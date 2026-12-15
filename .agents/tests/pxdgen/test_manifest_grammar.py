#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Local harness code (qemu:U80); not QEMU source and not pxdgen code.
"""The header=class[,flag] grammar of scripts/pxdgen-headers.txt.

The manifest is parsed twice: at configure time by the keyval check in
the top-level meson.build, and at build time by parse_manifest() and
manifest_headers() in scripts/pxdgen-gen.py.  Every case here runs
through both: the Python side imports the script, the Meson side runs
'meson setup' on a scratch project whose meson.build is the pxdgen
validation block cut verbatim from the top-level meson.build.  The
manifests are synthetic (BASE plus the case lines, written to scratch);
the real scripts/pxdgen-headers.txt is not read.

Compared per case: accept/reject on each side against the expectation;
for a reject, the reason substring expected for that side (the reasons
can differ: Meson checks the class before the field count and owns the
target/ rule, so e.g. 'bogus,x,y' is an unknown class to Meson and a
grammar error to Python); for an accept on both sides, the parsed
(header, class, flag) entries must be equal.  A change to either parser
that alters these outcomes fails here, so the parsers cannot drift
silently.  The known divergences (a line without '=', an inline '#'
comment, a duplicate header key) are pinned as such in DIVERGENT and
test_duplicate_key.

Run from the QEMU worktree root with the system python3:

    python3 .agents/tests/pxdgen/test_manifest_grammar.py [-v]

Meson is taken from $MESON (a command line), else from the meson wheel
in python/wheels/ (extracted into scratch); no other dependency.
Scratch goes under $PXDGEN_SCRATCH (default /tmp/opencode/u80).
PXDGEN_VERBOSE=1 prints each case's outcome on both sides.
"""
import contextlib
import glob
import importlib.util
import io
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.environ.get('QEMU_SRC',
                     os.path.abspath(os.path.join(HERE, '..', '..', '..')))
SCRATCH = os.environ.get('PXDGEN_SCRATCH', '/tmp/opencode/u80')

# Every case manifest is BASE plus the case lines, so that both scopes of
# pxdgen-gen.py have a header and the scratch Meson project a common and
# a system_target entry.
BASE = ['include/qom/object.h=common', 'target/arm/cpu.h=system_target']

# (name, case lines, expectation).  The expectation is None for accept,
# a reason substring both sides must print, or a dict giving it per side
# ('target/' is Meson-only: Python rejects the same lines as an unknown
# class of the scope's class set).
CASES = [
    ('class', ['include/a.h=system'], None),
    ('class,defines', ['include/a.h=system,defines'], None),
    ('common,defines', ['include/a.h=common,defines'], None),
    ('target,defines', ['target/arm/b.h=system_target,defines'], None),
    ('whitespace', ['include/a.h = system , defines '], None),
    ('comment line', ['# include/a.h=bogus', ''], None),
    ('unknown class', ['include/a.h=bogus'], 'unknown class'),
    ('empty class', ['include/a.h='], 'unknown class'),
    ('unknown flag', ['include/a.h=system,macros'], 'unknown flag'),
    ('flag case', ['include/a.h=system,DEFINES'], 'unknown flag'),
    ('empty flag', ['include/a.h=system,'], 'unknown flag'),
    ('second field', ['include/a.h=system,defines,defines'],
     'expected header=class[,flag]'),
    ('second empty field', ['include/a.h=system,defines,'],
     'expected header=class[,flag]'),
    ('system_target outside target/', ['include/a.h=system_target'],
     {'python': 'unknown class', 'meson': 'only the headers under target/'}),
    ('common under target/', ['target/arm/b.h=common'],
     {'python': 'unknown class', 'meson': 'only the headers under target/'}),
    ('bad class and second field', ['include/a.h=bogus,x,y'],
     {'python': 'expected header=class[,flag]', 'meson': 'unknown class'}),
]

# Known divergences: Meson's keyval.load() skips a line without '=' and
# cuts a '#' comment anywhere in a line; parse_manifest() rejects the
# first and keeps the second as part of the class.  The configure step
# accepts both; 'ninja pxdgen' then fails in pxdgen-gen.py.  These cases
# pin today's behaviour, so a fix to either parser shows up here.
DIVERGENT = [
    ('line without =', ['include/a.h'],
     {'python': 'expected header=class[,flag]', 'meson': None}),
    ('trailing comment', ['include/a.h=system # note'],
     {'python': 'unknown class', 'meson': None}),
]


