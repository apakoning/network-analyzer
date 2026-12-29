# Hardware smoke procedure and remaining coverage

Status: **partially completed**. Real RHEL 9.9 collection/reporting and RHEL 10.3 VM interruption/recovery results are [recorded separately](validation-rhel-2026-12-29.md). Physical suspend/resume remains pending. This cannot be certified by the isolated development environment, which has no real `ping` binary or physical suspend interface. Do not treat mocked commands, a paused container or a paused VM as a physical suspend/resume test.

Use the actual Linux host, its iputils `ping`, a wired interface where available, and a working target that you are authorised to probe. Review the official Ookla CLI's terms manually before running it. Capture the command output and database for review. Run from the repository with its virtual environment activated.

## Real ping and report pipeline

```bash
ping -V
python -c "import pandas, matplotlib; print(pandas.__version__, matplotlib.__version__)"
python netlog_collect.py --db /tmp/netlog-hardware.sqlite3 --once \
  --source-host hardware-test --source-collector wired --ping-target 1.1.1.1
python netlog_db.py --db /tmp/netlog-hardware.sqlite3 export /tmp/netlog-hardware.csv
python netlog_analyze.py --log-file /tmp/netlog-hardware.csv --timezone America/Paramaribo
MPLBACKEND=Agg python netlog_plot.py --log-file /tmp/netlog-hardware.csv \
  --timezone America/Paramaribo \
  --speed-graph /tmp/netlog-hardware-speed.png \
  --latency-graph /tmp/netlog-hardware-latency.png
```

Confirm plausible latency and throughput, explicit status, real transmitted/received counts and loss, and readable output graphs. Review actual probe `raw_output` against the stored counts and RTT. On a controlled lab destination, also check a known no-reply case and a deliberately delayed/failed execution; unknown execution counts must not be reported as measured loss.

## Suspend and resume on physical hardware

Start a **separate test collector** in one terminal:

```bash
python netlog_collect.py --db /tmp/netlog-suspend.sqlite3 --no-speedtest \
  --source-host hardware-test --source-collector suspend-test \
  --cycle-seconds 40 --ping-window 30 --probe-interval 1
```

While it is inside the ping window, use the host's normal suspend control. Leave it suspended for at least ten seconds, resume it, let a further complete cycle finish, then stop the collector with Ctrl+C. Do not suspend a remote host unless you have a reliable way to resume it. No automated suspend command is included here.

Inspect the evidence with Python's standard-library SQLite client:

```bash
python - <<'PY'
import json, sqlite3
c = sqlite3.connect('/tmp/netlog-suspend.sqlite3')
c.row_factory = sqlite3.Row
for table in ('sessions', 'session_liveness', 'health_events'):
    print(table)
    for row in c.execute('SELECT * FROM ' + table):
        print(dict(row))
print('Probes (UTC and BOOTTIME):')
for row in c.execute('SELECT started_utc, started_boottime_ns, ended_boottime_ns, status, sent, received FROM probes ORDER BY id'):
    print(dict(row))
print('Window summaries:')
for row in c.execute('SELECT time_utc, values_json FROM measurements ORDER BY id'):
    print(row['time_utc'], json.loads(row['values_json']))
print('Integrity:', c.execute('PRAGMA integrity_check').fetchone()[0])
c.close()
PY
```

Verify:

- The boot ID remains the same across suspend/resume; BOOTTIME advances through suspension.
- A suspension/deadline gap is recorded. No catch-up burst appears after resume.
- The affected baseline window does not invent packet loss for the monitoring gap. Probe errors/timeouts retain their explicit status and unknown counts where appropriate.
- A later complete window resumes normal counts and measurements.
- There is one liveness row for this session, with its latest heartbeat, rather than an appended event per heartbeat. An orderly Ctrl+C produces a shutdown record.
- SQLite integrity is `ok`.

Also perform an unclean-stop check in a disposable test run if required: termination without an orderly shutdown must leave an open session and last-seen evidence, not a fabricated network outage. Automated tests already cover process termination; physical power removal is not required by this procedure.

Record hardware, OS/kernel, iputils/dependency versions, test times, observed statuses/gaps and the database location in the validation notes. The maintainer approved release 0.3.0 with the remaining physical check explicitly deferred. Keep that limitation in the release notes and use this procedure for future physical-hardware validation.
