#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Generate Cython .pxd declarations for a set of QEMU headers with the
# external pxdgen tool.
#
# Each header is listed in a manifest ("header=class[,flag]") together
# with a compile class.  A class names an anchor translation unit; the header
# is parsed with the preprocessor flags that compile_commands.json
# records for that anchor, so that it sees the same defines and include
# directories as the code that uses it.  The optional flag "defines"
# also makes pxdgen write the header's macros (pxdgen -f defines).
#
# pxdgen is run as a separate program; nothing from it is imported here.

import argparse
import contextlib
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile

try:
    import fcntl
except ImportError:
    fcntl = None

# Include directory options
PATH_OPTS = ('-I', '-iquote', '-isystem', '-idirafter')
# Options passed to clang with their value
PASS_OPTS = ('-U', '-include', '-imacros', '--sysroot', '-isysroot',
             '-target', '--target')
# Options of PASS_OPTS whose value is a file or directory
PASS_PATH_OPTS = ('-include', '-imacros', '--sysroot', '-isysroot')
# Options that are dropped together with their value
DROP_OPTS = ('-o', '-MF', '-MT', '-MQ', '-x')
# Flags that change predefined macros and are therefore kept
PP_FLAGS = re.compile(r'-(std=.*|m.*|O.*|f(PIE|PIC|pie|pic)|'
                      r'fstack-protector.*|fno-common|f(un)?signed-char|'
                      r'fshort-wchar|pthread)$')
# Include directory search order of the compiler
INCLUDE_ORDER = ('-iquote', '-I', '-isystem', '-idirafter')

# Manifest flags and the pxdgen options they add
FLAGS = {'defines': ['-f', 'defines']}

DIAG = re.compile(r'^\[Clang\]\.*(Error|Fatal): ')
ANSI = re.compile(r'\x1b\[[0-9;]*m')


def error(msg):
    print('pxdgen-gen: error: ' + msg, file=sys.stderr)
    sys.exit(1)


def parse_manifest(path):
    headers = []
    with open(path, encoding='utf-8') as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if '=' not in line:
                error(f'{path}:{n}: expected header=class[,flag]')
            header, spec = (s.strip() for s in line.split('=', 1))
            cls, *flag = (s.strip() for s in spec.split(','))
            if len(flag) > 1:
                error(f'{path}:{n}: expected header=class[,flag]')
            headers.append((header, cls, flag[0] if flag else None))
    return headers


def parse_class(spec):
    """NAME=ANCHOR[,@OUTPUT-PREFIX][,+DEFINE...][,!DEFINE...]"""
    if '=' not in spec:
        error(f'bad --class {spec!r}')
    name, rest = spec.split('=', 1)
    anchor, *sig = rest.split(',')
    require = [s[1:] for s in sig if s.startswith('+')]
    forbid = [s[1:] for s in sig if s.startswith('!')]
    prefix = [s[1:] for s in sig if s.startswith('@')]
    if len(require) + len(forbid) + len(prefix) != len(sig) or \
       len(prefix) > 1:
        error(f'bad --class {spec!r}: expected @prefix, +define or !define')
    return name, {'anchor': anchor, 'require': require, 'forbid': forbid,
                  'prefix': prefix[0] if prefix else None}


def entry_args(entry):
    directory = entry['directory']
    if 'arguments' in entry:
        args = entry['arguments']
    else:
        args = shlex.split(entry['command'])
    out = []
    for arg in args[1:]:
        if arg.startswith('@'):
            with open(os.path.join(directory, arg[1:]),
                      encoding='utf-8') as f:
                out += shlex.split(f.read())
        else:
            out.append(arg)
    return out


