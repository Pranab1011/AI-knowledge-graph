"""``context-engine doctor``: what is configured, what is missing, and whether each part can be reached.

    context-engine doctor              # settings, connectivity, connectors, roles
    context-engine doctor --offline    # settings and connectors only; nothing is contacted
    context-engine doctor --json

It never prints a secret: settings show as set or missing, and URLs without their password. Disabled
connectors are listed by name and never imported. The exit code is 1 if anything failed.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

from .connectors import registry
from .connectors.config import ConfigError, load_options, resolve_settings
from .core.cron import Cron, CronError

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
        parts = urlparse(url)
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{parts.hostname}{port}{parts.path or ''}"
    except ValueError:
        return "(unparseable URL)"


class Doctor:
    def __init__(self, settings, offline=False, extra_connectors=None, store=None, storage=None):
        self.settings, self.offline, self.extra = settings, offline, extra_connectors
        self.checks, self._store, self._storage = [], store, storage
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

    # ---- settings -------------------------------------------------------------------------------

    def core_settings(self):
        s = self.settings
        self.add("settings", "database", "ok" if s.database_url else "fail",
                 f"{_where(s.database_url)}, schema {s.db_schema}" if s.database_url else "DATABASE_URL is not set")
        self.add("settings", "graph", "ok" if s.neo4j_uri and s.neo4j_password else "fail",
                 _where(s.neo4j_uri) if s.neo4j_uri and s.neo4j_password
                 else "NEO4J_URI and NEO4J_PASSWORD must both be set")
        self.add("settings", "model", "ok" if s.anthropic_api_key else "fail",
                 f"{s.model}, effort {s.effort}" if s.anthropic_api_key else "ANTHROPIC_API_KEY is not set")
        self.add("settings", "embeddings", "ok" if s.voyage_api_key else "fail",
                 f"{s.embedding_model}, {s.embedding_dimensions} dimensions" if s.voyage_api_key
                 else "VOYAGE_API_KEY is not set")
        try:
            from .core.profile import load_profile

            profile = load_profile(s.profile, s.team)
            self.add("settings", "profile", "ok",
                     f"{profile.name}: {len(profile.entity_types)} entity types, {len(profile.edge_types)} relations"
                     + (f", {len(profile.measures)} measures" if profile.measures else ""))
        except Exception as error:
            self.add("settings", "profile", "fail", f"{s.profile}: {error}")
        self.add("settings", "storage", "ok" if s.storage_backend != "s3" or s.s3_bucket else "fail",
                 {"local": f"local folder {s.storage_path}", "none": "none (raw files are not kept)",
                  "s3": f"S3 bucket {s.s3_bucket or '(S3_BUCKET missing)'}"
                        + (f" at {s.s3_endpoint_url}" if s.s3_endpoint_url else "")}[s.storage_backend])
        self.add("settings", "spending", "ok",
                 f"connectors {s.daily_usd} USD/day; graph "
                 + (f"{s.worker_daily_usd} USD/day" if s.worker_daily_usd is not None else "uncapped"))
        telemetry = s.get("GRAPHITI_TELEMETRY_ENABLED", "false").lower()
        self.add("settings", "telemetry", "ok" if telemetry == "false" else "warn",
                 "Graphiti telemetry off" if telemetry == "false" else "Graphiti telemetry is on")

    # ---- connectivity ---------------------------------------------------------------------------

    def connectivity(self):
        s = self.settings
        if s.database_url:
            try:
                from .core import migrate as migrations

                missing = migrations.pending(s.database_url, s.db_schema, self._migrations())
                self.database_ok = True
                self.add("reach", "database", "ok" if not missing else "warn",
                         "reachable, schema up to date" if not missing
                         else f"reachable; run `context-engine migrate` ({len(missing)} migrations to apply)")
                self.database_ok = not missing
            except Exception as error:
                self.add("reach", "database", "fail", f"{type(error).__name__}: {str(error).splitlines()[0][:200]}")
        if s.neo4j_uri and s.neo4j_password:
            try:
                from neo4j import GraphDatabase

                uri, user, password, database = s.neo4j()
                with GraphDatabase.driver(uri, auth=(user, password)) as driver:
                    driver.verify_connectivity()
                    driver.execute_query("RETURN 1", database_=database)
                self.add("reach", "graph", "ok", f"reachable, database {database}")
            except Exception as error:
                self.add("reach", "graph", "fail", f"{type(error).__name__}: {str(error).splitlines()[0][:200]}")
        if s.anthropic_api_key:
            try:
                from anthropic import Anthropic

                Anthropic(api_key=s.anthropic_api_key, max_retries=1).models.retrieve(s.model)
                self.add("reach", "model", "ok", f"{s.model} available")
            except Exception as error:
                self.add("reach", "model", "fail", f"{type(error).__name__}: {str(error).splitlines()[0][:200]}")
        if s.voyage_api_key:
            self.add("reach", "embeddings", "skip", "not contacted (a check would cost an embedding)")
        try:
            storage = self._storage or self._make_storage()
            storage.check()
            self.add("reach", "storage", "ok", storage.describe())
        except Exception as error:
            self.add("reach", "storage", "fail", f"{type(error).__name__}: {error}")

    def _make_storage(self):
        from .core.storage import storage_from_settings

        return storage_from_settings(self.settings)

    def _migrations(self):
        from .core.migrate import all_migrations

        dirs = []
        for connector, _option in self._enabled_connectors(quiet=True):
            if connector.migrations:
                dirs.append((connector.name, connector.migrations))
        return all_migrations(dirs)

    # ---- connectors -----------------------------------------------------------------------------

    def _enabled_connectors(self, quiet=False):
        try:
            options = load_options(self.settings)
        except ConfigError:
            return []
        out = []
        for name, option in sorted(options.items()):
            if option.enabled:
                try:
                    out.append((registry.load(name, self.extra), option))
                except Exception:
                    if not quiet:
                        raise
        return out

    def connectors(self):
        try:
            options = load_options(self.settings)
        except (ConfigError, Exception) as error:
            self.add("connectors", "config", "fail", f"{self.settings.connectors_file}: {error}")
            return
        known = dict(registry.available())
        known.update({name: "" for name in (self.extra or {})})
        source = "CONNECTORS" if self.settings.connectors is not None else self.settings.connectors_file
        for name in sorted(set(known) | set(options)):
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
            from .connectors.runner import Context, call

            ctx = Context(name, "", resolved.values, self.settings, None, None, None)
            result = asyncio.run(call(connector.check, ctx))
            self.add("connectors", name, "ok", f"enabled, {result}; " + ", ".join(notes))
        except Exception as error:
            self.add("connectors", name, "fail", f"check failed: {type(error).__name__}: {error}")

    # ---- roles ----------------------------------------------------------------------------------

    def roles(self):
        try:
            from .core.store import Store

            store = self._store or Store(self.settings.database_url, self.settings.db_schema,
                                         default_group=self.settings.default_group)
            beats = store.heartbeats()
            last_runs = store.connector_states()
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
        for state in last_runs:
            label = state["connector"] + (f" ({state['account']})" if state["account"] else "")
            status = "warn" if state["last_error"] else "ok"
            when = state["last_ok_at"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if state["last_ok_at"] else "never"
            self.add("runs", label, status, f"last good run {when}"
                     + (f"; last error: {state['last_error'][:160]}" if state["last_error"] else ""))

    # ---- output ---------------------------------------------------------------------------------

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


def main(offline=False, as_json=False, settings=None, out=print):
    from .settings import get_settings

    doctor = Doctor(settings or get_settings(), offline=offline).run()
    out(doctor.json() if as_json else doctor.text())
    return 1 if doctor.failed else 0
