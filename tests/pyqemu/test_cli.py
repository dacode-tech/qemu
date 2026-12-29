#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The pyqemu launcher CLI (U445, D82): ``python -m pyqemu
# [--build DIR] [--target TARGET] <target.py> [args...]``.
#
# Pure-Python cases (always run) build a fake build tree with a fake
# qemu._qemu_<target> module and check environment setup, target and
# build discovery, argument passing (sys.argv unchanged after the
# script), __name__/__file__/sibling imports, exit codes (success,
# SystemExit values, a script exception, missing file), launcher errors
# and the logging hook.  The machine case (with --pkgdir/--module, or
# PYQEMU_PKGDIR/PYQEMU_MODULE) runs a target script through the real
# build pyvenv and extension, builds and closes a pyqemu-board machine
# with Machine.local and checks that no sanitizer reported an error.
#
# Usage: test_cli.py [--pkgdir <build>/pyqemu] [--module qemu._qemu_<t>]
# Without --pkgdir (or PYQEMU_PKGDIR) the machine case is skipped.

import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import traceback
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCDIR = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCDIR, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for path in (WHEEL, os.path.join(SRCDIR, 'python'), SRCDIR):
    if path not in sys.path:
        sys.path.insert(0, path)

# pylint: disable=wrong-import-position
import pyqemu.cli as cli  # noqa: E402

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TARGET = MODULE.split('_qemu_', 1)[-1]

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
LAUNCHER_ENV = (
    'PYQEMU_BUILD', 'PYQEMU_PKGDIR', 'PYQEMU_TARGET', 'PYQEMU_MODULE',
    'PYQEMU_STATE_DIR', 'PYQEMU_LINK_GENDIR', 'PYQEMU_LOG_LEVEL',
)


def clean_env(**extra):
    """A launcher environment without inherited launcher variables."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('PYQEMU_') and k != 'MESON_BUILD_ROOT'}
    paths = [SRCDIR, os.path.join(SRCDIR, 'python'), WHEEL]
    if env.get('PYTHONPATH'):
        paths.append(env['PYTHONPATH'])
    env['PYTHONPATH'] = os.pathsep.join(paths)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['XDG_STATE_HOME'] = extra.pop('XDG_STATE_HOME', '')
    if not env['XDG_STATE_HOME']:
        del env['XDG_STATE_HOME']
    env.update(extra)
    return env


def run_launcher(args, env=None, cwd=None, timeout=120):
    """Run the launcher in a fresh interpreter and return the result."""
    return subprocess.run(
        [sys.executable, '-m', 'pyqemu', *args],
        env=env if env is not None else clean_env(),
        cwd=cwd if cwd is not None else SRCDIR,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        timeout=timeout, check=False)


def make_build(root, targets=('arm',), configured=True):
    """A fake build tree with a fake qemu._qemu_<target> module each."""
    build = Path(root) / 'build'
    qemu_dir = build / 'pyqemu' / 'qemu'
    qemu_dir.mkdir(parents=True)
    if configured:
        (build / 'meson-info').mkdir()
    for target in targets:
        (qemu_dir / f'_qemu_{target}.py').write_text(
            f'MARKER = {target!r}\n', encoding='utf-8')
    return build


def write_script(path, source):
    """Write a target script and return its path string."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source), encoding='utf-8')
    return str(path)


def test_help():
    with tempfile.TemporaryDirectory(prefix='pyqemu-cli-') as tmp:
        proc = run_launcher(['--help'], env=clean_env(
            XDG_STATE_HOME=str(Path(tmp) / 'state')))
        assert proc.returncode == 0, proc
        assert proc.stdout.startswith('usage: pyqemu'), proc
        assert '--build' in proc.stdout and '--target' in proc.stdout
        assert proc.stderr == '', proc.stderr


