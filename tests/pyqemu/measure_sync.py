#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""
U49: synchronization accuracy and overhead measurement (E10).

Measures the two synchronization modes of pyqemu (U46 performance, U47
clock_synchronized) on an optimized, non-sanitized build and writes the
raw JSON that
.agents/knowledge/patterns/synchronization-measurements.md reports
from (synchronization-design.md sections 9.2 and 14).

What it does:

- spawns lockstep_build:count peers through Machine.spawn (a Cortex-A15
  running the A32 counting loop) and rtc_build:pl031 peers for the RTC
  checks (same board plus a PL031; lockstep_build:count has no RTC
  device and Machine.spawn exposes no ports);
- clock_synchronized: a quantization sweep at 1 us, 10 us, 100 us,
  1 ms and 10 ms over a symmetric 100 MHz pair, a 100 MHz vs 800 MHz
  pair and a symmetric 800 MHz pair, with emulated and host RTC; a
  quantum_cycles sweep at the derived 100 MHz reference; bounded
  barriers (200, or 100 at 10 ms so the virtual span stays <= 1 s);
- performance mode: host pacing, fixed -icount shift=3,sleep=off and
  adaptive -icount shift=auto, each with emulated and host RTC, plus a
  mixed host/fixed/auto composition;
- RTC: emulated-peer agreement at barriers and per-instance reset
  preservation (guest PL031 over HMP xp), and host-RTC jitter against
  the host UTC clock;
- CPU (utime/stime from /proc/<pid>/stat), RSS (VmRSS) of the
  coordinator and each peer, sampled around each measurement window;
- invariant checks: the grant-ledger history bound (d_k in
  [k * quantum, k * quantum + 2^shift)) and the T1 instruction check
  (d_final <= instructions * 2^shift < d_final + 2^shift) from the
  guest registers, emulated RTC agreement, RTC reset preservation and
  host-RTC jitter.

Skew p95 is derived from time_status(history=True): the per-WAITING
(grants, vtime) records of each peer, because time_status only reports
skew max/mean (and the inter-peer spread max/mean).

Run it with the build tree's pyvenv (plain python3, no pytest required;
the generated link schema must exist in <build>):

  <build>/pyvenv/bin/python3 tests/pyqemu/measure_sync.py \\
      --pkgdir <build>/pyqemu --gendir <build> \\
      --module qemu._qemu_arm --out <raw.json>

