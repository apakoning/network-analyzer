# Changelog

## 0.3.0 — 2026-12-29

- Keep import previews valid across heartbeat-only updates; actual collection writes still invalidate them.
- Add migration 002 for one last-seen heartbeat row per session; preserve migration 001 checksums and legacy event history.
- Exercise pandas 3 separately in CI while retaining the supported pandas <3 requirement.

- Keep failed speed tests in reports and graphs instead of dropping the whole row.
- Record packet loss, counts and explicit per-probe statuses in a versioned SQLite store.
- Preserve raw observations, UTC/BOOTTIME timing, boot IDs, session settings and periodic heartbeats.
- Add preview/commit CSV import with original bytes, source-scoped overlap matching, pending conflicts and reversible decisions.
- Export active observations as UTC CSV with conflict metadata; convert to an explicit timezone before reporting.
- Replace deadline-based multi-packet ping with separately scheduled single-request processes and outer timeouts.
- Keep collector writes exclusively in SQLite; background report commands explicitly export snapshots.
- Existing CSVs are imported explicitly and never automatically rewritten. This replaces the earlier proposed in-place CSV upgrade.

## 0.2.0 — 2026-10-30

- Extracted as a standalone project with a root-level GitHub Actions workflow.
- Added virtual-environment setup, synthetic example data and an offline graph preview.
- Shared CSV validation between analysis and plotting; count failed speed tests and preserve missing latency.
- Validate intervals and existing CSV headers, initialise empty files, use a predictable ping locale and monotonic scheduling.
- Removed automatic acceptance of Ookla agreements; increased default interval to 15 minutes.
- Check collector process identity, serialise wrapper commands and honour custom graph directories.
- Added offline regression tests and Python 3.9/3.11 CI checks.
