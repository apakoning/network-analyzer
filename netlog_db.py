#!/usr/bin/env python3
"""Database maintenance, import preview/commit, export and audited conflict decisions."""

import argparse
import json
import os
import sqlite3
from pathlib import Path
from netlog_store import DEFAULT_DB, connect, resolve_conflict, reverse_decision
from netlog_transfer import import_csv, export_csv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    imp = commands.add_parser("import")
    imp.add_argument("file", type=Path)
    for flag in ("host", "collector", "timezone"):
        imp.add_argument("--" + flag, required=True)
    imp.add_argument("--commit", action="store_true")
    imp.add_argument(
        "--expect-plan", help="Token returned by the preview; required to commit"
    )
    exp = commands.add_parser("export")
    exp.add_argument("file", type=Path)
    exp.add_argument("--host")
    exp.add_argument("--collector")
    commands.add_parser("conflicts")
    res = commands.add_parser("resolve")
    res.add_argument("conflict", type=int)
    res.add_argument(
        "--activate",
        type=int,
        nargs="*",
        default=[],
        help="IDs to activate; omit to leave all pending",
    )
    rev = commands.add_parser("reverse")
    rev.add_argument("decision", type=int)
    for p in (res, rev):
        p.add_argument("--actor", required=True)
        p.add_argument("--reason", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    db = connect(args.db)
    try:
        if args.command == "init":
            result = {"database": str(args.db), "ready": True}
        elif args.command == "import":
            result = import_csv(
                db,
                args.file,
                args.host,
                args.collector,
                args.timezone,
                commit=args.commit,
                expected_plan=args.expect_plan,
            )
        elif args.command == "export":
            result = export_csv(db, args.file, args.host, args.collector)
        elif args.command == "resolve":
            result = {
                "decision": resolve_conflict(
                    db, args.conflict, args.activate, args.actor, args.reason
                )
            }
        elif args.command == "reverse":
            result = {
                "decision": reverse_decision(db, args.decision, args.actor, args.reason)
            }
        else:
            result = []
            for group in db.execute("SELECT * FROM conflicts ORDER BY id"):
                item = dict(group)
                item["members"] = [
                    dict(row)
                    for row in db.execute(
                        "SELECT m.id,m.time_utc,m.original_time,m.time_status,m.values_json,s.state FROM conflict_members c JOIN measurements m ON m.id=c.measurement_id JOIN measurement_state s ON s.measurement_id=m.id WHERE c.conflict_id=? ORDER BY m.id",
                        (group["id"],),
                    )
                ]
                item["decisions"] = [
                    dict(row)
                    for row in db.execute(
                        "SELECT * FROM decisions WHERE conflict_id=? ORDER BY id",
                        (group["id"],),
                    )
                ]
                result.append(item)
        print(json.dumps(result, indent=2))
    finally:
        db.close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        raise SystemExit(str(exc)) from exc
