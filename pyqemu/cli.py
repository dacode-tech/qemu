# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.cli: the thin ``pyqemu <target.py> [args]`` launcher (U445, D82).

A launcher process sets the environment a target Python script needs to
instantiate machines through the high-level API (`pyqemu.board`), then
runs the script in this process.  It creates no machine and adds no
process semantics (D1, D23, D82): the script itself uses
``Machine.local`` for single-machine tests and ``Machine.spawn`` plus a
``Coordinator`` for multi-machine or real runs.

Invocation
----------

Run under the build tree's venv Python (``python3 -m pyqemu``), from the
source tree or with its root on PYTHONPATH; the generated ``./run``
wrapper supplies the venv::

    <build>/run python3 -m pyqemu <target.py> [args...]
    <build>/pyvenv/bin/python3 -m pyqemu [--build DIR] <target.py> [args...]

Launcher options come before the script and are ``--build DIR``,
``--target TARGET``, ``--gdb TRANSPORT``, ``--gdb-wait`` and ``--help``
(``--`` ends them); everything from ``<target.py>`` on is passed to the
script unchanged.

``--gdb tcp`` or ``--gdb unix`` sets the default gdb transport (D91 GD1)
of every machine the script makes without its own ``gdb=`` option:
``tcp`` a TCP endpoint on 127.0.0.1 with a kernel-chosen port, ``unix`` a
Unix socket in a new 0700 directory under ``PYQEMU_STATE_DIR``; each
machine gets its own, reported by ``Machine.gdb`` /
``SpawnedMachine.gdb``.  ``--gdb-wait`` also keeps those machines
stopped until a debugger continues them.  A ``gdb=`` given to
``Machine.local``/``Machine.spawn`` (``gdb=False`` included) wins.  The
endpoint is unauthenticated and equivalent to the QEMU monitor; see
``pyqemu.board.GdbEndpoint``.  QEMU refuses a gdb stub on a machine
without a CPU, so a CPU-less pyqemu machine of such a script must pass
``gdb=False`` (the strict rule, not auto-skipped).  A spawned child
launched with ``gdb=False`` can start its stub later with
``SpawnedMachine.start_gdb()``.  The raw-QEMU host uplink child of
``pyqemu.link.uplink`` (``-M none``, no CPU) is not a pyqemu `Machine`
and does not read ``PYQEMU_GDB``, so it is unaffected.

Environment
-----------

The launcher resolves the configured build tree (``meson-info``) from,
in order, ``PYQEMU_BUILD``, ``PYQEMU_PKGDIR``'s parent, the build pyvenv
(``sys.prefix``), ``MESON_BUILD_ROOT``, or the working directory and its
parents.  It resolves the extension target from ``--target``,
``PYQEMU_TARGET``, or the only ``qemu._qemu_<target>`` extension built in
``<build>/pyqemu/qemu``.  It then sets, for the target script and for
the coordinator's spawned children:

- ``PYTHONPATH``: ``<build>/pyqemu`` (the extension namespace portion)
  and this package's source tree, before the inherited value;
- ``PYQEMU_BUILD``: the build tree, and ``PYQEMU_PKGDIR``:
  ``<build>/pyqemu``;
- ``PYQEMU_TARGET``: the target name (e.g. ``arm``), and
  ``PYQEMU_MODULE``: the extension module ``qemu._qemu_<target>``;
- ``PYQEMU_STATE_DIR``: the catalogue's per-user state root
  (`pyqemu.catalogue.user_state_root`: ``$XDG_STATE_HOME/qemu`` when
  absolute, else ``~/.local/state/qemu``), created if missing;
- ``PYQEMU_LINK_GENDIR``: the build tree, where the generated link
  schema lives (D33);
- with ``--gdb``/``--gdb-wait``: ``PYQEMU_GDB`` (``tcp`` or ``unix``)
  and ``PYQEMU_GDB_WAIT`` (``1``), the default gdb endpoint that
  ``pyqemu.board`` reads (``pyqemu.board.gdb_default``); without the
  flags an inherited value is kept.