def load_gen():
    path = os.path.join(SRC, 'scripts', 'pxdgen-gen.py')
    spec = importlib.util.spec_from_file_location('pxdgen_gen', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def meson_block():
    """The pxdgen_classes dict through the manifest foreach, verbatim."""
    with open(os.path.join(SRC, 'meson.build'), encoding='utf-8') as f:
        lines = f.read().split('\n')
    start = lines.index('  pxdgen_classes = {')
    loop = lines.index('  foreach header, value : pxdgen_headers', start)
    end = lines.index('  endforeach', loop)
    block = [l[2:] if l.startswith('  ') else l
             for l in lines[start:end + 1]]
    if "pxdgen_headers = keyval.load(pxdgen_manifest)" not in block:
        raise AssertionError('meson.build: pxdgen manifest block changed')
    classes = re.findall(r"^\s+'(\w+)': \[", '\n'.join(lines[start:loop]),
                         re.M)
    return '\n'.join(block) + '\n', classes


def meson_cmd(scratch):
    if os.environ.get('MESON'):
        return shlex.split(os.environ['MESON'])
    wheels = glob.glob(os.path.join(SRC, 'python', 'wheels',
                                    'meson-*-py3-none-any.whl'))
    if len(wheels) != 1:
        return None
    dest = os.path.join(scratch, 'meson')
    with zipfile.ZipFile(wheels[0]) as z:
        z.extractall(dest)
    return [sys.executable, '-c',
            'import sys; sys.path.insert(0, sys.argv.pop(1)); '
            'from mesonbuild.mesonmain import main; sys.exit(main())', dest]


ECHO = '''
foreach header, value : pxdgen_headers
  spec = value.split(',')
  message('PXDGEN-ENTRY ' + header + '|' + spec[0].strip() + '|' +
          (spec.length() == 2 ? spec[1].strip() : ''))
endforeach
'''


def reason(msg, expected):
    """The expected reason if msg carries it, else msg itself."""
    return expected if expected and expected in msg else msg


class ManifestGrammar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(SCRATCH, exist_ok=True)
        cls.tmp = tempfile.TemporaryDirectory(dir=SCRATCH,
                                              prefix='manifest-grammar-')
        cls.gen = load_gen()
        cls.block, cls.classes = meson_block()
        cls.meson = meson_cmd(cls.tmp.name)
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def manifest(self, lines):
        self.__class__.n += 1
        d = os.path.join(self.tmp.name, f'case{self.n}')
        os.makedirs(os.path.join(d, 'scripts'))
        path = os.path.join(d, 'scripts', 'pxdgen-headers.txt')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(BASE + lines) + '\n')
        return d, path

    def python(self, path):
        """('ok', entries) or ('error', message) from pxdgen-gen.py."""
        g = self.gen
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                arches = {h.split('/')[1] for h, _, _ in
                          g.parse_manifest(path) if h.startswith('target/')}
                common = {c: {} for c in self.classes}
                entries = set(g.manifest_headers(path, 'common', None,
                                                 common))
                for arch in sorted(arches):
                    entries |= set(g.manifest_headers(
                        path, 'target', arch, {'system_target': {}}))
        except SystemExit:
            return 'error', err.getvalue()
        return 'ok', {(h, c, f or '') for h, c, f in entries}

    def meson_setup(self, d, path):
        """('ok', entries) or ('error', message) from meson setup."""
        if self.meson is None:
            self.skipTest('no meson: set MESON or provide python/wheels')
        headers = set()
        with open(path, encoding='utf-8') as f:
            for line in f:
                line = line.split('#', 1)[0]
                if '=' in line:
                    headers.add(line.split('=', 1)[0].strip())
        for h in headers:
            os.makedirs(os.path.join(d, os.path.dirname(h)), exist_ok=True)
            open(os.path.join(d, h), 'w').close()
        with open(os.path.join(d, 'meson.build'), 'w',
                  encoding='utf-8') as f:
            f.write("project('u80-manifest-grammar')\n"
                    "keyval = import('keyval')\n" + self.block + ECHO)
        r = subprocess.run(self.meson + ['setup', os.path.join(d, 'build'),
                                         d],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, cwd=d)
        if r.returncode:
            errs = [l for l in r.stdout.splitlines()
                    if 'ERROR' in l or 'error' in l]
            return 'error', '\n'.join(errs) or r.stdout
        return 'ok', {tuple(l.split('PXDGEN-ENTRY ', 1)[1].split('|'))
                      for l in r.stdout.splitlines() if 'PXDGEN-ENTRY ' in l}

    def check(self, name, lines, expect):
        d, path = self.manifest(lines)
        py = self.python(path)
        ms = self.meson_setup(d, path)
        if not isinstance(expect, dict):
            expect = {'python': expect, 'meson': expect}
        if os.environ.get('PXDGEN_VERBOSE'):
            print(f'  {name}: ' + '; '.join(
                f'{s} ' + (st if st == 'ok' else
                           'rejects: ' + out.strip().splitlines()[-1])
                for s, (st, out) in (('python', py), ('meson', ms))),
                file=sys.stderr)
        for side, (status, out) in (('python', py), ('meson', ms)):
            want = expect[side]
            with self.subTest(case=name, side=side):
                if want is None:
                    self.assertEqual(status, 'ok', f'{name}: {out}')
                else:
                    self.assertEqual(status, 'error',
                                     f'{name}: accepted {out}')
                    self.assertEqual(reason(out, want), want)
        if py[0] == ms[0] == 'ok':
            with self.subTest(case=name, side='entries'):
                self.assertEqual(py[1], ms[1])

    def test_meson_block_found(self):
        self.assertIn('common', self.classes)
        self.assertIn('system', self.classes)
        self.assertEqual(sorted(self.gen.FLAGS), ['defines'])

    def test_cases(self):
        for name, lines, expect in CASES:
            self.check(name, lines, expect)

    def test_duplicate_key(self):
        # Known divergence: keyval.load() keeps the last value of a
        # repeated header, parse_manifest() keeps every line.  Both
        # accept; pxdgen-gen.py then generates the header twice.
        d, path = self.manifest(['include/a.h=common',
                                 'include/a.h=system,defines'])
        py = self.python(path)
        ms = self.meson_setup(d, path)
        self.assertEqual((py[0], ms[0]), ('ok', 'ok'), (py, ms))
        self.assertEqual(py[1] - ms[1], {('include/a.h', 'common', '')})
        self.assertEqual(ms[1] - py[1], set())

    def test_known_divergences(self):
        for name, lines, expect in DIVERGENT:
            self.check(name, lines, expect)


if __name__ == '__main__':
    unittest.main()
