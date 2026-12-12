"""The connector framework: on and off by configuration, settings, the runner's guarantees, jobs."""

import asyncio
import sys
from datetime import datetime, timezone

import pytest
from conftest import FakeStore, make_settings

from context_engine.connectors import registry
from context_engine.connectors.base import Auth, Connector, ConnectorError, Event, FetchResult, RetryableError, Setting
from context_engine.connectors.config import ConnectorOptions, enabled_names, load_options, resolve_settings
from context_engine.connectors.runner import run_connector, with_retries
from context_engine.core.profile import load_profile
from context_engine.core.storage import LocalStorage, NoStorage
from context_engine.jobs import Jobs


async def no_sleep(_):
    return None


def run(connector, store, storage=None, settings=None, option=None, profile=None, writer=None):
    settings = settings or make_settings()
    option = option or ConnectorOptions(connector.name, enabled=True)
    return asyncio.run(run_connector(connector, option, store=store, storage=storage or NoStorage(), settings=settings,
                                     profile=profile, writer=writer, sleep=no_sleep))


# ---- on and off -------------------------------------------------------------------------------

def write_config(tmp_path, text):
    path = tmp_path / "connectors.yaml"
    path.write_text(text)
    return str(path)


def test_nothing_is_on_by_default(tmp_path):
    assert enabled_names(make_settings()) == []
    assert enabled_names(make_settings(CONNECTORS_FILE=write_config(tmp_path, "connectors:\n  dummy: {}\n"))) == []


def test_file_and_environment(tmp_path):
    path = write_config(tmp_path, "connectors:\n  dummy:\n    enabled: true\n    schedule: '*/5 * * * *'\n"
                                  "    daily_usd: 0.5\n    settings: {DUMMY_ITEMS: 2}\n  other:\n    enabled: false\n")
    options = load_options(make_settings(CONNECTORS_FILE=path))
    assert options["dummy"].enabled and options["dummy"].schedule == "*/5 * * * *"
    assert options["dummy"].daily_usd == 0.5 and options["dummy"].settings == {"DUMMY_ITEMS": 2}
    # CONNECTORS decides exactly which are on; the file still gives their options.
    options = load_options(make_settings(CONNECTORS_FILE=path, CONNECTORS="other"))
    assert not options["dummy"].enabled and options["other"].enabled
    assert enabled_names(make_settings(CONNECTORS_FILE=path, CONNECTORS="")) == []


def test_a_disabled_connector_is_never_imported(monkeypatch, tmp_path):
    monkeypatch.setitem(registry.BUILTIN, "broken", "tests_missing_module.nowhere:Broken")
    settings = make_settings(CONNECTORS="dummy")
    jobs = Jobs(settings, FakeStore(), NoStorage(), load_profile("default"))
    assert [c.name for c, _ in jobs.enabled()] == ["dummy"]
    assert "tests_missing_module" not in sys.modules
    with pytest.raises(ModuleNotFoundError):
        Jobs(make_settings(CONNECTORS="broken"), FakeStore(), NoStorage(), None).enabled()


def test_registry_checks_names():
    class Misnamed(Connector):
        name = "something_else"

    with pytest.raises(ValueError, match="calls itself"):
        registry.load("mine", {"mine": Misnamed})
    with pytest.raises(registry.UnknownConnector):
        registry.load("nobody")


def test_settings_resolution():
    declared = (Setting("KEY_A"), Setting("PLAIN", secret=False), Setting("OPTIONAL", required=False, default="7"),
                Setting("SECRET_IN_FILE"))
    option = ConnectorOptions("x", True, settings={"PLAIN": "from-file", "SECRET_IN_FILE": "leaked"})
    resolved = resolve_settings(declared, option, make_settings(KEY_A="env"))
    assert resolved.values == {"KEY_A": "env", "PLAIN": "from-file", "OPTIONAL": "7", "SECRET_IN_FILE": None}
    assert resolved.missing == ["SECRET_IN_FILE"] and resolved.misplaced == ["SECRET_IN_FILE"]


# ---- the runner -------------------------------------------------------------------------------

