#!/usr/bin/env python3
# =========================================================
# netlog_plot.py
# =========================================================
#
# PURPOSE
# -------
# Read the CSV log and generate graph PNG files.
#
# DEFAULT INPUT
# -------------
# ~/.local/share/netlog/netlog-export.csv
#
# DEFAULT OUTPUT
# --------------
# ~/.local/share/netlog/netlog_speed.png
# ~/.local/share/netlog/netlog_latency.png
#
# DESIGN GOAL
# -----------
# This file ONLY plots data.
# It does not collect or analyze.
# =========================================================

import argparse
from pathlib import Path

import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from zoneinfo import ZoneInfo

DEFAULT_DATA_DIR = Path.home() / ".local" / "share" / "netlog"
DEFAULT_LOG_FILE = DEFAULT_DATA_DIR / "netlog-export.csv"
DEFAULT_SPEED_GRAPH = DEFAULT_DATA_DIR / "netlog_speed.png"
DEFAULT_LATENCY_GRAPH = DEFAULT_DATA_DIR / "netlog_latency.png"


from netlog_data import load_clean, describe_export


def label_time(df):
    zone = df.attrs.get("report_timezone", "UTC")
    plt.gca().xaxis.set_major_formatter(
        mdates.DateFormatter("%m-%d %H:%M %z", tz=ZoneInfo(zone))
    )
    plt.xlabel("Time (" + zone + "; UTC offset distinguishes repeated hours)")
    summary = df.attrs.get("export_metadata")
    if summary:
        plt.figtext(
            0.01,
            0.01,
            f"Review: {summary['unresolved_conflicts']} unresolved conflicts; {summary['pending_measurements']} pending measurements excluded",
            fontsize=8,
        )


def mark_failures(df: pd.DataFrame) -> None:
    """
    Draw a vertical line wherever a speedtest or ping window failed.
    """
    failed = df[df["speedtest_failed"] | df["ping_failed"]]
    for index, when in enumerate(failed["time"]):
        plt.axvline(
            when,
            color="red",
            alpha=0.3,
            label="Failed measurement" if index == 0 else None,
        )


def plot_speed(df: pd.DataFrame, output_file: Path) -> None:
    """
    Plot download/upload speed.
    """
    output_file.parent.mkdir(parents=True, exist_ok=True)

    plt.figure(figsize=(15, 6))
    plt.plot(df["time"], df["download"], marker=".", label="Download (Mbps)")
    plt.plot(df["time"], df["upload"], marker=".", label="Upload (Mbps)")
    mark_failures(df)
    plt.legend()
    label_time(df)
    plt.ylabel("Speed (Mbps)")
    plt.title("Internet Throughput Over Time")
    plt.xticks(rotation=45)
    plt.tight_layout()
    plt.savefig(output_file)

    print(f"Speed graph written to: {output_file}")


def plot_latency(df: pd.DataFrame, output_file: Path) -> None:
    """
    Plot latency and jitter separately from throughput.

    This avoids hiding low millisecond values under large Mbps values.
    """
    output_file.parent.mkdir(parents=True, exist_ok=True)

    plt.figure(figsize=(15, 6))
    plt.plot(df["time"], df["latency_avg"], marker=".", label="Latency Avg (ms)")
    plt.plot(df["time"], df["latency_max"], marker=".", label="Latency Max (ms)")
    plt.plot(df["time"], df["jitter"], marker=".", label="Jitter (ms)")
    mark_failures(df)
    plt.legend()
    label_time(df)
    plt.ylabel("Milliseconds")
    plt.title("Latency, Jitter and Packet Loss Over Time")
    plt.xticks(rotation=45)
    if (df["packet_loss"] > 0).any():
        latency_axis = plt.gca()
        loss_axis = latency_axis.twinx()
        loss_axis.plot(df["time"], df["packet_loss"], "kx", label="Packet loss (%)")
        loss_axis.set_ylim(0, 105)
        loss_axis.set_ylabel("Packet loss (%)")
        lines, labels = latency_axis.get_legend_handles_labels()
        loss_lines, loss_labels = loss_axis.get_legend_handles_labels()
        latency_axis.get_legend().remove()
        loss_axis.legend(lines + loss_lines, labels + loss_labels, loc="upper right")
        plt.sca(latency_axis)
    plt.tight_layout()
    plt.savefig(output_file)

    print(f"Latency graph written to: {output_file}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate graphs from a netlog CSV file."
    )

    parser.add_argument(
        "--log-file",
        type=Path,
        default=DEFAULT_LOG_FILE,
        help=f"CSV log file path. Default: {DEFAULT_LOG_FILE}",
    )

    parser.add_argument(
        "--speed-graph",
        type=Path,
        default=DEFAULT_SPEED_GRAPH,
        help=f"Speed graph output path. Default: {DEFAULT_SPEED_GRAPH}",
    )

    parser.add_argument(
        "--latency-graph",
        type=Path,
        default=DEFAULT_LATENCY_GRAPH,
        help=f"Latency graph output path. Default: {DEFAULT_LATENCY_GRAPH}",
    )

    parser.add_argument(
        "--show",
        action="store_true",
        help="Show graphs interactively after saving.",
    )

    parser.add_argument("--timezone", required=True, help="IANA reporting timezone")
    parser.add_argument("--input-timezone", help="Timezone for old offset-free CSVs")
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    log_file = args.log_file.expanduser()
    speed_graph = args.speed_graph.expanduser()
    latency_graph = args.latency_graph.expanduser()

    df = load_clean(log_file, args.timezone, args.input_timezone)
    describe_export(df)

    if df.empty:
        print("No usable data to plot.")
        return

    plot_speed(df, speed_graph)
    plot_latency(df, latency_graph)

    if args.show:
        plt.show()
    plt.close("all")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, pd.errors.ParserError) as error:
        raise SystemExit(str(error)) from error
