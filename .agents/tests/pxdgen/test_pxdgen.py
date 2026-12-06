# Local harness code (qemu:U7); not QEMU source and not pxdgen code.
"""pytest entry point: python3 -m pytest .agents/tests/pxdgen -q

One test per (fixture, check) plus one per suite check (pins, class
manifest).  Expected failures (manifest 'xfail' / check 'xfail') are
reported as xfail; an expected failure that passes is a hard failure so
the marker is removed together with the U8 fix.  pytest is optional: the
same checks run through 'python3 .agents/tests/pxdgen/run.py'.
"""
import importlib.util
import os
import sys

sys.dont_write_bytecode = True

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'harness'))
import core  # noqa: E402

_spec = importlib.util.spec_from_file_location('pxdgen_fixture_run',
                                               os.path.join(HERE, 'run.py'))
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)

CFG = core.Config()
FILTER = os.environ.get('PXDGEN_FILTER', '')
FIXTURES = [f for f in CFG.manifest['fixtures'] if FILTER in f['id']]
PARAMS = [(fx, n) for fx in FIXTURES for n in core.check_names(fx)]
_cache = {}
_suite = []


def _results(fx):
    if fx['id'] not in _cache:
        _, res = core.run_fixture(CFG, fx)
        _cache[fx['id']] = core.classify(fx, res)
    return _cache[fx['id']]


def _suite_rows():
    if not _suite:
        _suite.extend(runner.suite_checks(CFG))
    return _suite


@pytest.mark.parametrize('name', ['pins:toolchain', 'pins:inputs',
                                  'manifest'])
def test_suite(name):
    rows = [r for r in _suite_rows() if r[0].startswith(name)]
    assert rows, f'no suite check {name}'
    bad = [f'{r[0]}: {r[2]}' for r in rows if r[1] != 'PASS']
    assert not bad, '; '.join(bad)


@pytest.mark.parametrize('fx,name', PARAMS,
                         ids=[f"{f['id']}::{n}" for f, n in PARAMS])
def test_fixture(fx, name):
    status, defect, detail = _results(fx)[name]
    if status == 'XFAIL':
        pytest.xfail(f'{defect}: {detail}')
    if status == 'SKIP':
        pytest.skip(detail)
    assert status == 'PASS', f'{status} [{defect}] {detail}'
