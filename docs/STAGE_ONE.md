# Stage one: evidence and data interchange

Implemented scope: SQLite schema/migrations; source-scoped CSV preview/import; reversible conflict decisions; UTC CSV export with timezone-aware reports; and the existing windowed collector writing individual probes exclusively to SQLite. Continuous multi-target monitoring, incident rules, systemd, DNS/HTTPS checks and alerts are deferred.

The exact table definitions are in [001_initial.sql](../migrations/001_initial.sql).

| Table | Purpose |
| --- | --- |
| `schema_migrations` | Applied version, SQL digest and UTC application time |
| `meta` | Revision used to reject stale import previews |
| `sources` | Unique host and collector names |
| `sessions` | Source, boot ID, UTC/BOOTTIME start, software version, immutable settings |
| `health_events` | Periodic heartbeats, shutdowns, gaps and router baseline assessments |
| `collection_windows` | Window start, retained even if collection crashes before finalisation |
| `probes` | Per-request UTC/BOOTTIME timing, status, counts, percentage, RTT/bound, command and output |
| `speedtests` | Separate load-producing operation with its own timing, status and raw output |
| `measurements` | Finalised window or imported row; normalised values and original fields/time |
| `measurement_state` | Mutable active/pending/excluded reporting eligibility |
| `imports` | File digest, source, declared timezone and complete original bytes |
| `import_rows` | Every original row and its measurement mapping, including skipped overlaps |
| `conflicts`, `conflict_members` | Versions requiring review at a source/time key |
| `decisions` | Actor, reason, timestamp, complete before/after state, optional reversal reference |

## Storage guarantees

Foreign keys, WAL, FULL synchronous writes and bounded busy waits are enabled. All pending migrations apply in one transaction; changed applied scripts or unknown newer versions are rejected. Raw observations and decisions have UPDATE/DELETE rejection triggers. Eligibility and conflict resolution are projections which may change only through application transactions. These protections prevent accidental application edits; they are not tamper-proof against an administrator who controls the database.

Every probe is committed promptly, outside a window-long transaction. A completed speed test and final aggregate are committed together. A crash can leave an incomplete window with some committed probes; it is retained as evidence but excluded from aggregate exports. Heartbeats use an independent connection, so waiting on a subprocess does not imply the monitor is dead. Future coverage calculations must use session starts, last committed probe/heartbeat evidence, shutdowns and gaps; stage one does not calculate an uptime percentage.

BOOTTIME includes suspend time. Boot IDs scope clock comparability. UTC may move if the wall clock is corrected, so durations use BOOTTIME. Missing scheduled slots and detected suspension are gaps, not observed network failures.

## Import interpretation

An import names a host, collector and IANA timezone. Original file bytes, timestamp text and row fields are preserved. Normalised decimal strings make `4` and `4.00` equal. Loss percentages remain reported values; counts stay NULL unless the input explicitly supplied them. Invalid metrics or malformed row widths reject the import before any persistent write.

Deduplication assumes a file's identical occurrences overlap prior identical occurrences within the same source, up to the count already recorded. Thus three copies versus one stored adds two. It cannot establish whether separate files actually describe distinct identical observations. Source labels are supplied evidence, not proof of physical identity.

Timestamp candidates are validated by round-tripping through the declared timezone. A repeated local hour is resolved by order only when exactly one nondecreasing UTC interpretation is feasible for that row in the file. This assumes chronological input order; an unordered file must not be used to infer fold order. Unresolved folds, nonexistent times and invalid times have no UTC instant and remain pending. UTC exports cannot include them. Resolving timestamp meaning or correcting physical source identity is not a destructive edit to the original evidence; a future interpretation workflow may add explicit corrected observations. The current importer can import separately verified corrected data without altering the originals.

Preview runs the same planning transaction as commit and rolls it back. The token binds the file bytes, source, timezone and database revision. Commit requires that exact token. Any intervening import, decision, session, heartbeat or collection write invalidates it. The raw input is read once per command, so a change after reading cannot alter the rows committed by that command.

Existing active rows remain active when an incoming version conflicts. New conflicting rows are pending; if all conflicting versions are new, all are pending. Conflict decisions select explicit measurement IDs, permit keeping both, or leave all pending. Before/after states make reversal auditable. New distinct versions reopen review; repeated/reformatted overlaps do not undo earlier keep-both decisions. Measurements without resolved UTC timestamps cannot be activated. No active sample is exported twice through a join: exports read measurement IDs directly, not provenance rows.

## Probe semantics

Use one `ping -n -c 1 -W timeout target` process per scheduled request. Store sent/received counts from its summary, reported loss, exit code and raw output. A valid no-reply summary is distinct from command failure, parse failure or an outer execution timeout. Timed-out output remains raw evidence but does not populate counts. The iputils documentation distinguishes `-W` behaviour depending on replies; a single-request process avoids mixing early replies and final requests in a multi-packet command.

Source: [iputils ping manual](https://man7.org/linux/man-pages/man8/ping.8.html).

Window latency/jitter use successful RTTs. `<` RTT values retain their relation per probe; aggregates use the reported bound. Missing scheduled slots or unknown counts suppress the aggregate loss/count fields rather than manufacturing loss. Known per-probe evidence is still preserved. Speed tests occur after the baseline window and are independently labelled; imported legacy rows cannot recover timing that was never recorded.

## Export and reporting contract

CSV retains the original measurement columns, adds counts, explicit statuses, source names and a measurement ID, and writes UTC timestamps with `Z`. Only active, timestamp-resolved rows are exported. A matching metadata file gives conflict/pending counts, snapshot revision, export time and CSV digest. The two files are individually atomic; readers reject a mismatched pair.

Analysis and plotting require a chosen timezone and convert UTC before local hour grouping. Hour-of-day summaries intentionally combine dates and repeated DST hours; chronological plot labels include numeric UTC offsets. Legacy CSV reading requires an explicit input timezone. Failed speed tests retain ping data and graph markers. Percentiles are unchanged. Packet loss from known counts is weighted by sent packets; historical percentages with unknown counts are separately labelled means.

## Validation

Offline tests exercise migration rollback, immutable evidence, repeat/overlap imports, multiplicity, source separation, stale previews, conflict activation/reversal, DST folds/gaps, UTC export and hourly conversion, count preservation, timeout semantics, command construction, collector subprocess execution, heartbeats during blocked collection, duplicate collector locks, abrupt termination and graph creation. CLI integration uses temporary simulated executables. A real iputils smoke test is still required on the deployment host.
