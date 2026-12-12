"""Health per role.

Each long-running role (serve, worker, jobs) touches a heartbeat file in ``CONTEXT_HEALTH_DIR`` while
its loop is alive, and records a heartbeat row in the database now and then (for doctor). A container's
health check runs ``context-engine health``: every role that started in this container must have beaten
recently. ``serve`` also answers ``GET /health`` over HTTP.
"""

from __future__ import annotations

import logging
import os
import socket
import time
from pathlib import Path

log = logging.getLogger("context_engine.health")
BEAT_SECONDS = 15          # a role's loop beats at least this often
STALE_SECONDS = 120        # a beat older than this means the role is stuck or dead
DB_BEAT_SECONDS = 60       # how often a role records its beat in the database
INSTANCE = os.environ.get("RAILWAY_REPLICA_ID") or os.environ.get("HOSTNAME") or socket.gethostname()


class Heart:
    """Beats for one role. Cheap to call often: files are touched at most every BEAT_SECONDS / 3 and the
    database written at most every DB_BEAT_SECONDS."""

    def __init__(self, role, folder="/tmp/context-engine", store=None, clock=time.time):
        self.role, self.store, self.clock = role, store, clock
        self.path = Path(folder) / f"{role}.beat"
        self._file_at = self._db_at = 0.0

    def beat(self, detail=None):
        now = self.clock()
        if now - self._file_at >= BEAT_SECONDS / 3:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(str(now), encoding="utf-8")
                self._file_at = now
            except OSError as error:
                log.warning("could not write %s: %s", self.path, error)
        if self.store is not None and now - self._db_at >= DB_BEAT_SECONDS:
            self._db_at = now
            try:
                self.store.beat(self.role, INSTANCE, detail)
            except Exception as error:  # a heartbeat must never take a role down
                log.warning("could not record the %s heartbeat: %s", self.role, type(error).__name__)

    def stop(self):
        try:
            self.path.unlink()
        except OSError:
            pass


def check(folder="/tmp/context-engine", roles=None, clock=time.time, stale=STALE_SECONDS):
    """(ok, {role: age in seconds or None}). With no roles named, every role with a beat file is checked;
    no beat file at all is unhealthy (nothing has started)."""
    folder = Path(folder)
    found = {p.stem: p for p in folder.glob("*.beat")} if folder.is_dir() else {}
    roles = roles or sorted(found)
    ages = {}
    for role in roles:
        path = found.get(role) or folder / f"{role}.beat"
        try:
            ages[role] = clock() - float(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            ages[role] = None
    ok = bool(ages) and all(age is not None and age < stale for age in ages.values())
    return ok, ages
