"""Previewable, source-scoped CSV import and UTC CSV export."""

import csv
import hashlib
import io
import json
import os
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from netlog_store import (
    CSV_HEADER,
    METRICS,
    add_measurement,
    dumps,
    fingerprint,
    insert,
    source_id,
    utc_now,
)

EXTRA = [
    "packets_sent",
    "packets_received",
    "ping_status",
    "speedtest_status",
    "source_host",
    "source_collector",
    "measurement_id",
]


def number(text, key):
    if text is None or not str(text).strip():
        return None
    try:
        value = Decimal(str(text))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid {key}: {text!r}") from exc
    if not value.is_finite() or value < 0 or (key == "packet_loss" and value > 100):
        raise ValueError(f"Invalid {key}: {text!r}")
    if key.startswith("packets_") and value != value.to_integral_value():
        raise ValueError("Packet counts must be whole numbers")
    return format(value.normalize(), "f") if value else "0"


def time_candidates(text, zone):
    try:
        local = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return [], "invalid"
    if local.tzinfo is not None:
        return [local.astimezone(timezone.utc)], "utc"
    found = set()
    for fold in (0, 1):
        aware = local.replace(tzinfo=zone, fold=fold)
        utc = aware.astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None) == local:
            found.add(utc)
    result = sorted(found)
    return result, (
        "nonexistent" if not result else "ambiguous" if len(result) > 1 else "resolved"
    )


def resolve_times(records, zone):
    candidates = [time_candidates(r["time"], zone) for r in records]
    valid = [(i, c) for i, (c, _) in enumerate(candidates) if c]
    # File order is assumed chronological only for resolving repeated local hours.
    forward = []
    for _, choices in valid:
        feasible = (
            choices
            if not forward
            else [v for v in choices if any(p <= v for p in forward[-1])]
        )
        forward.append(feasible)
    backward = [None] * len(valid)
    for j in range(len(valid) - 1, -1, -1):
        choices = valid[j][1]
        backward[j] = (
            choices
            if j == len(valid) - 1
            else [v for v in choices if any(v <= n for n in backward[j + 1])]
        )
    result = [(None, status) for _, status in candidates]
    for j, (i, choices) in enumerate(valid):
        possible = set(forward[j]) & set(backward[j])
        status = candidates[i][1]
        if len(choices) == 1:
            chosen = choices[0]
        elif len(possible) == 1:
            chosen = next(iter(possible))
            status = "resolved_by_order"
        else:
            chosen = None
            if not possible:
                status = "order_conflict"
        result[i] = (
            (
                chosen.isoformat(timespec="microseconds").replace("+00:00", "Z")
                if chosen
                else None
            ),
            status,
        )
    return result


def read_import(content, zone_name, host, collector):
    zone = ZoneInfo(zone_name)
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""))
    if reader.fieldnames is None or len(set(reader.fieldnames)) != len(
        reader.fieldnames
    ):
        raise ValueError("Missing or duplicate CSV header")
    required = set(CSV_HEADER[:-1])
    if not required <= set(reader.fieldnames):
        raise ValueError(
            "Missing CSV columns: "
            + ", ".join(sorted(required - set(reader.fieldnames)))
        )
    allowed = set(CSV_HEADER + EXTRA)
    if set(reader.fieldnames) - allowed:
        raise ValueError(
            "Unsupported CSV columns: "
            + ", ".join(sorted(set(reader.fieldnames) - allowed))
        )
    records = list(reader)
    for row in records:
        if None in row or any(v is None for v in row.values()):
            raise ValueError("CSV row width does not match header")
        if (
            row.get("source_host", host) != host
            or row.get("source_collector", collector) != collector
        ):
            raise ValueError(
                "CSV contains a different source; export/import each source separately"
            )
    times = resolve_times(records, zone)
    result = []
    for line, (raw, (when, status)) in enumerate(zip(records, times), 2):
        values = {key: number(raw.get(key, ""), key) for key in METRICS}
        sent = number(raw.get("packets_sent"), "packets_sent")
        received = number(raw.get("packets_received"), "packets_received")
        if (sent is None) != (received is None) or (
            sent is not None and Decimal(received) > Decimal(sent)
        ):
            raise ValueError(f"Invalid packet counts on row {line}")
        # Historical percentages are retained as reported; never derive counts.
        values.update(
            packets_sent=sent,
            packets_received=received,
            ping_status=raw.get("ping_status") or "legacy_unknown",
            speedtest_status=raw.get("speedtest_status")
            or (
                "legacy_success"
                if all(
                    values[k] is not None and Decimal(values[k]) > 0
                    for k in ("download", "upload")
                )
                else "legacy_failed"
            ),
        )
        key = when if when else f"local:{zone_name}:{raw['time']}"
        result.append(
            dict(
                line=line,
                raw=raw,
                when=when,
                status=status,
                key=key,
                values=values,
                fingerprint=fingerprint(key, values),
            )
        )
    return result


