#!/usr/bin/env python3
# =========================================================
# netlog_analyze.py
# =========================================================
#
# PURPOSE
# -------
# Read the CSV log and print a useful summary.
#
# DEFAULT INPUT
# -------------
# ~/.local/share/netlog/netlog-export.csv
#
# DESIGN GOAL
# -----------
# This file ONLY analyzes data.
# It does not collect data and does not plot graphs.
# =========================================================

import argparse
from pathlib import Path

import pandas as pd

DEFAULT_LOG_FILE = Path.home() / ".local" / "share" / "netlog" / "netlog-export.csv"


from netlog_data import load_clean, describe_export


def print_summary(df: pd.DataFrame) -> None:
    """
    Print high-level summary stats.
    """
    if df.empty:
        print("No usable data.")
        return

    print("\n=== SUMMARY ===")
    print(f"Samples          : {len(df)}")
    if (
        "source_host" in df
        and len(df[["source_host", "source_collector"]].drop_duplicates()) > 1
    ):
        print(
            "WARNING: this report combines multiple sources; export one source for connection-specific statistics."
        )
    print(f"First sample     : {df['time'].min()}")
    print(f"Last sample      : {df['time'].max()}")
    print(f"Avg download     : {df['download'].mean():.2f} Mbps")
    print(f"Avg upload       : {df['upload'].mean():.2f} Mbps")
    print(f"Best download    : {df['download'].max():.2f} Mbps")
    print(f"Best upload      : {df['upload'].max():.2f} Mbps")
    print(f"Worst download   : {df['download'].min():.2f} Mbps")
    print(f"Worst upload     : {df['upload'].min():.2f} Mbps")
    print(f"Avg latency      : {df['latency_avg'].mean():.2f} ms")
    print(f"Max latency      : {df['latency_max'].max():.2f} ms")
    print(f"Avg jitter       : {df['jitter'].mean():.2f} ms")
    print(f"Max jitter       : {df['jitter'].max():.2f} ms")
    if df["packet_loss"].notna().any():
        if "packets_sent" in df and "packets_received" in df:
            sent = pd.to_numeric(df["packets_sent"], errors="coerce")
            received = pd.to_numeric(df["packets_received"], errors="coerce")
            known = sent.notna() & received.notna()
            if sent[known].sum() > 0:
                loss = (
                    100
                    * (sent[known].sum() - received[known].sum())
                    / sent[known].sum()
                )
                print(f"Packet loss (known counts): {loss:.2f} %")
            if (~known & df["packet_loss"].notna()).any():
                print(
                    f"Mean reported loss (counts unknown): {df.loc[~known, 'packet_loss'].mean():.2f} %"
                )
        else:
            print(
                f"Mean reported loss (counts unknown): {df['packet_loss'].mean():.2f} %"
            )
        print(f"Max packet loss  : {df['packet_loss'].max():.2f} %")

    print("\n=== PERCENTILES ===")
    print(f"95th latency avg : {df['latency_avg'].quantile(0.95):.2f} ms")
    print(f"95th latency max : {df['latency_max'].quantile(0.95):.2f} ms")
    print(f"95th jitter      : {df['jitter'].quantile(0.95):.2f} ms")
    print(f"5th download     : {df['download'].quantile(0.05):.2f} Mbps")
    print(f"5th upload       : {df['upload'].quantile(0.05):.2f} Mbps")