def test_dummy_end_to_end_with_raw_files(tmp_path):
    store, storage = FakeStore(), LocalStorage(tmp_path)
    dummy = registry.load("dummy")
    report = run(dummy, store, storage)
    assert report.ok and report.events == 3
    assert [e["dedupe_key"] for e in store.episodes] == ["dummy:1", "dummy:2", "dummy:3"]
    assert store.episodes[0]["group_id"] == "main" and store.episodes[0]["source"] == "dummy"
    assert store.states[("dummy", "")]["cursor"] == {"last": 3}
    assert storage.list("dummy") == ["dummy/notes/1.json", "dummy/notes/2.json", "dummy/notes/3.json"]
    assert store.runs[-1]["status"] == "ok"
    report = run(dummy, store, storage, option=ConnectorOptions("dummy", True, settings={"DUMMY_ITEMS": 2}))
    assert [e["dedupe_key"] for e in store.episodes][-2:] == ["dummy:4", "dummy:5"]


class Pages(Connector):
    """Three pages of two items, then nothing; a secret and an amount in every body."""

    name = "pages"
    auth = Auth.API_KEY
    settings = (Setting("PAGES_KEY"),)

    def __init__(self):
        self.calls, self.fail_on = 0, {}

    async def fetch(self, ctx, cursor):
        self.calls += 1
        if self.fail_on.get(self.calls):
            raise self.fail_on[self.calls]
        page = (cursor or 0) + 1
        return FetchResult([{"id": f"{page}-{i}"} for i in (1, 2)], page, more=page < 3)

    def to_events(self, ctx, items):
        return [Event(name=f"Item {i['id']}", body="used key sk-ant-abcdefghijklmnopqrstu and paid $400",
                      group="harbor-books", dedupe_key=i["id"],
                      reference_time=datetime(2026, 3, 1, tzinfo=timezone.utc)) for i in items]


def test_pages_are_followed_and_events_redacted_before_saving():
    store, pages = FakeStore(), Pages()
    report = run(pages, store, settings=make_settings(PAGES_KEY="k"), profile=load_profile("examples/agency"))
    assert report.ok and report.events == 6 and pages.calls == 3
    body = store.episodes[0]["body"]
    assert "sk-ant" not in body and "$400" not in body
    assert store.states[("pages", "")]["cursor"] == 3
    # Without amount masking in the profile, amounts stay; secrets never do.
    store = FakeStore()
    run(Pages(), store, settings=make_settings(PAGES_KEY="k"), profile=load_profile("default"))
    assert "$400" in store.episodes[0]["body"] and "sk-ant" not in store.episodes[0]["body"]


def test_missing_settings_fail_without_calling_the_source():
    pages, store = Pages(), FakeStore()
    report = run(pages, store)
    assert not report.ok and "PAGES_KEY" in report.accounts[0].error and pages.calls == 0


def test_transient_failures_are_retried_and_permanent_ones_stop_the_run():
    pages, store = Pages(), FakeStore()
    pages.fail_on = {1: RetryableError("rate limited"), 2: TimeoutError()}
    assert run(pages, store, settings=make_settings(PAGES_KEY="k")).ok
    pages, store = Pages(), FakeStore()
    pages.fail_on = {2: ConnectorError("bad credentials")}
    report = run(pages, store, settings=make_settings(PAGES_KEY="k"))
    assert not report.ok and "bad credentials" in report.accounts[0].error
    # The first page's events and cursor are kept; the next run starts after it.
    assert len(store.episodes) == 2 and store.states[("pages", "")]["cursor"] == 1


def test_with_retries_gives_up():
    calls = []

    def always():
        calls.append(1)
        raise RetryableError("still down")

    with pytest.raises(RetryableError):
        asyncio.run(with_retries(always, attempts=3, sleep=no_sleep))
    assert len(calls) == 3


class Thinker(Connector):
    name = "thinker"

    def fetch(self, ctx, cursor):
        return FetchResult([1, 2, 3], "done")

    async def to_events(self, ctx, items):
        events = []
        for item in items:
            text = await ctx.write("Summarise.", f"item {item} with token xoxb-12345678901-abc")
            events.append(Event(name=f"Summary {item}", body=text, dedupe_key=str(item)))
        return events