``PYQEMU_LOG_LEVEL`` (DEBUG, INFO, WARNING, ERROR or CRITICAL) configures
the root logger to stderr before the script runs; unset leaves logging
untouched.  The launcher does not redirect or reconfigure the terminal:
the script runs on the launcher's main thread with stdin, stdout and
stderr attached.  D80 console/chardev setup (pty, socket or file chardev
and terminal attachment) is the target script's job, not the launcher's.

Execution
---------

The script is run in this process in a fresh ``__main__`` module, like
``python <target.py>``: ``__name__ == '__main__'``, ``sys.argv`` is
``[<target.py>, *args]`` (argv[0] as given), ``__file__`` is the
absolute script path and the script's directory is first on
``sys.path``.  In-process execution adds no process boundary: the
launcher process exists only to run the script, starts no thread and
leaves the main thread, signals and the glib log handler to the
extension, as D23's in-process single-machine condition requires; the
script itself chooses `Machine.local` or `Machine.spawn`.  A script that
returns normally exits 0; its ``SystemExit`` value is the exit code
(``sys.exit("message")`` prints the message to stderr and exits 1); any
other exception propagates and exits 1 with its traceback.  Launcher
errors (usage, missing script, build tree or target extension, bad log
level) print ``pyqemu: error: ...`` to stderr and exit 2.
"""

from __future__ import annotations

import importlib.machinery
import logging
import os
import re
import sys
import tokenize
import types
from pathlib import Path
from typing import Mapping, Sequence

from .catalogue import user_state_root

__all__ = (
    'EXIT_USAGE', 'LauncherError', 'USAGE', 'built_targets',
    'configure_logging', 'find_build', 'launcher_env', 'main',
    'resolve_target', 'run_script',
)

EXIT_USAGE = 2

BUILD_ENV = 'PYQEMU_BUILD'
PKGDIR_ENV = 'PYQEMU_PKGDIR'
TARGET_ENV = 'PYQEMU_TARGET'
MODULE_ENV = 'PYQEMU_MODULE'
STATE_ENV = 'PYQEMU_STATE_DIR'
GENDIR_ENV = 'PYQEMU_LINK_GENDIR'
LOG_LEVEL_ENV = 'PYQEMU_LOG_LEVEL'
# D91 GD1: the default gdb transport (pyqemu.board.gdb_default reads
# them; the names are repeated there so that pyqemu.board does not
# import the launcher)
GDB_ENV = 'PYQEMU_GDB'
GDB_WAIT_ENV = 'PYQEMU_GDB_WAIT'
GDB_TRANSPORTS = ('tcp', 'unix')

_TARGET_RE = re.compile(r'[a-z0-9_]+')
_LOG_LEVELS = ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')

SHORT_USAGE = \
    'usage: pyqemu [--build DIR] [--target TARGET] [--gdb {tcp,unix}] ' \
    '[--gdb-wait] <target.py> [args...]'

USAGE = f"""\
{SHORT_USAGE}

Run a pyqemu target script with the build tree's environment.

options:
  --build DIR     the configured QEMU build tree (default: {BUILD_ENV},
                  {PKGDIR_ENV}'s parent, the build pyvenv, or
                  MESON_BUILD_ROOT)
  --target NAME   the extension target, e.g. arm (default: {TARGET_ENV},
                  or the only qemu._qemu_<target> extension built)
  --gdb TRANSPORT give every machine without gdb= a gdb endpoint of its
                  own: tcp (127.0.0.1, a free port) or unix (a socket
                  in a 0700 directory); sets {GDB_ENV}.  Unauthenticated:
                  equivalent to the QEMU monitor
  --gdb-wait      with --gdb: keep those machines stopped until the
                  debugger continues them; sets {GDB_WAIT_ENV}=1
  -h, --help      show this help and exit

