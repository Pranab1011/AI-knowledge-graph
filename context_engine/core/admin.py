"""Admin tasks: people and their tokens, groups, the queue.

    context-engine admin add-person ada "Ada Lovelace"      # prints the token once; only its hash is kept
    context-engine admin rotate-token ada
    context-engine admin deactivate-person ada               # and activate-person
    context-engine admin people
    context-engine admin add-group northwind "Northwind Clinic" --alias northwind-clinic
    context-engine admin groups
    context-engine admin status                              # queue, last 30 days' model use
    context-engine admin retry-failed
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone


def build_parser(parser=None):
    parser = parser or argparse.ArgumentParser(prog="context-engine admin")
    sub = parser.add_subparsers(dest="admin_command", required=True)
    p = sub.add_parser("add-person", help="add a person and print their token once")
    p.add_argument("id")
    p.add_argument("name")
    p = sub.add_parser("rotate-token", help="give a person a new token (the old one stops working)")
    p.add_argument("id")
    p = sub.add_parser("deactivate-person")
    p.add_argument("id")
    p = sub.add_parser("activate-person")
    p.add_argument("id")
    sub.add_parser("people")
    p = sub.add_parser("add-group", help="register a memory group (a client, a project)")
    p.add_argument("key")
    p.add_argument("name")
    p.add_argument("--alias", action="append", default=[])
    sub.add_parser("groups")
    sub.add_parser("status", help="queue and the last 30 days' model use")
    sub.add_parser("retry-failed", help="put failed events back in the queue")
    return parser


def run(args, store, settings, out=print):
    command = args.admin_command
    if command == "add-person":
        token = store.add_person(args.id, args.name)
        out(f"Token for {args.name} (shown once; only its hash is stored):\n{token}")
    elif command == "rotate-token":
        out(store.rotate_token(args.id))
    elif command in ("deactivate-person", "activate-person"):
        store.set_person_active(args.id, command == "activate-person")
        out(f"{args.id} {'activated' if command == 'activate-person' else 'deactivated'}.")
    elif command == "people":
        for person in store.people():
            out(f"{person['id']:20} {person['name']}{'' if person['active'] else '  (inactive)'}")
    elif command == "add-group":
        added = store.add_group(args.key, args.name, args.alias)
        out(f"{args.key}: {'added' if added else 'already registered; left as it was'}.")
    elif command == "groups":
        out(f"{settings.default_group:20} (default group)")
        for group in store.groups():
            aliases = f"  aka {', '.join(group['aliases'])}" if group["aliases"] else ""
            out(f"{group['key']:20} {group['name']}{aliases}")
    elif command == "status":
        out(f"Queue: {store.queue_counts() or 'empty'}")
        since = datetime.now(timezone.utc) - timedelta(days=30)
        usage = store.usage(since)
        cost = settings.cost_usd(usage["input_tokens"], usage["output_tokens"])
        out(f"Graph, last 30 days: {usage['events']} events, {usage['input_tokens']:,} in / "
            f"{usage['output_tokens']:,} out tokens, about ${cost:.2f}")
        for row in store.usage_by_source(since.date()):
            out(f"  {row['source']:20} {row['calls']:6} calls  ${row['usd']:.2f}")
    elif command == "retry-failed":
        out(f"{store.retry_failed()} events back in the queue")
    return 0
