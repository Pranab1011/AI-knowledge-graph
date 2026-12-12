"""``ai-knowledge-graph doctor``: what is configured, what is missing, and whether each part can be reached.

It never prints a secret, and never imports a disabled connector.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

from .connectors import registry
from .connectors.config import ConfigError, load_options, resolve_settings
from .connectors.runner import Context, call
from .core.cron import Cron, CronError
from .core.migrate import all_migrations, pending
from .core.profile import load_profile
from .core.storage import storage_from_settings
from .core.store import Store

MARK = {"ok": "ok  ", "warn": "warn", "fail": "FAIL", "off": "off ", "skip": "skip"}


@dataclass
class Check:
    section: str
    name: str
    status: str          # ok | warn | fail | off | skip
    detail: str = ""


def _where(url):
    """A database or graph URL without its credentials."""
    try:
        parts = urlparse(url or "")
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{parts.hostname}{port}{parts.path or ''}"
    except ValueError:
        return "(unparseable URL)"


def _reason(error):
    lines = str(error).splitlines()
    return f"{type(error).__name__}: {lines[0][:200]}" if lines else type(error).__name__


class Doctor:
    def __init__(self, settings, offline=False, extra_connectors=None):
        self.settings = settings
        self.offline = offline
        self.extra = extra_connectors
        self.checks = []
        self.database_ok = False

    def add(self, section, name, status, detail=""):
        self.checks.append(Check(section, name, status, detail))

    @property
    def failed(self):
        return any(c.status == "fail" for c in self.checks)

    def run(self):
        self.core_settings()
        if not self.offline:
            self.connectivity()
        self.connectors()
        if not self.offline and self.database_ok:
            self.roles()
        return self

    def setting(self, name, ok, detail, problem):
        self.add("settings", name, "ok" if ok else "fail", detail if ok else problem)

    def core_settings(self):
        s = self.settings
        self.setting("database", s.database_url, f"{_where(s.database_url)}, schema {s.db_schema}",
                     "DATABASE_URL is not set")
        self.setting("graph", s.neo4j_uri and s.neo4j_password, _where(s.neo4j_uri),
                     "NEO4J_URI and NEO4J_PASSWORD must both be set")
        self.setting("model", s.anthropic_api_key, f"{s.model}, effort {s.effort}", "ANTHROPIC_API_KEY is not set")
        self.setting("embeddings", s.voyage_api_key, f"{s.embedding_model}, {s.embedding_dimensions} dimensions",
                     "VOYAGE_API_KEY is not set")
        try:
            profile = load_profile(s.profile, s.team)
            self.add("settings", "profile", "ok",
                     f"{profile.name}: {len(profile.entity_types)} entity types, {len(profile.edge_types)} relations, "
                     f"{len(profile.measures)} measures")
        except Exception as error:
            self.add("settings", "profile", "fail", f"{s.profile}: {error}")
        if s.storage_backend == "s3":
            self.setting("storage", s.s3_bucket, f"S3 bucket {s.s3_bucket} at {s.s3_endpoint_url or 'AWS'}",
                         "S3_BUCKET is not set")
        elif s.storage_backend == "local":
            self.add("settings", "storage", "ok", f"local folder {s.storage_path}")
        else:
            self.add("settings", "storage", "ok", "none (raw files are not kept)")
        graph_cap = "uncapped" if s.worker_daily_usd is None else f"{s.worker_daily_usd} USD/day"
        self.add("settings", "spending", "ok", f"connectors {s.daily_usd} USD/day; graph {graph_cap}")
        if s.get("GRAPHITI_TELEMETRY_ENABLED", "false").lower() == "false":
            self.add("settings", "telemetry", "ok", "Graphiti telemetry off")
        else:
            self.add("settings", "telemetry", "warn", "Graphiti telemetry is on")

    def connectivity(self):
        s = self.settings
        if s.database_url:
            self.reach("database", self._database)
        if s.neo4j_uri and s.neo4j_password:
            self.reach("graph", self._graph)
        if s.anthropic_api_key:
            self.reach("model", self._model)
        if s.voyage_api_key:
            self.add("reach", "embeddings", "skip", "not contacted (a check would cost an embedding)")
        self.reach("storage", self._storage)

    def reach(self, name, check):
        try:
            status, detail = check()
        except Exception as error:
            status, detail = "fail", _reason(error)
        self.add("reach", name, status, detail)

    def _database(self):
        missing = pending(self.settings.database_url, self.settings.db_schema, self._migrations())
        if missing:
            return "warn", f"reachable; run `ai-knowledge-graph migrate` ({len(missing)} migrations to apply)"
        self.database_ok = True
        return "ok", "reachable, schema up to date"

    def _graph(self):
        from neo4j import GraphDatabase

        uri, user, password, database = self.settings.neo4j()
        with GraphDatabase.driver(uri, auth=(user, password)) as driver:
            driver.execute_query("RETURN 1", database_=database)
        return "ok", f"reachable, database {database}"

    def _model(self):
        from anthropic import Anthropic

        Anthropic(api_key=self.settings.anthropic_api_key, max_retries=1).models.retrieve(self.settings.model)
        return "ok", f"{self.settings.model} available"

    def _storage(self):
        storage = storage_from_settings(self.settings)
        storage.check()
        return "ok", storage.describe()

    def _migrations(self):
        return all_migrations([(c.name, c.migrations) for c in self.enabled_connectors(quiet=True) if c.migrations])

    def enabled_connectors(self, quiet=False):
        """The connectors that are on. `quiet` leaves out any that cannot be loaded, instead of raising."""
        try:
            options = load_options(self.settings)
        except ConfigError:
            return []
        out = []
        for name, option in sorted(options.items()):
            if not option.enabled:
                continue
            try:
                out.append(registry.load(name, self.extra))
            except Exception:
                if not quiet:
                    raise
        return out

    def connectors(self):
        try:
            options = load_options(self.settings)
        except Exception as error:
            self.add("connectors", "config", "fail", f"{self.settings.connectors_file}: {error}")
            return
        known = set(registry.available()) | set(self.extra or {})
        source = "CONNECTORS" if self.settings.connectors is not None else self.settings.connectors_file
        for name in sorted(known | set(options)):
            option = options.get(name)
            if not option or not option.enabled:
                self.add("connectors", name, "off", "disabled" if name in known else "named in config but not installed")
                continue
            if name not in known:
                self.add("connectors", name, "fail", f"enabled in {source} but no such connector is installed")
                continue
            self._connector(name, option)

    def _connector(self, name, option):
        try:
            connector = registry.load(name, self.extra)
        except Exception as error:
            self.add("connectors", name, "fail", f"cannot be loaded: {type(error).__name__}: {error}")
            return
        resolved = resolve_settings(connector.settings, option, self.settings)
        problems, notes = [], [f"auth {connector.auth.value}"]
        if resolved.missing:
            problems.append("missing " + ", ".join(resolved.missing))
        if resolved.misplaced:
            problems.append("secrets must come from the environment, not connectors.yaml: " + ", ".join(resolved.misplaced))
        try:
            notes.append(f"schedule {Cron(option.schedule or connector.schedule).expression}")
        except CronError as error:
            problems.append(f"bad schedule: {error}")
        if connector.uses_storage and self.settings.storage_backend == "none":
            problems.append("needs storage (STORAGE_BACKEND is none)")
        if problems:
            self.add("connectors", name, "fail", "; ".join(problems))
            return
        if self.offline:
            self.add("connectors", name, "ok", "enabled, settings complete; " + ", ".join(notes))
            return
        try:
            result = asyncio.run(call(connector.check, Context(name, "", resolved.values, self.settings)))
            self.add("connectors", name, "ok", f"enabled, {result}; " + ", ".join(notes))
        except Exception as error:
            self.add("connectors", name, "fail", f"check failed: {type(error).__name__}: {error}")

    def roles(self):
        try:
            store = Store.from_settings(self.settings)
            beats = store.heartbeats()
            states = store.connector_states()
        except Exception as error:
            self.add("roles", "heartbeats", "warn", f"could not be read: {type(error).__name__}")
            return
        now = datetime.now(timezone.utc)
        seen = {}
        for beat in beats:
            seen.setdefault(beat["role"], beat)
        for role in ("worker", "jobs"):
            beat = seen.get(role)
            if not beat:
                self.add("roles", role, "warn", "never seen")
                continue
            age = (now - beat["beat_at"]).total_seconds()
            self.add("roles", role, "ok" if age < 300 else "warn",
                     f"last seen {int(age)}s ago on {beat['instance']}")
        for state in states:
            label = state["connector"] + (f" ({state['account']})" if state["account"] else "")
            detail = "last good run never"
            if state["last_ok_at"]:
                detail = f"last good run {state['last_ok_at'].astimezone(timezone.utc):%Y-%m-%d %H:%M UTC}"
            if state["last_error"]:
                detail += f"; last error: {state['last_error'][:160]}"
            self.add("runs", label, "warn" if state["last_error"] else "ok", detail)

    def text(self):
        lines, section = [], None
        for check in self.checks:
            if check.section != section:
                section = check.section
                lines.append(f"\n{section}")
            lines.append(f"  [{MARK[check.status]}] {check.name:14} {check.detail}")
        lines.append("\n" + ("Problems found." if self.failed else "No problems found."))
        return "\n".join(lines).lstrip("\n")

    def json(self):
        return json.dumps({"ok": not self.failed, "checks": [asdict(c) for c in self.checks]}, indent=2)


def main(settings, offline=False, as_json=False):
    doctor = Doctor(settings, offline=offline).run()
    print(doctor.json() if as_json else doctor.text())
    return 1 if doctor.failed else 0
