"""Moves saved events into the graph, one at a time, oldest first.

Saving an event makes several model calls and can take tens of seconds, so `remember` and the
connectors only queue it. Events go in one at a time because Graphiti resolves each against what is
already in the graph, and in date order so contradictions are judged in the order things happened. A
failed event is retried up to store.MAX_ATTEMPTS times, then left as 'failed' with its error for a
person to look at; it is never dropped.

With ``CONTEXT_WORKER_DAILY_USD`` set, the worker stops taking events once the day's graph extraction
has cost that much, and carries on the next day (UTC).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

log = logging.getLogger("context_engine.worker")
IDLE_SECONDS = 5
BUDGET_WAIT_SECONDS = 300
GRAPH_SOURCE = "graph"


class Worker:
    def __init__(self, store, memory, settings, heart=None):
        self.store, self.memory, self.settings, self.heart = store, memory, settings, heart

    def over_budget(self):
        cap = self.settings.worker_daily_usd
        return cap is not None and self.store.spent(source=GRAPH_SOURCE) >= cap

    async def process_one(self):
        """Processes the next waiting event. Returns False when there was nothing to do."""
        episode = await asyncio.to_thread(self.store.claim_episode)
        if not episode:
            return False
        try:
            uuid, input_tokens, output_tokens = await self.memory.ingest(episode)
        except Exception as error:  # one bad event must not stop the queue
            log.exception("event %s failed", episode["id"])
            await asyncio.to_thread(self.store.fail_episode, episode["id"], f"{type(error).__name__}: {error}")
        else:
            await asyncio.to_thread(self.store.finish_episode, episode["id"], uuid, input_tokens, output_tokens)
            usd = self.settings.cost_usd(input_tokens, output_tokens)
            await asyncio.to_thread(self.store.add_usage, GRAPH_SOURCE, input_tokens, output_tokens, usd)
            log.info("event %s in graph (%s in / %s out tokens)", episode["id"], input_tokens, output_tokens)
        return True

    async def run(self, stop):
        released = await asyncio.to_thread(self.store.release_interrupted)
        if released:
            log.info("returned %s interrupted events to the queue", released)
        while not stop.is_set():
            wait = IDLE_SECONDS
            try:
                if await asyncio.to_thread(self.over_budget):
                    log.info("today's graph budget (%s USD) is spent; waiting", self.settings.worker_daily_usd)
                    busy, wait = False, BUDGET_WAIT_SECONDS
                else:
                    busy = await self.process_one()
            except Exception:  # the database being briefly unreachable must not kill the worker
                log.exception("worker could not reach the store")
                busy = False
            if self.heart:
                self.heart.beat({"at": datetime.now(timezone.utc).isoformat()})
            if not busy:
                await _sleep_until(stop, wait)


async def _sleep_until(stop, seconds):
    """Waits `seconds`, waking early if stopped, in short steps so the heartbeat stays fresh."""
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while not stop.is_set() and loop.time() < end:
        try:
            await asyncio.wait_for(stop.wait(), timeout=min(5, end - loop.time()))
        except asyncio.TimeoutError:
            pass


def main(settings=None):
    """The `worker` role: the queue into the graph, until SIGTERM."""
    import signal

    from ..settings import get_settings
    from .health import Heart
    from .memory import Memory
    from .profile import get_profile
    from .store import Store

    settings = settings or get_settings()
    profile = get_profile()
    store = Store(settings.database_url, settings.db_schema, default_group=settings.default_group,
                  mask_amounts=profile.mask_amounts)
    memory = Memory(store, profile=profile, settings=settings)
    heart = Heart("worker", settings.health_dir, store)

    async def go():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for name in ("SIGTERM", "SIGINT"):
            loop.add_signal_handler(getattr(signal, name), stop.set)
        heart.beat()
        await memory.setup()
        log.info("graph ready; waiting for events")
        try:
            await Worker(store, memory, settings, heart).run(stop)
        finally:
            heart.stop()
            await memory.close()

    asyncio.run(go())
