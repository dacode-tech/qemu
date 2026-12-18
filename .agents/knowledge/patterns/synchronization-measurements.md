# Synchronization accuracy and overhead measurements (U49)

Store: `qemu:U49` · Epic: E10 · Raw data:
[`measurements/u49-raw.json`](../measurements/u49-raw.json) (produced by
`tests/pyqemu/measure_sync.py`) · Worktree `qemu-wt-u49`, branch
`qemu/u49`, base `67ff051937` · Status: measured at 2026-12-18T22:55:22+00:00 UTC on one
optimized, unsanitized build; no `pyqemu/` code changed.  `qemu:U49`
measures what synchronization-design.md sections 9.2 and 13-14
describe; unsupported combinations and defaults are only recommended,
not changed.

Every number below is from that single run's raw JSON;
percentages and medians are computed from its per-run records.  The
raw file keeps the per-barrier `history=True` skew and spread samples
used for the p95 values.

## 1. Environment, build and commands

| Item | Value |
|---|---|
| Host CPU | Intel(R) Core(TM) i9-9900K CPU @ 3.60GHz, 8 physical cores / 16 threads, 1 socket, x86_64 |
| Frequency scaling | governor(s) at environment collection: `powersave` on 16 CPUs; single `scaling_cur_khz` sample at environment collection (before the runs): 800,000-4,801,763 kHz |
| CPU limits | cgroup `cpu.max` absent; `cpuset.cpus.effective` `0-15` |
| Kernel / memory | Linux 7.0.0-48-generic (#48-Ubuntu SMP PREEMPT_DYNAMIC Wed Dec  2 13:12:37 UTC 2026); 61.63 GiB (64,625,564 KiB) RAM, 53.53 GiB (56,134,688 KiB) available at start; swap 7.41 GiB used (7,768,172 of 16,777,208 KiB) |
| Background load | 1-min loadavg 1.71 at start, 2.36 at the final sample; max of the pre-run samples 2.21 |
| QEMU / build | commit `67ff0519373d72eabe0ea3eaf487e33f2963cb4d`, arm-softmmu system target, TCG, meson optimization=2, debug=true (symbols; `--enable-debug` not passed), asan=false, ubsan=false, python_bindings/pxdgen enabled |
| Python / protobuf | Python 3.14.4; protobuf 7.37.0 (build pyvenv); no pytest used |
| Peers / transport | 2 peers per sweep configuration (3 for the mixed check); socketpair for both the link and QMP; `Machine.spawn` subprocesses |
| Workload | `lockstep_build:count (A32 counting loop)`; RTC checks `rtc_build:pl031 (same board with PL031)` |
| Heartbeat / timeout | `--heartbeat-ms` default 100 applied to every Coordinator (lockstep, performance, RTC checks); `wait_peer` timeout 60.0 s; window 2.0 s, warmup 0.5 s |
| Run duration | measure_sync.py total wall 87.039 s, exit 0; 392 invariant checks, 0 failures |

Build (optimized, non-sanitized):

```sh
mkdir -p /media/2TB/mouse/qemu/qemu-wt-u49-build
cd /media/2TB/mouse/qemu/qemu-wt-u49-build
CYTHON=/media/2TB/mouse/qemu/toolchains/pxdgen-venv/bin/cython \
  /media/2TB/mouse/qemu/qemu-wt-u49/configure \
  --target-list=arm-softmmu --enable-python-bindings --enable-pxdgen \
  --disable-docs \
  --pxdgen-libclang=/media/2TB/mouse/qemu/toolchains/llvm-23.1.7/lib \
  --pxdgen-program=/media/2TB/mouse/qemu/toolchains/pxdgen-venv/bin/pxdgen
ninja -C /media/2TB/mouse/qemu/qemu-wt-u49-build pyqemu-arm-softmmu
./pyvenv/bin/meson compile -C . pyvenv_pyqemu_group pyqemu-link-schema
```

Run (from `/media/2TB/mouse/qemu/qemu-wt-u49`; plain python3 in the
build pyvenv, no LD_PRELOAD or sanitizer variables):

```sh
/media/2TB/mouse/qemu/qemu-wt-u49-build/pyvenv/bin/python3 \
  tests/pyqemu/measure_sync.py \
  --pkgdir /media/2TB/mouse/qemu/qemu-wt-u49-build/pyqemu \
  --gendir /media/2TB/mouse/qemu/qemu-wt-u49-build \
  --module qemu._qemu_arm \
  --out .agents/knowledge/measurements/u49-raw.json
python3 -m py_compile tests/pyqemu/measure_sync.py
```

Refinements against synchronization-design.md section 9.2 (recorded in
raw JSON `config`): barriers are 200 per point for 1 us..1 ms and 100
at 10 ms so the virtual span stays <= 1 s.  The matrix is thinned
explicitly: no `sym800` host-RTC point; asym host RTC only at 100 us
and 1 ms; lockstep is always 2 peers; single repetitions for `sym800`,
both asym-host points, the `quantum_cycles` sweep, `rounding-asym`,
the mixed composition and each RTC check; repetitions are 3 for
`sym100` emulated and `performance_each`, 2 for `asym100_800` emulated
and `sym100` host (3 at 1 ms), and 2 for `rounding-sym100`.  Three
extra 100,003 ns points (sym100 x2, 100/800 x1) exercise the ceiling
rounding skew because the 1 us..10 ms sweep quanta are the ones that
are multiples of the shift-3 unit (8 ns); the 100,003 ns rounding
points are excepted.  RTC checks use `rtc_build:pl031`, because
`lockstep_build:count` has no RTC device and `Machine.spawn` exposes no
link ports; the PL031 is read over HMP `xp` (RTCDR at 0x40002000).
Event-lateness counters are all 0: the counting-loop workload generates
no link port events (the U217 gap).  `--heartbeat-ms` is applied to
every `Coordinator` (100 ms default in this run), and `wait_peer` uses
a 60 s timeout.

## 2. clock_synchronized quantization sweep

Reference pairs: `sym100` = 100 MHz / 100 MHz (shift 3 / shift 3),
`asym100_800` = 100 MHz / 800 MHz (shift 3 / shift 0), `sym800` =
800 MHz / 800 MHz (shift 0 / shift 0).  The 1 us..10 ms sweep
`quantum_ns` values are exact multiples of 8 ns (the 100,003 ns
rounding points are not) and round-trip through `quantum_cycles`
without conversion error; `reference_hz` is derived from the slowest
declared core (`peers`), 100 MHz or 800 MHz as shown.  Skew p95/max
and spread p95/max are derived from `time_status(history=True)`: for
each peer and WAITING, `d = vtime - base`, ledger = `g * quantum`,
skew = `d - ledger` (bound `[0, 2^shift)`); spread is max-min of peer
elapsed time at each barrier.  `vspan` is barriers x applied quantum;
host time is `time_status()['host_ns']` (first GRANT to last barrier).

### Quantization sweep: accuracy and pace (median over repetitions)

| pair / RTC | q req -> app (ns) | app cycles | ref_hz (source) | reps | barriers | vspan (ms) | host (ms) | lat p50 / p95 / max (us) | rate (1/s) | v/h ratio | skew mean/p95/max (ns) | spread mean/p95/max (ns) | RTC spread (s) | late |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| asym100_800 / emulated | 1000 -> 1000 | 100 | 100 MHz (peers) | 2 | 200 | 0.2 | 37.8 | 180.2 / 257.6 / 550.2 | 5295 | 0.0053 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| asym100_800 / emulated | 10000 -> 10000 | 1000 | 100 MHz (peers) | 2 | 200 | 2 | 40.7 | 187.6 / 307.8 / 524.6 | 4918 | 0.0492 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| asym100_800 / emulated | 100000 -> 100000 | 10000 | 100 MHz (peers) | 2 | 200 | 20 | 65.5 | 318.6 / 407.0 / 682.5 | 3051 | 0.3051 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| asym100_800 / emulated | 1000000 -> 1000000 | 100000 | 100 MHz (peers) | 2 | 200 | 200 | 406.2 | 2021.3 / 2138.0 / 2264.8 | 492 | 0.4924 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| asym100_800 / emulated | 10000000 -> 10000000 | 1000000 | 100 MHz (peers) | 2 | 100 | 1000 | 1748.1 | 17477.6 / 17577.0 / 18168.9 | 57 | 0.5720 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| asym100_800-host / host | 100000 -> 100000 | 10000 | 100 MHz (peers) | 1 | 200 | 20 | 67.3 | 335.7 / 412.3 / 682.3 | 2973 | 0.2973 | 0.00/0/0 | 0.00/0/0 | n/a | 0 |
| asym100_800-host / host | 1000000 -> 1000000 | 100000 | 100 MHz (peers) | 1 | 200 | 200 | 401.4 | 1998.5 / 2096.4 / 2166.8 | 498 | 0.4982 | 0.00/0/0 | 0.00/0/0 | n/a | 0 |
| rounding-asym100_800 / emulated | 100003 -> 100003 | 10000.3 | 100 MHz (peers) | 1 | 200 | 20.0006 | 61.1 | 295.3 / 350.7 / 584.6 | 3276 | 0.3276 | 1.75/7/7 | 3.50/7/7 | 0 | 0 |
| rounding-sym100 / emulated | 100003 -> 100003 | 10000.3 | 100 MHz (peers) | 2 | 200 | 20.0006 | 40.6 | 194.2 / 262.9 / 453.4 | 4927 | 0.4928 | 3.50/7/7 | 0.00/0/0 | 0 | 0 |
| sym100 / emulated | 1000 -> 1000 | 100 | 100 MHz (peers) | 3 | 200 | 0.2 | 36.4 | 171.0 / 301.6 / 594.7 | 5496 | 0.0055 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| sym100 / emulated | 10000 -> 10000 | 1000 | 100 MHz (peers) | 3 | 200 | 2 | 37.0 | 158.2 / 308.4 / 605.7 | 5410 | 0.0541 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| sym100 / emulated | 100000 -> 100000 | 10000 | 100 MHz (peers) | 3 | 200 | 20 | 42.9 | 194.6 / 321.8 / 565.7 | 4662 | 0.4662 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| sym100 / emulated | 1000000 -> 1000000 | 100000 | 100 MHz (peers) | 3 | 200 | 200 | 79.4 | 382.9 / 542.8 / 768.8 | 2518 | 2.5176 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| sym100 / emulated | 10000000 -> 10000000 | 1000000 | 100 MHz (peers) | 3 | 100 | 1000 | 252.2 | 2516.6 / 2597.0 / 2783.0 | 397 | 3.9658 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| sym100-host / host | 1000 -> 1000 | 100 | 100 MHz (peers) | 2 | 200 | 0.2 | 37.7 | 176.9 / 272.3 / 504.4 | 5308 | 0.0053 | 0.00/0/0 | 0.00/0/0 | n/a | 0 |
| sym100-host / host | 10000 -> 10000 | 1000 | 100 MHz (peers) | 2 | 200 | 2 | 35.6 | 169.7 / 240.5 / 440.5 | 5618 | 0.0562 | 0.00/0/0 | 0.00/0/0 | n/a | 0 |
| sym100-host / host | 100000 -> 100000 | 10000 | 100 MHz (peers) | 2 | 200 | 20 | 40.8 | 184.2 / 331.3 / 539.5 | 4912 | 0.4912 | 0.00/0/0 | 0.00/0/0 | n/a | 0 |
| sym100-host / host | 1000000 -> 1000000 | 100000 | 100 MHz (peers) | 3 | 200 | 200 | 79.8 | 389.0 / 488.3 / 639.7 | 2506 | 2.5064 | 0.00/0/0 | 0.00/0/0 | n/a | 0 |
| sym100-host / host | 10000000 -> 10000000 | 1000000 | 100 MHz (peers) | 2 | 100 | 1000 | 249.0 | 2486.9 / 2578.4 / 2645.1 | 402 | 4.0168 | 0.00/0/0 | 0.00/0/0 | n/a | 0 |
| sym800 / emulated | 1000 -> 1000 | 800 | 800 MHz (peers) | 1 | 200 | 0.2 | 36.7 | 176.0 / 259.0 / 489.1 | 5456 | 0.0055 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| sym800 / emulated | 10000 -> 10000 | 8000 | 800 MHz (peers) | 1 | 200 | 2 | 38.7 | 182.4 / 269.3 / 436.1 | 5170 | 0.0517 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| sym800 / emulated | 100000 -> 100000 | 80000 | 800 MHz (peers) | 1 | 200 | 20 | 70.6 | 325.7 / 502.6 / 707.4 | 2834 | 0.2834 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| sym800 / emulated | 1000000 -> 1000000 | 800000 | 800 MHz (peers) | 1 | 200 | 200 | 417.5 | 2080.4 / 2226.0 / 2321.7 | 479 | 0.4790 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |
| sym800 / emulated | 10000000 -> 10000000 | 8000000 | 800 MHz (peers) | 1 | 100 | 1000 | 1783.0 | 17454.4 / 17721.5 / 37301.9 | 56 | 0.5609 | 0.00/0/0 | 0.00/0/0 | 0 | 0 |

### Quantization sweep: overhead (median over repetitions)

CPU is `/proc/<pid>/stat` utime/stime delta over the `run_until`
window (tick 10 ms; short runs 35-80 ms make percentages +/- one tick);
RSS is VmRSS at the window edges (peak of the two samples).  Each
processor is a separate process; coordinator + 2 peers CPU can exceed
one core in aggregate.

| pair / RTC | q (ns) | coordinator user/sys (s) | coord CPU% | peer a user/sys (s) | a CPU% | peer b user/sys (s) | b CPU% | RSS coord / a / b (KiB) |
|---|---|---|---|---|---|---|---|---|
| asym100_800 / emulated | 1000 | 0.030/0.005 | 92.5 | 0.020/0.005 | 65.9 | 0.015/0.010 | 66.1 | 38242 / 70616 / 70444 |
| asym100_800 / emulated | 10000 | 0.020/0.010 | 73.6 | 0.020/0.010 | 73.6 | 0.020/0.010 | 73.6 | 39578 / 70694 / 70590 |
| asym100_800 / emulated | 100000 | 0.020/0.005 | 38.1 | 0.015/0.010 | 38.1 | 0.055/0.010 | 99.0 | 41020 / 70512 / 70578 |
| asym100_800 / emulated | 1000000 | 0.025/0.010 | 8.6 | 0.075/0.010 | 20.9 | 0.365/0.005 | 91.1 | 42352 / 70616 / 70516 |
| asym100_800 / emulated | 10000000 | 0.020/0.005 | 1.4 | 0.230/0.005 | 13.4 | 1.720/0.010 | 99.0 | 43874 / 70596 / 70636 |
| asym100_800-host / host | 100000 | 0.020/0.000 | 29.7 | 0.020/0.010 | 44.5 | 0.060/0.000 | 89.1 | 44532 / 70492 / 70564 |
| asym100_800-host / host | 1000000 | 0.020/0.000 | 5.0 | 0.080/0.000 | 19.9 | 0.370/0.010 | 94.6 | 44700 / 70448 / 70592 |
| rounding-asym100_800 / emulated | 100003 | 0.020/0.010 | 49.1 | 0.020/0.010 | 49.1 | 0.050/0.010 | 98.1 | 45260 / 70724 / 70700 |
| rounding-sym100 / emulated | 100003 | 0.020/0.005 | 61.5 | 0.020/0.010 | 73.7 | 0.025/0.010 | 86.0 | 44968 / 70384 / 70672 |
| sym100 / emulated | 1000 | 0.020/0.010 | 74.9 | 0.020/0.010 | 82.2 | 0.020/0.000 | 54.8 | 37916 / 70532 / 70560 |
| sym100 / emulated | 10000 | 0.020/0.000 | 79.0 | 0.020/0.010 | 56.1 | 0.020/0.010 | 79.0 | 39156 / 70500 / 70536 |
| sym100 / emulated | 100000 | 0.030/0.010 | 90.5 | 0.020/0.010 | 90.5 | 0.020/0.010 | 73.0 | 40604 / 70640 / 70588 |
| sym100 / emulated | 1000000 | 0.020/0.010 | 38.0 | 0.060/0.010 | 88.0 | 0.060/0.010 | 88.0 | 41912 / 70576 / 70584 |
| sym100 / emulated | 10000000 | 0.020/0.000 | 7.9 | 0.230/0.000 | 91.2 | 0.220/0.000 | 91.2 | 43508 / 70464 / 70616 |
| sym100-host / host | 1000 | 0.020/0.010 | 79.4 | 0.020/0.010 | 79.4 | 0.015/0.010 | 66.4 | 38768 / 70638 / 70534 |
| sym100-host / host | 10000 | 0.020/0.010 | 84.0 | 0.020/0.005 | 70.1 | 0.025/0.005 | 84.0 | 40148 / 70718 / 70512 |
| sym100-host / host | 100000 | 0.020/0.010 | 73.6 | 0.025/0.010 | 85.2 | 0.020/0.010 | 73.6 | 41520 / 70542 / 70618 |
| sym100-host / host | 1000000 | 0.020/0.010 | 37.5 | 0.060/0.010 | 87.6 | 0.060/0.010 | 86.7 | 43028 / 70608 / 70700 |
| sym100-host / host | 10000000 | 0.010/0.005 | 6.0 | 0.225/0.005 | 92.4 | 0.230/0.000 | 92.4 | 44294 / 70624 / 70746 |
| sym800 / emulated | 1000 | 0.020/0.010 | 81.7 | 0.020/0.010 | 81.7 | 0.020/0.010 | 81.7 | 38500 / 70484 / 70512 |
| sym800 / emulated | 10000 | 0.020/0.010 | 77.4 | 0.030/0.000 | 77.4 | 0.020/0.010 | 77.4 | 39848 / 70732 / 70716 |
| sym800 / emulated | 100000 | 0.020/0.010 | 42.5 | 0.060/0.010 | 99.1 | 0.040/0.020 | 84.9 | 41260 / 70700 / 70552 |
| sym800 / emulated | 1000000 | 0.030/0.010 | 9.6 | 0.370/0.010 | 91.0 | 0.370/0.010 | 91.0 | 42612 / 70532 / 70552 |
| sym800 / emulated | 10000000 | 0.020/0.010 | 1.7 | 1.720/0.010 | 97.0 | 1.750/0.010 | 98.7 | 44068 / 70772 / 70524 |

### quantum_cycles sweep (100 MHz vs 800 MHz pair, emulated RTC, 1 rep)

Requested cycles convert exactly at the derived 100 MHz reference:
100 cycles = 1 us through 1,000,000 cycles = 10 ms; requested cycles
equal applied cycles in every row.

| req cycles | app ns | app cycles | ref_hz (source) | barriers | host (ms) | lat p50 / p95 / max (us) | rate (1/s) | v/h ratio | skew p95/max (ns) | coord/a/b CPU% | RSS coord/a/b (KiB) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 100 | 1000 | 100 | 100 MHz (peers) | 200 | 38.2 | 179.1 / 264.7 / 455.3 | 5241 | 0.0052 | 0/0 | 78.4/52.2/78.4 | 45440/70424/70560 |
| 1000 | 10000 | 1000 | 100 MHz (peers) | 200 | 38.6 | 183.2 / 255.4 / 468.8 | 5185 | 0.0519 | 0/0 | 77.6/77.6/77.6 | 45620/70580/70428 |
| 10000 | 100000 | 10000 | 100 MHz (peers) | 200 | 67.5 | 326.9 / 414.0 / 711.4 | 2965 | 0.2965 | 0/0 | 44.4/59.2/88.8 | 45820/70492/70580 |
| 100000 | 1000000 | 100000 | 100 MHz (peers) | 200 | 401.2 | 2003.7 / 2072.1 / 2156.8 | 499 | 0.4986 | 0/0 | 10.0/22.4/97.2 | 45984/70688/70696 |
| 1000000 | 10000000 | 1000000 | 100 MHz (peers) | 100 | 1740.9 | 17407.1 / 17513.8 / 17662.0 | 57 | 0.5744 | 0/0 | 1.1/13.8/99.4 | 46140/70508/70372 |

## 3. performance mode pacing sweep

No barrier: `barriers` 0, `quantum_ns` null; schedule is each instance's
own pace.  Window 2 s after 0.5 s warmup, coordinator heartbeat 100 ms,
3 repetitions per point; ratios/effective_hz are the per-peer window
from first to latest CLOCK (`time_status`), spread is inter-peer
virtual time including launch offsets (U46 14.3), RTC spread is
`rtc.spread_s` (emulated RTC seconds across the two peers).

| pacing / RTC | ratio a / b | eff_hz a / b (GHz) | spread max / mean (s) | RTC spread (s) | events late | CPU% coord / a / b | RSS coord / a / b (KiB) |
|---|---|---|---|---|---|---|---|
| auto / emulated | 0.9723 / 0.9641 | 0.972 / 0.964 | 0.141 / 0.094 | 0 | 0 | 0.5 / 100.5 / 100.0 | 46944 / 70580 / 70608 |
| auto / host | 0.9723 / 0.9640 | 0.972 / 0.964 | 0.165 / 0.099 | n/a | 0 | 0.0 / 100.0 / 100.0 | 47472 / 70440 / 70560 |
| fixed / emulated | 4.6656 / 4.6870 | 4.666 / 4.687 | 0.479 / 0.456 | 1 | 0 | 0.5 / 100.5 / 100.5 | 46744 / 70572 / 70572 |
| fixed / host | 4.6838 / 4.6913 | 4.684 / 4.691 | 0.469 / 0.465 | n/a | 0 | 0.5 / 100.0 / 100.5 | 47252 / 70496 / 70520 |
| host / emulated | 1.0000 / 1.0000 | 1.000 / 1.000 | 0.099 / 0.099 | 0 | 0 | 0.5 / 100.0 / 100.0 | 46600 / 70700 / 70664 |
| host / host | 1.0000 / 1.0000 | 1.000 / 1.000 | 0.098 / 0.098 | n/a | 0 | 0.5 / 100.0 / 100.0 | 47088 / 70408 / 70532 |

Pacing effects per host second (medians): host virtual clock 1.000x
(1.000 GHz effective_hz); fixed `-icount shift=3,sleep=off` 4.67x
(4.67 GHz at the default 1 GHz reference, consistent with the counting
loop's instruction rate x 8 ns); adaptive `-icount shift=auto` ~0.97x
(0.97 GHz) over a 2 s window.  Every peer runs about one core
(100.0-100.5%); the coordinator uses
0.0-1.0%.  CPU across the 18 runs: per-run peer user
2.00-2.01 s and sys 0.00-0.01 s per 2 s window (medians 2.00/0.00 s
for a and 2.00/0.00 s for b); per-run coordinator user 0.00-0.01 s and
sys 0.00-0.01 s (medians 0.01/0.00 s).  Peer RSS
70,284-70,792 KiB; coordinator
46,560-47,508 KiB.

Mixed 3-peer composition (host, fixed, auto; emulated RTC, 2 s window,
one run; raw `performance_mixed`): host 1.0000x / 1.000 GHz / rtc_s 946688402; fixed 4.4436x / 4.444 GHz / 946688411; auto 0.9618x / 0.962 GHz / 946688402.  Composition reports the slowest attached peer
(0.9618x, 0.962 GHz), host window 2.602 s, spread max 9.041 s / mean 4.908 s (fixed peers run ~4.4x faster plus spawn offsets), RTC spread 9 s, coordinator CPU 1.0%, coordinator RSS 47680 KiB; no peer stopped on coordinator close.

## 4. RTC results and invariants

Emulated RTC: policy epoch 2000-01-01 plus offset_s 3600 -> start
946688400 (argument `base=2000-01-01T01:00:00,clock=vm`).  In the lockstep
`rtc_build:pl031` run (q = 100 ms), guest PL031 RTCDR values at
barriers:

| target (s) | guest a | guest b | status rtc_s a/b | spread (s) | far from host |
|---|---|---|---|---|---|
| 0.5 | 946688400 | 946688400 | 946688400 / 946688400 | 0 | yes |
| 1 | 946688401 | 946688401 | 946688401 / 946688401 | 0 | yes |
| 1.5 | 946688401 | 946688401 | 946688401 / 946688401 | 0 | yes |

At every sampled barrier the guest RTC equals the status `rtc_s`
exactly and both peers agree with 0 s spread; the barrier invariant
therefore requires exact equality (0 s), not a 1 s tolerance (the peers
are parked at the same shared barrier vtime and the tested quanta do not
straddle a second boundary).

Per-instance reset (`system_reset` on peer a while WAITING at 1.5 s):
guest RTC a/b 946688401/946688401
-> 946688401/946688401 (exact),
status rtc_s unchanged, history length 16
-> 16 and virtual time
1,500,000,000 -> 1,500,000,000 unchanged,
peer still waiting -> reset preserved the timeline and ran no
instruction.  After 20 more barriers (3.5 s virtual): guest RTC both
946688403, status rtc_s both
946688403, spread 0 s, virtual time
3,500,000,000, history length 36,
far from host -> timeline advanced by +2 s with the reset applied and
peers still agree exactly.  (rtc_build:pl031 loops `b .`, so registers
stay (0,0) by design; history/vtime and the RTC are the evidence.)

Performance emulated RTC (`rtc_build:pl031`, host pacing, 2 s window):
argument `base=2000-01-01T01:00:00,clock=vm`; guest RTCDR
946688400 -> 946688402 on both
peers over 2.001 s host; status rtc_s initial
946688400/946688400, final
946688402/946688402; guest
spread 0 s, status spread 0 s.
The invariant includes the peer-spread check with a 1 s bound: with no
barrier and sequential spawns the emulated RTC follows each peer's own
virtual clock (launch-offset difference) and the PL031 is whole seconds;
measured spread was 0 s.

Host RTC (`RTCPolicy('host')`, argument `base=utc,clock=host`, 10
samples 0.2 s apart, 2 s window): the PL031 register is whole seconds,
so the sub-second difference `rtc - host_time` is in (-1, 0] (mean abs
0.492 s lockstep, 0.492 s
performance; max abs 0.897/0.893 s),
while against the host UTC whole second (`diff_to_host_floor_s`) the
maximum absolute difference was 0 s in both
modes, peers differed by 0 s,
and the maximum read latency was 0.006 s
(lockstep) / 0.001 s (performance).  The
host-RTC jitter bounds are 1.0 s for the midpoint difference (coarse
whole-second truncation: a value read inside the QMP window is the
floor of the host second, at most 1 s below the midpoint), 1 s for
`diff_to_host_floor_s` and 1 s between two sequential peer reads (a host
second boundary can fall inside the read); measured maxima are 0 s
floor difference, 0 s peer difference and
0.897/0.893 s fractional truncation.  Status `rtc` in host mode has mode `host`,
start and spread null.

Invariant summary (all from `u49-raw.json` `invariants`;
392 checks, 0 failures):

| Check | Checks | Result | Evidence |
|---|---|---|---|
| `emulated_rtc_barrier_agreement` | 42 | PASS | status rtc_s spread == 0 s in every emulated lockstep run, plus guest PL031 == status at 0.5/1/1.5 s and after reset (exact) |
| `host_rtc_jitter` | 2 | PASS | lockstep and performance: max floor diff 0 s, max fractional 0.897/0.893 s (<= 1 s), peer diff 0 s |
| `lockstep_ledger_history` | 51 | PASS | every WAITING d in [g*quantum, g*quantum + 2^shift) from `history=True`; 46 quantization runs + 5 cycles runs |
| `lockstep_ledger_instructions` | 102 | PASS | final regs: d_final <= instructions * 2^shift < d_final + 2^shift for each of 2 peers in 51 runs; busy-loop equality held |
| `performance_emulated_rtc_timeline` | 1 | PASS | guest RTC follows fixed start + elapsed, guest/status agreement <= 1 s, far from host, peer spread 0 s (<= 1 s) included in check |
| `performance_no_barrier_stop` | 43 | PASS | no peer stopped on coordinator close in every performance child exit |
| `process_clean_exit` | 149 | PASS | exit code 0, no sanitizer report in every child (lockstep, performance, RTC, including the 4 performance-RTC children) |
| `rtc_reset_preservation` | 1 | PASS | reset while WAITING keeps history/vtime/RTC exactly, peer waiting, guest PL031 == status |
| `rtc_timeline_advances_after_reset` | 1 | PASS | +2 s virtual advances guest RTC +2 s, both peers == status, spread 0 s |

## 5. Notes and limitations

- Optimized, unsanitized result: no ASan/UBSan and no LD_PRELOAD; the
  ASan numbers in synchronization-design.md 13.5 and 14.6 are not
  comparable and were not reused.
- CPU% at 1-100 us uses runs of 34-71 ms against a 10 ms `/proc` clock
  tick; treat those percentages as +/- one tick (user/sys seconds are
  printed exactly).  1 ms..10 ms runs are 79-1783 ms and stable.
- The skew p95 is 0 ns for all proposed quanta: the 1 us..10 ms sweep
  values are multiples of the shift-3 unit 8 ns, and shift 0 has unit
  1 ns; the extra 100,003 ns points show the expected ceiling-rounding
  skew (mean 3.50 ns, p95/max 7 ns for sym100; 7 ns skew and 7 ns
  inter-peer spread for 100/800, mean spread 3.50 ns).
- Event-lateness counters are 0 everywhere because the spawned
  counting-loop peers exchange no GPIO/IRQ/STREAM events
  (`Machine.spawn` exposes no ports, U217); the counters are reported
  but the late-event path is not exercised by this run.
- Performance-mode spread/RTC spread include spawn launch offsets and
  the ~4.67x fixed pace, not a clock error (U46 14.3).  Adaptive icount
  converges to ~0.97x within a 2 s window; the 0.5 s warmup may not be
  enough for its shift to settle.
- One `sym800` 10 ms run had a 37.3 ms latency max outlier while its
  p50 was 17.5 ms; the median p95 is 17.7 ms (raw `lockstep_sweep`).
- No `pyqemu/` defect was observed within this measurement scope.  The
  practical overhead findings are that a barrier costs ~160-190 us wall
  at tiny quanta (p50 158-188 us for sym100/asym at 1-10 us) and
  ~0.02-0.03 s CPU per process for 200 barriers, and that a 100/800 MHz
  pair is paced by the 800 MHz (shift 0) peer's instruction execution,
  so its virtual/host ratio stays ~0.49-0.57 even at 1-10 ms.

## 6. Recommendation on synchronization defaults

Data from `u49-raw.json`:

- **Quantum default: keep 1 ms.**  At 1 ms the symmetric 100 MHz pair
  runs at 2.52 virtual s per host s with barrier p50/p95
  382.9/542.8 us (rate 2518/s) and
  coordinator CPU 38% of a core; the 100/800 pair runs
  0.492x with p50/p95 2.02/2.14 ms.
  At 100 us the causal bound is 10x tighter but virtual throughput
  drops to 0.47x (sym100) / 0.31x (asym) and
  coordinator CPU rises to 90% / 38%; at
  10 ms the coordinator costs 8% / 1%
  and sym100 reaches 3.97x, but the worst-case inter-peer
  causal lag is 10x larger.  1 ms is the balance point in this data.
- **Quantum floor: keep 1 us accepted, document >= 100 us as the
  practical range** (no API change recommended from this run).  The
  1-10 us quanta work (all invariants pass) but are barrier-overhead
  dominated: ~160-190 us wall latency per barrier (group-median p50
  158.2-187.6 us across the 1-10 us points: sym100 171.0/158.2 us,
  asym 180.2/187.6 us; per-run p50 151.6-193.9 us), median virtual
  throughput <= 0.0562 host (sym100-host 10 us; per-run max 0.0565),
  coordinator 73.6-92.5% of a core during the active window (group
  medians).  100 us is the smallest point
  where virtual throughput is ~0.3-0.5x host on the tested pairs.
- **Heartbeat: no change recommended.**  100 ms gave 20 CLOCK samples
  in the 2 s window and stable paces across 3 repetitions in both RTC
  modes; no comparison against another interval was measured in this
  run.  The `--heartbeat-ms` option is applied to every Coordinator and
  recorded in raw config/runs; `heartbeat_ms=0` still reports no pace by
  design (U46).
- **Performance pacing: keep the host virtual clock as the performance
  default.**  It delivers 1.000x / 1.000 GHz; fixed `shift=3` gives
  4.67x / 4.67 GHz and adaptive `shift=auto` ~0.97x / 0.97 GHz, all at
  ~1 core per busy peer and 0.0-1.0% coordinator.  Fixed icount is the
  choice only when an explicit instruction-to-virtual-time rate is
  wanted; auto is self-calibrating near host pace.
- **RTC: keep emulated as the default.**  In lockstep peers agree with
  0 s spread at every sampled barrier (exact), a machine reset keeps
  the timeline and RTC, and the guest continues from there; host RTC
  follows host within whole-second granularity (0 s floor difference,
  <=1 s truncation) in both modes.  No change to the RTC defaults or
  the `skew_policy="report"` default is supported by this data.