def split_flags(entry, source):
    """Return (includes, defines, clang_args) for one compdb entry."""
    directory = entry['directory']
    args = entry_args(entry)
    includes = {opt: [] for opt in INCLUDE_ORDER}
    defines = []
    clang_args = []
    i = 0
    while i < len(args):
        arg = args[i]
        opt = value = None
        for o in PATH_OPTS + ('-D',) + PASS_OPTS + DROP_OPTS:
            if arg == o:
                if i + 1 >= len(args):
                    error(f'{source}: {arg} without a value')
                opt, value = o, args[i + 1]
                i += 1
                break
            if o.startswith('--') and arg.startswith(o + '='):
                opt, value = o, arg[len(o) + 1:]
                break
            if arg.startswith(o) and (len(o) == 2 or o in PATH_OPTS):
                opt, value = o, arg[len(o):]
                break
        i += 1
        if opt in PATH_OPTS:
            path = os.path.normpath(os.path.join(directory, value))
            # Meson private directories only hold files for .c sources
            if path.endswith('.p'):
                continue
            if path not in includes[opt]:
                includes[opt].append(path)
        elif opt == '-D':
            if value not in defines:
                defines.append(value)
        elif opt in PASS_OPTS:
            if opt in PASS_PATH_OPTS:
                value = os.path.normpath(os.path.join(directory, value))
            if opt.startswith('--'):
                clang_args.append(opt + '=' + value)
            else:
                clang_args += [opt, value]
        elif opt is None and PP_FLAGS.match(arg):
            if arg not in clang_args:
                clang_args.append(arg)
    return includes, defines, clang_args


class CompDB:
    def __init__(self, path):
        with open(path, encoding='utf-8') as f:
            self.entries = json.load(f)

    def flags(self, name, cls, source_root):
        """Flags of the entry compiling the anchor of class NAME.

        An anchor can be compiled more than once, for example for a
        system and a user-mode target.  Keep the entries whose output
        is in the class library and whose defines match the class; they
        must all have the same flags."""
        source = os.path.normpath(os.path.join(source_root, cls['anchor']))
        candidates = []
        found = []
        for e in self.entries:
            f = os.path.normpath(os.path.join(e['directory'], e['file']))
            if f != source:
                continue
            flags = split_flags(e, source)
            output = e.get('output', '?')
            why = class_mismatch(cls, flags[1])
            if cls['prefix'] and not output.startswith(cls['prefix']):
                why.append(f"output not under {cls['prefix']}")
            candidates.append(f"  {output}: {'; '.join(why) or 'match'}")
            if not why and flags not in found:
                found.append(flags)
        if len(found) != 1:
            what = 'no entry matches' if not found else \
                f'{len(found)} entries match'
            error(f"class {name}: {what} for {cls['anchor']} in "
                  'compile_commands.json; candidates:\n' +
                  ('\n'.join(candidates) or '  (none)'))
        return found[0]


def class_mismatch(cls, defines):
    names = {d.split('=', 1)[0] for d in defines}
    missing = [r for r in cls['require']
               if r not in (defines if '=' in r else names)]
    bad = [f for f in cls['forbid'] if f in names]
    why = []
    if missing:
        why.append(f'missing {missing}')
    if bad:
        why.append(f'forbidden {bad}')
    return why


def resource_dir(libclang):
    dirs = sorted(glob.glob(os.path.join(libclang, 'clang', '*', 'include')))
    if len(dirs) != 1:
        error(f'expected one clang resource directory under {libclang}, '
              f'found {len(dirs)}')
    return dirs[0]


def run_pxdgen(args, header, flag, flags, resdir, outdir):
    includes, defines, clang_args = flags
    srcinc = os.path.join(args.source_root, 'include')
    cmd = [args.pxdgen, '-L', args.libclang, '-x', 'c', '-j', '1',
           '-p', srcinc, '-P', srcinc,
           '-P', args.source_root, '-P', args.build_root]
    for opt in INCLUDE_ORDER:
        for path in includes[opt]:
            cmd += ['-I', path]
    cmd += ['-I', resdir]
    for d in defines:
        cmd += ['-D', d]
    cmd += ['-i', 'qemu/osdep.h']
    if flag:
        cmd += FLAGS[flag]
    for a in clang_args:
        cmd.append('--clang-arg=' + a)
    cmd += ['-o', outdir, os.path.join(args.source_root, header)]

    env = dict(os.environ, PYTHONHASHSEED='0', PYTHONDONTWRITEBYTECODE='1')
    p = subprocess.run(cmd, cwd=outdir, env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True,
                       check=False)
    diags = [line for line in ANSI.sub('', p.stderr).splitlines()
             if DIAG.match(line)]
    if p.returncode != 0 or diags:
        sys.stderr.write(p.stdout + p.stderr)
        error(f'pxdgen failed on {header} (exit {p.returncode}, '
              f'{len(diags)} clang errors)\ncommand: {shlex.join(cmd)}')
    elif p.stderr.strip():
        # Warnings (the dropped-macro report) stay visible in the build
        # log; only a failure or a clang diagnostic is an error here.
        sys.stderr.write(p.stderr)


