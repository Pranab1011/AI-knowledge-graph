"""Which connectors exist, without importing any of them.

Built-in connectors are listed here by import path. Connectors from other packages register under the
``context_engine.connectors`` entry-point group (in that package's ``pyproject.toml``):

    [project.entry-points."context_engine.connectors"]
    my_source = "my_package.my_module:MySourceConnector"

A connector's module is imported only when it is enabled, so a disabled connector's dependencies and
settings are never needed.
"""

from __future__ import annotations

import importlib
import re
from importlib.metadata import entry_points

from .base import Connector

GROUP = "context_engine.connectors"
BUILTIN = {
    "dummy": "context_engine.connectors.dummy:DummyConnector",
}
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


class UnknownConnector(KeyError):
    pass


def available():
    """{name: 'module:Class'} for every connector that could be enabled. Entry points may not shadow a built-in."""
    found = dict(BUILTIN)
    for entry in entry_points(group=GROUP):
        if entry.name not in found:
            found[entry.name] = entry.value
    return found


def load(name, extra=None):
    """Imports and makes one connector. `extra` adds {name: 'module:Class' or class} (tests, embedding)."""
    target = (extra or {}).get(name) or available().get(name)
    if target is None:
        raise UnknownConnector(name)
    if isinstance(target, str):
        module_name, _, attribute = target.partition(":")
        target = getattr(importlib.import_module(module_name), attribute)
    connector = target() if isinstance(target, type) else target
    if not isinstance(connector, Connector):
        raise TypeError(f"{name}: {target!r} is not a Connector")
    if connector.name != name or not _NAME.match(name):
        raise ValueError(f"connector registered as {name!r} calls itself {connector.name!r}")
    return connector