def import_csv(
    db, path, host, collector, zone_name, *, commit=False, expected_plan=None
):
    path = Path(path)
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    records = read_import(content, zone_name, host, collector)
    db.execute("BEGIN IMMEDIATE")
    try:
        revision = db.execute("SELECT value FROM meta WHERE key='revision'").fetchone()[
            0
        ]
        token = hashlib.sha256(
            dumps([revision, digest, host, collector, zone_name]).encode()
        ).hexdigest()
        if commit and expected_plan != token:
            raise ValueError(
                "Preview is missing or stale; preview again and use its plan token"
            )
        sid = source_id(db, host, collector)
        previous = db.execute(
            "SELECT id,timezone FROM imports WHERE source_id=? AND sha256=?",
            (sid, digest),
        ).fetchone()
        result = dict(
            plan=token,
            sha256=digest,
            added=0,
            skipped=0,
            flagged=0,
            rows=[],
            already_imported=bool(previous),
        )
        if previous:
            if previous["timezone"] != zone_name:
                raise ValueError(
                    "Identical file was already imported with a different timezone"
                )
            result["skipped"] = len(records)
            for row in db.execute(
                "SELECT r.row_number,m.id,m.time_utc,m.time_status,s.state FROM import_rows r JOIN measurements m ON m.id=r.measurement_id JOIN measurement_state s ON s.measurement_id=m.id WHERE r.import_id=? ORDER BY r.row_number",
                (previous["id"],),
            ):
                result["rows"].append(
                    dict(
                        row=row["row_number"],
                        measurement_id=row["id"],
                        action="skip",
                        time_utc=row["time_utc"],
                        time_status=row["time_status"],
                        state=row["state"],
                    )
                )
                if row["state"] == "pending":
                    result["flagged"] += 1
        else:
            iid = insert(
                db,
                "imports",
                source_id=sid,
                sha256=digest,
                filename=path.name,
                timezone=zone_name,
                imported_utc=utc_now(),
                original_bytes=content,
            )
            known = defaultdict(list)
            for row in db.execute(
                "SELECT id,fingerprint FROM measurements WHERE source_id=? ORDER BY id",
                (sid,),
            ):
                known[row["fingerprint"]].append(row["id"])
            seen = Counter()
            new_ids = set()
            touched = set()
            for row in records:
                fp = row["fingerprint"]
                occurrence = seen[fp]
                seen[fp] += 1
                if occurrence < len(known[fp]):
                    mid = known[fp][occurrence]
                    result["skipped"] += 1
                    action = "skip"
                else:
                    mid = add_measurement(
                        db,
                        sid,
                        row["when"],
                        row["values"],
                        original_time=row["raw"]["time"],
                        time_status=row["status"],
                        zone=zone_name,
                        raw=row["raw"],
                        active=row["when"] is not None,
                    )
                    if known[fp]:
                        state = db.execute(
                            "SELECT state FROM measurement_state WHERE measurement_id=?",
                            (known[fp][0],),
                        ).fetchone()[0]
                        db.execute(
                            "UPDATE measurement_state SET state=? WHERE measurement_id=?",
                            (state, mid),
                        )
                    new_ids.add(mid)
                    touched.add(row["key"])
                    result["added"] += 1
                    action = "add"
                insert(
                    db,
                    "import_rows",
                    import_id=iid,
                    row_number=row["line"],
                    measurement_id=mid,
                    original_fields_json=dumps(row["raw"]),
                )
                result["rows"].append(
                    dict(
                        row=row["line"],
                        measurement_id=mid,
                        action=action,
                        time_utc=row["when"],
                        time_status=row["status"],
                    )
                )
            for key in sorted(touched):
                members = db.execute(
                    "SELECT id,fingerprint,time_utc FROM measurements WHERE source_id=? AND time_key=? ORDER BY id",
                    (sid, key),
                ).fetchall()
                if len({m["fingerprint"] for m in members}) > 1 or any(
                    m["time_utc"] is None for m in members
                ):
                    reason = (
                        "timestamp unresolved"
                        if any(m["time_utc"] is None for m in members)
                        else "different values at same timestamp"
                    )
                    group = db.execute(
                        "SELECT id,resolved FROM conflicts WHERE source_id=? AND time_key=?",
                        (sid, key),
                    ).fetchone()
                    gid = (
                        group[0]
                        if group
                        else insert(
                            db, "conflicts", source_id=sid, time_key=key, reason=reason
                        )
                    )
                    duplicates_only = bool(group and group["resolved"]) and all(
                        known[m["fingerprint"]] for m in members if m["id"] in new_ids
                    )
                    if not duplicates_only:
                        db.execute("UPDATE conflicts SET resolved=0 WHERE id=?", (gid,))
                    for m in members:
                        db.execute(
                            "INSERT OR IGNORE INTO conflict_members VALUES (?,?)",
                            (gid, m["id"]),
                        )
                        if m["id"] in new_ids and not known[m["fingerprint"]]:
                            db.execute(
                                "UPDATE measurement_state SET state='pending' WHERE measurement_id=?",
                                (m["id"],),
                            )
            for row in result["rows"]:
                state = db.execute(
                    "SELECT state FROM measurement_state WHERE measurement_id=?",
                    (row["measurement_id"],),
                ).fetchone()[0]
                row["state"] = state
                if state == "pending":
                    result["flagged"] += 1
                    if row["action"] == "add":
                        row["action"] = "hold"
        if commit:
            db.execute("UPDATE meta SET value=value+1 WHERE key='revision'")
            db.commit()
        else:
            db.rollback()
        return result
    except BaseException:
        db.rollback()
        raise


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def export_csv(db, path, host=None, collector=None):
    if bool(host) != bool(collector):
        raise ValueError("Filter by both host and collector")
    path = Path(path)
    # Neither output may replace database or collector-lock files.
    output_paths = {str(path.resolve()), str(Path(str(path) + ".meta.json").resolve())}
    for row in db.execute("PRAGMA database_list"):
        if row[2] and output_paths & {
            str(Path(row[2]).resolve()) + suffix
            for suffix in ("", "-wal", "-shm", ".collector.lock")
        }:
            raise ValueError("Export would overwrite the database")
    db.execute("BEGIN")
    try:
        where = " AND src.host=? AND src.collector=?" if host else ""
        params = (host, collector) if host else ()
        rows = db.execute(
            "SELECT m.*,src.host,src.collector FROM measurements m JOIN measurement_state s ON s.measurement_id=m.id JOIN sources src ON src.id=m.source_id WHERE s.state='active' AND m.time_utc IS NOT NULL"
            + where
            + " ORDER BY m.time_utc,m.id",
            params,
        ).fetchall()
        conflicts = db.execute(
            "SELECT count(*) FROM conflicts c JOIN sources src ON src.id=c.source_id WHERE c.resolved=0"
            + where,
            params,
        ).fetchone()[0]
        pending = db.execute(
            "SELECT count(*) FROM measurements m JOIN measurement_state s ON s.measurement_id=m.id JOIN sources src ON src.id=m.source_id WHERE s.state='pending'"
            + where,
            params,
        ).fetchone()[0]
        revision = db.execute("SELECT value FROM meta WHERE key='revision'").fetchone()[
            0
        ]
        db.commit()
    except BaseException:
        db.rollback()
        raise
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=CSV_HEADER + EXTRA)
    writer.writeheader()
    for row in rows:
        values = json.loads(row["values_json"])
        writer.writerow(
            dict(
                time=row["time_utc"],
                **{k: values.get(k) for k in METRICS + EXTRA[:4]},
                source_host=row["host"],
                source_collector=row["collector"],
                measurement_id=row["id"],
            )
        )
    content = stream.getvalue().encode()
    summary = dict(
        exported_utc=utc_now(),
        timezone="UTC",
        rows=len(rows),
        unresolved_conflicts=conflicts,
        pending_measurements=pending,
        database_revision=revision,
        csv_sha256=hashlib.sha256(content).hexdigest(),
    )
    atomic_write(path, content)
    atomic_write(
        str(path) + ".meta.json", (json.dumps(summary, indent=2) + "\n").encode()
    )
    return summary
