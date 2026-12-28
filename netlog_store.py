"""Versioned SQLite evidence store. CSV is an export, never a second collector sink."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

VERSION = "0.3.0-stage1"
DEFAULT_DB = Path.home() / ".local/share/netlog/netlog.sqlite3"
CSV_HEADER = [
    "time",
    "speedtest_ping",
    "latency_min",
    "latency_avg",
    "latency_max",
    "jitter",
    "download",
    "upload",
    "packet_loss",
]
METRICS = CSV_HEADER[1:]
RAW_TABLES = (
    "sources",
    "sessions",
    "health_events",
    "collection_windows",
    "probes",
    "speedtests",
    "imports",
    "measurements",
    "import_rows",
    "decisions",
)


def utc_now():
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def dumps(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def migrate(db, directory=None):
    """One transaction for all pending migrations; reject changed/newer schemas."""
    directory = directory or Path(__file__).with_name("migrations")
    files = sorted(Path(directory).glob("[0-9][0-9][0-9]_*.sql"))
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, applied_utc TEXT NOT NULL)"
        )
        applied = dict(db.execute("SELECT version,sha256 FROM schema_migrations"))
        versions = {int(p.name.split("_")[0]) for p in files}
        if set(applied) - versions:
            raise ValueError("Database schema is newer than this application")
        for file in files:
            version = int(file.name.split("_")[0])
            sql = file.read_text()
            digest = hashlib.sha256(sql.encode()).hexdigest()
            if version in applied:
                if applied[version] != digest:
                    raise ValueError("Applied migration checksum changed: " + file.name)
                continue
            # executescript would implicitly commit. Execute complete statements instead.
            statement = ""
            for line in sql.splitlines(True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if statement.strip():
                raise ValueError("Incomplete migration: " + file.name)
            db.execute(
                "INSERT INTO schema_migrations VALUES (?,?,?)",
                (version, digest, utc_now()),
            )
        for table in RAW_TABLES:
            for verb in ("UPDATE", "DELETE"):
                db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{verb} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT,'raw evidence is append-only'); END"
                )
        db.commit()
    except BaseException:
        db.rollback()
        raise


def connect(path=DEFAULT_DB, initialize=True):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    if initialize:
        migrate(db)
    return db


@contextmanager
def transaction(db, bump=True):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        if bump:
            db.execute("UPDATE meta SET value=value+1 WHERE key='revision'")
        db.commit()
    except BaseException:
        db.rollback()
        raise


def insert(db, table, **fields):
    keys = ",".join(fields)
    placeholders = ",".join("?" for _ in fields)
    return db.execute(
        f"INSERT INTO {table} ({keys}) VALUES ({placeholders})", tuple(fields.values())
    ).lastrowid


def source_id(db, host, collector):
    if not host.strip() or not collector.strip():
        raise ValueError(
            "Both source host and collector must be explicit non-empty names"
        )
    row = db.execute(
        "SELECT id FROM sources WHERE host=? AND collector=?", (host, collector)
    ).fetchone()
    return row[0] if row else insert(db, "sources", host=host, collector=collector)


def fingerprint(time_key, values):
    return hashlib.sha256(dumps([time_key, values]).encode()).hexdigest()


def add_measurement(
    db,
    source,
    when,
    values,
    *,
    session=None,
    window=None,
    original_time=None,
    time_status="utc",
    zone="UTC",
    raw=None,
    active=True,
):
    key = when if when is not None else f"local:{zone}:{original_time}"
    mid = insert(
        db,
        "measurements",
        source_id=source,
        session_id=session,
        window_id=window,
        time_utc=when,
        time_key=key,
        original_time=original_time or when,
        time_status=time_status,
        timezone=zone,
        fingerprint=fingerprint(key, values),
        values_json=dumps(values),
        raw_fields_json=dumps(raw or {}),
        created_utc=utc_now(),
    )
    insert(
        db,
        "measurement_state",
        measurement_id=mid,
        state="active" if active else "pending",
    )
    return mid


def resolve_conflict(db, conflict_id, active_ids, actor, reason, reverses_id=None):
    """Choose active members (or none to leave unresolved). All changes are audited."""
    if not actor.strip() or not reason.strip():
        raise ValueError("Resolution requires actor and reason")
    with transaction(db):
        group = db.execute(
            "SELECT * FROM conflicts WHERE id=?", (conflict_id,)
        ).fetchone()
        if group is None:
            raise ValueError("Unknown conflict")
        rows = db.execute(
            "SELECT m.id,m.time_utc,s.state FROM conflict_members c JOIN measurements m ON m.id=c.measurement_id JOIN measurement_state s ON s.measurement_id=m.id WHERE conflict_id=? ORDER BY m.id",
            (conflict_id,),
        ).fetchall()
        members = {r["id"]: r for r in rows}
        selected = set(active_ids)
        if not selected <= members.keys():
            raise ValueError("Selected measurement is not a member of this conflict")
        if any(members[i]["time_utc"] is None for i in selected):
            raise ValueError(
                "Unresolved timestamps cannot be activated; reimport a corrected timestamp under a documented source"
            )
        before = {
            "resolved": group["resolved"],
            "states": {str(r["id"]): r["state"] for r in rows},
        }
        after = {
            "resolved": int(bool(selected)),
            "states": {
                str(i): (
                    ("active" if i in selected else "excluded")
                    if selected
                    else "pending"
                )
                for i in members
            },
        }
        if reverses_id is not None:
            decision = db.execute(
                "SELECT * FROM decisions WHERE id=? AND conflict_id=?",
                (reverses_id, conflict_id),
            ).fetchone()
            if decision is None or json.loads(decision["after_json"]) != before:
                raise ValueError(
                    "Can reverse only a decision whose resulting state is still current"
                )
            after = json.loads(decision["before_json"])
            if set(after["states"]) != set(before["states"]):
                raise ValueError(
                    "Conflict membership changed; make a new explicit decision"
                )
        for mid, state in after["states"].items():
            db.execute(
                "UPDATE measurement_state SET state=? WHERE measurement_id=?",
                (state, int(mid)),
            )
        db.execute(
            "UPDATE conflicts SET resolved=? WHERE id=?",
            (after["resolved"], conflict_id),
        )
        return insert(
            db,
            "decisions",
            conflict_id=conflict_id,
            time_utc=utc_now(),
            actor=actor,
            reason=reason,
            before_json=dumps(before),
            after_json=dumps(after),
            reverses_id=reverses_id,
        )


def reverse_decision(db, decision_id, actor, reason):
    row = db.execute(
        "SELECT conflict_id FROM decisions WHERE id=?", (decision_id,)
    ).fetchone()
    if row is None:
        raise ValueError("Unknown decision")
    return resolve_conflict(db, row[0], [], actor, reason, reverses_id=decision_id)