def test_env_args_and_imports():
    # --build and auto-target; the script sees the launcher environment,
    # its own directory on sys.path, the extension namespace portion and
    # __main__ semantics; options after the script are its arguments.
    with tempfile.TemporaryDirectory(prefix='pyqemu-cli-') as tmp:
        root = Path(tmp)
        build = make_build(root)
        scripts = root / 'scripts'
        scripts.mkdir(parents=True)
        (scripts / 'sibling.py').write_text("SIBLING = 'ok'\n",
                                            encoding='utf-8')
        script = write_script(scripts / 'target.py', """
            import json, os, sys
            import sibling
            import qemu._qemu_arm as ext
            print(json.dumps({
                'name': __name__,
                'file': __file__,
                'argv': sys.argv,
                'sibling': sibling.SIBLING,
                'marker': ext.MARKER,
                'build': os.environ.get('PYQEMU_BUILD'),
                'pkgdir': os.environ.get('PYQEMU_PKGDIR'),
                'target': os.environ.get('PYQEMU_TARGET'),
                'module': os.environ.get('PYQEMU_MODULE'),
                'state': os.environ.get('PYQEMU_STATE_DIR'),
                'gendir': os.environ.get('PYQEMU_LINK_GENDIR'),
                'pythonpath': os.environ.get('PYTHONPATH'),
                'sys_path0': sys.path[0],
            }))
        """)
        state_home = root / 'state'
        env = clean_env(XDG_STATE_HOME=str(state_home))
        inherited = env['PYTHONPATH']
        proc = run_launcher(
            ['--build', str(build), script, '--target', 'other',
             'two words', '-h'],
            env=env)
        assert proc.returncode == 0, (proc.returncode, proc.stderr)
        assert proc.stderr == '', proc.stderr
        out = json.loads(proc.stdout.splitlines()[-1])
        resolved_build = str(build.resolve())
        assert out['name'] == '__main__', out
        assert out['file'] == script, out
        assert out['argv'] == [script, '--target', 'other',
                               'two words', '-h'], out
        assert out['sibling'] == 'ok', out
        assert out['marker'] == 'arm', out
        assert out['build'] == resolved_build, out
        assert out['pkgdir'] == os.path.join(resolved_build, 'pyqemu'), out
        assert out['target'] == 'arm', out
        assert out['module'] == 'qemu._qemu_arm', out
        assert out['gendir'] == resolved_build, out
        assert out['state'] == str(state_home / 'qemu'), out
        assert (state_home / 'qemu').is_dir()
        assert out['sys_path0'] == str(scripts.resolve()), out
        assert out['pythonpath'] == os.pathsep.join([
            os.path.join(resolved_build, 'pyqemu'),
            str(Path(SRCDIR).resolve()), inherited
        ]), out
        # and -- ends the launcher options
        proc = run_launcher(
            ['--build', str(build), '--target', 'arm', '--', script,
             'last'], env=env)
        assert proc.returncode == 0, (proc.returncode, proc.stderr)
        out = json.loads(proc.stdout.splitlines()[-1])
        assert out['argv'] == [script, 'last'], out


def test_relative_script_path():
    # like "python sub/t.py": argv[0] is the path as given, __file__ is
    # absolute and the script's directory is first on sys.path
    with tempfile.TemporaryDirectory(prefix='pyqemu-cli-') as tmp:
        root = Path(tmp)
        build = make_build(root)
        script = write_script(root / 'sub' / 't.py', """
            import json, sys
            print(json.dumps({'file': __file__,
                              'argv0': sys.argv[0],
                              'path0': sys.path[0]}))
        """)
        proc = run_launcher(
            ['--build', str(build), 'sub/t.py', 'x'],
            env=clean_env(XDG_STATE_HOME=str(root / 'state')), cwd=root)
        assert proc.returncode == 0, (proc.returncode, proc.stderr)
        out = json.loads(proc.stdout.splitlines()[-1])
        assert out['argv0'] == 'sub/t.py', out
        assert out['file'] == os.path.abspath(script), out
        assert out['path0'] == os.path.dirname(os.path.abspath(script)), out


