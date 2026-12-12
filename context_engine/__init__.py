"""context-engine: a memory layer for AI tools."""

import os

# Graphiti reports anonymous usage by default. Off unless the operator turns it on, and set before
# graphiti_core can be imported anywhere in the process.
os.environ.setdefault("GRAPHITI_TELEMETRY_ENABLED", "false")

__version__ = "0.1.0"
