"""A connector that reads nothing from outside: each run makes a few numbered notes.

It proves the plumbing (on and off by configuration, cursors, raw files, events, doctor) without any
account or key. Its notes go into memory like any other event, so the graph worker will spend a little
on them; switch it off once you have seen it work.

    CONNECTORS=dummy context-engine jobs --once
"""

from __future__ import annotations

import json

from .base import Auth, Connector, Event, FetchResult, Setting


class DummyConnector(Connector):
    name = "dummy"
    title = "Dummy"
    description = "Makes a few numbered notes per run, to show connectors working."
    auth = Auth.NONE
    schedule = "*/30 * * * *"
    settings = (
        Setting("DUMMY_ITEMS", required=False, secret=False, default="3", help="notes made per run (at most 100)"),
        Setting("DUMMY_GROUP", required=False, secret=False, help="the memory group the notes go to (default group if unset)"),
    )

    def check(self, ctx):
        count = int(ctx.setting("DUMMY_ITEMS", "3"))
        if not 0 <= count <= 100:
            raise ValueError("DUMMY_ITEMS must be between 0 and 100")
        return f"makes {count} notes per run"

    def fetch(self, ctx, cursor):
        last = int((cursor or {}).get("last", 0))
        count = min(max(int(ctx.setting("DUMMY_ITEMS", "3")), 0), 100)
        items = [{"n": n, "made_at": ctx.now.isoformat()} for n in range(last + 1, last + count + 1)]
        for item in items:
            if ctx.can_store:
                ctx.put_raw(f"notes/{item['n']}.json", json.dumps(item), "application/json", external_id=str(item["n"]))
        return FetchResult(items=items, cursor={"last": last + count})

    def to_events(self, ctx, items):
        return [
            Event(
                name=f"Dummy note {item['n']}",
                body=f"Dummy note number {item['n']}, made by the dummy connector at {item['made_at']}.",
                kind="note", trust="low", group=ctx.setting("DUMMY_GROUP"),
                dedupe_key=str(item["n"]),
            )
            for item in items
        ]
