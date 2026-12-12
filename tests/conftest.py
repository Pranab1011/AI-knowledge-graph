import os
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["GRAPHITI_TELEMETRY_ENABLED"] = "false"

from context_engine import settings as settings_module  # noqa: E402
from context_engine.core import profile as profile_module  # noqa: E402


def make_settings(**env):
    """Settings from exactly these variables (nothing from the real environment or a .env file)."""
    base = {"CONNECTORS_FILE": "/nonexistent/connectors.yaml"}
    base.update({k: str(v) for k, v in env.items()})
    return settings_module.Settings.from_env(base)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """No test reads the developer's .env, Doppler or settings left by another test."""
    monkeypatch.setenv("CONTEXT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.delenv("DOPPLER_TOKEN", raising=False)
    settings_module.set_settings(make_settings())
    profile_module.set_profile(None)
    yield
    settings_module.set_settings(None)
    profile_module.set_profile(None)


class FakeStore:
    """The parts of Store connectors and the worker use, in memory."""

    def __init__(self, default_group="main"):
        self.default_group = default_group
        self.episodes, self.states, self.runs, self.objects, self.usage = [], {}, [], {}, []
        self.locked = set()

    def queue_episode(self, **row):
        if row.get("dedupe_key") and any(e.get("dedupe_key") == row["dedupe_key"] for e in self.episodes):
            return None
        self.episodes.append(row)
        return len(self.episodes)

    def connector_state(self, connector, account=""):
        return self.states.get((connector, account))

    def save_cursor(self, connector, account, cursor, items=0, events=0):
        state = self.states.setdefault((connector, account), {"cursor": None, "items": 0, "events": 0})
        state.update(cursor=cursor, items=state["items"] + items, events=state["events"] + events)

    def start_run(self, connector, account="", trigger="once"):
        self.runs.append({"connector": connector, "account": account, "trigger": trigger, "status": "running"})
        return len(self.runs)

    def finish_run(self, run_id, connector, account, status, items=0, events=0, error=None):
        self.runs[run_id - 1].update(status=status, items=items, events=events, error=error)

    def object_sha(self, path):
        return self.objects.get(path, {}).get("sha256")

    def save_object(self, connector, path, **fields):
        self.objects[path] = {"connector": connector, **fields}

    def add_usage(self, source, input_tokens, output_tokens, usd, day=None, calls=1):
        self.usage.append((source, input_tokens, output_tokens, usd))

    def spent(self, day=None, source=None, exclude=None):
        return sum(u[3] for u in self.usage if (source is None or u[0] == source) and (exclude is None or u[0] != exclude))

    @contextmanager
    def lock(self, name):
        if name in self.locked:
            yield False
            return
        self.locked.add(name)
        try:
            yield True
        finally:
            self.locked.discard(name)


NOW = datetime(2026, 3, 2, 12, 0, tzinfo=timezone.utc)
