"""The ``serve`` role: an MCP server at ``/mcp``, and ``/health``.

The bearer token names the person, and what their assistant saves is attributed to them.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
from datetime import datetime, timezone

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from .core.health import FILE_BEAT_SECONDS, Heart
from .core.loop import wait
from .core.memory import Memory
from .core.profile import get_profile
from .core.redact import redact
from .core.store import Store
from .core.worker import Worker

log = logging.getLogger("ai_knowledge_graph.server")
person_var = contextvars.ContextVar("person", default=None)
PUBLIC_PATHS = ("/health",)


class State:
    store = None
    memory = None
    settings = None
    profile = None


state = State()


def _person():
    person = person_var.get()
    if not person:
        raise PermissionError("No person is attached to this request.")
    return person


async def _call(fn, *args, **kwargs):
    return await asyncio.to_thread(fn, *args, **kwargs)


async def _group(name):
    if not name:
        return None
    if name.strip().lower() == state.settings.default_group:
        return {"key": state.settings.default_group, "name": state.settings.default_group, "pointers": {}}
    found = await _call(state.store.find_group, name)
    if not found:
        known = ", ".join(f"{g['key']} ({g['name']})" for g in await _call(state.store.groups))
        label = state.profile.group_label
        raise ValueError(f"No single {label} matches {name!r}. Known: {known or 'none registered yet'}")
    return found


def _render_source(source):
    text = f"{source['kind']} by {source['by']}"
    if source.get("date"):
        text += f" on {source['date']}"
    if source.get("event"):
        text += f" [event {source['event']}]"
    return text


def _render_fact(fact):
    line = f"- [{fact['id']}] {fact['fact']}"
    dates = []
    if fact["true_from"]:
        dates.append(f"true from {fact['true_from']}")
    if fact["true_until"]:
        dates.append(f"until {fact['true_until']}")
    if fact["recorded"]:
        dates.append(f"recorded {fact['recorded']}")
    line += f" ({fact['relation']}; {', '.join(dates)})"
    if fact["sources"]:
        line += " · source: " + "; ".join(map(_render_source, fact["sources"]))
    if fact["check_live"]:
        line += f" · older than {state.settings.stale_after_days} days: check live data before relying on it"
    if fact["retired_note"]:
        line += f" · retired: {fact['retired_note']}"
    return line


async def recall(query: str, group: str | None = None) -> str:
    found = await _group(group)
    groups = [found["key"]] if found else None
    facts = await state.memory.recall(query, group_ids=groups)
    current = [f for f in facts if f["status"] == "current"]
    retired = [f for f in facts if f["status"] == "retired"]
    recent = await _call(state.store.recent_episodes, groups, 6)
    out = [f"# Memory: {query}"]
    if found:
        out.append(f"{state.profile.group_label.title()}: {found['name']} (key `{found['key']}`)")
        if found.get("pointers"):
            out.append("Where to look for live data: " + json.dumps(found["pointers"]))
    out.append("\n## True now\n" + ("\n".join(map(_render_fact, current)) or "Nothing recorded yet."))
    if retired:
        out.append("\n## Older or retired\n" + "\n".join(map(_render_fact, retired)))
    if recent:
        out.append("\n## Recent events\n" + "\n".join(
            f"- {e['reference_time'].astimezone(timezone.utc):%Y-%m-%d} {e['kind']} by {e['author']}: {e['name']}"
            + ("" if e["status"] == "done" else f" ({e['status']}, not yet in the facts above)")
            for e in recent
        ))
    return "\n".join(out)


async def remember(text: str, group: str | None = None, when: str | None = None) -> str:
    person = _person()
    text = (text or "").strip()
    if not text:
        raise ValueError("Nothing to remember.")
    found = await _group(group)
    reference = datetime.now(timezone.utc)
    if when:
        reference = datetime.fromisoformat(when)
        reference = reference if reference.tzinfo else reference.replace(tzinfo=timezone.utc)
    episode_id = await _call(
        state.store.queue_episode,
        group_id=found["key"] if found else state.settings.default_group,
        kind="note", trust="high", author=person["id"], name=redact(text.splitlines()[0][:120]),
        body=redact(text), source_description=f"note from {person['name']}", reference_time=reference,
    )
    if episode_id is None:
        return "Already saved."
    return f"Saved as event {episode_id}. It will appear in recall within a few minutes, attributed to {person['name']}."


async def correct(fact_id: str, note: str, action: str = "retire", replacement: str | None = None) -> str:
    person = _person()
    result = await state.memory.correct(fact_id, action, redact(note), person["id"],
                                        redact(replacement) if replacement else None)
    text = f"{action.title()}d: \"{result['fact']}\"."
    if result["replacement_event"]:
        text += f" The correction is saved as event {result['replacement_event']}."
    return text


def _describe(profile):
    label = profile.group_label
    return {
        "recall": (f"Search memory. Give a question and, if it is about one {label}, its name or key as `group`. "
                   "Returns facts true now, older and retired facts with their dates, each with its source, "
                   "plus recent events."),
        "remember": ("Save something worth knowing later: a decision and why, a preference or constraint, a lesson, "
                     f"who someone is. Write it as you would tell a colleague, with names and reasons. `group` is the "
                     f"{label} it is about, if any. `when` is the ISO date it happened if not today."),
        "correct": ("Fix memory. `retire` marks a fact as no longer true (it is kept, with an end date and your note); "
                    "`restore` undoes a retirement. Give `replacement` to record what is true instead. Fact ids "
                    "come from recall."),
    }


def build_mcp(profile):
    mcp = FastMCP("ai-knowledge-graph", instructions=profile.server_instructions, host="0.0.0.0",
                  stateless_http=True, json_response=True)
    descriptions = _describe(profile)
    for fn in (recall, remember, correct):
        mcp.add_tool(fn, name=fn.__name__, description=descriptions[fn.__name__])
    return mcp


async def health(request: Request):
    try:
        queue = await _call(state.store.queue_counts)
    except Exception as error:
        return JSONResponse({"ok": False, "role": "serve", "error": type(error).__name__}, status_code=503)
    return JSONResponse({"ok": True, "role": "serve", "queue": queue})


class Auth:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in PUBLIC_PATHS:
            return await self.app(scope, receive, send)
        header = dict(scope.get("headers") or []).get(b"authorization", b"").decode()
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        person = await _call(state.store.person_for_token, token) if token else None
        if not person:
            return await JSONResponse({"error": "A valid personal token is required."}, status_code=401)(scope, receive, send)
        reset = person_var.set(person)
        try:
            await self.app(scope, receive, send)
        finally:
            person_var.reset(reset)


def create_app(store, memory, settings, profile, run_worker=False, heart=None):
    state.store, state.memory, state.settings, state.profile = store, memory, settings, profile
    mcp = build_mcp(profile)
    mcp_app = mcp.streamable_http_app()

    @contextlib.asynccontextmanager
    async def lifespan(app):
        stop = asyncio.Event()
        tasks = []
        async with mcp.session_manager.run():
            if heart:
                tasks.append(asyncio.create_task(_beat(heart, stop)))
            if run_worker:
                await memory.setup()
                worker = Worker(store, memory, settings, Heart("worker", settings.health_dir, store))
                tasks.append(asyncio.create_task(worker.run(stop)))
            yield
            stop.set()
            for task in tasks:
                await task
            await memory.close()

    app = Starlette(routes=[Route("/health", health), Mount("/", app=mcp_app)], lifespan=lifespan)
    return Auth(app)


async def _beat(heart, stop):
    while not stop.is_set():
        heart.beat()
        await wait(stop, FILE_BEAT_SECONDS)
    heart.stop()


def main(settings, with_worker=False, port=None):
    profile = get_profile()
    store = Store.from_settings(settings, profile.mask_amounts)
    app = create_app(store, Memory(store, profile, settings), settings, profile,
                     run_worker=with_worker or settings.serve_with_worker, heart=Heart("serve", settings.health_dir))
    uvicorn.run(app, host="0.0.0.0", port=port or settings.port)