def test_model_calls_are_redacted_and_capped_per_day():
    prompts = []

    async def writer(system, prompt, max_tokens):
        prompts.append(prompt)
        return "a summary", 1_000_000, 0

    store = FakeStore()
    settings = make_settings(CONTEXT_PRICE_INPUT="1", CONTEXT_DAILY_USD="10")
    report = run(Thinker(), store, settings=settings, option=ConnectorOptions("thinker", True, daily_usd=1.5), writer=writer)
    # Each call costs 1 USD: the first two run, the third is refused, and the page is not committed.
    assert report.accounts[0].status == "partial" and "1.5" in report.accounts[0].error
    assert len(prompts) == 2 and all("xoxb" not in p for p in prompts)
    assert store.spent(source="thinker") == 2
    assert ("thinker", "") not in store.states
    assert report.ok  # partial is not a failure


def test_overlapping_runs_are_skipped():
    store = FakeStore()
    store.locked.add("connector:dummy:")
    report = run(registry.load("dummy"), store)
    assert report.accounts[0].status == "skipped" and store.episodes == []


class TwoInboxes(Connector):
    name = "inboxes"

    def accounts(self, ctx):
        return ["a@example.com", "b@example.com"]

    def fetch(self, ctx, cursor):
        return FetchResult([ctx.account], {"seen": ctx.account})

    def to_events(self, ctx, items):
        return [Event(name=f"Mail for {items[0]}", body="hello", dedupe_key=items[0])]


def test_each_account_has_its_own_cursor():
    store = FakeStore()
    report = run(TwoInboxes(), store)
    assert [a.account for a in report.accounts] == ["a@example.com", "b@example.com"]
    assert store.states[("inboxes", "b@example.com")]["cursor"] == {"seen": "b@example.com"}


def test_bad_events_fail_the_run():
    class Bad(Thinker):
        name = "bad"

        def to_events(self, ctx, items):
            return [Event(name="x", body="y", kind="Not A Kind")]

    assert not run(Bad(), FakeStore()).ok


# ---- jobs -------------------------------------------------------------------------------------

def test_jobs_once_exit_codes(monkeypatch):
    class Fails(Pages):
        name = "fails"
        settings = ()

        def fetch(self, ctx, cursor):
            raise ConnectorError("down")

    extra = {"fails": Fails}
    profile = load_profile("default")
    both = Jobs(make_settings(CONNECTORS="dummy,fails"), FakeStore(), NoStorage(), profile, extra)
    assert asyncio.run(both.once()) == 0                      # one of two failed: not fatal
    only_failing = Jobs(make_settings(CONNECTORS="fails"), FakeStore(), NoStorage(), profile, extra)
    assert asyncio.run(only_failing.once()) == 1
    none = Jobs(make_settings(), FakeStore(), NoStorage(), profile)
    assert asyncio.run(none.once()) == 0
    with pytest.raises(SystemExit, match="Not enabled"):
        asyncio.run(both.once(["dummy", "other"]))


def test_scheduler_runs_what_is_due_once_per_minute(tmp_path, monkeypatch):
    import context_engine.jobs as jobs_module

    monkeypatch.setattr(jobs_module, "TICK_SECONDS", 0.01)
    path = write_config(tmp_path, "connectors:\n  dummy:\n    enabled: true\n    schedule: '0 * * * *'\n")
    store = FakeStore()
    jobs = Jobs(make_settings(CONNECTORS_FILE=path), store, NoStorage(), load_profile("default"))
    times = iter([datetime(2026, 3, 2, 9, 0, 5, tzinfo=timezone.utc), datetime(2026, 3, 2, 9, 0, 40, tzinfo=timezone.utc),
                  datetime(2026, 3, 2, 9, 1, 0, tzinfo=timezone.utc)])

    async def go():
        stop = asyncio.Event()
        ticks = []

        def clock():
            ticks.append(1)
            if len(ticks) == 3:
                stop.set()
            return next(times)

        await jobs.schedule(stop, clock=clock)

    asyncio.run(go())
    assert len(store.runs) == 1 and store.runs[0]["trigger"] == "schedule" and len(store.episodes) == 3
