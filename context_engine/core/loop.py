"""What the long-running roles share: stopping on a signal, and sleeping until then."""

from __future__ import annotations

import asyncio
import contextlib
import signal


def stop_on_signal():
    """An event that SIGTERM or SIGINT sets. Call it inside a running loop."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    return stop


async def wait(stop, seconds):
    """Sleeps for `seconds`, or until `stop` is set."""
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)