def main():
    ap = argparse.ArgumentParser(
        description='Generate Cython .pxd files with pxdgen')
    ap.add_argument('--pxdgen', required=True, help='pxdgen program')
    ap.add_argument('--libclang', required=True,
                    help='directory containing libclang')
    ap.add_argument('--compdb', required=True,
                    help='compile_commands.json')
    ap.add_argument('--manifest', required=True,
                    help='header=class[,flag] manifest')
    ap.add_argument('--source-root', required=True)
    ap.add_argument('--build-root', required=True)
    ap.add_argument('--arch', required=True,
                    help='target base architecture (target/ARCH/ headers)')
    ap.add_argument('--class', dest='classes', action='append', default=[],
                    metavar='NAME=ANCHOR[,+DEF][,!DEF]')
    ap.add_argument('--output-dir', required=True)
    ap.add_argument('--stamp', required=True,
                    help='file receiving the sha256 list of the tree')
    args = ap.parse_args()

    args.source_root = os.path.abspath(args.source_root)
    args.build_root = os.path.abspath(args.build_root)
    if not os.path.isabs(args.libclang):
        error(f'--libclang must be an absolute path: {args.libclang}')
    classes = dict(parse_class(c) for c in args.classes)
    compdb = CompDB(args.compdb)
    resdir = resource_dir(args.libclang)

    target_dir = 'target/' + args.arch + '/'
    headers = []
    for header, cls, flag in parse_manifest(args.manifest):
        if header.startswith('target/') and \
           not header.startswith(target_dir):
            continue
        if cls not in classes:
            error(f'{header}: unknown class {cls}')
        if flag is not None and flag not in FLAGS:
            error(f'{header}: unknown flag {flag}')
        headers.append((header, cls, flag))

    parent = os.path.dirname(os.path.abspath(args.output_dir)) or '.'
    os.makedirs(parent, exist_ok=True)
    # Remove the staging directory when ninja is interrupted
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(1))
    stage = tempfile.mkdtemp(
        prefix='.' + os.path.basename(args.output_dir) + '-', dir=parent)
    try:
        tree = os.path.join(stage, 'tree')
        os.makedirs(tree)
        for n, (header, cls, flag) in enumerate(headers):
            flags = compdb.flags(cls, classes[cls], args.source_root)
            out = os.path.join(stage, str(n))
            os.makedirs(out)
            run_pxdgen(args, header, flag, flags, resdir, out)
            collect(header, out, tree)
        install(tree, stage, args.output_dir, args.stamp)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def collect(header, out, tree):
    """Move one header's output into the tree."""
    produced = 0
    for d, _, files in os.walk(out):
        for f in files:
            rel = os.path.relpath(os.path.join(d, f), out)
            dst = os.path.join(tree, rel)
            if os.path.exists(dst):
                error(f'{header}: {rel} already generated')
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.rename(os.path.join(d, f), dst)
            produced += 1
    if not produced:
        error(f'pxdgen wrote nothing for {header}')


@contextlib.contextmanager
def locked(path):
    """Serialize concurrent runs replacing the same output."""
    with open(path, 'w', encoding='utf-8') as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)
        yield


def install(tree, stage, output_dir, stamp):
    """Replace output_dir with tree and write the stamp."""
    sums = []
    for d, _, files in os.walk(tree):
        for f in files:
            path = os.path.join(d, f)
            with open(path, 'rb') as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
            sums.append((os.path.relpath(path, tree), digest))
    with locked(output_dir + '.lock'):
        if os.path.exists(output_dir):
            os.rename(output_dir, os.path.join(stage, 'old'))
        os.rename(tree, output_dir)
        with open(stamp + '.tmp', 'w', encoding='utf-8') as f:
            for rel, digest in sorted(sums):
                f.write(f'{digest}  {rel}\n')
        os.replace(stamp + '.tmp', stamp)


if __name__ == '__main__':
    main()