def test_state_home_fallback():
    with tempfile.TemporaryDirectory(prefix='pyqemu-cli-') as tmp:
        root = Path(tmp)
        build = make_build(root)
        script = write_script(root / 'target.py', """
            import os
            print(os.environ['PYQEMU_STATE_DIR'])
        """)
        home = root / 'home'
        env = clean_env(HOME=str(home))
        env.pop('XDG_STATE_HOME', None)
        proc = run_launcher(['--build', str(build), script], env=env)
        assert proc.returncode == 0, (proc.returncode, proc.stderr)
        state = home / '.local' / 'state' / 'qemu'
        assert proc.stdout.strip() == str(state), proc.stdout
        assert state.is_dir()


def test_build_and_target_discovery():
    with tempfile.TemporaryDirectory(prefix='pyqemu-cli-') as tmp:
        root = Path(tmp)
        build = make_build(root)
        script = write_script(root / 'target.py', """
            import os
            print(os.environ['PYQEMU_BUILD'], os.environ['PYQEMU_TARGET'])
        """)
        state = str(root / 'state')
        want = f'{build.resolve()} arm'
        for name, env_extra in (
                ('PYQEMU_BUILD', {'PYQEMU_BUILD': str(build)}),
                ('PYQEMU_PKGDIR', {
                    'PYQEMU_PKGDIR': str(build / 'pyqemu')}),
                ('PYQEMU_TARGET', {
                    'PYQEMU_BUILD': str(build),
                    'PYQEMU_TARGET': 'arm'})):
            proc = run_launcher(
                [script], env=clean_env(
                    XDG_STATE_HOME=state, **env_extra))
            assert proc.returncode == 0, (name, proc.stderr)
            assert proc.stdout.strip() == want, (name, proc.stdout)

        # the pure helpers: sys.prefix = <build>/pyvenv, MESON_BUILD_ROOT,
        # and the working directory and its parents
        venv = build / 'pyvenv'
        with mock.patch.object(cli.sys, 'prefix', str(venv)):
            assert cli.find_build({}) == build.resolve()
        work = build / 'below' / 'deeper'
        work.mkdir(parents=True)
        with mock.patch.object(cli.sys, 'prefix', '/nonexistent'), \
                contextlib.chdir(work):
            assert cli.find_build({'MESON_BUILD_ROOT': str(build)}) == \
                build.resolve()
            assert cli.find_build({}) == build.resolve()
            try:
                cli.find_build({'PYQEMU_BUILD': str(root / 'nope')})
            except cli.LauncherError as exc:
                assert 'PYQEMU_BUILD' in str(exc)
            else:
                raise AssertionError('an invalid PYQEMU_BUILD was accepted')

        # two targets: ambiguous without --target, selected with it or
        # with PYQEMU_TARGET; an unbuilt target is a useful error
        multi = make_build(root / 'multi', targets=('arm', 'aarch64'))
        proc = run_launcher(
            [script], env=clean_env(XDG_STATE_HOME=state,
                                    PYQEMU_BUILD=str(multi)))
        assert proc.returncode == 2, proc
        assert 'several extensions are built' in proc.stderr, proc.stderr
        assert 'aarch64, arm' in proc.stderr, proc.stderr
        for args, extra, want_target in (
                (['--target', 'aarch64'], {}, 'aarch64'),
                ([], {'PYQEMU_TARGET': 'aarch64'}, 'aarch64'),
                (['--target=aarch64'], {}, 'aarch64')):
            proc = run_launcher(
                [*args, script], env=clean_env(
                    XDG_STATE_HOME=state, PYQEMU_BUILD=str(multi), **extra))
            assert proc.returncode == 0, (args, proc.stderr)
            assert proc.stdout.strip() == \
                f'{multi.resolve()} {want_target}', proc.stdout
        proc = run_launcher(
            ['--target', 'riscv32', script],
            env=clean_env(XDG_STATE_HOME=state,
                          PYQEMU_BUILD=str(multi)))
        assert proc.returncode == 2, proc
        assert "target 'riscv32' is not built" in proc.stderr, proc.stderr
        assert 'ninja pyqemu-riscv32-softmmu' in proc.stderr, proc.stderr
        proc = run_launcher(
            ['--target', 'BAD!', script],
            env=clean_env(XDG_STATE_HOME=state,
                          PYQEMU_BUILD=str(multi)))
        assert proc.returncode == 2, proc
        assert 'invalid target' in proc.stderr, proc.stderr