def print_problem_windows(df: pd.DataFrame) -> None:
    """
    Flag likely bad periods using simple percentile rules.

    This is not advanced anomaly detection.
    It is a practical first pass.
    """
    if df.empty:
        return

    print("\n=== POSSIBLE PROBLEM WINDOWS ===")

    high_latency_threshold = df["latency_max"].quantile(0.95)
    high_jitter_threshold = df["jitter"].quantile(0.95)
    low_download_threshold = df["download"].quantile(0.05)
    low_upload_threshold = df["upload"].quantile(0.05)

    bad = df[
        df["speedtest_failed"]
        | df["ping_failed"]
        | (df["packet_loss"] > 0)
        | (df["latency_max"] > high_latency_threshold)
        | (df["jitter"] > high_jitter_threshold)
        | (df["download"] < low_download_threshold)
        | (df["upload"] < low_upload_threshold)
    ]

    if bad.empty:
        print("No major problem windows detected.")
        return

    if len(bad) > 20:
        print(f"Showing the latest 20 of {len(bad)} flagged samples.")

    def show(value: float, unit: str) -> str:
        return "n/a" if pd.isna(value) else f"{value:.2f}{unit}"

    for _, row in bad.tail(20).iterrows():
        print(
            f"{row['time']} | "
            + (
                "SPEEDTEST FAILED | "
                if row["speedtest_failed"]
                else "SPEEDTEST SKIPPED | " if row["speedtest_skipped"] else ""
            )
            + ("PING INCOMPLETE | " if row["ping_failed"] else "")
            + f"down={show(row['download'], ' Mbps')} | "
            f"up={show(row['upload'], ' Mbps')} | "
            f"lat_avg={show(row['latency_avg'], ' ms')} | "
            f"lat_max={show(row['latency_max'], ' ms')} | "
            f"jitter={show(row['jitter'], ' ms')} | "
            f"loss={show(row['packet_loss'], '%')}"
        )


def print_hourly_summary(df: pd.DataFrame) -> None:
    """
    Show average network behavior by hour of day.
    """
    if df.empty:
        return

    print("\n=== HOURLY AVERAGES ===")
    print("Local hour of day; repeated DST hours and different dates are combined.")

    hourly = df.copy()
    hourly["hour"] = hourly["time"].dt.hour

    grouped = (
        hourly.groupby("hour")
        .agg(
            {
                "download": "mean",
                "upload": "mean",
                "latency_avg": "mean",
                "jitter": "mean",
                "speedtest_failed": "sum",
                "speedtest_skipped": "sum",
            }
        )
        .round(2)
    )

    if "packets_sent" in hourly and "packets_received" in hourly:
        sent = pd.to_numeric(hourly["packets_sent"], errors="coerce")
        received = pd.to_numeric(hourly["packets_received"], errors="coerce")
        known = sent.notna() & received.notna()
        hourly["known_sent"] = sent.where(known)
        hourly["known_received"] = received.where(known)
        hourly["reported_loss_mean"] = hourly["packet_loss"].where(~known)
        counts = hourly.groupby("hour")[["known_sent", "known_received"]].sum(
            min_count=1
        )
        grouped["packet_loss_known_counts"] = (
            100
            * (counts["known_sent"] - counts["known_received"])
            / counts["known_sent"].where(counts["known_sent"] > 0)
        ).round(2)
        grouped["reported_loss_mean"] = (
            hourly.groupby("hour")["reported_loss_mean"].mean().round(2)
        )
    else:
        grouped["reported_loss_mean"] = (
            hourly.groupby("hour")["packet_loss"].mean().round(2)
        )
    print(grouped.to_string())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze a netlog CSV file.")

    parser.add_argument(
        "--log-file",
        type=Path,
        default=DEFAULT_LOG_FILE,
        help=f"CSV log file path. Default: {DEFAULT_LOG_FILE}",
    )

    parser.add_argument(
        "--timezone",
        required=True,
        help="IANA reporting timezone, e.g. America/Paramaribo or UTC",
    )
    parser.add_argument(
        "--input-timezone",
        help="Required only for old CSVs with offset-free timestamps",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    log_file = args.log_file.expanduser()

    df = load_clean(log_file, args.timezone, args.input_timezone)
    describe_export(df)

    print(f"Analyzing: {log_file}")
    print(
        f"CSV rows: {df.attrs['total_rows']} | failed speedtests: {df.attrs['failed_speedtests']} | skipped speedtests: {df.attrs['skipped_speedtests']} | invalid timestamps: {df.attrs['invalid_timestamps']}"
    )
    print(
        "Throughput summaries exclude failed speedtests; missing ping measurements are not zero latency."
    )
    print_summary(df)
    print_problem_windows(df)
    print_hourly_summary(df)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, pd.errors.ParserError) as error:
        raise SystemExit(str(error)) from error
