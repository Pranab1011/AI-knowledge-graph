"""What a connector is.

A connector reads one outside source (an inbox, a meeting recorder, a social account) and turns what is
new into memory events. It declares:

- ``name``: lower_snake_case, the key in ``connectors.yaml`` and ``CONNECTORS``;
- ``settings``: each ``Setting`` it reads, whether required and whether secret;
- ``auth``: how it gets access (``none``, ``api_key``, ``oauth``, ``service_account``), for doctor and docs;
- ``schedule``: its default cron (5 fields, UTC), overridable in ``connectors.yaml``;
- ``fetch(ctx, cursor)``: new items since the cursor, keeping raw files with ``ctx.put_raw``; returns a
  ``FetchResult`` with the items, the next cursor and whether there is more right now;
- ``to_events(ctx, items)``: memory ``Event``s for those items. May call the model through
  ``ctx.write``, which counts against the daily spend cap and redacts the prompt first;
- optionally ``accounts(ctx)``: several sources under one connector (one per inbox or API key), each
  with its own cursor; ``check(ctx)``: a cheap connectivity test for doctor; ``migrations``: a folder
  of SQL files for tables of its own (in the engine's schema, applied by ``migrate``).

Either method may be ``async``. The runner redacts every event before it is saved, retries what fails
transiently, and advances the cursor only after a page's events are saved.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class Auth(str, Enum):
    NONE = "none"
    API_KEY = "api_key"
    OAUTH = "oauth"
    SERVICE_ACCOUNT = "service_account"


@dataclass(frozen=True)
class Setting:
    name: str                    # the environment variable, e.g. NOTES_API_KEY
    required: bool = True
    secret: bool = True          # secrets must come from the environment, never connectors.yaml
    help: str = ""
    default: Any = None


@dataclass
class Event:
    """One memory event. `dedupe_key` makes saving it again a no-op; make it stable for the same item."""

    name: str
    body: str
    kind: str = "note"
    group: str | None = None                  # None: the default group
    reference_time: datetime | None = None    # when it happened; None: now
    trust: str = "medium"                     # exact | high | medium | low
    author: str | None = None                 # None: the connector's name
    source_description: str | None = None
    dedupe_key: str | None = None


@dataclass
class FetchResult:
    items: list = field(default_factory=list)
    cursor: Any = None
    more: bool = False                        # True: call fetch again now with the new cursor


class RetryableError(RuntimeError):
    """A failure worth trying again soon (a timeout, a rate limit, a 5xx)."""


class ConnectorError(RuntimeError):
    """A failure that retrying will not fix (bad credentials, a missing permission)."""


class Connector:
    name: str = ""
    title: str = ""
    description: str = ""
    auth: Auth = Auth.NONE
    settings: tuple = ()
    schedule: str = "0 */6 * * *"
    migrations: str | None = None             # a folder of .sql files with a {schema} placeholder
    uses_storage: bool = False                # True: doctor flags STORAGE_BACKEND=none as a problem
    max_pages: int = 20                       # fetch calls per account per run, at most

    def accounts(self, ctx) -> list:
        return [""]

    def check(self, ctx):
        """A cheap call that proves access works. Reads nothing into memory. Default: nothing to check."""
        return "no check"

    def fetch(self, ctx, cursor) -> FetchResult:
        raise NotImplementedError

    def to_events(self, ctx, items) -> list:
        raise NotImplementedError
