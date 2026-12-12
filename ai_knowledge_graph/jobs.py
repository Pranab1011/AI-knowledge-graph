"""The ``jobs`` role: runs enabled connectors, on their own schedules or once.

With ``--once`` the exit code is non-zero only if every connector failed, so one flaky source does not
mark the whole run as broken.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from .connectors import registry
from .connectors.config import load_options
from .connectors.runner import run_connector
from .core.cron import Cron
from .core.health import Heart
from .core.loop import stop_on_signal, wait
from .core.profile import get_profile
from .core.storage import storage_from_settings
from .core.store import Store

log = logging.getLogger("ai_knowledge_graph.jobs")
TICK_SECONDS = 20


class Jobs:
    def __init__(self, settings, store, storage, profile, extra_connectors=None):
        self.settings = settings
        self.store = store
        self.storage = storage
        self.profile = profile
        self.extra = extra_connectors

    def enabled(self, only=None):
        """[(connector, options)], importing only the connectors that are on."""
        options = load_options(self.settings)
        names = sorted(n for n, o in options.items() if o.enabled)
        if only:
            unknown = [n for n in only if n not in names]
            if unknown:
                raise SystemExit(f"Not enabled: {', '.join(unknown)} (enabled: {', '.join(names) or 'none'})")
            names = [n for n in names if n in only]
        return [(registry.load(name, self.extra), options[name]) for name in names]

    async def run(self, connector, option, trigger):
        report = await run_connector(connector, option, store=self.store, storage=self.storage, settings=self.settings,
                                     profile=self.profile, trigger=trigger)
        for account in report.accounts:
            label = connector.name + (f" ({account.account})" if account.account else "")
            log.info("%s: %s, %s items, %s events%s", label, account.status, account.items, account.events,
                     f" ({account.error})" if account.error else "")
        return report

    async def once(self, only=None):
        """Returns the exit code."""
        enabled = self.enabled(only)
        if not enabled:
            log.info("no connectors are enabled; nothing to do")
            return 0
        reports = []
        for connector, option in enabled:
            try:
                reports.append(await self.run(connector, option, "once"))
            except Exception:
                log.exception("%s failed", connector.name)
                reports.append(None)
        failed = sum(1 for r in reports if r is None or not r.ok)
        return 1 if failed == len(reports) else 0

    async def schedule(self, stop, heart=None, clock=lambda: datetime.now(timezone.utc)):
        """Starts each connector when its cron matches, unless its last run is still going."""
        enabled = self.enabled()
        crons = {c.name: Cron(o.schedule or c.schedule) for c, o in enabled}
        for connector, _ in enabled:
            log.info("%s: %s", connector.name, crons[connector.name].expression)
        if not enabled:
            log.info("no connectors are enabled; the scheduler is idle")
        running, last_slot = {}, {}
        while not stop.is_set():
            now = clock().replace(second=0, microsecond=0)
            for connector, option in enabled:
                name = connector.name
                if crons[name].matches(now) and last_slot.get(name) != now:
                    last_slot[name] = now
                    if name in running and not running[name].done():
                        log.warning("%s is still running; skipping %s", name, now.isoformat())
                        continue
                    running[name] = asyncio.create_task(self._safe_run(connector, option))
            if heart:
                heart.beat({"connectors": sorted(crons), "running": sorted(n for n, t in running.items() if not t.done())})
            await wait(stop, TICK_SECONDS)
        await asyncio.gather(*running.values())

    async def _safe_run(self, connector, option):
        try:
            await self.run(connector, option, "schedule")
        except Exception:
            log.exception("%s failed", connector.name)


def main(settings, once=False, only=None):
    profile = get_profile()
    store = Store.from_settings(settings, profile.mask_amounts)
    jobs = Jobs(settings, store, storage_from_settings(settings), profile)
    if once:
        return asyncio.run(jobs.once(only))
    heart = Heart("jobs", settings.health_dir, store)

    async def go():
        try:
            await jobs.schedule(stop_on_signal(), heart)
        finally:
            heart.stop()

    asyncio.run(go())
    return 0
