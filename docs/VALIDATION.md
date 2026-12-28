# Stage-one validation

Validated on 28 December 2026 against upstream `apakoning/network-analyzer` main commit `8169e121e36d2bde6f1a7a0c4a2ae124d03a736f` (tree `f53eb5600db86e3685a95a66200cdd433842026a`). The delivered patch includes the outage/packet-loss changes; do not apply that earlier patch separately first.

| Check | Result |
| --- | --- |
| Python 3.9.25 | 43 tests passed |
| Python 3.11.18 | 43 tests passed |
| Python 3.12.16 | 43 tests passed |
| Python compilation | Passed |
| Bash wrapper syntax | Passed |
| Ruff undefined/unused/syntax checks (`F,E9`) | Passed |
| Synthetic example analysis and both graphs | Passed |
| Migration rollback, evidence immutability | Passed |
| Preview, overlap multiplicity, source separation, conflict reversal | Passed |
| DST import handling, export conversion and repeated-hour graph labels | Passed |
| Process-level collection, heartbeats, duplicate lock, abrupt-stop recovery | Passed with temporary simulated command executables |
| SQLite integrity after abrupt-stop and benchmark tests | `ok` |

A 10,000-row synthetic historical dataset took approximately 0.995 seconds to preview, 0.948 seconds to commit, and 0.174 seconds to export on this development environment. Timings are illustrative and filesystem-dependent.

Python 3.9's compatible Matplotlib dependency emitted upstream pyparsing deprecation warnings; these did not fail the checks.

## Deployment check still required

There is no real `ping` executable in the development environment. Packet-summary parsing and timeout behaviour were tested with simulated iputils output and real subprocess boundaries, not a live ICMP exchange. No actual Ookla bandwidth test was run. On the intended Linux host, run:

```bash
python netlog_collect.py --once --source-host my-pc --source-collector wired
```

Inspect the `ping=`, `loss=`, `sent=`, `received=` and `speedtest=` output, then export and generate a report as described in [USAGE.md](../USAGE.md). Test controlled partial/total loss only against authorised lab targets. A real host smoke test remains necessary before relying on this for operational evidence.

Stage one intentionally holds unresolved historical timestamps pending. It does not guess their UTC meaning or provide a general timestamp/source-editing interface. It also does not implement continuous monitoring, availability percentages, incident detection, systemd deployment or alerts.

## Review follow-up: heartbeat previews and retention

The follow-up suite contains **47 tests**. It passes locally with the supported pandas 2 requirements on Python 3.9, 3.11 and 3.12, and with **pandas 3.0.6 on Python 3.12**. A separate pandas 3 CI matrix entry was added; `requirements.txt` remains `pandas>=2.0,<3.0` pending review of that CI coverage.

New checks prove both token directions: a heartbeat from a separate connection between preview and commit leaves the token valid, while the real collection persistence path makes it stale. They also verify that repeated heartbeats update one session row, older BOOTTIME values cannot regress last-seen state, and a version-1 database upgrades through `002_session_liveness.sql` without changing its version-1 checksum or deleting historical heartbeat evidence.

`001_initial.sql` is unchanged. The heartbeat process integration/crash test now inspects the compact liveness table. Raw measurements, shutdowns and gap events remain append-only; there is no general automatic evidence-pruning policy.

The required real iputils and physical suspend/resume checks remain **pending**, not replaced by these automated tests. See [HARDWARE_SMOKE.md](HARDWARE_SMOKE.md) for the deployment-host procedure. Do not merge until those results are reviewed.

The first follow-up CI attempt failed before tests because `ubuntu-latest` selected Ubuntu 26.04 and `setup-python` had no Python 3.9 build for it. CI is now pinned to Ubuntu 22.04, and matrix fail-fast is disabled so compatibility jobs can finish independently. This runner setup failure is not recorded as a successful test run.