Environment: the build's pyvenv (protobuf runtime installed, e.g.
"meson compile pyvenv_pyqemu_group"), the generated
<build>/pyqemu/link/link_pb2.py ("meson compile pyqemu-link-schema"),
and an optimized build without sanitizers (no LD_PRELOAD, no ASan/UBSan
options).  The script sets sys.path and passes pythonpath=[<pkgdir>,
tests/] to Machine.spawn, so no PYTHONPATH is needed; the parent never
imports the extension.  --select limits the sections to a comma list of
lockstep, cycles, rtc_lockstep, performance, rtc_performance, mixed
(default all).
"""

import argparse
import datetime
import glob
import json
import os
import platform
import re
import statistics
import subprocess
import sys
import time

TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
for _path in (SRCROOT, os.path.join(SRCROOT, 'python'), TESTS):
    if _path not in sys.path:
        sys.path.append(_path)

# pylint: disable=wrong-import-position
import lockstep_build as lb  # noqa: E402
from pyqemu.rtc import RTCPolicy  # noqa: E402  (pure Python)
from pyqemu.sync import SyncPolicy  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
RTC_BASE = 0x4000_2000
EPOCH = '2000-01-01'
EPOCH_S = 946684800
OFFSET_S = 3600
START = EPOCH_S + OFFSET_S
YEAR = 365 * 86400
QUANTA_NS = (1_000, 10_000, 100_000, 1_000_000, 10_000_000)
CYCLES_REQ = (100, 1_000, 10_000, 100_000, 1_000_000)
HZ100 = 100_000_000
HZ800 = 800_000_000
PAIR_100 = (HZ100, HZ100)
PAIR_100_800 = (HZ100, HZ800)
PAIR_800 = (HZ800, HZ800)
PERF_PACINGS = (('host', None), ('fixed', 'shift=3,sleep=off'),
                ('auto', 'shift=auto'))
PERF_RTCS = ('emulated', 'host')
RUN_TIMEOUT = 300.0
WARMUP_S = 0.5
WINDOW_S = 2.0
WAIT_PEER_TIMEOUT = 60.0
HEARTBEAT_MS = 100
MAX_BARRIERS = 200
MAX_SPAN_NS = 1_000_000_000
CLK_TCK = os.sysconf('SC_CLK_TCK')

PKGDIR = None
GENDIR = None
MODULE = 'qemu._qemu_arm'
link = None
INVARIANTS = {}
LOADAVG_MAX = 0.0


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def board():
    # pylint: disable=import-outside-toplevel
    import pyqemu.board
    return pyqemu.board


def loadavg():
    return list(os.getloadavg())


def note_load():
    global LOADAVG_MAX  # pylint: disable=global-statement
    cur = os.getloadavg()[0]
    if cur > LOADAVG_MAX:
        LOADAVG_MAX = cur


def invariant(name, ok, detail=None):
    rec = INVARIANTS.setdefault(name, {'checks': 0, 'failures': []})
    rec['checks'] += 1
    if not ok:
        rec['failures'].append(detail if detail is not None else 'failed')


def setup_runtime():
    global link  # pylint: disable=global-statement
    import google.protobuf
    import pyqemu.link as link_mod
    link_mod.load_schema(GENDIR)
    link = link_mod
    return google.protobuf.__version__


def proc_sample(pid):
    try:
        with open(f'/proc/{pid}/stat', encoding='ascii') as f:
            fields = f.read().rsplit(')', 1)[1].split()
        utime = int(fields[11]) / CLK_TCK
        stime = int(fields[12]) / CLK_TCK
        rss_kb = None
        with open(f'/proc/{pid}/status', encoding='ascii') as f:
            for line in f:
                if line.startswith('VmRSS:'):
                    rss_kb = int(line.split()[1])
                    break
        return {'utime_s': utime, 'stime_s': stime, 'rss_kb': rss_kb}
    except (OSError, ValueError, IndexError):
        return None


def sample_group(procs):
    return {
        'coordinator': proc_sample(os.getpid()),
        'peers': {pid: (proc_sample(p.pid) if p.pid is not None else None)
                  for pid, p in procs.items()},
    }


def _delta(before, after, wall_s):
    if before is None or after is None:
        return None
    user = max(0.0, after['utime_s'] - before['utime_s'])
    sysc = max(0.0, after['stime_s'] - before['stime_s'])
    cpu = user + sysc
    rss = [x for x in (before['rss_kb'], after['rss_kb']) if x is not None]
    return {
        'user_s': round(user, 6),
        'sys_s': round(sysc, 6),
        'cpu_s': round(cpu, 6),
        'cpu_percent': round(100.0 * cpu / wall_s, 3) if wall_s > 0
        else None,
        'rss_kb_start': before['rss_kb'],
        'rss_kb_end': after['rss_kb'],
        'rss_kb_peak': max(rss) if rss else None,
    }


def cpu_group(before, after, wall_s):
    return {
        'wall_s': round(wall_s, 6),
        'coordinator': _delta(before['coordinator'], after['coordinator'],
                              wall_s),
        'peers': {pid: _delta(before['peers'].get(pid),
                              after['peers'].get(pid), wall_s)
                  for pid in after['peers']},
    }


def percentile(values, frac):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(frac * len(ordered)))]


def regs(p):
    out = p.qmp('human-monitor-command',
                **{'command-line': 'info registers'})
    r0 = int(re.search(r'R00=([0-9a-f]+)', out).group(1), 16)
    pc = int(re.search(r'R15=([0-9a-f]+)', out).group(1), 16)
    return r0, pc


def read_pl031(p):
    out = p.qmp('human-monitor-command',
                **{'command-line': f'xp /1wx {RTC_BASE:#x}'})
    m = re.search(r':\s*0x([0-9a-f]+)', out)
    if m is None:
        raise RuntimeError(f'unexpected xp output: {out!r}')
    return int(m.group(1), 16)


def spawn(coord, peer_id, build='lockstep_build:count', **opts):
    return board().Machine.spawn(_target(), build, link=coord,
                                 peer_id=peer_id,
                                 pythonpath=[PKGDIR, TESTS], **opts)


def close_all(coord, procs):
    """Close every resource once; collect and raise any unexpected error."""
    errors = []
    if coord is not None:
        try:
            coord.close()
        except Exception as exc:  # pylint: disable=broad-except
            errors.append(('coordinator', exc))
    exits = {}
    for pid, p in procs.items():
        err = None
        try:
            p.close()
        except Exception as exc:  # pylint: disable=broad-except
            err = repr(exc)
            errors.append((f'peer {pid}', exc))
        out = p.output or ''
        san = any(r in out for r in SANITIZER_REPORTS)
        ok = p.exitcode == 0 and not san and err is None
        exits[pid] = {'exitcode': p.exitcode, 'sanitizer': san, 'ok': ok,
                      'close_error': err,
                      'stopped_on_down': 'stopping the machine' in out}
    if errors:
        detail = '; '.join(f'{who}: {exc!r}' for who, exc in errors)
        raise RuntimeError(f'cleanup failed: {detail}') from errors[0][1]
    return exits


def close_in_finally(coord, procs):
    """close_all from a finally block without masking an in-flight error."""
    active = sys.exc_info()[1]
    try:
        return close_all(coord, procs)
    except Exception as cleanup_exc:  # pylint: disable=broad-except
        if active is None:
            raise
        raise active from cleanup_exc


def make_rtc(mode):
    if mode == 'host':
        return RTCPolicy('host')
    return RTCPolicy(epoch=EPOCH, offset_s=OFFSET_S)


def barriers_for(q_ns):
    return max(20, min(MAX_BARRIERS, MAX_SPAN_NS // q_ns))


def analyze_history(st, q_ns, target_ns, barriers):
    """
    Check the grant-ledger history of every peer and derive the
    per-barrier skew and inter-peer spread statistics from
    time_status(history=True).  Ledger after g grants is min(g * q,
    target); with our exact target multiples it is g * q.
    """
    peers = st['peers']
    failures = []
    skew_by_peer = {}
    elapsed_by_peer = {}
    spread = []
    per_peer = {}
    for pid, peer in peers.items():
        unit = 1 << peer['icount_shift']
        base = peer['base_vtime_ns']
        hist = peer.get('history') or []
        skews = []
        elapsed = []
        if not hist or hist[0][0] != 0 or hist[0][1] != base:
            failures.append(f'{pid}: bad base history entry')
        if len(hist) != barriers + 1:
            failures.append(f'{pid}: history length {len(hist)} != '
                            f'{barriers + 1}')
        for g, vtime in hist[1:]:
            ledger = min(g * q_ns, target_ns)
            d = vtime - base
            if not ledger <= d < ledger + unit:
                if len(failures) < 20:
                    failures.append(f'{pid}: grant {g} at {d} ns outside '
                                    f'[{ledger}, {ledger + unit})')
            skews.append(d - ledger)
            elapsed.append(d)
        skew_by_peer[pid] = skews
        elapsed_by_peer[pid] = elapsed
        per_peer[pid] = {
            'unit_ns': unit,
            'history_len': len(hist),
            'skew_p50_ns': percentile(skews, 0.5),
            'skew_p95_ns': percentile(skews, 0.95),
            'skew_max_ns': max(skews) if skews else None,
            'elapsed_last_ns': elapsed[-1] if elapsed else None,
        }
    n = min((len(v) for v in elapsed_by_peer.values()), default=0)
    for i in range(n):
        vals = [elapsed_by_peer[pid][i]
                for pid in sorted(elapsed_by_peer)]
        spread.append(max(vals) - min(vals))
    all_skews = [v for vals in skew_by_peer.values() for v in vals]
    return {
        'passed': not failures,
        'failures': failures,
        'per_peer': per_peer,
        'skew_samples': len(all_skews),
        'skew_p50_ns': percentile(all_skews, 0.5),
        'skew_p95_ns': percentile(all_skews, 0.95),
        'skew_max_ns': max(all_skews) if all_skews else None,
        'spread_samples': len(spread),
        'spread_p50_ns': percentile(spread, 0.5),
        'spread_p95_ns': percentile(spread, 0.95),
        'spread_max_ns': max(spread) if spread else None,
        'skew_per_barrier_ns': {pid: skew_by_peer[pid]
                                for pid in sorted(skew_by_peer)},
        'spread_per_barrier_ns': spread,
    }


def run_lockstep_point(pt):
    hz_a, hz_b = pt['pair']
    rtc = make_rtc(pt['rtc'])
    policy = SyncPolicy('clock_synchronized', rtc=rtc, **pt['spec'])
    resolved = policy.resolve([hz_a, hz_b])
    q_ns = resolved['quantum_ns']
    barriers = barriers_for(q_ns)
    target = barriers * q_ns
    coord = link.Coordinator(sync=policy, time_limit_ns=0,
                             heartbeat_ms=HEARTBEAT_MS)
    procs = {}
    exits = None
    rec = {
        'tag': pt['tag'], 'mode': 'clock_synchronized',
        'repetition': pt['repetition'],
        'heartbeat_ms': HEARTBEAT_MS,
        'pair': {'a_hz': hz_a, 'b_hz': hz_b},
        'requested_policy': pt['spec'],
        'rtc_mode': pt['rtc'],
        'build': pt['build'],
        'quantum_ns': q_ns, 'barriers_requested': barriers,
        'virtual_span_ns': target,
        'target_ns': target,
    }
    try:
        note_load()
        coord.declare('a', cpu_hz=hz_a)
        coord.declare('b', cpu_hz=hz_b)
        procs['a'] = spawn(coord, 'a', pt['build'])
        procs['b'] = spawn(coord, 'b', pt['build'])
        for pid in ('a', 'b'):
            coord.wait_peer(pid, WAIT_PEER_TIMEOUT)
        before = sample_group(procs)
        t0 = time.monotonic()
        coord.run_until(target, timeout=RUN_TIMEOUT)
        wall_s = time.monotonic() - t0
        after = sample_group(procs)
        st = coord.time_status(history=True)
        rec['icount'] = {pid: p.icount for pid, p in procs.items()}
        reg_info = {}
        for pid, p in procs.items():
            r0, pc = regs(p)
            insns = lb.instructions(r0, pc)
            peer = st['peers'][pid]
            unit = 1 << peer['icount_shift']
            d_final = peer['virtual_ns'] - peer['base_vtime_ns']
            insns_ns = insns * unit
            ok = d_final <= insns_ns < d_final + unit
            invariant('lockstep_ledger_instructions', ok,
                      {'tag': pt['tag'], 'peer': pid,
                       'repetition': pt['repetition']})
            reg_info[pid] = {
                'r0': r0, 'pc': pc, 'instructions': insns,
                'unit_ns': unit, 'elapsed_ns': d_final,
                'insns_unit_ns': insns_ns, 'invariant': ok,
                'exact_busy': insns_ns == d_final,
            }
        rec['registers'] = reg_info
    finally:
        exits = close_in_finally(coord, procs)
    rec['exit'] = exits
    for pid, ex in exits.items():
        invariant('process_clean_exit', ex['ok'],
                  {'tag': pt['tag'], 'peer': pid, 'exit': ex})
    hs = analyze_history(st, q_ns, target, barriers)
    invariant('lockstep_ledger_history', hs['passed'],
              {'tag': pt['tag'], 'repetition': pt['repetition'],
               'failures': hs['failures'][:10]})
    rec['history'] = hs
    rec.update({
        'applied': {
            'quantum_ns': st['quantum_ns'],
            'quantum_cycles': st['quantum_cycles'],
            'reference_hz': st['reference_hz'],
            'reference_source': st['reference_source'],
            'requested': st['requested'],
        },
        'barriers': st['barriers'],
        'rounds': st['rounds'],
        'partial_grants': st['partial_grants'],
        'state': st['state'],
        'failure': st['failure'],
        'icount_shifts': {pid: st['peers'][pid]['icount_shift']
                          for pid in st['peers']},
        'wall_s': round(wall_s, 6),
        'host_ns_status': st['host_ns'],
        'virtual_to_host_ratio': st['virtual_to_host_ratio'],
        'effective_hz': st['effective_hz'],
        'barrier_latency_ns': st['barrier_latency_ns'],
        'barrier_rate_hz': (st['barriers'] / (st['host_ns'] / 1e9)
                            if st['host_ns'] else None),
        'skew_ns': st['skew_ns'],
        'events_late': st['events_late'],
        'max_lateness_ns': st['max_lateness_ns'],
        'events_dropped': st['events_dropped'],
        'rtc': st['rtc'],
        'rtc_s': {pid: st['peers'][pid]['rtc_s'] for pid in st['peers']},
        'peers': {
            pid: {k: st['peers'][pid][k] for k in (
                'claimed', 'waiting', 'cpu_hz', 'icount_shift', 'grants',
                'grant_ledger_ns', 'base_vtime_ns', 'virtual_ns',
                'elapsed_ns', 'skew_ns', 'max_skew_ns', 'mean_skew_ns',
                'intermediate_waits', 'wait_host_ns', 'events_late',
                'max_lateness_ns', 'events_dropped', 'rtc_s')}
            for pid in st['peers']
        },
        'cpu': cpu_group(before, after, wall_s),
    })
    if pt['rtc'] == 'emulated':
        rtc_vals = [st['peers'][pid]['rtc_s'] for pid in st['peers']
                    if st['peers'][pid]['rtc_s'] is not None]
        spread_s = (max(rtc_vals) - min(rtc_vals)) if rtc_vals else None
        ok = (st['rtc']['spread_s'] == 0 and
              spread_s == 0 and len(rtc_vals) == len(st['peers']))
        invariant('emulated_rtc_barrier_agreement', ok,
                  {'tag': pt['tag'], 'repetition': pt['repetition'],
                   'spread_s': st['rtc']['spread_s'],
                   'rtc_s': rec['rtc_s']})
        rec['rtc_check'] = {'peer_values_s': rec['rtc_s'],
                            'spread_s': spread_s,
                            'status_spread_s': st['rtc']['spread_s'],
                            'invariant': ok}
    return rec


def run_lockstep_sweep():
    plan = []
    for q in QUANTA_NS:
        for r in range(1, 4):
            plan.append({'tag': 'sym100', 'pair': PAIR_100,
                         'rtc': 'emulated', 'spec': {'quantum_ns': q},
                         'repetition': r, 'build':
                         'lockstep_build:count'})
        for r in range(1, 3):
            plan.append({'tag': 'asym100_800', 'pair': PAIR_100_800,
                         'rtc': 'emulated', 'spec': {'quantum_ns': q},
                         'repetition': r, 'build':
                         'lockstep_build:count'})
        plan.append({'tag': 'sym800', 'pair': PAIR_800,
                     'rtc': 'emulated', 'spec': {'quantum_ns': q},
                     'repetition': 1, 'build': 'lockstep_build:count'})
        host_reps = 3 if q == 1_000_000 else 2
        for r in range(1, host_reps + 1):
            plan.append({'tag': 'sym100-host', 'pair': PAIR_100,
                         'rtc': 'host', 'spec': {'quantum_ns': q},
                         'repetition': r, 'build':
                         'lockstep_build:count'})
    for q in (100_000, 1_000_000):
        plan.append({'tag': 'asym100_800-host', 'pair': PAIR_100_800,
                     'rtc': 'host', 'spec': {'quantum_ns': q},
                     'repetition': 1, 'build': 'lockstep_build:count'})
    # not a multiple of the shift-3 unit (8 ns): exercises the ceiling
    # rounding skew in the history (T1's 100_003 ns)
    for r in range(1, 3):
        plan.append({'tag': 'rounding-sym100', 'pair': PAIR_100,
                     'rtc': 'emulated', 'spec': {'quantum_ns': 100_003},
                     'repetition': r, 'build': 'lockstep_build:count'})
    plan.append({'tag': 'rounding-asym100_800', 'pair': PAIR_100_800,
                 'rtc': 'emulated', 'spec': {'quantum_ns': 100_003},
                 'repetition': 1, 'build': 'lockstep_build:count'})
    out = []
    for pt in plan:
        print(f"  lockstep {pt['tag']} q={pt['spec']} "
              f"r{pt['repetition']}", flush=True)
        out.append(run_lockstep_point(pt))
    return out


def run_cycles_sweep():
    out = []
    for cycles in CYCLES_REQ:
        pt = {'tag': 'cycles-asym100_800', 'pair': PAIR_100_800,
              'rtc': 'emulated', 'spec': {'quantum_cycles': cycles},
              'repetition': 1, 'build': 'lockstep_build:count'}
        print(f'  cycles {cycles}', flush=True)
        out.append(run_lockstep_point(pt))
    return out


def rtc_guest_values(procs):
    return {pid: read_pl031(p) for pid, p in procs.items()}


def run_lockstep_rtc():
    # emulated: guest PL031 agreement at barriers and reset preservation
    policy = SyncPolicy('clock_synchronized', quantum_ns=100_000_000,
                        rtc=make_rtc('emulated'))
    coord = link.Coordinator(sync=policy, time_limit_ns=0,
                             heartbeat_ms=HEARTBEAT_MS)
    procs = {}
    exits = None
    rec = {'mode': 'clock_synchronized', 'rtc_mode': 'emulated',
           'heartbeat_ms': HEARTBEAT_MS,
           'quantum_ns': 100_000_000, 'start_s': START,
           'build': 'rtc_build:pl031', 'barrier_checks': []}
    try:
        note_load()
        coord.declare('a', cpu_hz=HZ100)
        coord.declare('b', cpu_hz=HZ100)
        procs['a'] = spawn(coord, 'a', 'rtc_build:pl031')
        procs['b'] = spawn(coord, 'b', 'rtc_build:pl031')
        for pid in ('a', 'b'):
            coord.wait_peer(pid, WAIT_PEER_TIMEOUT)
        targets = (500_000_000, 1_000_000_000, 1_500_000_000)
        for target in targets:
            coord.run_until(target, timeout=RUN_TIMEOUT)
            st = coord.time_status()
            vals = rtc_guest_values(procs)
            status_vals = {pid: st['peers'][pid]['rtc_s']
                           for pid in st['peers']}
            spread = max(vals.values()) - min(vals.values())
            ok = (spread == 0 and vals['a'] == vals['b'] and
                  st['rtc']['spread_s'] == 0 and
                  all(vals[pid] == status_vals[pid] for pid in vals))
            invariant('emulated_rtc_barrier_agreement', ok,
                      {'scenario': 'lockstep_rtc',
                       'target_ns': target, 'values': vals})
            rec['barrier_checks'].append({
                'target_ns': target, 'guest_rtc_s': vals,
                'status_rtc_s': status_vals,
                'spread_s': spread,
                'status_spread_s': st['rtc']['spread_s'],
                'far_from_host': abs(vals['a'] - time.time()) > 10 * YEAR,
                'invariant': ok,
            })
        # per-instance reset while WAITING at the barrier
        st_before = coord.time_status(history=True)
        rtc_before = rtc_guest_values(procs)
        hist_before = {pid: len(st_before['peers'][pid]['history'])
                       for pid in st_before['peers']}
        vt_before = {pid: st_before['peers'][pid]['virtual_ns']
                     for pid in st_before['peers']}
        procs['a'].qmp('system_reset')
        time.sleep(0.5)
        st_reset = coord.time_status(history=True)
        rtc_reset = rtc_guest_values(procs)
        regs_reset = regs(procs['a'])
        hist_reset = {pid: len(st_reset['peers'][pid]['history'])
                      for pid in st_reset['peers']}
        vt_reset = {pid: st_reset['peers'][pid]['virtual_ns']
                    for pid in st_reset['peers']}
        reset_ok = (
            hist_reset == hist_before and
            vt_reset == vt_before and
            rtc_reset == rtc_before and
            all(rtc_reset[pid] == st_reset['peers'][pid]['rtc_s']
                for pid in rtc_reset) and
            abs(rtc_reset['a'] - time.time()) > 10 * YEAR and
            st_reset['peers']['a']['waiting']
        )
        invariant('rtc_reset_preservation', reset_ok,
                  {'scenario': 'lockstep_rtc', 'rtc_before': rtc_before,
                   'rtc_reset': rtc_reset, 'regs': regs_reset,
                   'hist_before': hist_before, 'hist_reset': hist_reset,
                   'vt_before': vt_before, 'vt_reset': vt_reset})
        rec['reset'] = {
            'rtc_before_s': rtc_before, 'rtc_after_s': rtc_reset,
            'regs_after': list(regs_reset),
            'history_len_before': hist_before,
            'history_len_after': hist_reset,
            'vtime_before': vt_before, 'vtime_after': vt_reset,
            'status_rtc_s': {pid: st_reset['peers'][pid]['rtc_s']
                             for pid in st_reset['peers']},
            'far_from_host': abs(rtc_reset['a'] - time.time()) > 10 * YEAR,
            'invariant': reset_ok,
        }
        # the timeline continues after the reset: +2 s of virtual time
        coord.run_until(3_500_000_000, timeout=RUN_TIMEOUT)
        st_after = coord.time_status(history=True)
        rtc_after = rtc_guest_values(procs)
        regs_after = regs(procs['a'])
        spread_after = max(rtc_after.values()) - min(rtc_after.values())
        vt_after = {pid: st_after['peers'][pid]['virtual_ns']
                    for pid in st_after['peers']}
        after_agree = (
            spread_after == 0 and rtc_after['a'] == rtc_after['b'] and
            all(rtc_after[pid] == st_after['peers'][pid]['rtc_s']
                for pid in rtc_after)
        )
        advanced_ok = (
            rtc_after['a'] >= rtc_reset['a'] + 2 and
            after_agree and
            abs(rtc_after['a'] - time.time()) > 10 * YEAR and
            all(len(st_after['peers'][pid]['history']) >
                hist_reset[pid] for pid in st_after['peers']) and
            all(vt_after[pid] >= vt_reset[pid] + 1_900_000_000
                for pid in vt_after)
        )
        invariant('emulated_rtc_barrier_agreement', after_agree,
                  {'scenario': 'lockstep_rtc_after_reset',
                   'values': rtc_after})
        invariant('rtc_timeline_advances_after_reset', advanced_ok,
                  {'rtc_reset': rtc_reset, 'rtc_after': rtc_after,
                   'regs_after': list(regs_after)})
        rec['after_reset'] = {
            'guest_rtc_s': rtc_after,
            'status_rtc_s': {pid: st_after['peers'][pid]['rtc_s']
                             for pid in st_after['peers']},
            'spread_s': spread_after,
            'vtime': vt_after,
            'regs': list(regs_after),
            'history_len': {pid: len(st_after['peers'][pid]['history'])
                            for pid in st_after['peers']},
            'far_from_host': abs(rtc_after['a'] - time.time()) > 10 * YEAR,
            'invariant': advanced_ok,
        }
    finally:
        exits = close_in_finally(coord, procs)
    rec['exit'] = exits
    for pid, ex in exits.items():
        invariant('process_clean_exit', ex['ok'],
                  {'scenario': 'lockstep_rtc', 'peer': pid})
    return rec


def sample_host_jitter(procs, samples=10, interval_s=0.2):
    rows = []
    for _ in range(samples):
        time.sleep(interval_s)
        t0 = time.time()
        vals = rtc_guest_values(procs)
        t1 = time.time()
        host_mid = (t0 + t1) / 2.0
        diff = {pid: v - host_mid for pid, v in vals.items()}
        diff_int = {pid: v - int(host_mid) for pid, v in vals.items()}
        rows.append({
            'host_time_s': round(host_mid, 6),
            'guest_rtc_s': vals,
            'diff_s': {pid: round(d, 6) for pid, d in diff.items()},
            'diff_to_host_floor_s': diff_int,
            'read_latency_s': round(t1 - t0, 6),
        })
    max_abs = max(abs(d) for row in rows for d in row['diff_s'].values())
    max_abs_int = max(abs(d) for row in rows
                      for d in row['diff_to_host_floor_s'].values())
    peer_diff = max(abs(row['guest_rtc_s']['a'] -
                        row['guest_rtc_s']['b']) for row in rows)
    mean_abs = statistics.mean(abs(d) for row in rows
                               for d in row['diff_s'].values())
    max_read = max(row['read_latency_s'] for row in rows)
    # The PL031 RTCDR register is whole seconds: the read value is the
    # host UTC second at the read instant, at most one second behind
    # the midpoint host time (coarse truncation), and two sequential
    # peer reads can straddle a second boundary (<= 1 s apart).
    return {
        'samples': rows,
        'sample_count': len(rows),
        'interval_s': interval_s,
        'max_abs_diff_s': round(max_abs, 6),
        'mean_abs_diff_s': round(mean_abs, 6),
        'max_abs_diff_to_int_s': max_abs_int,
        'max_peer_diff_s': peer_diff,
        'max_read_latency_s': round(max_read, 6),
        'tolerance_s': 1.0,
        'invariant': max_abs_int <= 1 and max_abs <= 1.0 and
        peer_diff <= 1,
    }


def run_lockstep_host_rtc():
    policy = SyncPolicy('clock_synchronized', quantum_ns=10_000_000,
                        rtc=make_rtc('host'))
    coord = link.Coordinator(sync=policy, time_limit_ns=0,
                             heartbeat_ms=HEARTBEAT_MS)
    procs = {}
    exits = None
    rec = {'mode': 'clock_synchronized', 'rtc_mode': 'host',
           'heartbeat_ms': HEARTBEAT_MS,
           'quantum_ns': 10_000_000, 'build': 'rtc_build:pl031'}
    try:
        note_load()
        coord.declare('a', cpu_hz=HZ100)
        coord.declare('b', cpu_hz=HZ100)
        procs['a'] = spawn(coord, 'a', 'rtc_build:pl031')
        procs['b'] = spawn(coord, 'b', 'rtc_build:pl031')
        for pid in ('a', 'b'):
            coord.wait_peer(pid, WAIT_PEER_TIMEOUT)
        coord.run_until(100_000_000, timeout=RUN_TIMEOUT)
        st = coord.time_status()
        rec['rtc_status'] = st['rtc']
        rec['rtc_argument'] = procs['a'].rtc.argument
        jitter = sample_host_jitter(procs)
        invariant('host_rtc_jitter', jitter['invariant'],
                  {'scenario': 'lockstep_host_rtc',
                   'max_abs_diff_s': jitter['max_abs_diff_s']})
        rec['jitter'] = jitter
    finally:
        exits = close_in_finally(coord, procs)
    rec['exit'] = exits
    for pid, ex in exits.items():
        invariant('process_clean_exit', ex['ok'],
                  {'scenario': 'lockstep_host_rtc', 'peer': pid})
    return rec


def perf_peer_info(e):
    return {
        'attached': e['attached'],
        'down_reason': e['down_reason'],
        'pacing': e['pacing'],
        'icount': e['icount'],
        'icount_shift': e['icount_shift'],
        'base_vtime_ns': e['base_vtime_ns'],
        'virtual_ns': e['virtual_ns'],
        'elapsed_ns': e['elapsed_ns'],
        'host_ns': e['host_ns'],
        'virtual_to_host_ratio': e['virtual_to_host_ratio'],
        'effective_hz': e['effective_hz'],
        'skew_ns': e['skew_ns'],
        'max_skew_ns': e['max_skew_ns'],
        'events_late': e['events_late'],
        'max_lateness_ns': e['max_lateness_ns'],
        'events_dropped': e['events_dropped'],
        'rtc_s': e['rtc_s'],
    }


def run_performance_point(pt):
    rtc = make_rtc(pt['rtc'])
    policy = SyncPolicy('performance', rtc=rtc)
    coord = link.Coordinator(sync=policy, heartbeat_ms=HEARTBEAT_MS)
    procs = {}
    exits = None
    rec = {
        'tag': pt['tag'], 'mode': 'performance',
        'repetition': pt['repetition'],
        'heartbeat_ms': HEARTBEAT_MS,
        'rtc_mode': pt['rtc'], 'pacing': pt['pacing'],
        'icount_arg': pt['icount'], 'peers_requested': pt['peer_ids'],
        'build': pt['build'],
    }
    try:
        note_load()
        for pid in pt['peer_ids']:
            opts = {}
            icount = pt['icounts'][pid]
            if icount is not None:
                opts['icount'] = icount
            procs[pid] = spawn(coord, pid, pt['build'], **opts)
        for pid in pt['peer_ids']:
            coord.wait_peer(pid, WAIT_PEER_TIMEOUT)
        time.sleep(WARMUP_S)
        insns0 = {}
        if pt['build'] == 'lockstep_build:count':
            for pid, p in procs.items():
                insns0[pid] = lb.instructions(*regs(p))
        before = sample_group(procs)
        t0 = time.monotonic()
        time.sleep(pt['window_s'])
        wall_s = time.monotonic() - t0
        after = sample_group(procs)
        st = coord.time_status()
        progress = {}
        if pt['build'] == 'lockstep_build:count':
            for pid, p in procs.items():
                insns1 = lb.instructions(*regs(p))
                delta = insns1 - insns0[pid]
                progress[pid] = {
                    'instructions_start': insns0[pid],
                    'instructions_end': insns1,
                    'instructions_delta': delta,
                    'instructions_per_s': round(delta / wall_s, 1)
                    if wall_s > 0 else None,
                }
        rec['peers'] = {pid: perf_peer_info(st['peers'][pid])
                        for pid in st['peers']}
        rec['composition'] = {
            'state': st['state'], 'failure': st['failure'],
            'barrier_active': st['barrier_active'],
            'rounds': st['rounds'], 'barriers': st['barriers'],
            'quantum_ns': st['quantum_ns'],
            'reference_hz': st['reference_hz'],
            'reference_source': st['reference_source'],
            'requested': st['requested'],
            'host_ns': st['host_ns'],
            'virtual_to_host_ratio': st['virtual_to_host_ratio'],
            'effective_hz': st['effective_hz'],
            'skew_ns': st['skew_ns'],
            'events_late': st['events_late'],
            'max_lateness_ns': st['max_lateness_ns'],
            'events_dropped': st['events_dropped'],
            'rtc': st['rtc'],
        }
        rec['window_s'] = round(wall_s, 6)
        rec['progress'] = progress
        rec['cpu'] = cpu_group(before, after, wall_s)
    finally:
        exits = close_in_finally(coord, procs)
    for pid, ex in exits.items():
        invariant('process_clean_exit', ex['ok'],
                  {'tag': pt['tag'], 'peer': pid, 'exit': ex})
        invariant('performance_no_barrier_stop',
                  not ex['stopped_on_down'],
                  {'tag': pt['tag'], 'peer': pid})
    rec['exit'] = {pid: {
        'exitcode': ex['exitcode'], 'sanitizer': ex['sanitizer'],
        'ok': ex['ok'], 'stopped_on_down': ex['stopped_on_down'],
        'close_error': ex['close_error'],
    } for pid, ex in exits.items()}
    return rec


def run_performance_sweep():
    plan = []
    for rtc in PERF_RTCS:
        for pname, icount in PERF_PACINGS:
            for r in range(1, 4):
                plan.append({
                    'tag': f'{pname}-{rtc}', 'pacing': pname,
                    'icount': icount, 'rtc': rtc, 'repetition': r,
                    'peer_ids': ['a', 'b'],
                    'icounts': {'a': icount, 'b': icount},
                    'build': 'lockstep_build:count',
                    'window_s': WINDOW_S,
                })
    out = []
    for pt in plan:
        print(f"  performance {pt['tag']} r{pt['repetition']}", flush=True)
        out.append(run_performance_point(pt))
    return out


def run_performance_mixed():
    pt = {
        'tag': 'mixed-emulated', 'pacing': 'mixed',
        'icount': 'host|shift=3,sleep=off|shift=auto',
        'rtc': 'emulated', 'repetition': 1,
        'peer_ids': ['host', 'fixed', 'auto'],
        'icounts': {'host': None, 'fixed': 'shift=3,sleep=off',
                    'auto': 'shift=auto'},
        'build': 'lockstep_build:count', 'window_s': WINDOW_S,
    }
    print('  performance mixed', flush=True)
    return run_performance_point(pt)


def run_performance_rtc():
    rec = {'heartbeat_ms': HEARTBEAT_MS}
    # emulated RTC with guest PL031: agreement between peers and timeline
    policy = SyncPolicy('performance', rtc=make_rtc('emulated'))
    coord = link.Coordinator(sync=policy, heartbeat_ms=HEARTBEAT_MS)
    procs = {}
    exits = None
    try:
        note_load()
        for pid in ('a', 'b'):
            procs[pid] = spawn(coord, pid, 'rtc_build:pl031')
        for pid in ('a', 'b'):
            coord.wait_peer(pid, WAIT_PEER_TIMEOUT)
        time.sleep(WARMUP_S)
        t0 = time.time()
        vals0 = rtc_guest_values(procs)
        st0 = coord.time_status()
        time.sleep(WINDOW_S)
        t1 = time.time()
        vals1 = rtc_guest_values(procs)
        st1 = coord.time_status()
        spread = max(vals1.values()) - min(vals1.values())
        elapsed = t1 - t0
        status_final = {pid: st1['peers'][pid]['rtc_s']
                        for pid in st1['peers']}
        ok = (
            all(START <= v <= START + elapsed + 2
                for v in vals1.values()) and
            all(abs((vals1[pid] - vals0[pid]) - elapsed) <= 1.5
                for pid in vals1) and
            all(abs(vals1[pid] - status_final[pid]) <= 1
                for pid in vals1) and
            all(abs(vals1[pid] - time.time()) > 10 * YEAR
                for pid in vals1) and
            spread <= 1
        )
        invariant('performance_emulated_rtc_timeline', ok,
                  {'vals0': vals0, 'vals1': vals1,
                   'peer_spread_s': spread})
        rec['emulated'] = {
            'rtc_status': st1['rtc'],
            'rtc_argument': procs['a'].rtc.argument,
            'start_s': START,
            'host_elapsed_s': round(elapsed, 6),
            'guest_rtc_initial_s': vals0,
            'guest_rtc_final_s': vals1,
            'guest_rtc_delta_s': {pid: vals1[pid] - vals0[pid]
                                  for pid in vals1},
            'status_rtc_s_initial': {pid: st0['peers'][pid]['rtc_s']
                                     for pid in st0['peers']},
            'status_rtc_s_final': status_final,
            'peer_spread_s': spread,
            'status_spread_s': st1['rtc']['spread_s'],
            'invariant': ok,
        }
    finally:
        exits = close_in_finally(coord, procs)
    rec['emulated']['exit'] = exits
    for pid, ex in exits.items():
        invariant('process_clean_exit', ex['ok'],
                  {'scenario': 'performance_emulated_rtc', 'peer': pid})
        invariant('performance_no_barrier_stop',
                  not ex['stopped_on_down'],
                  {'scenario': 'performance_emulated_rtc', 'peer': pid})
    # host RTC jitter in performance mode
    policy = SyncPolicy('performance', rtc=make_rtc('host'))
    coord = link.Coordinator(sync=policy, heartbeat_ms=HEARTBEAT_MS)
    procs = {}
    exits = None
    try:
        note_load()
        for pid in ('a', 'b'):
            procs[pid] = spawn(coord, pid, 'rtc_build:pl031')
        for pid in ('a', 'b'):
            coord.wait_peer(pid, WAIT_PEER_TIMEOUT)
        time.sleep(WARMUP_S)
        jitter = sample_host_jitter(procs)
        invariant('host_rtc_jitter', jitter['invariant'],
                  {'scenario': 'performance_host_rtc',
                   'max_abs_diff_s': jitter['max_abs_diff_s']})
        rec['host_jitter'] = {
            'rtc_argument': procs['a'].rtc.argument,
            'jitter': jitter,
        }
    finally:
        exits = close_in_finally(coord, procs)
    rec['host_jitter']['exit'] = exits
    for pid, ex in exits.items():
        invariant('process_clean_exit', ex['ok'],
                  {'scenario': 'performance_host_rtc', 'peer': pid})
        invariant('performance_no_barrier_stop',
                  not ex['stopped_on_down'],
                  {'scenario': 'performance_host_rtc', 'peer': pid})
    return rec


def collect_environment(protobuf_version):
    # pylint: disable=too-many-locals
    env = {}
    cpu_lines = []
    try:
        with open('/proc/cpuinfo', encoding='ascii', errors='replace') as f:
            for line in f:
                if line.startswith('model name'):
                    cpu_lines.append(line.split(':', 1)[1].strip())
                    break
    except OSError:
        pass
    env['cpu_model'] = cpu_lines[0] if cpu_lines else None
    env['logical_cpus'] = os.cpu_count()
    cores = set()
    sockets = set()
    for path in glob.glob('/sys/devices/system/cpu/cpu[0-9]*'):
        try:
            with open(os.path.join(path, 'topology/core_id'),
                      encoding='ascii') as f:
                core = int(f.read().strip())
            with open(os.path.join(path, 'topology/physical_package_id'),
                      encoding='ascii') as f:
                pkg = int(f.read().strip())
            cores.add((pkg, core))
            sockets.add(pkg)
        except (OSError, ValueError):
            pass
    env['physical_cores'] = len(cores) if cores else None
    env['sockets'] = len(sockets) if sockets else None
    env['threads_per_core'] = (
        env['logical_cpus'] // len(cores) if cores else None)
    govex = {}
    curfreq = []
    for path in glob.glob(
            '/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor'):
        try:
            with open(path, encoding='ascii') as f:
                word = f.read().strip()
            govex[word] = govex.get(word, 0) + 1
        except OSError:
            pass
    env['cpufreq_governors'] = govex
    for path in glob.glob(
            '/sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq'):
        try:
            with open(path, encoding='ascii') as f:
                curfreq.append(int(f.read().strip()))
        except (OSError, ValueError):
            pass
    env['scaling_cur_khz'] = {
        'min': min(curfreq) if curfreq else None,
        'max': max(curfreq) if curfreq else None,
    }
    def read_one(path):
        try:
            with open(path, encoding='ascii') as f:
                return f.read().strip()
        except OSError:
            return None
    env['cgroup'] = read_one('/proc/self/cgroup')
    env['cpu_max'] = read_one('/sys/fs/cgroup/cpu.max')
    env['cpuset_cpus_effective'] = read_one(
        '/sys/fs/cgroup/cpuset.cpus.effective')
    meminfo = {}
    try:
        with open('/proc/meminfo', encoding='ascii') as f:
            for line in f:
                if line.startswith(('MemTotal:', 'MemAvailable:',
                                    'SwapTotal:', 'SwapFree:')):
                    key, val = line.split(':', 1)
                    meminfo[key] = int(val.strip().split()[0])
    except OSError:
        pass
    env['mem_total_kb'] = meminfo.get('MemTotal')
    env['mem_available_kb_start'] = meminfo.get('MemAvailable')
    env['swap_total_kb'] = meminfo.get('SwapTotal')
    env['swap_free_kb'] = meminfo.get('SwapFree')
    if env['swap_total_kb'] is not None and env['swap_free_kb'] is not None:
        env['swap_used_kb'] = env['swap_total_kb'] - env['swap_free_kb']
    else:
        env['swap_used_kb'] = None
    env['kernel_release'] = platform.release()
    env['kernel_version'] = platform.version()
    env['machine'] = platform.machine()
    env['python_version'] = platform.python_version()
    env['protobuf_version'] = protobuf_version
    try:
        env['qemu_commit'] = subprocess.check_output(
            ['git', '-C', SRCROOT, 'rev-parse', 'HEAD'],
            text=True, timeout=10).strip()
        env['qemu_branch'] = subprocess.check_output(
            ['git', '-C', SRCROOT, 'rev-parse', '--abbrev-ref', 'HEAD'],
            text=True, timeout=10).strip()
    except Exception:  # pylint: disable=broad-except
        env['qemu_commit'] = None
        env['qemu_branch'] = None
    buildopts = {}
    path = os.path.join(GENDIR, 'meson-info', 'intro-buildoptions.json')
    try:
        with open(path, encoding='utf-8') as f:
            for item in json.load(f):
                if item['name'] in ('optimization', 'debug', 'asan',
                                    'ubsan', 'python_bindings', 'pxdgen',
                                    'debug_tcg', 'b_ndebug'):
                    buildopts[item['name']] = item['value']
    except (OSError, ValueError, KeyError):
        pass
    env['build_options'] = buildopts
    configured = read_one(os.path.join(GENDIR, 'config-host.mak'))
    targets = None
    if configured:
        for line in configured.splitlines():
            if line.startswith('TARGET_DIRS='):
                targets = line.split('=', 1)[1]
    env['configured_targets'] = targets
    env['tcg'] = True
    env['transport'] = 'socketpair (Machine.spawn link and QMP)'
    env['peers_per_configuration'] = 2
    env['measurement_workload'] = 'lockstep_build:count (A32 counting loop)'
    env['rtc_workload'] = 'rtc_build:pl031 (same board with PL031)'
    env['loadavg_start'] = loadavg()
    env['loadavg_end'] = None
    env['loadavg_max_1m_observed'] = None
    return env


def aggregate(runs, keyfields, metrics):
    groups = {}
    for run in runs:
        key = tuple(run.get(k) if not isinstance(run.get(k), (dict, list))
                    else json.dumps(run.get(k), sort_keys=True)
                    for k in keyfields)
        groups.setdefault(key, []).append(run)
    out = []
    for key in sorted(groups):
        rows = groups[key]
        item = {'group': dict(zip(keyfields, key)), 'runs': len(rows)}
        for name, getter in metrics.items():
            vals = []
            for row in rows:
                v = getter(row)
                if v is not None:
                    vals.append(v)
            if vals:
                item[name] = {
                    'median': statistics.median(vals),
                    'min': min(vals),
                    'max': max(vals),
                    'count': len(vals),
                }
        out.append(item)
    return out


def _first(*path):
    def get(row):
        cur = row
        for p in path:
            if not isinstance(cur, dict):
                return None
            cur = cur.get(p)
        return cur
    return get


def main():
    # pylint: disable=global-statement,too-many-locals,too-many-branches
    # pylint: disable=too-many-statements
    global PKGDIR, GENDIR, MODULE, WINDOW_S, HEARTBEAT_MS  # noqa: PLW0603
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument('--pkgdir', default=os.environ.get('PYQEMU_PKGDIR'))
    parser.add_argument('--gendir',
                        default=os.environ.get('PYQEMU_LINK_GENDIR'))
    parser.add_argument('--module', default=os.environ.get(
        'PYQEMU_MODULE', 'qemu._qemu_arm'))
    parser.add_argument('--out', default=None)
    parser.add_argument('--select', default='all')
    parser.add_argument('--window-s', type=float, default=2.0)
    parser.add_argument('--heartbeat-ms', type=int, default=HEARTBEAT_MS)
    args = parser.parse_args()
    PKGDIR, GENDIR, MODULE = args.pkgdir, args.gendir, args.module
    WINDOW_S = args.window_s
    HEARTBEAT_MS = args.heartbeat_ms
    if not PKGDIR or not GENDIR:
        parser.error('--pkgdir and --gendir (or PYQEMU_PKGDIR and '
                     'PYQEMU_LINK_GENDIR) are required')
    wanted = set(args.select.split(',')) if args.select != 'all' else {
        'lockstep', 'cycles', 'rtc_lockstep', 'performance',
        'rtc_performance', 'mixed'}
    protobuf_version = setup_runtime()
    env = collect_environment(protobuf_version)
    started = time.monotonic()
    raw = {
        'schema': 'u49-sync-measurement-1',
        'generated_utc': datetime.datetime.now(
            datetime.timezone.utc).isoformat(timespec='seconds'),
        'environment': env,
        'config': {
            'window_s': WINDOW_S,
            'heartbeat_ms': HEARTBEAT_MS,
            'heartbeat_scope': 'every Coordinator (lockstep, performance, '
                               'RTC checks)',
            'wait_peer_timeout_s': WAIT_PEER_TIMEOUT,
            'max_barriers': MAX_BARRIERS,
            'max_span_ns': MAX_SPAN_NS,
            'quantum_sweep_ns': list(QUANTA_NS),
            'cycles_sweep': list(CYCLES_REQ),
            'rtc_epoch': EPOCH, 'rtc_offset_s': OFFSET_S,
            'rtc_start_s': START,
            'lockstep_pairs': {'sym100': list(PAIR_100),
                               'asym100_800': list(PAIR_100_800),
                               'sym800': list(PAIR_800)},
            'repetitions': {'lockstep_sym100_emulated': 3,
                            'lockstep_asym_emulated': 2,
                            'lockstep_sym800_emulated': 1,
                            'lockstep_sym100_host': '2 (3 at 1 ms)',
                            'performance_each': 3},
            'skew_p95_source': 'time_status(history=True) per-WAITING '
                               '(grants, vtime); ledger = min(g * quantum, '
                               'target)',
            'cpu_sampling': '/proc/<pid>/stat utime+stime delta and '
                            '/proc/<pid>/status VmRSS before/after window',
        },
    }
    if 'lockstep' in wanted:
        print('lockstep quantization sweep', flush=True)
        raw['lockstep_sweep'] = run_lockstep_sweep()
    if 'cycles' in wanted:
        print('clock_synchronized quantum_cycles sweep', flush=True)
        raw['cycles_sweep'] = run_cycles_sweep()
    if 'rtc_lockstep' in wanted:
        print('clock_synchronized RTC checks', flush=True)
        raw['lockstep_rtc'] = {
            'emulated_reset': run_lockstep_rtc(),
            'host_jitter': run_lockstep_host_rtc(),
        }
    if 'performance' in wanted:
        print('performance pacing sweep', flush=True)
        raw['performance_sweep'] = run_performance_sweep()
    if 'mixed' in wanted:
        print('performance mixed pacing composition', flush=True)
        raw['performance_mixed'] = run_performance_mixed()
    if 'rtc_performance' in wanted:
        print('performance RTC checks', flush=True)
        raw['performance_rtc'] = run_performance_rtc()
    raw['total_wall_s'] = round(time.monotonic() - started, 3)
    env['loadavg_end'] = loadavg()
    env['loadavg_max_1m_observed'] = round(LOADAVG_MAX, 2)
    try:
        with open('/proc/meminfo', encoding='ascii') as f:
            for line in f:
                if line.startswith('MemAvailable:'):
                    env['mem_available_kb_end'] = int(
                        line.split(':', 1)[1].strip().split()[0])
                    break
    except OSError:
        pass
    # aggregates for report tables
    if 'lockstep_sweep' in raw:
        raw['lockstep_aggregates'] = aggregate(
            raw['lockstep_sweep'],
            ('tag', 'rtc_mode', 'quantum_ns'),
            {
                'barrier_latency_p50_ns': _first(
                    'barrier_latency_ns', 'p50'),
                'barrier_latency_p95_ns': _first(
                    'barrier_latency_ns', 'p95'),
                'barrier_latency_max_ns': _first(
                    'barrier_latency_ns', 'max'),
                'barrier_rate_hz': _first('barrier_rate_hz'),
                'virtual_to_host_ratio': _first('virtual_to_host_ratio'),
                'effective_hz': _first('effective_hz'),
                'history_skew_p95_ns': _first('history', 'skew_p95_ns'),
                'history_skew_max_ns': _first('history', 'skew_max_ns'),
                'history_spread_p95_ns': _first('history', 'spread_p95_ns'),
                'history_spread_max_ns': _first('history', 'spread_max_ns'),
                'coordinator_cpu_percent': _first(
                    'cpu', 'coordinator', 'cpu_percent'),
                'peer_a_cpu_percent': _first('cpu', 'peers', 'a',
                                             'cpu_percent'),
                'peer_b_cpu_percent': _first('cpu', 'peers', 'b',
                                             'cpu_percent'),
                'coordinator_rss_kb': _first('cpu', 'coordinator',
                                             'rss_kb_peak'),
                'peer_a_rss_kb': _first('cpu', 'peers', 'a', 'rss_kb_peak'),
                'peer_b_rss_kb': _first('cpu', 'peers', 'b', 'rss_kb_peak'),
                'host_ns_status': _first('host_ns_status'),
            })
    if 'cycles_sweep' in raw:
        raw['cycles_aggregates'] = aggregate(
            raw['cycles_sweep'], ('tag', 'quantum_ns'),
            {
                'requested_quantum_cycles': _first(
                    'applied', 'requested', 'quantum_cycles'),
                'barrier_latency_p50_ns': _first(
                    'barrier_latency_ns', 'p50'),
                'virtual_to_host_ratio': _first('virtual_to_host_ratio'),
            })
    if 'performance_sweep' in raw:
        def perf_metric(pid, name):
            def getter(row):
                peers = row.get('peers') or {}
                return (peers.get(pid) or {}).get(name)
            return getter
        raw['performance_aggregates'] = aggregate(
            raw['performance_sweep'], ('tag', 'pacing', 'rtc_mode'),
            {
                'peer_a_ratio': perf_metric('a', 'virtual_to_host_ratio'),
                'peer_b_ratio': perf_metric('b', 'virtual_to_host_ratio'),
                'peer_a_effective_hz': perf_metric('a', 'effective_hz'),
                'peer_b_effective_hz': perf_metric('b', 'effective_hz'),
                'peer_spread_max_ns': _first('composition', 'skew_ns',
                                             'peer_spread_max'),
                'peer_spread_mean_ns': _first('composition', 'skew_ns',
                                              'peer_spread_mean'),
                'rtc_spread_s': _first('composition', 'rtc', 'spread_s'),
                'events_late': _first('composition', 'events_late'),
                'max_lateness_ns': _first('composition', 'max_lateness_ns'),
                'coordinator_cpu_percent': _first(
                    'cpu', 'coordinator', 'cpu_percent'),
                'peer_a_cpu_percent': _first('cpu', 'peers', 'a',
                                             'cpu_percent'),
                'peer_b_cpu_percent': _first('cpu', 'peers', 'b',
                                             'cpu_percent'),
                'coordinator_rss_kb': _first('cpu', 'coordinator',
                                             'rss_kb_peak'),
                'peer_a_rss_kb': _first('cpu', 'peers', 'a', 'rss_kb_peak'),
                'peer_b_rss_kb': _first('cpu', 'peers', 'b', 'rss_kb_peak'),
            })
    inv_report = {}
    total_failures = 0
    for name in sorted(INVARIANTS):
        rec = INVARIANTS[name]
        fails = rec['failures']
        total_failures += len(fails)
        inv_report[name] = {
            'checks': rec['checks'],
            'passed': not fails,
            'failure_count': len(fails),
            'failures': fails[:10],
        }
    raw['invariants'] = inv_report
    raw['summary'] = {
        'invariant_checks': sum(r['checks'] for r in INVARIANTS.values()),
        'invariant_failure_count': total_failures,
        'lockstep_runs': len(raw.get('lockstep_sweep', [])),
        'cycles_runs': len(raw.get('cycles_sweep', [])),
        'performance_runs': len(raw.get('performance_sweep', [])),
        'total_wall_s': raw['total_wall_s'],
    }
    if args.out:
        outdir = os.path.dirname(os.path.abspath(args.out))
        if outdir:
            os.makedirs(outdir, exist_ok=True)
        with open(args.out, 'w', encoding='utf-8') as f:
            json.dump(raw, f, indent=2, sort_keys=False)
            f.write('\n')
    print('U49 SUMMARY ' + json.dumps(raw['summary'], sort_keys=True))
    for name in sorted(inv_report):
        r = inv_report[name]
        print(f"  invariant {name}: {'PASS' if r['passed'] else 'FAIL'} "
              f"({r['checks']} checks, {r['failure_count']} failures)")
    if args.out:
        print(f'raw JSON: {args.out}')
    return 1 if total_failures else 0


if __name__ == '__main__':
    sys.exit(main())
