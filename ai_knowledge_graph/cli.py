"""The ``ai-knowledge-graph`` command. Every role runs from it."""

from __future__ import annotations

import argparse
import logging

from . import settings as settings_module
from .core import admin

log = logging.getLogger("ai_knowledge_graph")


def _parser():
    parser = argparse.ArgumentParser(prog="ai-knowledge-graph", description="A memory layer for AI tools.")
    parser.add_argument("--log-level", default="INFO")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("serve", help="run the MCP server")
    p.add_argument("--with-worker", action="store_true", help="also run the graph worker in this process")
    p.add_argument("--port", type=int)
    sub.add_parser("worker", help="move saved events into the graph")
    p = sub.add_parser("jobs", help="run enabled connectors on their schedules")
    p.add_argument("--once", action="store_true", help="run every enabled connector once, then exit")
    p.add_argument("--only", help="comma-separated connector names (with --once)")
    p = sub.add_parser("migrate", help="create or update the schema")
    p.add_argument("--database-url", help="defaults to DATABASE_URL")
    p.add_argument("--grant-to", help="an existing role to grant read/write (no delete) on the schema")
    p = sub.add_parser("doctor", help="check settings, connectivity and connectors")
    p.add_argument("--offline", action="store_true", help="contact nothing")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("health", help="exit 0 if this container's roles are alive")
    p.add_argument("roles", nargs="*")
    sub.add_parser("connectors", help="list connectors that could be enabled")
    admin.add_commands(sub.add_parser("admin", help="people, tokens, groups, the queue"))
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    settings = settings_module.get_settings()
    if settings_module.FROM_DOPPLER:
        log.info("settings: %s read from Doppler", len(settings_module.FROM_DOPPLER))
    return COMMANDS[args.command](args, settings) or 0


# Each command imports what it needs, so `health`, which containers run every 30 seconds, stays quick.

def _serve(args, settings):
    from .server import main

    main(settings, with_worker=args.with_worker, port=args.port)


def _worker(args, settings):
    from .core.worker import main

    main(settings)


def _jobs(args, settings):
    from .jobs import main

    only = [name.strip() for name in (args.only or "").split(",") if name.strip()]
    if only and not args.once:
        raise SystemExit("--only works with --once")
    return main(settings, once=args.once, only=only)


def _migrate(args, settings):
    from .core.migrate import all_migrations, migrate
    from .doctor import Doctor

    url = args.database_url or settings.database_url
    if not url:
        raise SystemExit("Set DATABASE_URL (or pass --database-url).")
    folders = [(c.name, c.migrations) for c in Doctor(settings).enabled_connectors() if c.migrations]
    migrate(url, settings.db_schema, all_migrations(folders), grant_to=args.grant_to)


def _doctor(args, settings):
    from .doctor import main

    return main(settings, offline=args.offline, as_json=args.json)


def _health(args, settings):
    from .core.health import check

    ok, ages = check(settings.health_dir, args.roles)
    for role, age in ages.items():
        print(f"{role}: " + ("no heartbeat" if age is None else f"{age:.0f}s since last beat"))
    if not ages:
        print("no role has started here")
    return 0 if ok else 1


def _connectors(args, settings):
    from .connectors import registry
    from .connectors.config import load_options

    options = load_options(settings)
    for name, target in sorted(registry.available().items()):
        state = "on " if name in options and options[name].enabled else "off"
        print(f"[{state}] {name:20} {target}")


def _admin(args, settings):
    from .core.store import Store

    admin.run(args, Store.from_settings(settings), settings)


COMMANDS = {"serve": _serve, "worker": _worker, "jobs": _jobs, "migrate": _migrate, "doctor": _doctor,
            "health": _health, "connectors": _connectors, "admin": _admin}