Arguments from <target.py> on are passed to the script unchanged.
The script sees {BUILD_ENV}, {PKGDIR_ENV}, {TARGET_ENV},
{MODULE_ENV}, {STATE_ENV} and {GENDIR_ENV}, and
PYTHONPATH with <build>/pyqemu and the pyqemu source tree.
{LOG_LEVEL_ENV} sets the root log level (DEBUG..CRITICAL).
"""


class LauncherError(Exception):
    """The launcher could not set up the environment or the script."""


def _configured_build(path: str | os.PathLike[str], source: str) -> Path:
    """Return ``path`` as a configured build tree, or raise LauncherError."""
    candidate = Path(path).expanduser()
    if not candidate.is_dir() or not (candidate / 'meson-info').is_dir():
        raise LauncherError(
            f'{source} {os.fspath(path)!r} is not a configured QEMU build '
            'tree (no meson-info)')
    return candidate.resolve()


def find_build(env: Mapping[str, str] | None = None) -> Path:
    """
    Locate the configured QEMU build tree: ``PYQEMU_BUILD``,
    ``PYQEMU_PKGDIR``'s parent, the build pyvenv (when ``sys.prefix`` is
    ``<build>/pyvenv``), ``MESON_BUILD_ROOT``, or the working directory
    and its parents, whichever has ``meson-info``.  An explicit variable
    naming a non-build tree is an error, not skipped.
    """
    env = os.environ if env is None else env
    if env.get(BUILD_ENV):
        return _configured_build(env[BUILD_ENV], BUILD_ENV)
    if env.get(PKGDIR_ENV):
        pkgdir = Path(env[PKGDIR_ENV]).expanduser()
        return _configured_build(pkgdir.parent, PKGDIR_ENV)
    prefix = Path(sys.prefix)
    if prefix.name == 'pyvenv' and \
            (prefix.parent / 'meson-info').is_dir():
        return prefix.parent.resolve()
    if env.get('MESON_BUILD_ROOT'):
        return _configured_build(env['MESON_BUILD_ROOT'],
                                 'MESON_BUILD_ROOT')
    cwd = Path.cwd()
    for candidate in (cwd, *cwd.parents):
        if (candidate / 'meson-info').is_dir():
            return candidate.resolve()
    raise LauncherError(
        'cannot find the configured QEMU build tree (no meson-info); '
        'run under the build pyvenv or in the build tree, or pass '
        f'--build DIR / set {BUILD_ENV}')


def built_targets(build: Path | str) -> list[str]:
    """The extension targets built in ``<build>/pyqemu/qemu`` (sorted)."""
    qemu_dir = Path(build) / 'pyqemu' / 'qemu'
    try:
        entries = list(qemu_dir.iterdir())
    except OSError:
        return []
    targets = set()
    for entry in entries:
        if not entry.is_file() or not entry.name.startswith('_qemu_'):
            continue
        # e.g. _qemu_arm, _qemu_arm.so or _qemu_arm.cpython-314-...so
        target = entry.name[len('_qemu_'):].split('.', 1)[0]
        if _TARGET_RE.fullmatch(target):
            targets.add(target)
    return sorted(targets)


def resolve_target(build: Path | str, requested: str | None = None,
                   env: Mapping[str, str] | None = None) -> str:
    """
    Pick the extension target: ``requested`` (``--target``), else
    ``PYQEMU_TARGET``, else the only extension built in the tree.
    Raises LauncherError when the target is invalid, not built, or
    ambiguous.
    """
    env = os.environ if env is None else env
    qemu_dir = Path(build) / 'pyqemu' / 'qemu'
    targets = built_targets(build)
    target = requested if requested is not None else env.get(TARGET_ENV)
    if target is None or target == '':
        if len(targets) == 1:
            return targets[0]
        if not targets:
            raise LauncherError(
                f'no qemu._qemu_<target> extension is built in {qemu_dir}; '
                'build one with "ninja pyqemu-<target>-softmmu"')
        raise LauncherError(
            'several extensions are built (' + ', '.join(targets) +
            '); choose one with --target or ' + TARGET_ENV)
    if not _TARGET_RE.fullmatch(target):
        raise LauncherError(
            f'invalid target {target!r}; expected a name like "arm"')
    if target not in targets:
        have = ', '.join(targets) if targets else 'none'
        raise LauncherError(
            f'target {target!r} is not built in {qemu_dir} (built: '
            f'{have}); build it with "ninja pyqemu-{target}-softmmu"')
    return target


def launcher_env(build: Path | str, target: str,
                 env: Mapping[str, str] | None = None, *,
                 gdb: str | None = None,
                 gdb_wait: bool = False) -> dict[str, str]:
    """
    Return the environment for a target script: a copy of ``env`` with
    the extension and source tree prepended to PYTHONPATH and the
    launcher's ``PYQEMU_*`` variables set (module doc).  ``PYQEMU_STATE_DIR``
    is the catalogue's `user_state_root` for ``env``.  ``gdb`` (``tcp``
    or ``unix``) and ``gdb_wait`` set ``PYQEMU_GDB`` and
    ``PYQEMU_GDB_WAIT``, the default gdb endpoint (D91 GD1); None and
    False keep what ``env`` has.
    """
    if gdb is not None and gdb not in GDB_TRANSPORTS:
        raise LauncherError(f'--gdb {gdb!r}: expected one of '
                            f'{", ".join(GDB_TRANSPORTS)}')
    resolved = Path(build).expanduser().resolve()
    base = dict(os.environ if env is None else env)
    pkgdir = str(resolved / 'pyqemu')
    source_root = str(Path(__file__).resolve().parent.parent)
    paths = [pkgdir, source_root]
    existing = base.get('PYTHONPATH')
    if existing:
        paths.append(existing)
    base['PYTHONPATH'] = os.pathsep.join(paths)
    base[BUILD_ENV] = str(resolved)
    base[PKGDIR_ENV] = pkgdir
    base[TARGET_ENV] = target
    base[MODULE_ENV] = f'qemu._qemu_{target}'
    base[GENDIR_ENV] = str(resolved)
    base[STATE_ENV] = str(user_state_root(base))
    if gdb is not None:
        base[GDB_ENV] = gdb
    if gdb_wait:
        base[GDB_WAIT_ENV] = '1'
    return base


def configure_logging(env: Mapping[str, str] | None = None) -> None:
    """
    Configure the root logger on stderr from ``PYQEMU_LOG_LEVEL``; an
    unset or empty value leaves logging untouched.
    """
    env = os.environ if env is None else env
    name = env.get(LOG_LEVEL_ENV)
    if not name:
        return
    level = name.upper()
    if level not in _LOG_LEVELS:
        raise LauncherError(
            f'{LOG_LEVEL_ENV}={name!r} is not a log level; expected one '
            'of ' + ', '.join(_LOG_LEVELS))
    logging.basicConfig(level=getattr(logging, level), stream=sys.stderr,
                        format='%(levelname)s:%(name)s:%(message)s')


def _check_script(script: str) -> Path:
    target = Path(script)
    if not target.exists():
        raise LauncherError(f'target script {script!r} does not exist')
    if not target.is_file():
        raise LauncherError(f'target script {script!r} is not a file')
    return target


def _apply_environment(build: Path, target: str, gdb: str | None = None,
                       gdb_wait: bool = False) -> None:
    new_env = launcher_env(build, target, gdb=gdb, gdb_wait=gdb_wait)
    state = Path(new_env[STATE_ENV])
    try:
        state.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LauncherError(
            f'cannot create state directory {state}: {exc}') from exc
    os.environ.update(new_env)
    source_root = str(Path(__file__).resolve().parent.parent)
    for path in (source_root, str(build / 'pyqemu')):
        while path in sys.path:
            sys.path.remove(path)
        sys.path.insert(0, path)
    configure_logging(os.environ)


def run_script(script: str, args: Sequence[str] = ()) -> int:
    """
    Run target ``script`` with ``args`` as ``python script args...``:
    set ``sys.argv`` (argv[0] as given), put the script's directory
    first on ``sys.path``, execute the script in a fresh ``__main__``
    module with an absolute ``__file__`` and return its exit code.  A
    ``SystemExit`` is normalized as the Python interpreter does; any
    other exception propagates.
    """
    _check_script(script)
    script_path = os.path.abspath(script)
    script_dir = os.path.dirname(script_path)
    with tokenize.open(script_path) as source_file:
        source = source_file.read()
    code = compile(source, script_path, 'exec')
    sys.argv = [script, *args]
    sys.path.insert(0, script_dir)
    module = types.ModuleType('__main__')
    module.__file__ = script_path
    module.__cached__ = None
    module.__loader__ = importlib.machinery.SourceFileLoader(
        '__main__', script_path)
    module.__package__ = None
    module.__spec__ = None
    sys.modules['__main__'] = module
    try:
        exec(code, module.__dict__)
    except SystemExit as exc:
        code_obj = exc.code
        if code_obj is None:
            return 0
        if isinstance(code_obj, int):
            return code_obj
        print(code_obj, file=sys.stderr)
        return 1
    return 0


def _parse_args(argv: Sequence[str]) -> \
        tuple[str, list[str], str | None, str | None, str | None,
              bool] | None:
    """
    Parse the launcher options up to the target script.  Returns None
    for ``--help``; else (script, script args, --build, --target,
    --gdb, --gdb-wait).  Everything after the script path is returned as
    the script's arguments unchanged.
    """
    rest = list(argv)
    build = target = gdb = None
    gdb_wait = False
    while rest:
        arg = rest[0]
        if arg in ('-h', '--help'):
            return None
        if arg == '--':
            rest = rest[1:]
            break
        if arg == '--gdb-wait':
            gdb_wait = True
            rest = rest[1:]
            continue
        if arg in ('--build', '--target', '--gdb') or \
                arg.startswith(('--build=', '--target=', '--gdb=')):
            if '=' in arg:
                name, value = arg.split('=', 1)
                rest = rest[1:]
            else:
                name = arg
                if len(rest) < 2:
                    raise LauncherError(f'{name} requires a value')
                value, rest = rest[1], rest[2:]
            if not value:
                raise LauncherError(f'{name} requires a value')
            if name == '--build':
                build = value
            elif name == '--gdb':
                if value not in GDB_TRANSPORTS:
                    raise LauncherError(
                        f'--gdb {value!r}: expected one of '
                        f'{", ".join(GDB_TRANSPORTS)}')
                gdb = value
            else:
                target = value
            continue
        if arg.startswith('-'):
            raise LauncherError(
                f'unknown option {arg!r}; launcher options must come '
                'before the target script')
        break
    if not rest:
        raise LauncherError('missing target script\n' + SHORT_USAGE)
    if gdb_wait and gdb is None:
        raise LauncherError('--gdb-wait needs --gdb tcp or --gdb unix')
    return rest[0], rest[1:], build, target, gdb, gdb_wait


def main(argv: Sequence[str] | None = None) -> int:
    """
    The launcher CLI entry point (``python -m pyqemu``): parse the
    launcher options, resolve the build and target, set the environment
    and run the target script.  Returns the exit code.
    """
    raw = sys.argv[1:] if argv is None else list(argv)
    try:
        parsed = _parse_args(raw)
        if parsed is None:
            sys.stdout.write(USAGE)
            return 0
        script, script_args, build_opt, target_opt, gdb, gdb_wait = parsed
        _check_script(script)
        if build_opt is not None:
            build = _configured_build(build_opt, '--build')
        else:
            build = find_build()
        target = resolve_target(build, target_opt)
        _apply_environment(build, target, gdb, gdb_wait)
        return run_script(script, script_args)
    except LauncherError as exc:
        print(f'pyqemu: error: {exc}', file=sys.stderr)
        return EXIT_USAGE