def test_logging_hook():
    with tempfile.TemporaryDirectory(prefix='pyqemu-cli-') as tmp:
        root = Path(tmp)
        build = make_build(root)
        script = write_script(root / 'target.py', """
            import logging
            logging.getLogger('pyqemu.test').info('info-here')
        """)
        state = str(root / 'state')
        proc = run_launcher(
            ['--build', str(build), script],
            env=clean_env(XDG_STATE_HOME=state))
        assert proc.returncode == 0, proc.stderr
        assert 'info-here' not in proc.stderr, proc.stderr
        proc = run_launcher(
            ['--build', str(build), script],
            env=clean_env(XDG_STATE_HOME=state, PYQEMU_LOG_LEVEL='info'))
        assert proc.returncode == 0, proc.stderr
        assert 'INFO:pyqemu.test:info-here' in proc.stderr, proc.stderr
        proc = run_launcher(
            ['--build', str(build), script],
            env=clean_env(XDG_STATE_HOME=state,
                          PYQEMU_LOG_LEVEL='loud'))
        assert proc.returncode == 2, proc
        assert 'PYQEMU_LOG_LEVEL' in proc.stderr, proc.stderr


def test_exit_codes():
    with tempfile.TemporaryDirectory(prefix='pyqemu-cli-') as tmp:
        root = Path(tmp)
        build = make_build(root)
        state = str(root / 'state')
        env = clean_env(XDG_STATE_HOME=state)

        def run(body):
            script = write_script(root / 'target.py', body)
            return run_launcher(['--build', str(build), script], env=env)

        proc = run('pass\n')
        assert proc.returncode == 0, proc
        proc = run('import sys; sys.exit()\n')
        assert proc.returncode == 0, proc
        proc = run('import sys; sys.exit(7)\n')
        assert proc.returncode == 7, proc
        proc = run("import sys; sys.exit('bye now')\n")
        assert proc.returncode == 1, proc
        assert 'bye now' in proc.stderr, proc.stderr
        assert 'pyqemu: error' not in proc.stderr, proc.stderr
        proc = run("raise ValueError('kaboom')\n")
        assert proc.returncode == 1, proc
        assert 'Traceback' in proc.stderr, proc.stderr
        assert 'ValueError: kaboom' in proc.stderr, proc.stderr
        assert 'target.py' in proc.stderr, proc.stderr
        assert 'pyqemu: error' not in proc.stderr, proc.stderr


def test_launcher_errors():
    with tempfile.TemporaryDirectory(prefix='pyqemu-cli-') as tmp:
        root = Path(tmp)
        build = make_build(root)
        state = str(root / 'state')
        env = clean_env(XDG_STATE_HOME=state)
        script = write_script(root / 'target.py', 'pass\n')

        for args, needle in (
                ([], 'missing target script'),
                ([str(root / 'nonexistent.py')], 'does not exist'),
                ([str(root)], 'is not a file'),
                (['--nope', script], 'unknown option'),
                (['--build'], 'requires a value'),
                (['--build', str(root / 'nope'), script],
                 'not a configured QEMU build tree'),
                (['--target'], 'requires a value')):
            proc = run_launcher(args, env=env)
            assert proc.returncode == 2, (args, proc.returncode, proc.stderr)
            assert 'pyqemu: error:' in proc.stderr, (args, proc.stderr)
            assert needle in proc.stderr, (args, proc.stderr)
            assert 'Traceback' not in proc.stderr, (args, proc.stderr)

        # a missing extension tree is a useful error
        empty = root / 'empty'
        (empty / 'meson-info').mkdir(parents=True)
        (empty / 'pyqemu' / 'qemu').mkdir(parents=True)
        proc = run_launcher(['--build', str(empty), script], env=env)
        assert proc.returncode == 2, proc
        assert 'no qemu._qemu_<target> extension' in proc.stderr, proc.stderr
        assert 'ninja pyqemu-<target>-softmmu' in proc.stderr, proc.stderr


