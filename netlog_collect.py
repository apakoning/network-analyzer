#!/usr/bin/env python3
"""Collect scheduled ping windows and separately labelled speed tests into SQLite."""

import argparse
import fcntl
import json
import math
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

from netlog_store import (
    DEFAULT_DB,
    VERSION,
    add_measurement,
    connect,
    dumps,
    insert,
    source_id,
    transaction,
    utc_now,
)


def boottime_ns():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def stamp():
    return utc_now(), boottime_ns()


def text(value):
    return value.decode(errors="replace") if isinstance(value, bytes) else value or ""


def execute(command, timeout):
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "LC_ALL": "C"},
        )
        return result.returncode, result.stdout + result.stderr, None
    except subprocess.TimeoutExpired as exc:
        return None, text(exc.stdout) + text(exc.stderr), "execution_timeout"
    except OSError as exc:
        return None, str(exc), "execution_error"


def parse_ping(output, exit_code):
    """Use counts only when a complete, valid iputils summary is present."""
    result = dict(
        status="parse_error",
        sent=None,
        received=None,
        reported_loss=None,
        rtt_ms=None,
        rtt_relation=None,
    )
    summary = re.search(
        r"(\d+) packets transmitted,\s*(\d+) (?:packets )?received,.*?([\d.]+)% packet loss",
        output,
    )
    if exit_code not in (0, 1):
        result["status"] = "execution_error"
        return result
    if not summary:
        return result
    sent, received = int(summary[1]), int(summary[2])
    try:
        loss = float(summary[3])
    except ValueError:
        return result
    if sent != 1 or received > sent or not math.isfinite(loss) or not 0 <= loss <= 100:
        return result
    # The command is a single echo request; inconsistent summaries aren't evidence.
    if abs(loss - (sent - received) * 100 / sent) > 0.01:
        return result
    result.update(sent=sent, received=received, reported_loss=loss)
    if not received:
        result["status"] = "no_reply"
        return result
    rtt = re.search(r"\btime([=<])\s*([\d.]+)\s*ms", output)
    if rtt:
        try:
            value = float(rtt[2])
        except ValueError:
            return result
        if math.isfinite(value) and value >= 0:
            result.update(status="success", rtt_ms=value, rtt_relation=rtt[1])
    return result


def run_probe(target, timeout, outer_timeout):
    command = ["ping", "-n", "-c", "1", "-W", str(timeout), target]
    started, start_ns = stamp()
    code, output, error = execute(command, outer_timeout)
    ended, end_ns = stamp()
    parsed = (
        parse_ping(output, code)
        if error is None
        else dict(
            status=error,
            sent=None,
            received=None,
            reported_loss=None,
            rtt_ms=None,
            rtt_relation=None,
        )
    )
    return dict(
        started_utc=started,
        ended_utc=ended,
        started_boottime_ns=start_ns,
        ended_boottime_ns=end_ns,
        exit_code=code,
        raw_output=output,
        command_json=dumps(command),
        target=target,
        **parsed,
    )


def extract_json_object(output):
    start = output.find("{")
    end = output.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("Speedtest returned no JSON object")
    return json.loads(output[start : end + 1])


def run_speedtest(skip=False):
    command = ["speedtest", "--format=json"]
    started, start_ns = stamp()
    code, output, error = (None, "", None) if skip else execute(command, 95)
    result = dict(
        status="skipped" if skip else error or "execution_error",
        ping_ms=None,
        download_mbps=None,
        upload_mbps=None,
    )
    if not skip and error is None and code == 0:
        try:
            data = extract_json_object(output)
            ping = float(data["ping"]["latency"])
            down = float(data["download"]["bandwidth"]) * 8 / 1_000_000
            up = float(data["upload"]["bandwidth"]) * 8 / 1_000_000
            if (
                not all(math.isfinite(v) for v in (ping, down, up))
                or ping < 0
                or down <= 0
                or up <= 0
            ):
                raise ValueError("Invalid speed test measurements")
            result.update(
                status="success", ping_ms=ping, download_mbps=down, upload_mbps=up
            )
        except (ValueError, KeyError, TypeError, OverflowError):
            result["status"] = "parse_error"
    ended, end_ns = stamp()
    return dict(
        started_utc=started,
        ended_utc=ended,
        started_boottime_ns=start_ns,
        ended_boottime_ns=end_ns,
        raw_output=output,
        command_json=dumps(command),
        **result,
    )


def health(db, session, kind="heartbeat", details=None):
    when, clock = stamp()
    with transaction(db, bump=kind != "heartbeat"):
        if kind == "heartbeat":
            # Only the latest evidence of liveness is needed after a crash.
            # Do not invalidate an import preview or grow the raw event history.
            db.execute(
                """INSERT INTO session_liveness
                   (session_id,last_utc,last_boottime_ns,heartbeat_count)
                   VALUES (?,?,?,1)
                   ON CONFLICT(session_id) DO UPDATE SET
                     last_utc=excluded.last_utc,
                     last_boottime_ns=excluded.last_boottime_ns,
                     heartbeat_count=session_liveness.heartbeat_count+1
                   WHERE excluded.last_boottime_ns >= session_liveness.last_boottime_ns""",
                (session, when, clock),
            )
        else:
            insert(
                db,
                "health_events",
                session_id=session,
                time_utc=when,
                boottime_ns=clock,
                kind=kind,
                details_json=dumps(details or {}),
            )


