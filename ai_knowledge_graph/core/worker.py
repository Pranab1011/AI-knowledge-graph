"""The ``worker`` role: moves saved events into the graph.

One at a time and in date order, because Graphiti resolves each event against what is already there.
"""

from __future__ import annotations

import asyncio
import logging

from .health import FILE_BEAT_SECONDS, Heart
from .loop import stop_on_signal, wait
from .memory import Memory
from .profile import get_profile
from .store import GRAPH_SOURCE, Store

log = logging.getLogger("ai_knowledge_graph.worker")
IDLE_SECONDS = 5
BUDGET_WAIT_SECONDS = 300


class Worker:
    def __init__(self, store, memory, settings, heart=None):
        self.store, self.memory, self.settings, self.heart = store, memory, settings, heart

    def over_budget(self):
        cap = self.settings.worker_daily_usd
        return cap is not None and self.store.spent(source=GRAPH_SOURCE) >= cap

    async def process_one(self):
        """Returns False when the queue is empty."""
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
            pause = IDLE_SECONDS
            try:
                if await asyncio.to_thread(self.over_budget):
                    log.info("today's graph budget (%s USD) is spent; waiting", self.settings.worker_daily_usd)
                    busy, pause = False, BUDGET_WAIT_SECONDS
                else:
                    busy = await self.process_one()
            except Exception:  # the database being briefly unreachable must not kill the worker
                log.exception("worker could not reach the store")
                busy = False
            if self.heart:
                self.heart.beat()
            if not busy:
                await _idle(stop, pause, self.heart)


async def _idle(stop, seconds, heart):
    """Waits, beating often enough to stay healthy."""
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while not stop.is_set() and (left := end - loop.time()) > 0:
        if heart:
            heart.beat()
        await wait(stop, min(FILE_BEAT_SECONDS, left))


def main(settings):
    profile = get_profile()
    store = Store.from_settings(settings, profile.mask_amounts)
    memory = Memory(store, profile, settings)
    heart = Heart("worker", settings.health_dir, store)

    async def go():
        stop = stop_on_signal()
        heart.beat()
        await memory.setup()
        log.info("graph ready; waiting for events")
        try:
            await Worker(store, memory, settings, heart).run(stop)
        finally:
            heart.stop()
            await memory.close()

    asyncio.run(go())
