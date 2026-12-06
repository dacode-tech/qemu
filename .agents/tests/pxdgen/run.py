#!/usr/bin/env python3
# Local harness code (qemu:U7); not QEMU source and not pxdgen code.
"""pxdgen regression fixtures: regenerate, byte-compare and validate.

usage:
  run.py [check] [-k SUBSTR] [--no-xfail] [--report FILE]
  run.py regen [-k SUBSTR] [--force]
  run.py list

Environment: QEMU_SRC, QEMU_BUILD, PXDGEN_FORK, PXDGEN_LLVM, PXDGEN_VENV,
PXDGEN_SCRATCH, PXDGEN_CC (see README.md).
Exit status: 0 when every check is PASS, XFAIL or SKIP; 1 on FAIL or XPASS.
"""
import argparse
import json
import os
import sys

sys.dont_write_bytecode = True

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'harness'))
import core  # noqa: E402

PIN_KEYS = ('pxdgen_head', 'pxdgen_dirty_files', 'pxdgen_diff_sha256',
            'pxdgen_cursors_sha256', 'libclang_version', 'python_version',
            'cython_version')


def suite_checks(cfg, regen=False):
    """Pins and class-manifest checks: -> [(name, status, detail)]."""
    rows = []
    pins = cfg.manifest['pins']
    live = cfg.live_pins()
    bad = [f'{k}={live[k]!r} (pinned {pins[k]!r})' for k in PIN_KEYS
           if live[k] != pins[k]]
    rows.append(('pins:toolchain', 'FAIL' if bad else 'PASS',
                 '; '.join(bad)))
    digests = cfg.input_digests()
    pfile = os.path.join(core.GOLDEN, 'PINS.json')
    if regen:
        os.makedirs(core.GOLDEN, exist_ok=True)
        with open(pfile, 'w') as f:
            json.dump(dict(live, **digests,
                           qemu_revision=pins['qemu_revision'],
                           target=pins['target'], mode=pins['mode']),
                      f, indent=1, sort_keys=True)
            f.write('\n')
    if os.path.exists(pfile):
        with open(pfile) as f:
            gold = json.load(f)
        drift = [k for k in digests if gold.get(k) != digests[k]]
        rows.append(('pins:inputs', 'FAIL' if drift else 'PASS',
                     'drift: ' + ', '.join(drift) if drift else ''))
    else:
        rows.append(('pins:inputs', 'FAIL', 'no golden/PINS.json'))

    # per-header class manifest
    hdrs = {k: v for k, v in cfg.manifest['headers'].items()
            if not k.startswith('_')}
    for h, v in sorted(hdrs.items()):
        det, info = [], []
        if not os.path.exists(os.path.join(cfg.src, h)):
            det.append('header missing')
        try:
            prof = cfg.profile(v['anchor'])
            cprof = cfg.profile(cfg.manifest['classes'][v['class']]['anchor'])
        except LookupError as e:
            rows.append((f'manifest:{h}', 'FAIL', str(e)))
            continue
        kept = [tuple(k) for k in prof['kept']]
        miss, forb = cfg.class_check(v['class'], kept)
        if miss or forb:
            det.append(f"anchor {v['anchor']} is not class {v['class']}: "
                       f"missing={miss} forbidden={forb}")
        if (cfg.defines(kept) != cfg.defines([tuple(k) for k in
                                              cprof['kept']])
                or prof['pp'] != cprof['pp']):
            det.append(f"anchor {v['anchor']} defines/pp differ from class "
                       f"anchor {cprof['anchor']}")
        extra = [x for o, x in kept if o != '-D'
                 and [o, x] not in cprof['kept']]
        if extra:
            info.append(f'+{len(extra)} include dirs vs {cprof["anchor"]}')
        pf = os.path.join(core.PROFILES,
                          v['anchor'].replace('/', '_') + '.json')
        normp = json.loads(cfg.norm(json.dumps(prof)))
        if regen:
            os.makedirs(core.PROFILES, exist_ok=True)
            with open(pf, 'w') as f:
                json.dump(normp, f, indent=1)
                f.write('\n')
        if not os.path.exists(pf):
            det.append('no profile golden')
        else:
            with open(pf) as f:
                if json.load(f) != normp:
                    det.append(f'profile drift vs {os.path.relpath(pf, core.ROOT)}')
        rows.append((f'manifest:{h}', 'FAIL' if det else 'PASS',
                     '; '.join(det + info)))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument('cmd', nargs='?', default='check',
                    choices=('check', 'regen', 'list'))
    ap.add_argument('-k', dest='filter', default='')
    ap.add_argument('--no-xfail', action='store_true',
                    help='report expected failures as FAIL')
    ap.add_argument('--force', action='store_true',
                    help='regen even when the toolchain pins differ')
    ap.add_argument('--report', help='write a JSON report here '
                    '(default: $PXDGEN_SCRATCH/report.json)')
    a = ap.parse_args()
    cfg = core.Config()
    fixtures = [f for f in cfg.manifest['fixtures'] if a.filter in f['id']]
    if a.cmd == 'list':
        for f in fixtures:
            print(f['id'], ' '.join(core.check_names(f)))
        return 0
    regen = a.cmd == 'regen'
    rows = suite_checks(cfg, regen=False)
    if regen:
        if rows[0][1] != 'PASS' and not a.force:
            print(f'refusing to regen: {rows[0][2]}', file=sys.stderr)
            return 2
        rows = suite_checks(cfg, regen=True)
    report = {'config': {'QEMU_SRC': cfg.src, 'QEMU_BUILD': cfg.build,
                         'PXDGEN_FORK': cfg.fork, 'PXDGEN_LLVM': cfg.llvm,
                         'PXDGEN_VENV': cfg.venv,
                         'PXDGEN_SCRATCH': cfg.scratch},
              'suite': rows, 'fixtures': {}}
    for name, st, det in rows:
        print(f'{"suite":28} {name:44} {st:5} {det}')
    for fx in fixtures:
        _, res = core.run_fixture(cfg, fx, regen=regen)
        cl = core.classify(fx, res, honour_xfail=not a.no_xfail)
        report['fixtures'][fx['id']] = {k: list(v) for k, v in cl.items()}
        for name, (st, did, det) in cl.items():
            tag = f'[{did}]' if did else ''
            print(f'{fx["id"]:28} {name:20} {st:5} {tag:6} {det}')
    counts = {}
    for name, st, _ in rows:
        counts[st] = counts.get(st, 0) + 1
    for cl in report['fixtures'].values():
        for st, _, _ in cl.values():
            counts[st] = counts.get(st, 0) + 1
    print('summary: ' + ' '.join(f'{k}={v}' for k, v in sorted(counts.items())))
    rp = a.report or os.path.join(cfg.scratch, 'report.json')
    os.makedirs(os.path.dirname(rp), exist_ok=True)
    report['summary'] = counts
    with open(rp, 'w') as f:
        json.dump(report, f, indent=1)
    return 1 if counts.get('FAIL') or counts.get('XPASS') else 0


if __name__ == '__main__':
    sys.exit(main())
