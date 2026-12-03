"""Local CLI for the Watchdog Control Center foundation."""

import argparse
import json
import math
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from uuid import UUID

from .host import sample_host
from .legacy import LegacyWatchdog, SourceError
from .store import current_status, open_store, record_host, record_poll, session_history
from .web import serve


def nonnegative_seconds(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise argparse.ArgumentTypeError("expected a finite nonnegative number of seconds")
    return seconds


def named_path(value):
    name, separator, path = value.partition("=")
    if not separator or not name.strip() or not path.strip():
        raise argparse.ArgumentTypeError("expected LABEL=PATH")
    return name.strip(), Path(path).expanduser().resolve()


def collect(db, args, source):
    observed_at = time.time()
    try:
        chats = source.catalog()
    except SourceError as error:
        record_poll(db, args.source_id, args.host_id, args.project_id, observed_at, error=str(error))
        print(json.dumps({"source_id": args.source_id, "error": str(error)}), file=sys.stderr, flush=True)
        return 1
    inserted = record_poll(db, args.source_id, args.host_id, args.project_id, observed_at, chats=chats)
    print(json.dumps({"source_id": args.source_id, "chats": len(chats), "new_observations": inserted}), flush=True)
    return 0


def collect_host(db, args):
    observed_at = time.time()
    sample = sample_host(args.disk, args.git)
    record_host(db, args.host_id, observed_at, sample)
    print(json.dumps({"host_id": args.host_id, "observed_at": observed_at,
                      "cpu_available": sample["cpu"] is not None, "disks": len(sample["disks"]),
                      "repositories": len(sample["repositories"])}), flush=True)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("watchdog.sqlite3"))
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("collect", help="read the current Watchdog chat catalog")
    ingest.add_argument("--origin", default="http://127.0.0.1:8765")
    for key in ("source-id", "host-id", "project-id"):
        ingest.add_argument(f"--{key}", required=True)
    ingest.add_argument("--operator-key-file", type=Path)
    ingest.add_argument("--include-titles", action="store_true", help="store chat titles in the local database")
    ingest.add_argument("--interval", type=nonnegative_seconds, default=0)
    host = commands.add_parser("sample-host", help="read local Linux resources and configured Git worktrees")
    host.add_argument("--host-id", required=True)
    host.add_argument("--disk", action="append", type=named_path, default=[])
    host.add_argument("--git", action="append", type=named_path, default=[])
    host.add_argument("--interval", type=nonnegative_seconds, default=0)
    status = commands.add_parser("status", help="show source freshness and last visible chat observations")
    status.add_argument("--stale-after", type=nonnegative_seconds, default=120)
    history = commands.add_parser("history", help="show stored observations for a chat")
    history.add_argument("--source-id", required=True)
    history.add_argument("--chat-id", type=UUID, required=True)
    web = commands.add_parser("serve", help="serve the local read-only Control Center")
    web.add_argument("--port", type=int, default=8770)
    web.add_argument("--stale-after", type=nonnegative_seconds, default=120)
    args = parser.parse_args(argv)
    if args.command in {"collect", "sample-host"} and 0 < args.interval < 5:
        parser.error("--interval must be 0 (one poll) or at least 5 seconds")
    if args.command == "sample-host" and not sys.platform.startswith("linux"):
        parser.error("sample-host requires Linux or WSL")
    if args.command == "sample-host" and any(len(dict(items)) != len(items) for items in (args.disk, args.git)):
        parser.error("disk names and repository names must each be unique")
    if args.command == "serve" and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    try:
        if args.command == "collect":
            key = args.operator_key_file.read_text(encoding="utf-8").strip() if args.operator_key_file else None
            source = LegacyWatchdog(args.origin, operator_key=key, include_titles=args.include_titles)
        if args.command == "serve":
            serve(args.db, args.port, args.stale_after)
            return 0
        with closing(open_store(args.db)) as db:
            if args.command == "status":
                with db:
                    db.execute("BEGIN")
                    result = current_status(db, time.time(), args.stale_after)
                print(json.dumps(result, indent=2))
                return 0
            if args.command == "history":
                print(json.dumps(session_history(db, args.source_id, str(args.chat_id)), indent=2))
                return 0
            while True:
                result = collect_host(db, args) if args.command == "sample-host" else collect(db, args, source)
                if not args.interval:
                    return result
                time.sleep(args.interval)
    except KeyboardInterrupt:
        return 130
    except ValueError as error:
        print(f"watchdog-center: {error}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error):
        print("watchdog-center: local file or database is unavailable", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
