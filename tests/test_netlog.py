import csv
import io
import json
import os
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import netlog_collect as c
import netlog_store as s
import netlog_transfer as t
from netlog_data import load_clean
from netlog_analyze import print_problem_windows, print_hourly_summary, print_summary


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / "test.sqlite3"
        self.db = s.connect(self.path)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def csv(self, rows, header=None, name="input.csv"):
        path = self.root / name
        with path.open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(header or s.CSV_HEADER)
            w.writerows(rows)
        return path

    def row(self, when="2026-12-28 12:00:00", down="400", loss="0"):
        return [when, "2", "1", "2", "3", "1", down, "350", loss]

    def preview(self, path, host="a", collector="netlog", zone="UTC"):
        return t.import_csv(self.db, path, host, collector, zone)

    def import_(self, path, host="a", collector="netlog", zone="UTC"):
        plan = self.preview(path, host, collector, zone)
        return t.import_csv(
            self.db,
            path,
            host,
            collector,
            zone,
            commit=True,
            expected_plan=plan["plan"],
        )

    def export(self):
        file = self.root / "export.csv"
        summary = t.export_csv(self.db, file)
        return file, summary

    def test_migrations_idempotent_and_evidence_immutable(self):
        s.migrate(self.db)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM schema_migrations").fetchone()[0], 2
        )
        self.import_(self.csv([self.row()]))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE measurements SET time_utc='x'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM imports")

    def test_failed_migration_rolls_back_all_pending_changes(self):
        directory = self.root / "migrations"
        directory.mkdir()
        for real in Path(s.__file__).with_name("migrations").glob("*.sql"):
            (directory / real.name).write_bytes(real.read_bytes())
        (directory / "003_failure.sql").write_text(
            "CREATE TABLE temporary_table (id INTEGER);\nTHIS IS INVALID;\n"
        )
        with self.assertRaises(sqlite3.Error):
            s.migrate(self.db, directory)
        self.assertIsNone(
            self.db.execute(
                "SELECT name FROM sqlite_master WHERE name='temporary_table'"
            ).fetchone()
        )
        self.assertEqual(
            self.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0],
            2,
        )

    def test_preview_has_no_persistent_writes(self):
        result = self.preview(self.csv([self.row()]))
        self.assertEqual(result["added"], 1)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM sources").fetchone()[0], 0
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM imports").fetchone()[0], 0
        )

    def test_commit_requires_fresh_preview(self):
        file = self.csv([self.row()])
        plan = self.preview(file)
        with s.transaction(self.db):
            s.source_id(self.db, "other", "collector")
        with self.assertRaisesRegex(ValueError, "stale"):
            t.import_csv(
                self.db,
                file,
                "a",
                "netlog",
                "UTC",
                commit=True,
                expected_plan=plan["plan"],
            )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM measurements").fetchone()[0], 0
        )

    def test_file_changed_since_preview_rejected(self):
        file = self.csv([self.row()])
        plan = self.preview(file)
        self.csv([self.row(down="401")])
        with self.assertRaisesRegex(ValueError, "stale"):
            t.import_csv(
                self.db,
                file,
                "a",
                "netlog",
                "UTC",
                commit=True,
                expected_plan=plan["plan"],
            )

    def test_repeat_hash_and_original_bytes(self):
        file = self.csv([self.row()])
        self.import_(file)
        self.assertTrue(self.import_(file)["already_imported"])
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM measurements").fetchone()[0], 1
        )
        self.assertEqual(
            self.db.execute("SELECT original_bytes FROM imports").fetchone()[0],
            file.read_bytes(),
        )

    def test_repeat_with_different_timezone_rejected(self):
        file = self.csv([self.row()])
        self.import_(file)
        with self.assertRaisesRegex(ValueError, "different timezone"):
            self.preview(file, zone="America/Paramaribo")

    def test_normalized_duplicate_multiplicity(self):
        self.import_(self.csv([self.row(down="4")]))
        result = self.import_(self.csv([self.row(down="4.00")] * 3, name="more.csv"))
        self.assertEqual(
            (result["added"], result["skipped"], result["flagged"]), (2, 1, 0)
        )
        _, summary = self.export()
        self.assertEqual(summary["rows"], 3)
        self.assertIn(
            "4.00",
            self.db.execute(
                "SELECT original_fields_json FROM import_rows ORDER BY import_id DESC LIMIT 1"
            ).fetchone()[0],
        )

    def test_sources_are_never_merged(self):
        file = self.csv([self.row()])
        self.import_(file)
        self.import_(file, host="b")
        self.assertEqual(self.export()[1]["rows"], 2)

    def test_existing_active_survives_conflicting_import(self):
        self.import_(self.csv([self.row()]))
        result = self.import_(self.csv([self.row(down="20")], name="conflict.csv"))
        self.assertEqual(result["flagged"], 1)
        file, summary = self.export()
        self.assertEqual(
            (
                summary["rows"],
                summary["unresolved_conflicts"],
                summary["pending_measurements"],
            ),
            (1, 1, 1),
        )
        df = load_clean(file)
        self.assertEqual(df.iloc[0]["download"], 400)
        self.assertEqual(df.attrs["export_metadata"]["unresolved_conflicts"], 1)

    def test_two_new_conflicting_rows_both_held(self):
        self.import_(self.csv([self.row(), self.row(down="20")]))
        summary = self.export()[1]
        self.assertEqual((summary["rows"], summary["pending_measurements"]), (0, 2))

    def test_resolution_activation_keep_both_and_reversal(self):
        self.import_(self.csv([self.row(), self.row(down="20")]))
        gid = self.db.execute("SELECT id FROM conflicts").fetchone()[0]
        ids = [r[0] for r in self.db.execute("SELECT id FROM measurements")]
        decision = s.resolve_conflict(
            self.db, gid, [ids[1]], "tester", "choose incoming"
        )
        self.assertEqual(self.export()[1]["rows"], 1)
        s.reverse_decision(self.db, decision, "tester", "undo")
        self.assertEqual(self.export()[1]["rows"], 0)
        s.resolve_conflict(self.db, gid, ids, "tester", "distinct measurements")
        self.assertEqual(self.export()[1]["rows"], 2)
        # Reformatted overlap cannot reopen or collapse a keep-both decision.
        self.import_(
            self.csv(
                [self.row(down="400.00"), self.row(down="20.00")], name="again.csv"
            )
        )
        self.assertEqual(self.export()[1]["unresolved_conflicts"], 0)
        self.assertEqual(self.export()[1]["rows"], 2)

    def test_cannot_reverse_decision_after_membership_changes(self):
        self.import_(self.csv([self.row(), self.row(down="20")]))
        decision = s.resolve_conflict(self.db, 1, [1], "tester", "choose")
        self.import_(self.csv([self.row(down="50")], name="third.csv"))
        with self.assertRaises(ValueError):
            s.reverse_decision(self.db, decision, "tester", "undo")

    def test_legacy_loss_does_not_invent_packet_counts(self):
        self.import_(self.csv([self.row(loss="25")]))
        values = json.loads(
            self.db.execute("SELECT values_json FROM measurements").fetchone()[0]
        )
        self.assertEqual(values["packet_loss"], "25")
        self.assertIsNone(values["packets_sent"])
        self.assertIsNone(values["packets_received"])

    def test_invalid_csv_does_not_modify_database(self):
        for rows in (
            [self.row(loss="150")],
            [self.row() + ["extra"]],
            [self.row(down="NaN")],
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.preview(self.csv(rows))
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM imports").fetchone()[0], 0
        )

    def test_failed_speedtest_preserves_ping_through_export(self):
        row = self.row(loss="30")
        row[1] = ""
        row[6] = ""
        row[7] = ""
        self.import_(self.csv([row]))
        file, _ = self.export()
        df = load_clean(file)
        self.assertTrue(df.iloc[0]["speedtest_failed"])
        self.assertEqual(df.iloc[0]["latency_avg"], 2)
        out = io.StringIO()
        with redirect_stdout(out):
            print_problem_windows(df)
        self.assertIn("SPEEDTEST FAILED", out.getvalue())
        self.assertIn("loss=30.00%", out.getvalue())

    def test_export_roundtrip_same_source_deduplicates(self):
        self.import_(self.csv([self.row()]))
        file, _ = self.export()
        self.assertEqual(self.import_(file)["added"], 0)

    def test_export_metadata_detects_changed_file(self):
        self.import_(self.csv([self.row()]))
        file, _ = self.export()
        file.write_bytes(file.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "metadata"):
            load_clean(file)

    def test_export_cannot_overwrite_database(self):
        with self.assertRaisesRegex(ValueError, "overwrite"):
            t.export_csv(self.db, self.path)
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_dst_ambiguous_nonexistent_and_original_time(self):
        self.import_(
            self.csv(
                [self.row("2026-10-25 02:30:00"), self.row("2026-03-29 02:30:00")]
            ),
            zone="Europe/Amsterdam",
        )
        self.assertEqual(self.export()[1]["rows"], 0)
        rows = self.db.execute(
            "SELECT time_status,original_time FROM measurements"
        ).fetchall()
        self.assertIn(rows[0]["time_status"], ("ambiguous", "order_conflict"))
        self.assertEqual(rows[1]["time_status"], "nonexistent")
        gid = self.db.execute(
            "SELECT conflict_id FROM conflict_members WHERE measurement_id=1"
        ).fetchone()[0]
        with self.assertRaisesRegex(ValueError, "timestamps"):
            s.resolve_conflict(self.db, gid, [1], "tester", "guess")

    def test_dst_order_can_settle_repeated_hour(self):
        self.import_(
            self.csv(
                [self.row("2026-10-25 02:50:00"), self.row("2026-10-25 02:10:00")]
            ),
            zone="Europe/Amsterdam",
        )
        rows = self.db.execute(
            "SELECT time_utc,time_status FROM measurements ORDER BY id"
        ).fetchall()
        self.assertEqual([r["time_status"] for r in rows], ["resolved_by_order"] * 2)
        self.assertIn("00:50", rows[0]["time_utc"])
        self.assertIn("01:10", rows[1]["time_utc"])

    def test_export_reporting_across_both_clock_changes(self):
        times = [
            "2026-03-29T00:30:00Z",
            "2026-03-29T01:30:00Z",
            "2026-10-25T00:30:00Z",
            "2026-10-25T01:30:00Z",
        ]
        self.import_(self.csv([self.row(v) for v in times]))
        file, _ = self.export()
        df = load_clean(file, "Europe/Amsterdam")
        self.assertEqual(df["time"].dt.hour.tolist(), [1, 3, 2, 2])
        self.assertEqual(
            [v.strftime("%z") for v in df["time"]], ["+0100", "+0200", "+0200", "+0100"]
        )
        out = io.StringIO()
        with redirect_stdout(out):
            print_hourly_summary(df)
        self.assertIn("repeated DST hours", out.getvalue())

    def test_reports_require_timezone_for_legacy_csv(self):
        file = self.csv([self.row()])
        with self.assertRaisesRegex(ValueError, "input-timezone"):
            load_clean(file)
        self.assertEqual(len(load_clean(file, "UTC", "UTC")), 1)

    def test_all_failed_reports_and_graphs(self):
        self.import_(
            self.csv([["2026-12-28 12:00:00", "", "", "", "", "", "", "", "100"]])
        )
        file, _ = self.export()
        df = load_clean(file)
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import netlog_plot as plot

        with redirect_stdout(io.StringIO()):
            print_summary(df)
            print_hourly_summary(df)
            print_problem_windows(df)
            plot.plot_speed(df, self.root / "speed.png")
            plot.plot_latency(df, self.root / "latency.png")
        self.assertGreater((self.root / "speed.png").stat().st_size, 1000)
        plt.close("all")


