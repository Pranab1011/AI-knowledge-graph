"""What a connector is. docs/connectors.md shows how to write one.

Any method may be ``async``.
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
    name: str
    body: str
    kind: str = "note"
    group: str | None = None                  # None: the default group
    reference_time: datetime | None = None    # when it happened; None: now
    trust: str = "medium"                     # exact | high | medium | low
    author: str | None = None                 # None: the connector's name
    source_description: str | None = None
    dedupe_key: str | None = None             # stable per item, so saving it again does nothing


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
    name: str = ""                            # lower_snake_case, as in connectors.yaml and CONNECTORS
    title: str = ""
    description: str = ""
    auth: Auth = Auth.NONE
    settings: tuple = ()
    schedule: str = "0 */6 * * *"             # UTC; connectors.yaml can override it
    migrations: str | None = None             # a folder of .sql files with a {schema} placeholder
    uses_storage: bool = False                # True: doctor flags STORAGE_BACKEND=none as a problem
    max_pages: int = 20                       # fetch calls per account per run, at most

    def accounts(self, ctx) -> list:
        """Several sources under one connector, such as one per inbox. Each gets its own cursor."""
        return [""]

    def check(self, ctx):
        """A cheap call that proves access works, for doctor."""
        return "no check"

    def fetch(self, ctx, cursor) -> FetchResult:
        """What is new since `cursor`, which is None on the first run."""
        raise NotImplementedError

    def to_events(self, ctx, items) -> list:
        """The Events for the items fetch returned."""
        raise NotImplementedError
