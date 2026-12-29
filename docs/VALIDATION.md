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

## Live deployment checks

The isolated development environment lacks real `ping`; automated tests use fixtures.
The maintainer has now supplied real RHEL 9.9 collection, Ookla, export/report and
PNG-generation results, plus RHEL 10.3 QEMU/KVM guest interruption/recovery evidence.
See [the live RHEL validation record](validation-rhel-2026-12-29.md) for the exact
runtime commit, observed output, scope and limitations.

Physical-machine suspend/resume remains **pending**. The guest's scheduled RTC
wake-up did not restore usable access as planned; recovery was observed after a
virtual key event. That result must not be labelled an automatic wake-up or
physical-hardware pass. The maintainer subsequently authorised merge/publication
with this limitation explicitly disclosed; see the release decision below.

Stage one intentionally holds unresolved historical timestamps pending. It does not guess their UTC meaning or provide a general timestamp/source-editing interface. It also does not implement continuous monitoring, availability percentages, incident detection, systemd deployment or alerts.

## Review follow-up: heartbeat previews and retention

The follow-up suite contains **47 tests**. It passes locally with the supported pandas 2 requirements on Python 3.9, 3.11 and 3.12, and with **pandas 3.0.6 on Python 3.12**. A separate pandas 3 CI matrix entry was added; `requirements.txt` remains `pandas>=2.0,<3.0` pending review of that CI coverage.

New checks prove both token directions: a heartbeat from a separate connection between preview and commit leaves the token valid, while the real collection persistence path makes it stale. They also verify that repeated heartbeats update one session row, older BOOTTIME values cannot regress last-seen state, and a version-1 database upgrades through `002_session_liveness.sql` without changing its version-1 checksum or deleting historical heartbeat evidence.

`001_initial.sql` is unchanged. The heartbeat process integration/crash test now inspects the compact liveness table. Raw measurements, shutdowns and gap events remain append-only; there is no general automatic evidence-pruning policy.

Real iputils collection has now been observed in the maintainer's live runs.
Physical suspend/resume remains **pending**; the guest interruption/recovery test
is recorded separately. See [the live results](validation-rhel-2026-12-29.md) and
[HARDWARE_SMOKE.md](HARDWARE_SMOKE.md). Do not mark the outstanding physical check
passed from the VM test.

The first follow-up CI attempt failed before tests because `ubuntu-latest` selected Ubuntu 26.04 and `setup-python` had no Python 3.9 build for it. CI is now pinned to Ubuntu 22.04, and matrix fail-fast is disabled so compatibility jobs can finish independently. This runner setup failure is not recorded as a successful test run.


The corrected CI run passed all four matrix jobs, including pandas 3 compatibility:
[Python Checks run 52399573653](https://github.com/apakoning/network-analyzer/actions/runs/52399573653).
The supported pandas requirement remains below 3.0.


## Release 0.3.0 decision — 29 December 2026

After reviewing the live RHEL results and remaining limitations, the maintainer
explicitly authorised merging and publishing stage one. Physical suspend/resume
is an acknowledged coverage gap, not a successful test. The guest RTC wake-up
problem is also disclosed. The original hardware gate is therefore deferred for
this release with maintainer approval; no test result has been changed to passed.

Runtime preparation changes the software-version identifier from `0.3.0-stage1`
to `0.3.0`; the collection/storage logic exercised in the live tests is unchanged.
Automated regression checks and CI are required on the release candidate. The
supported pandas range remains below 3.0 despite successful pandas 3 CI coverage.
