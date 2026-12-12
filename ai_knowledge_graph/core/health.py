"""Heartbeats.

Each long-running role touches a file while its loop is alive, for the container's health check, and
now and then a database row, for doctor.
"""

from __future__ import annotations

import contextlib
import logging
import os
import socket
import time
from pathlib import Path

log = logging.getLogger("ai_knowledge_graph.health")
FILE_BEAT_SECONDS = 5
DB_BEAT_SECONDS = 60
STALE_SECONDS = 120        # older than this, the role is stuck or dead
INSTANCE = os.environ.get("RAILWAY_REPLICA_ID") or os.environ.get("HOSTNAME") or socket.gethostname()


class Heart:
    """One role's heartbeat. Writes are throttled, so a loop can call beat() on every pass."""

    def __init__(self, role, folder, store=None, clock=time.time):
        self.role, self.store, self.clock = role, store, clock
        self.path = Path(folder) / f"{role}.beat"
        self._file_at = self._db_at = 0.0

    def beat(self, detail=None):
        now = self.clock()
        if now - self._file_at >= FILE_BEAT_SECONDS:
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
        with contextlib.suppress(OSError):
            self.path.unlink()


def check(folder, roles=None, clock=time.time):
    """(ok, {role: seconds since its last beat, or None}), for the named roles or every one that started here."""
    folder = Path(folder)
    ages = {}
    for role in roles or sorted(path.stem for path in folder.glob("*.beat")):
        try:
            ages[role] = clock() - float((folder / f"{role}.beat").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            ages[role] = None
    ok = bool(ages) and all(age is not None and age < STALE_SECONDS for age in ages.values())
    return ok, ages
