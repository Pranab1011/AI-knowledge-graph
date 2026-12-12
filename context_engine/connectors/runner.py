"""Runs a connector: cursor in, items fetched, events saved, cursor out.

For each account of the connector, under a lock so two runs never overlap:

1. read its cursor from ``connector_state``;
2. ``fetch`` (retried on transient failures), keeping raw files through ``ctx.put_raw``;
3. ``to_events``; every event is redacted (and amounts masked, if the profile says so) and queued for
   the graph, de-duplicated by its ``dedupe_key``;
4. save the new cursor, and repeat while the connector says there is more (up to ``max_pages``).

The cursor moves only after a page's events are saved, so a crash re-reads at most one page, and the
dedupe keys stop that page being saved twice. Model calls inside a connector go through ``ctx.write``,
which stops the run once the day's spend cap is reached; the run is then 'partial' and resumes from
its cursor next time.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from ..core.redact import mask_amounts, redact
from .base import ConnectorError, Event, FetchResult, RetryableError
from .config import resolve_settings

log = logging.getLogger("context_engine.connectors")
_KIND = re.compile(r"^[a-z][a-z0-9_]*$")
_GROUP = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
GRAPH_SOURCE = "graph"


class BudgetExceeded(RuntimeError):
    pass


class Budget:
    """The daily model spend cap: one per connector (connectors.yaml `daily_usd`) and one for all
    connectors together (CONTEXT_DAILY_USD). The graph worker's own spending is capped separately."""

    def __init__(self, store, source, total_cap, own_cap=None):
        self.store, self.source, self.total_cap, self.own_cap = store, source, total_cap, own_cap

    def check(self):
        if self.own_cap is not None and self.store.spent(source=self.source) >= self.own_cap:
            raise BudgetExceeded(f"{self.source} has spent its {self.own_cap} USD for today")
        if self.total_cap is not None and self.store.spent(exclude=GRAPH_SOURCE) >= self.total_cap:
            raise BudgetExceeded(f"connectors have spent today's {self.total_cap} USD (CONTEXT_DAILY_USD)")

    def record(self, input_tokens, output_tokens, usd):
        self.store.add_usage(self.source, input_tokens, output_tokens, usd)


class Context:
    """What a connector's fetch and to_events receive."""

    def __init__(self, connector, account, values, settings, store, storage, budget, profile=None, writer=None,
                 now=None):
        self.connector, self.account, self.values = connector, account, values
        self.engine = settings
        self.store, self.storage, self.budget, self.profile = store, storage, budget, profile
        self._writer = writer
        self.now = now or datetime.now(timezone.utc)
        self.log = logging.getLogger(f"context_engine.connectors.{connector}")

    def setting(self, name, default=None):
        value = self.values.get(name)
        return default if value is None else value

    @property
    def can_store(self):
        return self.storage is not None and self.storage.kind != "none"

    def put_raw(self, path, data, content_type=None, external_id=None, occurred_at=None, attributes=None):
        """Keeps a raw file under <connector>/[<account>/]<path>. A file with the same content is not
        written again. Returns the stored path."""
        if isinstance(data, str):
            data = data.encode("utf-8")
        prefix = self.connector + "/" + (f"{self.account}/" if self.account else "")
        full = prefix + str(path).lstrip("/")
        sha = hashlib.sha256(data).hexdigest()
        if self.store.object_sha(full) == sha:
            return full
        self.storage.put(full, data, content_type)
        self.store.save_object(self.connector, full, sha256=sha, size=len(data), content_type=content_type,
                               external_id=external_id, occurred_at=occurred_at, attributes=attributes)
        return full

    async def write(self, system, prompt, max_tokens=1200):
        """A model call within the daily cap. The prompt is redacted first. Returns the text."""
        self.budget.check()
        writer = self._writer
        if writer is None:
            from ..core.llm import write as writer
        text, input_tokens, output_tokens = await writer(redact(system), redact(prompt), max_tokens)
        self.budget.record(input_tokens, output_tokens, self.engine.cost_usd(input_tokens, output_tokens))
        return text


def _transient(error):
    if isinstance(error, RetryableError):
        return True
    if isinstance(error, ConnectorError):
        return False
    if isinstance(error, (TimeoutError, ConnectionError, asyncio.TimeoutError)):
        return True
    try:
        import httpx

        if isinstance(error, httpx.TransportError):
            return True
        if isinstance(error, httpx.HTTPStatusError):
            return error.response.status_code in (408, 425, 429, 500, 502, 503, 504)
    except ImportError:  # pragma: no cover
        pass
    return False


async def call(fn, *args):
    result = fn(*args)
    if inspect.isawaitable(result):
        result = await result
    return result