class Heartbeat:
    """Dedicated connection keeps evidence of liveness during blocking subprocesses."""

    def __init__(self, path, session, interval=5):
        self.path = path
        self.session = session
        self.interval = interval
        self.stop_event = threading.Event()
        self.failure = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        db = None
        try:
            db = connect(self.path, initialize=False)
            while not self.stop_event.wait(self.interval):
                health(db, self.session)
        except Exception as exc:
            self.failure = exc
        finally:
            if db is not None:
                db.close()

    def __enter__(self):
        self.thread.start()
        return self

    def check(self):
        if self.failure:
            raise RuntimeError("Heartbeat persistence failed") from self.failure

    def __exit__(self, *args):
        self.stop_event.set()
        self.thread.join()
        self.check()


def store_probe(db, session, window, target, args, role="baseline"):
    awake_start = time.monotonic_ns()
    result = run_probe(target, args.probe_timeout, args.process_timeout)
    suspended = (
        result["ended_boottime_ns"]
        - result["started_boottime_ns"]
        - (time.monotonic_ns() - awake_start)
    )
    with transaction(db):
        insert(db, "probes", session_id=session, window_id=window, role=role, **result)
    if suspended > 1_000_000_000:
        health(
            db,
            session,
            "gap",
            {
                "window_id": window,
                "reason": "suspend during probe",
                "suspended_ns": suspended,
            },
        )
        result["monitor_gap"] = True
    return result


def ping_window(db, session, window, args):
    probes = []
    missed = 0
    start = boottime_ns()
    stop = start + int(args.ping_window * 1e9)
    interval = int(args.probe_interval * 1e9)
    due = start
    while due < stop:
        now = boottime_ns()
        if now < due:
            # Short waits let Linux resume be noticed instead of oversleeping a window.
            time.sleep(min((due - now) / 1e9, 0.25))
            continue
        if now >= stop:
            break
        if now - due >= interval:
            skipped = (now - due) // interval
            missed += skipped
            health(
                db,
                session,
                "gap",
                dict(
                    window_id=window,
                    reason="missed_probe_deadlines",
                    from_boottime_ns=due,
                    to_boottime_ns=now,
                    missed_slots=skipped,
                ),
            )
            due += skipped * interval
        probes.append(store_probe(db, session, window, args.ping_target, args))
        due += interval
    now = boottime_ns()
    if due < stop:
        skipped = (stop - due + interval - 1) // interval
        missed += skipped
        health(
            db,
            session,
            "gap",
            dict(
                window_id=window,
                reason="window_ended_with_missed_slots",
                from_boottime_ns=due,
                to_boottime_ns=now,
                missed_slots=skipped,
            ),
        )
    return probes, missed


def summarize(probes, speed, missed=0):
    rtts = [p["rtt_ms"] for p in probes if p["status"] == "success"]
    all_known = (
        bool(probes)
        and not missed
        and all(p["sent"] is not None and not p.get("monitor_gap") for p in probes)
    )
    sent = sum(p["sent"] for p in probes) if all_known else None
    received = sum(p["received"] for p in probes) if all_known else None
    jitter = (
        sum(abs(b - a) for a, b in zip(rtts, rtts[1:])) / (len(rtts) - 1)
        if len(rtts) > 1
        else 0 if rtts else None
    )
    status = (
        "unknown"
        if not all_known
        else (
            "no_reply"
            if received == 0
            else "partial_loss" if received < sent else "success"
        )
    )
    metrics = dict(
        speedtest_ping=speed["ping_ms"],
        download=speed["download_mbps"],
        upload=speed["upload_mbps"],
        latency_min=min(rtts) if rtts else None,
        latency_avg=sum(rtts) / len(rtts) if rtts else None,
        latency_max=max(rtts) if rtts else None,
        jitter=jitter,
        packet_loss=100 * (sent - received) / sent if sent else None,
        packets_sent=sent,
        packets_received=received,
        ping_status=status,
        speedtest_status=speed["status"],
    )
    # Match CSV import normalisation without losing the raw per-probe precision.
    from netlog_transfer import number

    return {
        k: number(v, k) if k not in ("ping_status", "speedtest_status") else v
        for k, v in metrics.items()
    }


