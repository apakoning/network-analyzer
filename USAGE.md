# Usage

Activate the project's virtual environment. Every Python entry point supports `--help`.

## Upgrade from CSV collection

```bash
bash netlog_watch.sh stop
python -m unittest discover -s tests -v
python netlog_db.py init
python netlog_db.py import "$HOME/.local/share/netlog/netlog.csv" \
  --host my-pc --collector wired --timezone America/Paramaribo
```

Review the preview JSON, then repeat the import command with `--commit --expect-plan TOKEN`. There is no automatic confirmation and no legacy-file rewrite. The original file is retained byte-for-byte inside SQLite as well as at its original location. Exactly repeated files within a source are recognised by SHA-256. Formatting changes are matched through normalised row values and occurrence counts. Two sources never deduplicate against each other.

Use the timezone where the historical data was collected, not necessarily your current timezone. Offset-free times in a DST fold are resolved only if chronological file order uniquely determines the interpretation; otherwise they remain pending. Nonexistent or invalid local times also remain pending. No guessed UTC timestamps are exported.

## Conflict review

```bash
python netlog_db.py conflicts
# Keep the active version by selecting its measurement ID:
python netlog_db.py resolve 1 --activate 10 --actor Alain --reason "Retain original measurement"
# Activate the incoming version instead:
python netlog_db.py resolve 1 --activate 11 --actor Alain --reason "Verified corrected measurement"
# Explicitly keep both as distinct observations:
python netlog_db.py resolve 1 --activate 10 11 --actor Alain --reason "Confirmed distinct measurements"
# Leave all members pending:
python netlog_db.py resolve 1 --actor Alain --reason "Need more information"
# Reverse a decision using the decision ID returned by resolve:
python netlog_db.py reverse 3 --actor Alain --reason "Reconsider prior decision"
```

IDs above are examples; use those listed by `conflicts`. Select every occurrence you want active when a version has multiple duplicates. Selecting neither keeps the conflict unresolved. Reversal restores the prior states and is itself logged. A stale reversal is rejected if later decisions or new conflict members changed the state; make a new explicit decision instead.

Keeping both marks the observations as distinct through their measurement IDs and decision history. It does not pretend to repair a mislabelled physical host. For a source correction, preserve these originals and import the corrected original data with its true host/collector identity; reports can export that corrected source separately. Unresolved timestamps cannot be activated by merely selecting an ID; preserve them pending until the original time can be established. Stage one deliberately does not guess an interpretation or provide a general evidence-editing command.

## Collection

```bash
python netlog_collect.py --once --source-host my-pc --source-collector wired \
  --router 192.168.1.1 --ping-target 1.1.1.1
# Ping only; no Ookla installation or speed-test traffic:
python netlog_collect.py --once --no-speedtest
# Custom sampling settings:
python netlog_collect.py --cycle-seconds 1800 --ping-window 10 \
  --probe-interval 1 --probe-timeout 1 --process-timeout 3
```

Probe scheduling is serial and uses BOOTTIME. If a probe takes longer than an interval, overdue slots are skipped and recorded as a gap; probes are never launched in a catch-up burst. The default sampling interval was changed from the old collector's 0.2 seconds to one second to support separate processes at modest cost. The process timeout must exceed the ping timeout. SIGINT/SIGTERM writes a shutdown event when possible. SIGKILL/power loss leaves a session without shutdown evidence.

Before relying on counts, run a real one-shot collection on your Linux host and check the printed `loss=`, `sent=` and `received=` fields, then export and inspect the report. For controlled total loss, use an authorised lab target known to discard ICMP; do not assume an arbitrary unreachable address proves 100% network loss.

## Export and reporting

```bash
python netlog_db.py export /tmp/wired.csv --host my-pc --collector wired
python netlog_analyze.py --log-file /tmp/wired.csv --timezone America/Paramaribo
MPLBACKEND=Agg python netlog_plot.py --log-file /tmp/wired.csv \
  --timezone America/Paramaribo --speed-graph /tmp/speed.png --latency-graph /tmp/latency.png
```

Keep the adjacent `.meta.json` with the CSV. It records the database revision, UTC export time, digest, unresolved conflicts and excluded pending count for the selected source. Export uses a consistent read snapshot. Each output is atomically replaced; replacing the CSV and sidecar is not one filesystem transaction, so readers detect a mismatched pair and require another export.

Times in exports are explicitly UTC. `--timezone` chooses local display and hourly grouping; repeated autumn hours are combined in hour-of-day averages and distinguished by offsets on chronological graphs. The exporter includes active measurements only. It preserves empty throughput fields on failed speed tests. Known packet counts produce weighted loss totals; historical percentages with unknown counts are reported separately.

For old CSVs used directly without import, explicitly supply `--input-timezone`. Ambiguous/nonexistent local times are excluded rather than guessed. Importing first offers better provenance and review.

## Background helper and custom paths

```bash
export NETLOG_DATA_DIR="$HOME/network-tests"
export NETLOG_STATE_DIR="$HOME/.local/state/network-tests"
export NETLOG_PYTHON="$PWD/.venv/bin/python"
export NETLOG_TIMEZONE=America/Paramaribo
bash netlog_watch.sh start --source-collector wired
bash netlog_watch.sh analyze
MPLBACKEND=Agg bash netlog_watch.sh plot
bash netlog_watch.sh tail
bash netlog_watch.sh stop
```

`NETLOG_DB_FILE` changes the database; `NETLOG_LOG_FILE` changes only the generated export. The default export is `netlog-export.csv`, separate from historical `netlog.csv`. A custom export path is replaced each time; do not point it at an original CSV you want to retain. Stop requests are asynchronous; check status/output before immediately restarting. A database-level advisory collector lock also prevents duplicate writers started outside the wrapper. Import/export can run alongside collection. Five-second heartbeats update the per-session last-seen row without advancing the import revision, so they do not invalidate previews. Actual measurements, session changes, non-heartbeat health events, imports and decisions still invalidate a preview. Preview after a collection window finishes and commit before the next such write; stop collection if you need a longer review interval.

## Heartbeat retention and schema upgrades

Stop older collector processes before upgrading; an old executable would keep appending its legacy heartbeat events. Opening the database with the new code applies `002_session_liveness.sql` transactionally. It seeds the latest heartbeat per session from existing history without changing `001_initial.sql`, its checksum, or the original events. New heartbeat writes update one last-seen row per session and leave the import revision alone.

This bounds heartbeat **row growth**, not all storage or I/O. Probes, completed windows, session records, gaps and original imports remain append-only, and a new session adds another liveness row. There is no automatic evidence pruning. For long-running deployments, archive closed datasets and start a separate database under an explicit retention policy. Use SQLite's backup API for a live database; do not copy just its main file while WAL writes are active. A long read transaction can delay WAL checkpointing.

The compact table intentionally does not retain every heartbeat's timing. It supplies the last committed evidence of liveness after an unclean stop; explicit gap/shutdown records and raw measurements remain available for future coverage calculations. It is not a heartbeat-history availability metric.

Release 0.3.0 is approved with the documented live results and a physical suspend/resume coverage gap. Use [the real-hardware smoke procedure](docs/HARDWARE_SMOKE.md) to complete that remaining check. Pandas 3 compatibility has a separate successful CI entry; the supported requirement remains below 3.0.