def test_machine_module():
    # The real path: the build pyvenv and extension, the build resolved
    # from sys.prefix (the build pyvenv) and the target passed with
    # --target (a build may have several extensions built; the pure
    # tests cover auto-target selection and ambiguity); Machine.local
    # builds and closes a pyqemu-board.
    if not PKGDIR:
        raise AssertionError('run with --pkgdir or PYQEMU_PKGDIR')
    build = Path(PKGDIR).resolve().parent
    with tempfile.TemporaryDirectory(prefix='pyqemu-cli-') as tmp:
        root = Path(tmp)
        state_home = root / 'state'
        script = write_script(root / 'machine_target.py', f"""
            import json, os, sys
            from pyqemu.board import Machine

            target = {TARGET!r}

            def build(m):
                m.add_cpu('cortex-a15-arm-cpu')
                m.add_ram('sram', 0, 0x10000)

            with Machine.local(target, build) as m:
                out = {{
                    'name': __name__,
                    'arg': sys.argv[1],
                    'target': os.environ['PYQEMU_TARGET'],
                    'module': os.environ['PYQEMU_MODULE'],
                    'build': os.environ['PYQEMU_BUILD'],
                    'pkgdir': os.environ['PYQEMU_PKGDIR'],
                    'state': os.environ['PYQEMU_STATE_DIR'],
                    'gendir': os.environ['PYQEMU_LINK_GENDIR'],
                    'phase': m.phase,
                    'pc': m.cpus[0].pc,
                    'ext_loaded': ({MODULE!r} in sys.modules),
                }}
            print(json.dumps(out))
        """)
        env = clean_env(XDG_STATE_HOME=str(state_home))
        proc = run_launcher(['--target', TARGET, script, 'arg1'],
                            env=env, timeout=180)
        assert proc.returncode == 0, (proc.returncode, proc.stderr)
        assert not any(r in proc.stderr for r in SANITIZER_REPORTS), \
            proc.stderr
        assert 'pyqemu: error:' not in proc.stderr, proc.stderr
        out = json.loads(proc.stdout.splitlines()[-1])
        assert out == {
            'name': '__main__',
            'arg': 'arg1',
            'target': TARGET,
            'module': f'qemu._qemu_{TARGET}',
            'build': str(build),
            'pkgdir': str(Path(PKGDIR).resolve()),
            'state': str(state_home / 'qemu'),
            'gendir': str(build),
            'phase': 'ready',
            'pc': 0,
            'ext_loaded': True,
        }, out
        assert (state_home / 'qemu').is_dir()


def main():
    global PKGDIR, MODULE, TARGET  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    TARGET = MODULE.split('_qemu_', 1)[-1]
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if args.only and args.only not in name:
            continue
        if name == 'test_machine_module' and not PKGDIR:
            print(f'SKIP {name}: PYQEMU_PKGDIR is not set')
            continue
        try:
            fn()
            ran += 1
            print(f'PASS {name}')
        except Exception:  # pylint: disable=broad-except
            failed += 1
            print(f'FAIL {name}')
            traceback.print_exc()
    if failed:
        return 1
    return 0 if ran else 77


if __name__ == '__main__':
    sys.exit(main())
