# Live RHEL checks — 28–29 December 2026

Runtime commit tested: `349c0c7cbcc3016d6c882421b91e3a63981dcb99` on
`stage-one-sqlite`. Results were supplied by the maintainer as terminal screenshots;
the development agent did not directly inspect the host databases or operate the VMs.
Later changes recording these results are documentation only.

## RHEL 9.9: real collection and export/report pipeline

The terminal identified Red Hat Enterprise Linux 9.9 (Plow), with iputils 20210202.
The run used `/tmp/netlog-hardware.sqlite3`, source host `rhel-desktop` and collector
`hardware-test`.

| Check | Observed result |
| --- | --- |
| Real ping window | `success`; 20 sent, 20 received, 0% loss |
| Ookla speed test | `success`; approximately 415.00 Mbps down, 406.04 Mbps up |
| CSV export and analysis | Completed successfully |
| Reported mean latency / jitter | 58.30 ms / 0.17 ms |
| Reporting timezone | America/Paramaribo; displayed UTC-03:00 |
| Export metadata | Zero unresolved conflicts; zero pending measurements |
| Graph generation | Both speed and latency PNGs written successfully |

The screenshot confirms file generation, not a visual inspection of the resulting
PNGs. With one sample, the plots contain isolated points. The earlier ping-only
run also produced three normal windows of 30/30 replies. The maintainer confirmed
that machine had not suspended: power-control actions were restricted, so that run
is **not** suspend/resume evidence.

## RHEL 10.3 QEMU/KVM guest: interruption and recovery

The guest identified Red Hat Enterprise Linux 10.3 (Coughlan), with iputils
20240905. The libvirt domain was `rhel10.3`. The kernel advertised `freeze mem disk`
and `/sys/power/mem_sleep` showed only `[s2idle]`. RTC wake-up was enabled.

The collector used `/tmp/netlog-guest-suspend.sqlite3`, source host `rhel10-vm`,
collector `guest-suspend-test`, a 30-second ping window every 40 seconds and no
speed test. A delayed guest `rtcwake -m mem -s 20` attempted a timed suspension.
The scheduled alarm did not restore usable access as expected: SSH timed out,
while libvirt still reported the VM running and `dompmwakeup` rejected it as not
being in a QEMU suspended state. After a virtual Shift-key event, a new SSH
connection succeeded. This is not a verified automatic RTC wake-up test, and it
does not identify the underlying virtual wake-up problem.

Read-only SQLite queries then showed:

| Check | Observed result |
| --- | --- |
| Boot identity | Stored session boot ID matched the current guest boot ID |
| Gap evidence | `window_ended_with_missed_slots`, 25 scheduled slots missed |
| Scheduling | A `cycle overrun; no catch-up burst` event was recorded |
| Affected window | `ping_status=unknown`; packet counts and packet-loss percentage were NULL |
| Successful RTT evidence in affected window | Retained, without inventing loss for the gap |
| Later complete window | `success`; 30 sent, 30 received, 0% loss |
| Speed test | Explicitly `skipped`, with NULL throughput |
| Heartbeats | One session-liveness row; heartbeat counter advancing |
| Database integrity | `PRAGMA integrity_check` returned `ok` |
| Graceful termination | SIGINT recorded a shutdown event with `reason=signal` |

The first affected window began around 02:59:16 UTC. Gap events were recorded
around 03:18:58 UTC, the following completed window began around 03:19:38 UTC,
and orderly shutdown was recorded at 03:20:59 UTC on 29 December. These observed
times are intentionally distinguished from the requested 20-second RTC delay.

The gap and later normal window demonstrate the collector's handling of this
**guest interruption and recovery**. They do not prove that the virtual clock
path matches physical suspend, that all wake-up methods work, or that the planned
20-second sleep completed automatically. No controlled live partial/total network
loss scenario was exercised in these screenshots.

## Remaining scope

- Physical-machine suspend/resume remains untested. The existing pre-merge
  requirement was not satisfied by this VM result. The maintainer subsequently
  approved publication with the physical coverage gap explicitly disclosed.
- Automatic RTC wake-up in this guest was unsuccessful as a usable recovery path.
  Do not repeat that procedure without first establishing a reliable way to wake
  the guest. `enabled` in an RTC wake-up attribute is not proof that a particular
  virtual sleep configuration will wake on its alarm.
- Automated tests and CI cover additional failure/import cases but are separate
  evidence from these interactive runs.
- Keep the supplied test databases if further review is needed. The documented
  paths are in `/tmp` and may not survive reboot or cleanup.

No collector logic was changed to obtain or document these results. The maintainer
subsequently authorised merge and publication with these limitations disclosed.
Release preparation only changes the software-version label to `0.3.0`; it does
not relabel the physical or automatic RTC wake-up checks as passed.