def collect_once(db, session, source, args):
    awake_start = time.monotonic_ns()
    started, start_ns = stamp()
    with transaction(db):
        window = insert(
            db,
            "collection_windows",
            session_id=session,
            started_utc=started,
            started_boottime_ns=start_ns,
        )
    probes, missed = ping_window(db, session, window, args)
    # Baseline ping window finishes before the deliberately load-producing test.
    speed = run_speedtest(args.no_speedtest)
    suspended = boottime_ns() - start_ns - (time.monotonic_ns() - awake_start)
    if suspended > 1_000_000_000:
        health(
            db,
            session,
            "gap",
            {
                "window_id": window,
                "reason": "suspend during collection cycle",
                "suspended_ns": suspended,
            },
        )
    with transaction(db):
        insert(db, "speedtests", window_id=window, **speed)
        values = summarize(probes, speed, missed)
        add_measurement(
            db,
            source,
            started,
            values,
            session=session,
            window=window,
            raw={"probe_count": len(probes), "missed_slots": missed},
        )
    print(
        f"[{started}] ping={values['ping_status']} loss={values['packet_loss']}% "
        f"sent={values['packets_sent']} received={values['packets_received']} "
        f"down={values['download']} Mbps up={values['upload']} Mbps speedtest={speed['status']}",
        flush=True,
    )


def parse_args():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    p.add_argument("--source-host", default=socket.gethostname())
    p.add_argument("--source-collector", default="netlog")
    p.add_argument("--cycle-seconds", type=float, default=900)
    p.add_argument("--ping-target", default="1.1.1.1")
    p.add_argument(
        "--router", help="Optional router target for a session-start reachability check"
    )
    p.add_argument("--ping-window", type=float, default=20)
    p.add_argument("--probe-interval", type=float, default=1)
    p.add_argument("--probe-timeout", type=float, default=1)
    p.add_argument("--process-timeout", type=float, default=3)
    p.add_argument("--no-speedtest", action="store_true")
    p.add_argument("--once", action="store_true")
    args = p.parse_args()
    for key in (
        "cycle_seconds",
        "ping_window",
        "probe_interval",
        "probe_timeout",
        "process_timeout",
    ):
        value = getattr(args, key)
        if not math.isfinite(value) or value <= 0:
            p.error(f'--{key.replace("_","-")} must be finite and positive')
    if args.probe_interval < 0.01:
        p.error("--probe-interval must be at least 0.01 seconds")
    if args.process_timeout <= args.probe_timeout:
        p.error("--process-timeout must exceed --probe-timeout")
    for target in (args.ping_target, args.router):
        if target and (target.startswith("-") or any(c.isspace() for c in target)):
            p.error("Invalid ping target")
    return args


def main():
    args = parse_args()
    os.umask(0o077)
    for command in ("ping",) if args.no_speedtest else ("ping", "speedtest"):
        if shutil.which(command) is None:
            raise RuntimeError("Required command not found: " + command)
    if not hasattr(time, "CLOCK_BOOTTIME"):
        raise RuntimeError("Linux CLOCK_BOOTTIME is required")
    args.db = args.db.expanduser()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with Path(str(args.db) + ".collector.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("A collector already owns this database") from exc
        db = connect(args.db)
        config = {
            k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()
        }
        config.update(
            clock="CLOCK_BOOTTIME",
            heartbeat_seconds=5,
            ping_version=execute(["ping", "-V"], 3)[1].strip(),
        )
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        when, clock = stamp()
        with transaction(db):
            source = source_id(db, args.source_host, args.source_collector)
            session = insert(
                db,
                "sessions",
                source_id=source,
                boot_id=boot_id,
                started_utc=when,
                started_boottime_ns=clock,
                software_version=VERSION,
                config_json=dumps(config),
            )

        def stop(signum, frame):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, stop)
        health(db, session)
        reason = "normal"
        try:
            with Heartbeat(args.db, session) as heartbeat:
                if args.router:
                    result = store_probe(
                        db, session, None, args.router, args, role="router_baseline"
                    )
                    health(
                        db,
                        session,
                        "router_baseline",
                        {
                            "target": args.router,
                            "status": result["status"],
                            "assessment": (
                                "responded"
                                if result["status"] == "success"
                                else "local reachability could not be assessed with this probe"
                            ),
                        },
                    )
                else:
                    health(
                        db,
                        session,
                        "router_baseline",
                        {
                            "assessment": "not configured; local reachability not assessed"
                        },
                    )
                while True:
                    start = boottime_ns()
                    mono = time.monotonic_ns()
                    collect_once(db, session, source, args)
                    heartbeat.check()
                    if args.once:
                        break
                    due = start + int(args.cycle_seconds * 1e9)
                    if boottime_ns() >= due:
                        health(
                            db,
                            session,
                            "gap",
                            {"reason": "cycle overrun; no catch-up burst"},
                        )
                        due = boottime_ns() + int(args.cycle_seconds * 1e9)
                    while boottime_ns() < due:
                        heartbeat.check()
                        time.sleep(max(0, min(0.25, (due - boottime_ns()) / 1e9)))
                    elapsed = boottime_ns() - start
                    awake = time.monotonic_ns() - mono
                    if elapsed - awake > 1_000_000_000:
                        health(
                            db,
                            session,
                            "gap",
                            {
                                "reason": "suspend detected",
                                "suspended_ns": elapsed - awake,
                            },
                        )
        except KeyboardInterrupt:
            reason = "signal"
        except BaseException:
            reason = "error"
            raise
        finally:
            try:
                health(db, session, "shutdown", {"reason": reason})
            finally:
                db.close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        raise SystemExit(str(exc)) from exc