class ProbeTests(unittest.TestCase):
    success = "64 bytes from 1.1.1.1: icmp_seq=1 ttl=64 time=2.5 ms\n1 packets transmitted, 1 received, 0% packet loss, time 0ms\n"
    failure = "1 packets transmitted, 0 received, 100% packet loss, time 0ms\n"

    def test_success_and_total_loss(self):
        result = c.parse_ping(self.success, 0)
        self.assertEqual(
            (result["status"], result["sent"], result["received"], result["rtt_ms"]),
            ("success", 1, 1, 2.5),
        )
        result = c.parse_ping(self.failure, 1)
        self.assertEqual((result["status"], result["reported_loss"]), ("no_reply", 100))

    def test_less_than_rtt_is_preserved(self):
        result = c.parse_ping(self.success.replace("time=2.5", "time<1"), 0)
        self.assertEqual((result["rtt_relation"], result["rtt_ms"]), ("<", 1))

    def test_outer_timeout_ignores_partial_counts(self):
        with patch.object(
            c.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(
                "ping", 3, output=self.failure.encode()
            ),
        ):
            result = c.run_probe("1.1.1.1", 1, 3)
        self.assertEqual(result["status"], "execution_timeout")
        self.assertIsNone(result["sent"])
        self.assertIsNone(result["received"])
        self.assertIsNone(result["reported_loss"])
        self.assertIn("packets transmitted", result["raw_output"])

    def test_errors_never_become_loss(self):
        for output, code in [
            ("ping: unknown host", 2),
            ("no summary", 0),
            ("ping: permission denied", 2),
        ]:
            result = c.parse_ping(output, code)
            self.assertIsNone(result["sent"])
            self.assertIsNone(result["reported_loss"])

    def test_single_packet_command_and_locale(self):
        result = subprocess.CompletedProcess([], 0, self.success, "")
        with patch.object(c.subprocess, "run", return_value=result) as run:
            c.run_probe("1.1.1.1", 1.5, 3)
        self.assertEqual(
            run.call_args.args[0], ["ping", "-n", "-c", "1", "-W", "1.5", "1.1.1.1"]
        )
        self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "C")

    def test_speed_conversion_and_statuses(self):
        payload = '{"ping":{"latency":3},"download":{"bandwidth":50000000},"upload":{"bandwidth":25000000}}'
        with patch.object(c, "execute", return_value=(0, payload, None)):
            result = c.run_speedtest()
        self.assertEqual(
            (result["status"], result["download_mbps"], result["upload_mbps"]),
            ("success", 400, 200),
        )
        with patch.object(
            c, "execute", return_value=(None, payload, "execution_timeout")
        ):
            result = c.run_speedtest()
        self.assertEqual(result["status"], "execution_timeout")
        self.assertIsNone(result["download_mbps"])
        with patch.object(c, "execute", return_value=(0, "{}", None)):
            self.assertEqual(c.run_speedtest()["status"], "parse_error")

    def test_window_counts_and_jitter_do_not_invent_loss(self):
        probes = [
            c.parse_ping(self.success, 0),
            c.parse_ping(self.failure, 1),
            c.parse_ping(self.success.replace("2.5", "6.5"), 0),
        ]
        result = c.summarize(probes, c.run_speedtest(skip=True))
        self.assertEqual(
            (result["packets_sent"], result["packets_received"], result["jitter"]),
            ("3", "2", "4"),
        )
        self.assertAlmostEqual(float(result["packet_loss"]), 100 / 3)
        probes.append(
            dict(status="execution_timeout", sent=None, received=None, rtt_ms=None)
        )
        result = c.summarize(probes, c.run_speedtest(skip=True))
        self.assertEqual(result["ping_status"], "unknown")
        self.assertIsNone(result["packet_loss"])

    def test_invalid_intervals(self):
        for args in (
            ["--cycle-seconds", "0"],
            ["--probe-timeout", "nan"],
            ["--process-timeout", "0.5"],
        ):
            with patch.object(
                sys, "argv", ["netlog_collect.py"] + args
            ), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                c.parse_args()

    def test_wrapper_does_not_stop_unrelated_pid(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "state"
            state.mkdir()
            (state / "netlog_collect.pid").write_text(str(os.getpid()))
            result = subprocess.run(
                ["bash", str(Path(c.__file__).with_name("netlog_watch.sh")), "stop"],
                env={
                    **os.environ,
                    "NETLOG_DATA_DIR": d,
                    "NETLOG_STATE_DIR": str(state),
                },
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((state / "netlog_collect.pid").exists())


class CollectorIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.database = self.root / "capture.sqlite3"
        self.script = Path(c.__file__)
        self.env = {
            **os.environ,
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
        }
        ping = self.bin / "ping"
        ping.write_text("#!" + sys.executable + "\n" + """import os,sys,time
if '-V' in sys.argv:
 print('ping from iputils test fixture');sys.exit(0)
time.sleep(float(os.environ.get('NETLOG_TEST_DELAY','0')))
print('64 bytes from 1.1.1.1: icmp_seq=1 ttl=64 time=2.5 ms')
print('1 packets transmitted, 1 received, 0% packet loss, time 0ms')
""")
        ping.chmod(0o755)
        speed = self.bin / "speedtest"
        speed.write_text(
            "#!"
            + sys.executable
            + "\n"
            + """print('{"ping":{"latency":3},"download":{"bandwidth":50000000},"upload":{"bandwidth":25000000}}')
"""
        )
        speed.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def args(self):
        return [
            sys.executable,
            str(self.script),
            "--db",
            str(self.database),
            "--source-host",
            "fixture",
            "--source-collector",
            "test",
            "--ping-window",
            "0.35",
            "--probe-interval",
            "0.1",
        ]

    def test_cli_records_to_sqlite_then_exports_and_reports(self):
        result = subprocess.run(
            self.args() + ["--once", "--router", "192.0.2.1"],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        db = s.connect(self.database)
        try:
            self.assertGreaterEqual(
                db.execute(
                    "SELECT count(*) FROM probes WHERE role='baseline'"
                ).fetchone()[0],
                2,
            )
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM health_events WHERE kind='shutdown'"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute("SELECT boot_id FROM sessions").fetchone()[0],
                Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            )
            self.assertGreaterEqual(
                db.execute("SELECT started_boottime_ns FROM speedtests").fetchone()[0],
                db.execute(
                    "SELECT max(ended_boottime_ns) FROM probes WHERE role='baseline'"
                ).fetchone()[0],
            )
            file = self.root / "output.csv"
            summary = t.export_csv(db, file)
            self.assertEqual(summary["rows"], 1)
            self.assertEqual(
                load_clean(file, "America/Paramaribo").iloc[0]["download"], 400
            )
            self.assertFalse((self.root / "netlog.csv").exists())
            result = subprocess.run(
                [
                    sys.executable,
                    str(self.script.with_name("netlog_analyze.py")),
                    "--log-file",
                    str(file),
                    "--timezone",
                    "America/Paramaribo",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("0 unresolved conflicts", result.stdout)
            self.assertIn("known counts", result.stdout)
        finally:
            db.close()

    def test_duplicate_collector_lock_and_unclean_stop(self):
        import time

        env = {**self.env, "NETLOG_TEST_DELAY": "60"}
        process = subprocess.Popen(
            self.args() + ["--process-timeout", "30"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 8
            ready = False
            while time.monotonic() < deadline:
                if self.database.exists():
                    db = sqlite3.connect(self.database)
                    try:
                        ready = (
                            db.execute(
                                "SELECT COALESCE(sum(heartbeat_count),0) FROM session_liveness"
                            ).fetchone()[0]
                            >= 2
                        )
                    except sqlite3.Error:
                        pass
                    finally:
                        db.close()
                if ready:
                    break
                time.sleep(0.05)
            self.assertTrue(
                ready, "periodic heartbeat did not persist during blocking ping"
            )
            second = subprocess.run(
                self.args() + ["--once"],
                env=self.env,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertNotEqual(second.returncode, 0)
            self.assertIn("already owns", second.stderr)
            import signal

            os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=5)
            db = s.connect(self.database)
            try:
                self.assertEqual(
                    db.execute(
                        "SELECT count(*) FROM health_events WHERE kind='shutdown'"
                    ).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    db.execute("SELECT count(*) FROM collection_windows").fetchone()[0],
                    1,
                )
                self.assertEqual(
                    db.execute("SELECT count(*) FROM measurements").fetchone()[0], 0
                )
                self.assertEqual(
                    db.execute("PRAGMA integrity_check").fetchone()[0], "ok"
                )
            finally:
                db.close()
        finally:
            if process.poll() is None:
                import signal

                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()

    def test_deadline_overrun_records_gap_without_catchup(self):
        clock = [0]
        args = SimpleNamespace(ping_window=3, probe_interval=1, ping_target="1.1.1.1")

        def probe(*args):
            clock[0] = 3_000_000_000
            return c.parse_ping(ProbeTests.success, 0)

        with patch.object(c, "boottime_ns", side_effect=lambda: clock[0]), patch.object(
            c, "store_probe", side_effect=probe
        ) as run, patch.object(c, "health") as health:
            probes, missed = c.ping_window(None, 1, 1, args)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(missed, 2)
        self.assertEqual(len(probes), 1)
        self.assertEqual(health.call_args.args[2], "gap")


class AdditionalImportTests(DatabaseTests):
    # Reuse only fixture helpers, not inherited test cases (see load_tests below).
    def test_duplicate_growth_preserves_resolved_versions(self):
        self.import_(self.csv([self.row(), self.row(down="20")]))
        s.resolve_conflict(self.db, 1, [1, 2], "tester", "distinct")
        result = self.import_(
            self.csv([self.row(), self.row(), self.row(down="20")], name="growth.csv")
        )
        self.assertEqual(result["added"], 1)
        summary = self.export()[1]
        self.assertEqual((summary["rows"], summary["unresolved_conflicts"]), (3, 0))

    def test_export_sidecar_cannot_overwrite_database(self):
        other_path = self.root / "danger.csv.meta.json"
        other = s.connect(other_path)
        try:
            with self.assertRaisesRegex(ValueError, "overwrite"):
                t.export_csv(other, self.root / "danger.csv")
        finally:
            other.close()

    def test_weighted_packet_loss(self):
        header = s.CSV_HEADER + ["packets_sent", "packets_received"]
        rows = [
            self.row("2026-12-28 12:00:00", loss="50") + ["2", "1"],
            self.row("2026-12-28 12:01:00", loss="0") + ["98", "98"],
        ]
        self.import_(self.csv(rows, header))
        file, _ = self.export()
        out = io.StringIO()
        with redirect_stdout(out):
            print_summary(load_clean(file))
        self.assertIn("known counts): 1.00 %", out.getvalue())

    def test_intentionally_skipped_speedtest_is_not_failed(self):
        row = self.row()
        row[1] = ""
        row[6] = ""
        row[7] = ""
        header = s.CSV_HEADER + ["ping_status", "speedtest_status"]
        self.import_(self.csv([row + ["success", "skipped"]], header))
        file, _ = self.export()
        df = load_clean(file)
        self.assertFalse(df.iloc[0]["speedtest_failed"])
        self.assertTrue(df.iloc[0]["speedtest_skipped"])
        self.assertEqual(df.attrs["failed_speedtests"], 0)
        out = io.StringIO()
        with redirect_stdout(out):
            print_problem_windows(df)
        self.assertNotIn("SPEEDTEST FAILED", out.getvalue())

    def test_unknown_ping_status_is_flagged_even_with_some_replies(self):
        header = s.CSV_HEADER + ["ping_status", "speedtest_status"]
        row = self.row()
        row[-1] = ""
        self.import_(self.csv([row + ["unknown", "success"]], header))
        file, _ = self.export()
        df = load_clean(file)
        self.assertTrue(df.iloc[0]["ping_failed"])
        out = io.StringIO()
        with redirect_stdout(out):
            print_problem_windows(df)
        self.assertIn("PING INCOMPLETE", out.getvalue())

    def test_explicit_zero_rtt_is_not_a_legacy_failure(self):
        row = self.row()
        row[2:6] = ["0", "0", "0", "0"]
        header = s.CSV_HEADER + ["ping_status", "speedtest_status"]
        self.import_(self.csv([row + ["success", "success"]], header))
        file, _ = self.export()
        df = load_clean(file)
        self.assertEqual(df.iloc[0]["latency_avg"], 0)
        self.assertFalse(df.iloc[0]["ping_failed"])

    def test_graph_formatter_distinguishes_repeated_local_hour(self):
        self.import_(
            self.csv(
                [self.row("2026-10-25T00:30:00Z"), self.row("2026-10-25T01:30:00Z")]
            )
        )
        file, _ = self.export()
        df = load_clean(file, "Europe/Amsterdam")
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.dates as dates
        import netlog_plot as plot

        with redirect_stdout(io.StringIO()):
            plot.plot_speed(df, self.root / "fold.png")
        formatter = plt.gca().xaxis.get_major_formatter()
        labels = [formatter(dates.date2num(v)) for v in df["time"]]
        self.assertIn("+0200", labels[0])
        self.assertIn("+0100", labels[1])
        plt.close("all")

    def make_session(self, db=None):
        db = db or self.db
        with s.transaction(db):
            source = s.source_id(db, "a", "netlog")
            session = s.insert(
                db,
                "sessions",
                source_id=source,
                boot_id="test-boot",
                started_utc="2026-12-28T12:00:00.000000Z",
                started_boottime_ns=1,
                software_version=s.VERSION,
                config_json="{}",
            )
        return source, session

    def test_heartbeat_between_preview_and_commit_preserves_token(self):
        _, session = self.make_session()
        file = self.csv([self.row()])
        plan = self.preview(file)
        revision = self.db.execute(
            "SELECT value FROM meta WHERE key='revision'"
        ).fetchone()[0]
        # Match the collector: heartbeat uses an independent writer connection.
        other = s.connect(self.path, initialize=False)
        try:
            c.health(other, session)
        finally:
            other.close()
        self.assertEqual(
            self.db.execute("SELECT value FROM meta WHERE key='revision'").fetchone()[
                0
            ],
            revision,
        )
        result = t.import_csv(
            self.db, file, "a", "netlog", "UTC", commit=True, expected_plan=plan["plan"]
        )
        self.assertEqual(result["added"], 1)
        self.assertEqual(
            self.db.execute("SELECT heartbeat_count FROM session_liveness").fetchone()[
                0
            ],
            1,
        )

    def test_collection_between_preview_and_commit_invalidates_token(self):
        source, session = self.make_session()
        file = self.csv([self.row()])
        plan = self.preview(file)
        probe = c.parse_ping(ProbeTests.success, 0)
        args = SimpleNamespace(no_speedtest=True)
        # Use the real collection persistence path; replace only network sampling.
        with patch.object(c, "ping_window", return_value=([probe], 0)), redirect_stdout(
            io.StringIO()
        ):
            c.collect_once(self.db, session, source, args)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM measurements").fetchone()[0], 1
        )
        with self.assertRaisesRegex(ValueError, "stale"):
            t.import_csv(
                self.db,
                file,
                "a",
                "netlog",
                "UTC",
                commit=True,
                expected_plan=plan["plan"],
            )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM imports").fetchone()[0], 0
        )

    def test_heartbeats_update_one_row_and_do_not_regress_last_seen(self):
        _, session = self.make_session()
        for clock in range(10, 110):
            with patch.object(c, "stamp", return_value=(f"utc-{clock}", clock)):
                c.health(self.db, session)
        with patch.object(c, "stamp", return_value=("stale", 1)):
            c.health(self.db, session)
        last = self.db.execute("SELECT * FROM session_liveness").fetchone()
        self.assertEqual(last["last_boottime_ns"], 109)
        self.assertEqual(last["last_utc"], "utc-109")
        self.assertEqual(last["heartbeat_count"], 100)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM session_liveness").fetchone()[0], 1
        )
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) FROM health_events WHERE kind='heartbeat'"
            ).fetchone()[0],
            0,
        )
        c.health(self.db, session, "gap", {"reason": "test"})
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) FROM health_events WHERE kind='gap'"
            ).fetchone()[0],
            1,
        )

    def test_migration_002_preserves_001_and_backfills_last_seen(self):
        directory = self.root / "legacy-migrations"
        directory.mkdir()
        original = Path(s.__file__).with_name("migrations") / "001_initial.sql"
        (directory / original.name).write_bytes(original.read_bytes())
        old = s.connect(self.root / "old.sqlite3", initialize=False)
        try:
            s.migrate(old, directory)
            _, session = self.make_session(old)
            with s.transaction(old):
                for clock in (10, 20, 30):
                    s.insert(
                        old,
                        "health_events",
                        session_id=session,
                        time_utc=f"utc-{clock}",
                        boottime_ns=clock,
                        kind="heartbeat",
                        details_json="{}",
                    )
            checksum = old.execute(
                "SELECT sha256 FROM schema_migrations WHERE version=1"
            ).fetchone()[0]
            s.migrate(old)
            row = old.execute("SELECT * FROM session_liveness").fetchone()
            self.assertEqual(
                (row["last_utc"], row["last_boottime_ns"], row["heartbeat_count"]),
                ("utc-30", 30, 3),
            )
            self.assertEqual(
                old.execute(
                    "SELECT sha256 FROM schema_migrations WHERE version=1"
                ).fetchone()[0],
                checksum,
            )
            self.assertEqual(
                old.execute("SELECT count(*) FROM health_events").fetchone()[0], 3
            )
            with self.assertRaises(sqlite3.IntegrityError):
                old.execute("DELETE FROM health_events")
            s.migrate(old)
            self.assertEqual(
                old.execute("SELECT heartbeat_count FROM session_liveness").fetchone()[
                    0
                ],
                3,
            )
        finally:
            old.close()


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for cls in (DatabaseTests, ProbeTests, CollectorIntegrationTests):
        suite.addTests(loader.loadTestsFromTestCase(cls))
    suite.addTests(
        AdditionalImportTests(name)
        for name in AdditionalImportTests.__dict__
        if name.startswith("test_")
    )
    return suite


if __name__ == "__main__":
    unittest.main()
