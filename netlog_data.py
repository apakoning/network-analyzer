"""Read UTC exports; convert to an explicitly selected timezone before grouping."""

import hashlib
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd
from netlog_transfer import time_candidates

NUMERIC_COLS = [
    "speedtest_ping",
    "latency_min",
    "latency_avg",
    "latency_max",
    "jitter",
    "download",
    "upload",
]


def load_clean(log_file: Path, report_timezone="UTC", input_timezone=None):
    zone = ZoneInfo(report_timezone)
    log_file = Path(log_file)
    if not log_file.exists():
        raise FileNotFoundError(f"Log file does not exist: {log_file}")
    try:
        df = pd.read_csv(log_file)
    except pd.errors.EmptyDataError as exc:
        raise ValueError(
            "CSV is empty; collect at least one measurement first."
        ) from exc
    missing = set(["time", *NUMERIC_COLS]) - set(df.columns)
    if missing:
        raise ValueError("Missing CSV columns: " + ", ".join(sorted(missing)))
    total = len(df)
    times = []
    for value in df["time"]:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            times.append(None)
            continue
        if parsed.tzinfo is None:
            if input_timezone is None:
                raise ValueError(
                    "Offset-free CSV times require --input-timezone; SQLite exports already contain UTC offsets"
                )
            choices, status = time_candidates(str(value), ZoneInfo(input_timezone))
            parsed = choices[0] if len(choices) == 1 else None
        times.append(parsed)
    df["time"] = pd.to_datetime(times, utc=True, errors="coerce").tz_convert(zone)
    if "packet_loss" not in df.columns:
        df["packet_loss"] = float("nan")
    for col in [*NUMERIC_COLS, "packet_loss"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
        df.loc[(df[col] < 0) | (df[col] == float("inf")), col] = float("nan")
    df.loc[df["packet_loss"] > 100, "packet_loss"] = float("nan")
    invalid = int(df["time"].isna().sum())
    ping_cols = ["latency_min", "latency_avg", "latency_max", "jitter"]
    legacy = (
        df["ping_status"].fillna("legacy_unknown").eq("legacy_unknown")
        if "ping_status" in df
        else True
    )
    df.loc[legacy & (df[ping_cols] == 0).all(axis=1), ping_cols] = float("nan")
    df = df.dropna(subset=["time"]).sort_values("time")
    df["speedtest_skipped"] = (
        df["speedtest_status"].eq("skipped") if "speedtest_status" in df else False
    )
    df["ping_failed"] = df["latency_avg"].isna()
    if "ping_status" in df:
        df["ping_failed"] |= ~df["ping_status"].isin(
            ["success", "partial_loss", "legacy_unknown"]
        )
    df["speedtest_failed"] = ~((df["download"] > 0) & (df["upload"] > 0))
    if "speedtest_status" in df:
        df["speedtest_failed"] |= ~df["speedtest_status"].isin(
            ["success", "legacy_success"]
        )
    df["speedtest_failed"] &= ~df["speedtest_skipped"]
    df.loc[
        df["speedtest_failed"] | df["speedtest_skipped"],
        ["speedtest_ping", "download", "upload"],
    ] = float("nan")
    df.attrs.update(
        total_rows=total,
        invalid_timestamps=invalid,
        failed_speedtests=int(df["speedtest_failed"].sum()),
        skipped_speedtests=int(df["speedtest_skipped"].sum()),
        report_timezone=report_timezone,
    )
    metadata = Path(str(log_file) + ".meta.json")
    if metadata.exists():
        summary = json.loads(metadata.read_text())
        if summary["csv_sha256"] != hashlib.sha256(log_file.read_bytes()).hexdigest():
            raise ValueError("Export metadata does not match CSV; export again")
        df.attrs["export_metadata"] = summary
    return df


def describe_export(df):
    print("Reporting timezone: " + df.attrs["report_timezone"])
    summary = df.attrs.get("export_metadata")
    if summary:
        print(
            f"Export: {summary['unresolved_conflicts']} unresolved conflicts; {summary['pending_measurements']} pending measurements excluded."
        )
    else:
        print("No export metadata: unresolved conflict count is unavailable.")
