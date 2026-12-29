# Network Analyzer

[![Checks](https://github.com/apakoning/network-analyzer/actions/workflows/python-checks.yml/badge.svg)](https://github.com/apakoning/network-analyzer/actions/workflows/python-checks.yml)

A Linux network measurement tool with a SQLite evidence store, source-aware historical CSV import, UTC export, reports and graphs. It records individual ping probes during sampling windows and runs separately labelled speed tests afterwards. Failed speed tests remain visible and retain their independent ping results.

This is **stage one**: dependable recording and historical-data handling. It still samples in windows; it is not yet a continuous outage monitor. See [the design](docs/STAGE_ONE.md) and [usage examples](USAGE.md).

## Install

Requires Linux, Python 3.9+, iputils `ping`, and `flock` (util-linux) for the wrapper. The official [Ookla Speedtest CLI](https://www.speedtest.net/apps/cli) is required unless using `--no-speedtest`. This is not the Python `speedtest-cli` package. Run Ookla manually first to review its agreements; the collector never accepts them automatically.

```bash
git clone https://github.com/apakoning/network-analyzer.git
cd network-analyzer
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Collect and report

```bash
# One 20-second ping window, followed by a speed test:
python netlog_collect.py --once --source-host my-pc --source-collector wired

# Export the database snapshot; timestamps contain UTC offsets:
python netlog_db.py export /tmp/netlog-export.csv
python netlog_analyze.py --log-file /tmp/netlog-export.csv --timezone America/Paramaribo
MPLBACKEND=Agg python netlog_plot.py --log-file /tmp/netlog-export.csv \
  --timezone America/Paramaribo \
  --speed-graph /tmp/netlog-speed.png --latency-graph /tmp/netlog-latency.png
```

The default database is `~/.local/share/netlog/netlog.sqlite3`; the wrapper exports to `netlog-export.csv`, preserving the old `netlog.csv` path. The collector writes **only SQLite**. CSV and its `.meta.json` summary are produced explicitly by the exporter. The summary discloses pending measurements and unresolved conflicts and contains a digest checked by the reporting tools.

For the background helper:

```bash
export NETLOG_PYTHON="$PWD/.venv/bin/python"
export NETLOG_TIMEZONE=America/Paramaribo
bash netlog_watch.sh start --source-collector wired
bash netlog_watch.sh status
bash netlog_watch.sh analyze
MPLBACKEND=Agg bash netlog_watch.sh plot
bash netlog_watch.sh stop
```

`analyze` and `plot` export a fresh database snapshot before reading it. `tail` follows collector output. This helper is not a supervised systemd service.

## Existing CSVs

Stop the old collector before upgrading. Existing CSVs are never rewritten or automatically imported. Name their source host and collector, and provide the timezone that applied when the old local timestamps were recorded:

```bash
python netlog_db.py import /path/to/netlog.csv \
  --host my-pc --collector wired --timezone America/Paramaribo
```

This command only previews. Review its `added`, `skipped`, `flagged` and per-row results. Repeat with `--commit --expect-plan TOKEN`, using the returned `plan` token. If the input file or import-relevant database state changed, preview again. Heartbeats do not invalidate the token. Measurements, session changes, non-heartbeat health events, imports and decisions still do; preview after a collection window finishes and commit before the next write, or stop collection if you need more review time.

Matching uses normalised values within one source and preserves occurrence counts. Existing active measurements survive conflicting imports; new conflicting versions are pending. When two conflicting versions first arrive together, both are pending. Original file bytes and row fields are retained. See [conflict review and reversal](USAGE.md#conflict-review).

## Measurement boundaries

- Defaults: one 20-second window every 900 seconds, one scheduled probe per second against `1.1.1.1`. Short interruptions between windows are not observed.
- Each request is a separate `ping -n -c 1 -W TIMEOUT TARGET`. It has its own timestamp, status, raw output, counts and RTT. An outer process timeout means unknown counts, not inferred packet loss.
- Counts come from the ping summary. The reported percentage is stored independently per probe. Window loss is derived from counts only if every attempted probe has known counts and no scheduled slots were missed. Imported percentages never manufacture counts.
- Latency and jitter use successful replies. Jitter is the mean absolute difference between consecutive successful RTT samples, including across failed probes. A single successful reply has zero calculable successive difference. Raw `<` RTT bounds remain marked in the probe record; window calculations use the reported bound.
- Speed tests transfer substantial data. They run after baseline pings, with their own start/end times and status. `--no-speedtest` records an explicit skipped status.
- UTC timestamps are accompanied by Linux `CLOCK_BOOTTIME` readings and a boot ID. Clock readings are comparable only within the same boot. Missed deadlines and detected suspension produce health gaps, never catch-up bursts.
- Session heartbeats persist every five seconds, including during blocking commands. Migration `002_session_liveness.sql` keeps one mutable last-seen row per session rather than appending every heartbeat; prior heartbeat history remains intact. After an unclean stop, the period following the last committed evidence is unknown. Incomplete windows retain their probes but are not exported as complete measurements.
- `--router ADDRESS` makes a session-start reachability check. No reply means local reachability could not be assessed with that probe; it does not prove the router or line failed.
- Graphs show gaps and red failure markers. Percentile problem flags remain relative indicators, not fixed service-level thresholds or proof of provider fault.
- Reports require a timezone. Hour-of-day summaries combine repeated DST hours; chronological graphs include UTC offsets to distinguish them.

## Configuration

| Setting | Meaning |
| --- | --- |
| `NETLOG_DATA_DIR` / `XDG_DATA_HOME` | Wrapper data directory |
| `NETLOG_STATE_DIR` / `XDG_STATE_HOME` | Wrapper PID and output directory |
| `NETLOG_DB_FILE` | Wrapper SQLite database path |
| `NETLOG_LOG_FILE` | Wrapper CSV **export** path |
| `NETLOG_TIMEZONE` | Required reporting timezone for wrapper analysis/plotting |
| `NETLOG_PYTHON` | Wrapper Python executable |

Direct Python commands use home-directory defaults unless given explicit paths. Do not put the database on a filesystem without reliable SQLite locking. Back up live databases with SQLite's backup API, not by copying only the main file while WAL writes are active.

## Offline demonstration and tests

```bash
python netlog_analyze.py --log-file examples/sample-netlog.csv --input-timezone UTC --timezone UTC
MPLBACKEND=Agg python netlog_plot.py --log-file examples/sample-netlog.csv \
  --input-timezone UTC --timezone UTC \
  --speed-graph /tmp/netlog-speed.png --latency-graph /tmp/netlog-latency.png
MPLBACKEND=Agg python -m unittest discover -s tests -v
```

The example is synthetic. Automated tests use simulated iputils output and temporary executable fixtures, never a real speed test. Separate [live RHEL results](docs/validation-rhel-2026-12-29.md) record successful RHEL 9.9 collection/reporting and RHEL 10.3 guest interruption/recovery. Physical suspend/resume remains untested.

## Origin and license

Extracted from [Handy-Scripts](https://github.com/apakoning/Handy-Scripts/tree/main/network/Network-Analyzer). Earlier history remains there. [MIT](LICENSE). Maintained by [Alain A.P. Koningverdraag](https://github.com/apakoning).

## Compatibility and merge checks

The supported dependency remains `pandas>=2.0,<3.0`. CI also exercises pandas 3.x on Python 3.12 by deliberately overriding that range in a separate matrix entry; passing local tests alone does not widen the supported requirement. See [validation](docs/VALIDATION.md).

Release 0.3.0 is approved for publication with the documented live RHEL 9.9 collection and RHEL 10.3 guest interruption/recovery results. Physical-machine suspend/resume remains untested, and the guest RTC alarm did not provide a verified automatic wake-up path. These limitations are disclosed rather than counted as passes. See [the live validation record](docs/validation-rhel-2026-12-29.md) and [the remaining hardware checks](docs/HARDWARE_SMOKE.md).
