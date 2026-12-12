"""The one command. Every role runs from the same package and the same image:

    context-engine serve [--with-worker] [--port N]   MCP server for AI tools (/mcp, /health)
    context-engine worker                             saved events -> graph, one at a time
    context-engine jobs [--once] [--only a,b]         connectors: built-in scheduler, or one pass
    context-engine migrate [--grant-to ROLE]          create or update the schema
    context-engine doctor [--offline] [--json]        what is configured, missing and reachable
    context-engine health [ROLE ...]                  container health check (heartbeat files)
    context-engine connectors                         every connector that could be enabled
    context-engine admin ...                          people, tokens, groups, the queue
"""

from __future__ import annotations

import argparse
import logging
import sys


def _parser():
    from .core import admin

    parser = argparse.ArgumentParser(prog="context-engine", description="A memory layer for AI tools.",
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument("--log-level", default="INFO")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("serve", help="run the MCP server")
    p.add_argument("--with-worker", action="store_true", default=None, help="also run the graph worker in this process")
    p.add_argument("--port", type=int)
    sub.add_parser("worker", help="move saved events into the graph")
    p = sub.add_parser("jobs", help="run enabled connectors")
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
    admin.build_parser(sub.add_parser("admin", help="people, tokens, groups, the queue"))
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    logging.basicConfig(level=getattr(logging, str(args.log_level).upper(), logging.INFO),
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    from . import settings as settings_module

    settings = settings_module.get_settings()
    if settings_module.FROM_DOPPLER:
        logging.getLogger("context_engine").info("settings: %s read from Doppler", len(settings_module.FROM_DOPPLER))
    command = args.command
    if command == "serve":
        from .server import main as serve

        serve(settings, with_worker=args.with_worker, port=args.port)
        return 0
    if command == "worker":
        from .core.worker import main as worker

        worker(settings)
        return 0
    if command == "jobs":
        from .jobs import main as jobs

        only = [n.strip() for n in args.only.split(",") if n.strip()] if args.only else None
        if only and not args.once:
            raise SystemExit("--only works with --once")
        return jobs(once=args.once, only=only, settings=settings)
    if command == "migrate":
        from .core.migrate import all_migrations, migrate
        from .doctor import Doctor

        url = args.database_url or settings.database_url
        if not url:
            raise SystemExit("Set DATABASE_URL (or pass --database-url).")
        dirs = [(c.name, c.migrations) for c, _o in Doctor(settings)._enabled_connectors() if c.migrations]
        migrate(url, settings.db_schema, all_migrations(dirs), grant_to=args.grant_to)
        return 0
    if command == "doctor":
        from .doctor import main as doctor

        return doctor(offline=args.offline, as_json=args.json, settings=settings)
    if command == "health":
        from .core.health import check

        ok, ages = check(settings.health_dir, args.roles or None)
        for role, age in ages.items():
            print(f"{role}: " + ("no heartbeat" if age is None else f"{age:.0f}s since last beat"))
        if not ages:
            print("no role has started here")
        return 0 if ok else 1
    if command == "connectors":
        from .connectors import registry
        from .connectors.config import load_options

        options = load_options(settings)
        for name, target in sorted(registry.available().items()):
            state = "on " if options.get(name) and options[name].enabled else "off"
            print(f"[{state}] {name:20} {target}")
        return 0
    if command == "admin":
        from .core import admin
        from .core.store import Store

        store = Store(settings.database_url, settings.db_schema, default_group=settings.default_group)
        return admin.run(args, store, settings)
    return 2


def entry():  # pragma: no cover
    sys.exit(main())


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
