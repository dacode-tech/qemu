#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Local harness code (qemu:U97); not QEMU source.
#
# Compile Cython-generated C the way the bindings will (contract
# section 2): the full compile command of the common class anchor
# (qom/object.c in libqom, including -Werror) from the build's
# compile_commands.json, with "-include qemu/osdep.h" first and the
# Python include directory added.  The object goes to --output.
#
# Usage: ccstub.py --build B --pyinc DIR --output OBJ FILE.c
import argparse
import json
import os
import shlex
import subprocess
import sys

ap = argparse.ArgumentParser()
ap.add_argument('--build', required=True)
ap.add_argument('--pyinc', required=True)
ap.add_argument('--output', required=True)
ap.add_argument('source')
args = ap.parse_args()

with open(os.path.join(args.build, 'compile_commands.json')) as f:
    entries = [e for e in json.load(f)
               if e['file'].endswith('qom/object.c')
               and e['output'].startswith('libqom.a.p/')]
if len(entries) != 1:
    sys.exit(f'ccstub: expected one libqom qom/object.c entry, '
             f'found {len(entries)}')
entry = entries[0]
argv = shlex.split(entry['command'])
cmd, skip = [], 0
for a in argv:
    if skip:
        skip -= 1
        continue
    if a in ('-o', '-MQ', '-MF'):
        skip = 1
        continue
    if a in ('-c', '-MD') or a == entry['file']:
        continue
    cmd.append(a)
cmd += ['-include', 'qemu/osdep.h', '-I', args.pyinc,
        '-c', os.path.abspath(args.source),
        '-o', os.path.abspath(args.output)]
print('ccstub: ' + shlex.join(cmd), file=sys.stderr)
sys.exit(subprocess.run(cmd, cwd=entry['directory']).returncode)
