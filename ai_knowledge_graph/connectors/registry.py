"""Which connectors exist. One is imported only when it is enabled.

Other packages add theirs under the ``ai_knowledge_graph.connectors`` entry-point group.
"""

from __future__ import annotations

import importlib
import re
from importlib.metadata import entry_points

from .base import Connector

GROUP = "ai_knowledge_graph.connectors"
BUILTIN = {
    "dummy": "ai_knowledge_graph.connectors.dummy:DummyConnector",
}
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


class UnknownConnector(KeyError):
    pass


def available():
    """{name: 'module:Class'}. An entry point cannot replace a built-in connector."""
    return {entry.name: entry.value for entry in entry_points(group=GROUP)} | BUILTIN


def load(name, extra=None):
    """`extra` adds {name: class}, for tests."""
    target = (extra or {}).get(name) or available().get(name)
    if target is None:
        raise UnknownConnector(name)
    if isinstance(target, str):
        module_name, _, attribute = target.partition(":")
        target = getattr(importlib.import_module(module_name), attribute)
    connector = target()
    if not isinstance(connector, Connector):
        raise TypeError(f"{name}: {target!r} is not a Connector")
    if connector.name != name or not _NAME.match(name):
        raise ValueError(f"connector registered as {name!r} calls itself {connector.name!r}")
    return connector
