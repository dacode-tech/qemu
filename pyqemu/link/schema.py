# SPDX-License-Identifier: GPL-2.0-or-later
"""
Loading of the generated link schema module.

The schema is ``pyqemu/link/link.proto``.  protoc compiles it into
``<gendir>/pyqemu/link/link_pb2.py``; that module is a build output
(D33, the D10 rule) and lives outside the source tree:

- the QEMU build generates it under ``<build>`` (pyqemu/link/meson.build),
  so ``<gendir>`` is the build directory;
- elsewhere, run ``protoc -I <srcdir> --python_out=<gendir>
  <srcdir>/pyqemu/link/link.proto`` and name ``<gendir>``.

`load` finds ``<gendir>`` from its argument, else from the environment
variable ``PYQEMU_LINK_GENDIR``, and imports the module as
``pyqemu.link.link_pb2`` by appending ``<gendir>/pyqemu/link`` to this
package's search path.  The module needs the Python ``protobuf``
runtime (the ``pyqemu`` group of pythondeps.toml).

The loaded module is process-wide, like any import and like protobuf's
default descriptor pool it registers into: it is immutable schema data,
not per-machine state.  Loading it again from a different ``<gendir>``
is refused.
"""

import importlib
import os
import sys
import threading
from types import ModuleType
from typing import Any, Dict, Optional

from .errors import SchemaUnavailable


ENV_GENDIR = 'PYQEMU_LINK_GENDIR'
MODULE = 'pyqemu.link.link_pb2'

_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {'module': None, 'dir': None}


def load(gendir: Optional[str] = None) -> ModuleType:
    """
    Import and return the generated schema module.

    :param gendir: the protoc ``--python_out`` directory; defaults to
        ``$PYQEMU_LINK_GENDIR``.  Ignored once a module is loaded from
        the same directory.
    :raise SchemaUnavailable: no directory is known, the generated file
        is missing, the protobuf runtime cannot import it, or a module
        from another directory is already loaded.
    """
    pkg_path = sys.modules[__package__].__path__
    with _LOCK:
        if gendir is None:
            gendir = os.environ.get(ENV_GENDIR)
        if _STATE['module'] is not None:
            if gendir is not None and \
               os.path.realpath(gendir) != _STATE['dir']:
                raise SchemaUnavailable(
                    f'{MODULE} is already loaded from {_STATE["dir"]}')
            loaded_module: ModuleType = _STATE['module']
            return loaded_module
        if gendir is None:
            raise SchemaUnavailable(
                f'no generated schema: pass gendir or set {ENV_GENDIR}')
        gendir = os.path.realpath(gendir)
        subdir = os.path.join(gendir, 'pyqemu', 'link')
        if not os.path.isfile(os.path.join(subdir, 'link_pb2.py')):
            raise SchemaUnavailable(
                f'{subdir}/link_pb2.py does not exist; generate it with '
                f'protoc from pyqemu/link/link.proto')
        if subdir not in pkg_path:
            pkg_path.append(subdir)
        try:
            module = importlib.import_module(MODULE)
        except ImportError as exc:
            raise SchemaUnavailable(
                f'cannot import {MODULE}: {exc} (needs the protobuf '
                f'runtime, the pyqemu group of pythondeps.toml)') from exc
        except Exception as exc:  # protobuf version checks raise others
            raise SchemaUnavailable(
                f'cannot import {MODULE}: {exc!r}') from exc
        _STATE['module'] = module
        _STATE['dir'] = gendir
        return module


def loaded() -> Optional[ModuleType]:
    """The loaded schema module, or None."""
    module: Optional[ModuleType] = _STATE['module']
    return module