async def with_retries(fn, *args, attempts=4, base_delay=2.0, sleep=asyncio.sleep):
    for attempt in range(1, attempts + 1):
        try:
            return await call(fn, *args)
        except Exception as error:
            if attempt == attempts or not _transient(error):
                raise
            delay = min(base_delay * 2 ** (attempt - 1), 60)
            log.warning("%s failed (%s); retrying in %.0fs", getattr(fn, "__qualname__", fn), type(error).__name__, delay)
            await sleep(delay)


def clean_event(event: Event, connector, default_group, amounts=False):
    """The event as it is saved: redacted, amounts masked when asked, fields checked."""
    if not isinstance(event, Event):
        raise TypeError(f"{connector}: to_events must return Event objects")
    if not _KIND.match(event.kind or ""):
        raise ValueError(f"{connector}: bad event kind {event.kind!r}")
    group = event.group or default_group
    if not _GROUP.match(group):
        raise ValueError(f"{connector}: bad group key {group!r}")
    if event.trust not in ("exact", "high", "medium", "low"):
        raise ValueError(f"{connector}: bad trust {event.trust!r}")
    name, body = redact(event.name or ""), redact(event.body or "")
    if amounts:
        name, body = mask_amounts(name), mask_amounts(body)
    return dict(
        group_id=group, kind=event.kind, trust=event.trust, author=event.author or connector,
        name=(name.strip() or f"{connector} event")[:200], body=body,
        source_description=event.source_description or f"{event.kind} from the {connector} connector",
        reference_time=event.reference_time or datetime.now(timezone.utc),
        dedupe_key=f"{connector}:{event.dedupe_key}" if event.dedupe_key else None, source=connector,
    )


@dataclass
class AccountReport:
    account: str
    status: str = "ok"         # ok | partial | failed | skipped
    items: int = 0
    events: int = 0
    error: str | None = None


@dataclass
class RunReport:
    connector: str
    accounts: list = field(default_factory=list)

    @property
    def ok(self):
        return all(a.status in ("ok", "partial", "skipped") for a in self.accounts)

    @property
    def events(self):
        return sum(a.events for a in self.accounts)


async def run_connector(connector, option, *, store, storage, settings, profile=None, trigger="once", writer=None,
                        sleep=asyncio.sleep):
    resolved = resolve_settings(connector.settings, option, settings)
    report = RunReport(connector.name)
    if resolved.missing:
        report.accounts.append(AccountReport("", "failed", error="missing settings: " + ", ".join(resolved.missing)))
        return report
    budget = Budget(store, connector.name, settings.daily_usd, option.daily_usd if option else None)
    amounts = bool(profile and profile.mask_amounts)
    base = Context(connector.name, "", resolved.values, settings, store, storage, budget, profile, writer)
    try:
        accounts = await call(connector.accounts, base) or [""]
    except Exception as error:
        report.accounts.append(AccountReport("", "failed", error=f"accounts: {type(error).__name__}: {error}"))
        return report
    for account in accounts:
        ctx = Context(connector.name, account, resolved.values, settings, store, storage, budget, profile, writer)
        report.accounts.append(await _run_account(connector, ctx, store, settings, amounts, trigger, sleep))
    return report


async def _run_account(connector, ctx, store, settings, amounts, trigger, sleep):
    account = ctx.account
    result = AccountReport(account)
    with store.lock(f"connector:{connector.name}:{account}") as got:
        if not got:
            result.status, result.error = "skipped", "another run of this connector is in progress"
            return result
        run_id = await asyncio.to_thread(store.start_run, connector.name, account, trigger)
        try:
            state = await asyncio.to_thread(store.connector_state, connector.name, account)
            cursor = state["cursor"] if state else None
            for _page in range(max(1, connector.max_pages)):
                fetched = await with_retries(connector.fetch, ctx, cursor, sleep=sleep)
                if not isinstance(fetched, FetchResult):
                    raise TypeError(f"{connector.name}.fetch must return a FetchResult")
                events = await with_retries(connector.to_events, ctx, fetched.items, sleep=sleep) if fetched.items else []
                saved = 0
                for event in events or []:
                    row = clean_event(event, connector.name, settings.default_group, amounts)
                    if await asyncio.to_thread(lambda r=row: store.queue_episode(**r)) is not None:
                        saved += 1
                await asyncio.to_thread(store.save_cursor, connector.name, account, fetched.cursor, len(fetched.items), saved)
                cursor = fetched.cursor
                result.items += len(fetched.items)
                result.events += saved
                if not fetched.more:
                    break
        except BudgetExceeded as stopped:
            result.status, result.error = "partial", str(stopped)
            log.warning("%s%s: %s", connector.name, f" ({account})" if account else "", stopped)
        except Exception as error:
            result.status, result.error = "failed", f"{type(error).__name__}: {redact(str(error))}"
            log.exception("%s%s failed", connector.name, f" ({account})" if account else "")
        await asyncio.to_thread(store.finish_run, run_id, connector.name, account, result.status, result.items,
                                result.events, result.error)
    return result
