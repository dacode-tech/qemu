# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.catalogue: pinned SVD/DTS inputs, their hash checks and caches.

The OC4 resolve/hash/cache stage of the machine-definition pipeline
(.agents/knowledge/patterns/machine-definition-schema.md sections 3.3,
3.4, OC4, OC10, OC11; D9, D19, D22).  Pure Python standard library:
importing this module imports no extension and no QEMU code, and it
needs no new dependency.

Catalogue
---------

The catalogue is metadata only: no DTS or SVD byte is vendored into the
QEMU tree (D22).  It is a TOML file, by default
``pyqemu/machines/catalogue.toml`` next to this package::

    catalogue_version = 1

    [[inputs]]
    id = "stm32f405-svd"        # [a-z0-9][a-z0-9._-]*, unique
    kind = "svd"                # "svd" | "dts" | "overlay"
    url = "https://..."         # pinned URL: http, https or file
    revision = "<commit or tag>"
    sha256 = "<64 lowercase hex>"
    size = 2164865              # bytes, > 0
    licence = "..."             # per-file record (D9, D22)
    licence_source = "..."
    copyright = "..."
    provenance = "..."          # upstream project, path, revision
    reviewed_by = "..."
    reviewed_date = "YYYY-MM-DD"
    # optional:
    notes = "..."
    path = "arm/st/f4/stm32f405.dtsi"   # relative install/include name;
                                        # default: the URL's basename
    includes = ["other-id", ...]        # dts/overlay only: kind "dts"
    overlays = ["overlay-id", ...]      # dts only: kind "overlay"

`load_catalogue` validates it into an immutable `Catalogue` of
`CatalogueEntry` values; any missing or malformed field, an unknown
field, a duplicate id or a dangling ``includes``/``overlays`` reference
is a `ProvenanceError` (OC10: no input without a verified hash and a
per-file licence/provenance record).

Cache
-----

An `InputCache` is a small immutable object naming one cache root, the
catalogue and the local source directories; all state lives on disk
under the root, never in a module global (D1, OC11).  The root is either
project-local (`InputCache.project`, a directory the user chooses, for
example to check the cache in) or the per-user state cache
(`InputCache.user`: ``$XDG_STATE_HOME/qemu``, else
``~/.local/state/qemu``).  Neither may lie inside the QEMU source tree
(D22, OC10): a cache root, a source directory or an explicit input path
inside ``source_root`` (by default the QEMU tree this package runs from,
see `qemu_source_root`) is refused with `ProvenanceError`.  Layout::

    <root>/inputs/sha256/<sha256>/<basename>   pinned input bytes
    <root>/svd/<id>/<processor>/<key>/artifact     pre-processed SVD
    <root>/svd/<id>/<processor>/<key>/record.json  its record
    <root>/dtb/<id>/<key>/out.dtb              compiled DTB
    <root>/dtb/<id>/<key>/record.json          its record

Every file is written atomically (a temporary file in the same
directory, then ``os.replace``), the artifact first and its record last,
so a reader sees either no record or a complete one.  A record states
the cache format, the input sha256(s), the processor or tool identity
and the sha256 of the artifact; a cache hit re-hashes the artifact and
any mismatch rebuilds the entry.  Two processes filling one entry at
once both write complete files; the artifact hash check makes a mixed
pair a miss, not a wrong hit.  A result carries the artifact bytes it
verified (``data``); re-reading its ``path`` with ``read_bytes`` checks
the recorded sha256 again and raises `ProvenanceError` on a mismatch.

Inputs (`InputCache.resolve`): an explicit ``local`` path, else
``<source dir>/<entry.path>`` in the first source directory that has
it, else the cached copy.  A present file is hashed on every run and a
size or sha256 mismatch is a `ProvenanceError` (it is never silently
replaced).  An absent input is fetched from the pinned URL with
``urllib`` (http, https, file), checked against the pinned size and
sha256 and installed in the cache; a fetch failure or a mismatch is a
`ProvenanceError`.

Pre-processed SVD (`InputCache.svd_artifact`): the caller supplies the
processor (U22/U24), a callable ``processor(data: bytes) -> bytes | str``
given the verified SVD bytes, plus a name and a version.  The cache is
reused, without calling the processor, when its record names the same
SVD sha256, processor name and version; otherwise it is rebuilt.

DTB (`InputCache.compile_dtb`, section 3.4, D19 P1): the pinned DTS, its
transitive ``includes`` and the overlays are staged in a temporary
directory, preprocessed with ``cpp`` (fixed flags `CPP_BASE_FLAGS`, the
user's include directories, defines and extra flags) and compiled with
``dtc -@`` to a DTB.  Overlays are source overlays, Zephyr style: the
staged top file includes the base DTS, then each overlay in order.  The
cache key is the sha256 of a canonical JSON of the input hashes, the
flags, include directories and defines, and the identity of both tools
(resolved path, ``--version`` output and executable sha256).  Files
``cpp`` reads from the user's include directories are not pinned: their
paths and hashes come from ``cpp -MD`` and are stored in the record, and
a hit re-hashes them.  This does not detect a file newly added to an
earlier include directory that would now shadow a recorded dependency:
after adding such a file, change the flags or delete the cache entry.
A missing tool, a nonzero exit, a missing dependency file or an output
without the FDT magic is a `DtsCompileError` carrying the tool's
stderr.  Reading the DTB into IR is the DTS/DTB importer's work
(`pyqemu.dts`: its FDT reader and `import_dtb`), not this module's.
"""

import dataclasses
import datetime
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .ir import DtsCompileError, FrozenMap, Provenance, ProvenanceError

__all__ = (
    'CATALOGUE_VERSION', 'CACHE_FORMAT', 'CPP_BASE_FLAGS', 'FDT_MAGIC',
    'CatalogueEntry', 'Catalogue', 'load_catalogue', 'parse_catalogue',
    'default_catalogue_path', 'qemu_source_root', 'user_state_root',
    'ResolvedInput', 'CachedArtifact', 'ToolIdentity', 'DtsTools',
    'DtbArtifact', 'InputCache',
)

CATALOGUE_VERSION = 1
CACHE_FORMAT = 1
KINDS = ('svd', 'dts', 'overlay')
CPP_BASE_FLAGS = ('-nostdinc', '-undef', '-D__DTS__',
                  '-x', 'assembler-with-cpp')
FDT_MAGIC = b'\xd0\x0d\xfe\xed'

_ID_RE = re.compile(r'[a-z0-9][a-z0-9._-]*\Z')
_SHA_RE = re.compile(r'[0-9a-f]{64}\Z')
_NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*\Z')
_SEGMENT_RE = re.compile(r'[A-Za-z0-9._+-]+\Z')
_DATE_RE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}\Z')
_URL_SCHEMES = ('http', 'https', 'file')
_REQUIRED = ('id', 'kind', 'url', 'revision', 'sha256', 'size', 'licence',
             'licence_source', 'copyright', 'provenance', 'reviewed_by',
             'reviewed_date')
_OPTIONAL = ('notes', 'path', 'includes', 'overlays')
_TOP_NAME = '.pyqemu-top.dts'
_DEPS_TARGET = 'pyqemu-dts'
_DEFAULT = object()


# Catalogue

@dataclass(frozen=True)
class CatalogueEntry:
    """
    One pinned input with its per-file licence/provenance record (D9).

    ``path`` is the relative name the input is installed and staged
    under (the URL's basename unless the catalogue gives one);
    ``includes`` and ``overlays`` are catalogue ids (DTS inputs only).
    """

    id: str
    kind: Literal['svd', 'dts', 'overlay']
    url: str
    revision: str
    sha256: str
    size: int
    licence: str
    licence_source: str
    copyright: str
    provenance: str
    reviewed_by: str
    reviewed_date: str
    path: str
    notes: str | None = None
    includes: tuple[str, ...] = ()
    overlays: tuple[str, ...] = ()


@dataclass(frozen=True)
class Catalogue:
    """
    A validated, read-only catalogue (OC11).

    ``origin`` is where it was loaded from (a path or a caller label).
    """

    version: int
    entries: tuple[CatalogueEntry, ...]
    origin: str

    def __iter__(self) -> Iterator[CatalogueEntry]:
        return iter(self.entries)

    def __len__(self) -> int:
        return len(self.entries)

    def __contains__(self, entry_id: object) -> bool:
        return any(e.id == entry_id for e in self.entries)

    def get(self, entry_id: str) -> CatalogueEntry:
        """The entry ``entry_id``; an unknown id is a `ProvenanceError`."""
        for e in self.entries:
            if e.id == entry_id:
                return e
        raise ProvenanceError(f'no catalogue entry {entry_id!r} in '
                              f'{self.origin}', at=str(entry_id))


def default_catalogue_path() -> Path:
    """``pyqemu/machines/catalogue.toml`` next to this module."""
    return Path(__file__).resolve().parent / 'machines' / 'catalogue.toml'


def _check_str(rec: Mapping, key: str, at: str) -> str:
    value = rec[key]
    if not isinstance(value, str) or not value.strip():
        raise ProvenanceError(f'{at}: {key} must be a non-empty string',
                              at=at)
    return value


def _check_relpath(value: str, at: str) -> str:
    if not all(_SEGMENT_RE.match(s) and s not in ('.', '..')
               for s in value.split('/')):
        raise ProvenanceError(f'{at}: path {value!r} must be a relative '
                              'POSIX path of [A-Za-z0-9._+-] segments, '
                              'without "." or ".."', at=at)
    return value


def _check_entry(rec: Any, at: str) -> CatalogueEntry:
    if not isinstance(rec, Mapping):
        raise ProvenanceError(f'{at}: expected a table', at=at)
    unknown = sorted(set(rec) - set(_REQUIRED) - set(_OPTIONAL))
    if unknown:
        raise ProvenanceError(f'{at}: unknown field(s) {", ".join(unknown)}',
                              at=at)
    missing = [k for k in _REQUIRED if k not in rec]
    if missing:
        raise ProvenanceError(f'{at}: missing licence/provenance field(s) '
                              f'{", ".join(missing)}', at=at)
    rec = dict(rec)
    if isinstance(rec['reviewed_date'], datetime.date) and \
            not isinstance(rec['reviewed_date'], datetime.datetime):
        rec['reviewed_date'] = rec['reviewed_date'].isoformat()
    for key in _REQUIRED:
        if key != 'size':
            _check_str(rec, key, at)
    entry_id = rec['id']
    if not _ID_RE.match(entry_id):
        raise ProvenanceError(f'{at}: bad id {entry_id!r}', at=at)
    if rec['kind'] not in KINDS:
        raise ProvenanceError(f'{at}: kind {rec["kind"]!r} is not one of '
                              f'{", ".join(KINDS)}', at=at)
    if not _SHA_RE.match(rec['sha256']):
        raise ProvenanceError(f'{at}: sha256 must be 64 lowercase hex '
                              'digits', at=at)
    size = rec['size']
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise ProvenanceError(f'{at}: size must be a positive integer', at=at)
    try:
        if not _DATE_RE.match(rec['reviewed_date']):
            raise ValueError('not YYYY-MM-DD')
        datetime.date.fromisoformat(rec['reviewed_date'])
    except ValueError:
        raise ProvenanceError(f'{at}: reviewed_date must be YYYY-MM-DD',
                              at=at) from None
    try:
        url = urllib.parse.urlsplit(rec['url'])
    except ValueError as e:
        raise ProvenanceError(f'{at}: malformed url: {e}', at=at) from e
    if url.scheme not in _URL_SCHEMES or not url.path:
        raise ProvenanceError(f'{at}: url must be an http, https or file '
                              'URL with a path', at=at)
    if 'path' in rec:
        path = _check_relpath(_check_str(rec, 'path', at), at)
    else:
        path = _check_relpath(
            urllib.parse.unquote(url.path.rsplit('/', 1)[-1]), at)
    notes = _check_str(rec, 'notes', at) if 'notes' in rec else None
    refs = {}
    for key in ('includes', 'overlays'):
        value = rec.get(key, [])
        if not isinstance(value, list) or \
                not all(isinstance(v, str) for v in value):
            raise ProvenanceError(f'{at}: {key} must be a list of ids', at=at)
        if value and (rec['kind'] == 'svd' or
                      (key == 'overlays' and rec['kind'] != 'dts')):
            raise ProvenanceError(f'{at}: a {rec["kind"]} input has no '
                                  f'{key}', at=at)
        refs[key] = tuple(value)
    return CatalogueEntry(
        id=entry_id, kind=rec['kind'], url=rec['url'],
        revision=rec['revision'], sha256=rec['sha256'], size=size,
        licence=rec['licence'], licence_source=rec['licence_source'],
        copyright=rec['copyright'], provenance=rec['provenance'],
        reviewed_by=rec['reviewed_by'], reviewed_date=rec['reviewed_date'],
        path=path, notes=notes, **refs)


def parse_catalogue(text: str, *, origin: str = '<string>') -> Catalogue:
    """Parse and validate catalogue TOML ``text``; see the module doc."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ProvenanceError(f'{origin}: malformed TOML: {e}',
                              at=origin) from e
    unknown = sorted(set(doc) - {'catalogue_version', 'inputs'})
    if unknown:
        raise ProvenanceError(f'{origin}: unknown key(s) '
                              f'{", ".join(unknown)}', at=origin)
    version = doc.get('catalogue_version')
    if type(version) is not int or version != CATALOGUE_VERSION:
        raise ProvenanceError(f'{origin}: catalogue_version must be '
                              f'{CATALOGUE_VERSION}', at=origin)
    inputs = doc.get('inputs', [])
    if not isinstance(inputs, list):
        raise ProvenanceError(f'{origin}: inputs must be an array of '
                              'tables', at=origin)
    entries = []
    seen = set()
    for i, rec in enumerate(inputs):
        entry = _check_entry(rec, f'{origin}:inputs[{i}]')
        if entry.id in seen:
            raise ProvenanceError(f'{origin}: duplicate id {entry.id!r}',
                                  at=entry.id)
        seen.add(entry.id)
        entries.append(entry)
    kinds = {e.id: e.kind for e in entries}
    for e in entries:
        for key, want in (('includes', 'dts'), ('overlays', 'overlay')):
            for ref in getattr(e, key):
                if kinds.get(ref) != want:
                    raise ProvenanceError(
                        f'{origin}: {e.id}.{key} names {ref!r}, which is '
                        f'not a {want} entry', at=e.id)
    return Catalogue(CATALOGUE_VERSION, tuple(entries), origin)


def load_catalogue(source: 'Catalogue | str | os.PathLike | None' = None
                   ) -> Catalogue:
    """
    Load and validate a catalogue.

    ``source`` is a `Catalogue` (returned as is), a path to a TOML file,
    or None for `default_catalogue_path`.  An unreadable file is a
    `ProvenanceError`.
    """
    if isinstance(source, Catalogue):
        return source
    path = default_catalogue_path() if source is None else Path(source)
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as e:
        raise ProvenanceError(f'cannot read catalogue {path}: {e}',
                              at=str(path)) from e
    return parse_catalogue(text, origin=str(path))


# Locations

def qemu_source_root() -> Path | None:
    """
    The QEMU source tree this package runs from, or None.

    It is the parent of the ``pyqemu`` package directory when that holds
    a QEMU ``VERSION`` file and ``pyqemu/qemu/meson.build``.
    """
    root = Path(__file__).resolve().parent.parent
    if (root / 'VERSION').is_file() and \
            (root / 'pyqemu' / 'qemu' / 'meson.build').is_file():
        return root
    return None


def user_state_root(env: Mapping[str, str] | None = None) -> Path:
    """
    The per-user state cache root: ``$XDG_STATE_HOME/qemu`` when that is
    an absolute path, else ``$HOME/.local/state/qemu``.  ``env`` defaults
    to ``os.environ``.
    """
    env = os.environ if env is None else env
    state = env.get('XDG_STATE_HOME', '')
    if state and os.path.isabs(state):
        return Path(state) / 'qemu'
    home = env.get('HOME') or str(Path.home())
    return Path(home) / '.local' / 'state' / 'qemu'


def _guard(path: Path, source_root: Path | None, what: str) -> Path:
    path = Path(os.path.abspath(path))
    if source_root is not None and \
            path.resolve().is_relative_to(Path(source_root).resolve()):
        raise ProvenanceError(f'{what} {path} is inside the QEMU source '
                              f'tree {source_root}; inputs and caches '
                              'live outside it (D22, OC10)', at=str(path))
    return path


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.tmp-')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha256(path: Path) -> str | None:
    h = hashlib.sha256()
    try:
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(1 << 20), b''):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True).encode()


def _read_record(path: Path) -> dict | None:
    try:
        rec = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def _read_artifact(path: Path) -> tuple[bytes | None, str | None]:
    try:
        data = path.read_bytes()
    except OSError:
        return None, None
    return data, _sha256(data)


def _read_verified(path: Path, record: Mapping) -> bytes:
    """
    The bytes at ``path`` if they still hash to the record's
    ``artifact_sha256``, else `ProvenanceError` (the slot was changed
    after the artifact was returned).
    """
    data, digest = _read_artifact(path)
    if data is None or digest != record.get('artifact_sha256'):
        raise ProvenanceError(f'{path}: the cached artifact no longer '
                              'matches its record', at=str(path))
    return data


# Result values

@dataclass(frozen=True)
class ResolvedInput:
    """
    A pinned input whose size and sha256 were verified this run.

    ``origin`` is ``"local"`` (an explicit path or a source directory),
    ``"cache"`` (the hash-keyed cache) or ``"fetched"`` (downloaded and
    installed in the cache by this call).
    """

    entry: CatalogueEntry
    path: Path
    origin: Literal['local', 'cache', 'fetched']

    @property
    def sha256(self) -> str:
        """The verified (pinned) sha256."""
        return self.entry.sha256

    def provenance(self, location: str = '/') -> Provenance:
        """An IR `Provenance` naming this input (D22)."""
        kind = 'svd' if self.entry.kind == 'svd' else 'dts'
        return Provenance(kind, self.entry.id, location,
                          catalog_sha256=self.entry.sha256)


@dataclass(frozen=True)
class CachedArtifact:
    """
    A pre-processed SVD artifact.  ``record`` is the read-only cache
    record; ``rebuilt`` says whether this call ran the processor.
    ``data`` holds the artifact bytes this call produced or verified
    against ``record["artifact_sha256"]``; use it rather than ``path``,
    which another process sharing the cache may replace.
    """

    path: Path
    record: FrozenMap
    rebuilt: bool
    input: ResolvedInput
    data: bytes = dataclasses.field(repr=False)

    @property
    def text(self) -> str:
        """``data`` as UTF-8 text."""
        return self.data.decode('utf-8')

    def read_bytes(self) -> bytes:
        """Re-read ``path``; see `_read_verified`."""
        return _read_verified(self.path, self.record)


@dataclass(frozen=True)
class ToolIdentity:
    """A tool as keyed in the DTB cache: path, version and file hash."""

    name: str
    path: str
    version: str
    sha256: str


@dataclass(frozen=True)
class DtsTools:
    """
    The ``cpp`` and ``dtc`` to run: a path (containing ``/``) or a name
    looked up on ``search_path`` (default ``$PATH``).
    """

    cpp: str = 'cpp'
    dtc: str = 'dtc'
    search_path: str | None = None
    timeout: float = 300.0


@dataclass(frozen=True)
class DtbArtifact:
    """
    A compiled DTB.  ``key`` is the cache key, ``inputs`` the verified
    pinned inputs (base DTS first, then includes and overlays), ``tools``
    the cpp and dtc identities; ``rebuilt`` says whether this call ran
    them.  ``data`` holds the verified DTB bytes, as in `CachedArtifact`.
    """

    path: Path
    key: str
    record: FrozenMap
    rebuilt: bool
    inputs: tuple[ResolvedInput, ...]
    tools: tuple[ToolIdentity, ...]
    data: bytes = dataclasses.field(repr=False)

    def read_bytes(self) -> bytes:
        """Re-read ``path``; see `_read_verified`."""
        return _read_verified(self.path, self.record)

    def provenance(self) -> Provenance:
        """An IR `Provenance` naming the base DTS (D22)."""
        return self.inputs[0].provenance()


# Tools

def _run(argv: Sequence[str], what: str, timeout: float,
         cwd: Path | None = None) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(list(argv), capture_output=True, check=False,
                              stdin=subprocess.DEVNULL, cwd=cwd,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        raise DtsCompileError(f'{what}: cannot run {argv[0]}: {e}',
                              at=argv[0]) from e
    if proc.returncode != 0:
        stderr = proc.stderr.decode('utf-8', 'replace').strip()
        raise DtsCompileError(f'{what} failed (exit {proc.returncode}): '
                              f'{" ".join(argv)}\n{stderr}', at=argv[0])
    return proc


def _tool_identity(name: str, tool: str, tools: DtsTools) -> ToolIdentity:
    path = tool if '/' in tool else \
        shutil.which(tool, path=tools.search_path)
    if path is None or not os.access(path, os.X_OK) or \
            not os.path.isfile(path):
        raise DtsCompileError(f'{name}: {tool!r} not found or not '
                              'executable (D19: install it or pass its path)',
                              at=tool)
    path = os.path.realpath(path)
    proc = _run([path, '--version'], f'{name} --version', tools.timeout)
    version = (proc.stdout + proc.stderr).decode('utf-8', 'replace').strip()
    digest = _file_sha256(Path(path))
    if digest is None:
        raise DtsCompileError(f'{name}: cannot read {path}', at=path)
    return ToolIdentity(name, path, version, digest)


def _parse_deps(text: str) -> list[str]:
    """The prerequisites of a ``cpp -MD`` make rule."""
    text = text.replace('\\\r\n', ' ').replace('\\\n', ' ')
    head = _DEPS_TARGET + ':'
    text = text.lstrip()
    if not text.startswith(head):
        raise ValueError('unexpected dependency rule target')
    text = text[len(head):].split('\n', 1)[0]
    deps, cur, i = [], [], 0
    while i < len(text):
        c = text[i]
        if c == '\\' and i + 1 < len(text) and text[i + 1] in ' #\\':
            cur.append(text[i + 1])
            i += 2
            continue
        if c == '$' and text[i + 1:i + 2] == '$':
            cur.append('$')
            i += 2
            continue
        if c.isspace():
            if cur:
                deps.append(''.join(cur))
                cur = []
        else:
            cur.append(c)
        i += 1
    if cur:
        deps.append(''.join(cur))
    return deps


def _defines(defines: 'Mapping[str, str | None] | Iterable[str]'
             ) -> tuple[str, ...]:
    if isinstance(defines, Mapping):
        items = [k if v is None else f'{k}={v}' for k, v in defines.items()]
    elif isinstance(defines, str):
        raise TypeError('defines must be a mapping or a sequence of strings')
    else:
        items = list(defines)
    for d in items:
        if not isinstance(d, str) or not re.match(r'[A-Za-z_]\w*(=|\Z)', d):
            raise ValueError(f'bad define {d!r}: NAME or NAME=VALUE')
    return tuple(items)


def _strs(values: Iterable[str], what: str) -> tuple[str, ...]:
    if isinstance(values, str):
        raise TypeError(f'{what} must be a sequence of strings')
    out = tuple(values)
    if not all(isinstance(v, str) for v in out):
        raise TypeError(f'{what} must be a sequence of strings')
    return out


# The cache

@dataclass(frozen=True)
class InputCache:
    """
    The resolve/hash/cache stage over one cache root (OC4, OC10).

    ``root`` is the cache root, ``scope`` ``"project"`` or ``"user"``,
    ``catalogue`` the read-only catalogue, ``source_dirs`` local source
    directories searched for ``<dir>/<entry.path>`` before the cache,
    ``source_root`` the tree inputs and caches must stay out of (the
    default is `qemu_source_root`; None disables the guard),
    ``allow_fetch`` whether an absent input may be downloaded and
    ``fetch_timeout`` the download timeout in seconds.  Construct it with
    `project` or `user`.  It holds no mutable state: everything it
    caches is on disk under ``root``.
    """

    root: Path
    scope: Literal['project', 'user']
    catalogue: Catalogue
    source_dirs: tuple[Path, ...] = ()
    source_root: Path | None = None
    allow_fetch: bool = True
    fetch_timeout: float = 60.0

    @classmethod
    def _make(cls, root: Path, scope: str, catalogue: Any,
              source_dirs: Iterable, source_root: Any,
              allow_fetch: bool, fetch_timeout: float) -> 'InputCache':
        if source_root is _DEFAULT:
            source_root = qemu_source_root()
        if source_root is not None:
            source_root = Path(os.path.abspath(source_root))
        if isinstance(source_dirs, (str, bytes, os.PathLike)):
            raise TypeError('source_dirs must be a sequence of paths')
        root = _guard(Path(root), source_root, 'cache root')
        dirs = tuple(_guard(Path(d), source_root, 'source directory')
                     for d in _strs([os.fspath(d) for d in source_dirs],
                                    'source_dirs'))
        return cls(root, scope, load_catalogue(catalogue), dirs,
                   source_root, allow_fetch, fetch_timeout)

    @classmethod
    def project(cls, root: 'str | os.PathLike', *,
                catalogue: 'Catalogue | str | os.PathLike | None' = None,
                source_dirs: Iterable['str | os.PathLike'] = (),
                source_root: Any = _DEFAULT, allow_fetch: bool = True,
                fetch_timeout: float = 60.0) -> 'InputCache':
        """A project-local cache rooted at the explicit ``root``."""
        return cls._make(Path(root), 'project', catalogue, source_dirs,
                         source_root, allow_fetch, fetch_timeout)

    @classmethod
    def user(cls, *, env: Mapping[str, str] | None = None,
             catalogue: 'Catalogue | str | os.PathLike | None' = None,
             source_dirs: Iterable['str | os.PathLike'] = (),
             source_root: Any = _DEFAULT, allow_fetch: bool = True,
             fetch_timeout: float = 60.0) -> 'InputCache':
        """The per-user state cache at `user_state_root` (``env``)."""
        return cls._make(user_state_root(env), 'user', catalogue,
                         source_dirs, source_root, allow_fetch,
                         fetch_timeout)

    # Inputs

    def input_path(self, entry: CatalogueEntry) -> Path:
        """Where the cache keeps the bytes of ``entry``."""
        return self.root / 'inputs' / 'sha256' / entry.sha256 / \
            entry.path.rsplit('/', 1)[-1]

    def _entry(self, entry: 'CatalogueEntry | str') -> CatalogueEntry:
        if isinstance(entry, CatalogueEntry):
            if self.catalogue.get(entry.id) != entry:
                raise ProvenanceError(f'{entry.id}: not the catalogue\'s '
                                      'entry', at=entry.id)
            return entry
        return self.catalogue.get(entry)

    @staticmethod
    def _verify(entry: CatalogueEntry, data: bytes, where: str) -> None:
        if len(data) != entry.size:
            raise ProvenanceError(f'{entry.id}: {where} has {len(data)} '
                                  f'bytes, the catalogue pins {entry.size}',
                                  at=where)
        digest = _sha256(data)
        if digest != entry.sha256:
            raise ProvenanceError(f'{entry.id}: {where} has sha256 {digest},'
                                  f' the catalogue pins {entry.sha256}',
                                  at=where)

    def _fetch(self, entry: CatalogueEntry) -> bytes:
        if not self.allow_fetch:
            raise ProvenanceError(f'{entry.id}: not available locally and '
                                  'fetching is disabled', at=entry.url)
        try:
            with urllib.request.urlopen(entry.url,
                                        timeout=self.fetch_timeout) as resp:
                data = resp.read(entry.size + 1)
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise ProvenanceError(f'{entry.id}: cannot fetch {entry.url}: '
                                  f'{e}', at=entry.url) from e
        self._verify(entry, data, entry.url)
        return data

    def resolve_bytes(self, entry: 'CatalogueEntry | str', *,
                      local: 'str | os.PathLike | None' = None
                      ) -> tuple[ResolvedInput, bytes]:
        """
        `resolve`, also returning the verified bytes, so a consumer
        reads exactly what was hashed.
        """
        entry = self._entry(entry)
        if local is not None:
            candidates = [(_guard(Path(local), self.source_root, 'input'),
                           'local', True)]
        else:
            candidates = [(d / entry.path, 'local', False)
                          for d in self.source_dirs]
            candidates.append((self.input_path(entry), 'cache', False))
        for path, origin, required in candidates:
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                if required:
                    raise ProvenanceError(f'{entry.id}: {path} does not '
                                          'exist', at=str(path)) from None
                continue
            except OSError as e:
                raise ProvenanceError(f'{entry.id}: cannot read {path}: {e}',
                                      at=str(path)) from e
            self._verify(entry, data, str(path))
            return ResolvedInput(entry, path, origin), data
        data = self._fetch(entry)
        path = self.input_path(entry)
        _atomic_write(path, data)
        return ResolvedInput(entry, path, 'fetched'), data

    def resolve(self, entry: 'CatalogueEntry | str', *,
                local: 'str | os.PathLike | None' = None) -> ResolvedInput:
        """
        Resolve and verify catalogue input ``entry`` (an id or entry).

        ``local`` is an explicit file to use; otherwise the source
        directories, then the cache are searched, and an absent input is
        fetched from its pinned URL into the cache.  Every present file
        is hashed; a size/sha256 mismatch or a fetch failure is a
        `ProvenanceError`.
        """
        return self.resolve_bytes(entry, local=local)[0]

    # Pre-processed SVD

    def svd_artifact(self, entry: 'CatalogueEntry | str',
                     processor: Callable[[bytes], 'bytes | str'], *,
                     name: str, version: str,
                     local: 'str | os.PathLike | None' = None
                     ) -> CachedArtifact:
        """
        The pre-processed artifact of SVD ``entry`` (OC4).

        The SVD is resolved and verified (`resolve`) on every call.  The
        cache slot ``svd/<id>/<name>/<key>/`` (``key`` the sha256 of the
        SVD sha256, processor ``name`` and ``version``) is reused when its
        record names the same values and the artifact bytes hash to the
        recorded sha256; otherwise ``processor(svd_bytes)`` runs and its
        ``bytes`` or ``str`` (stored as UTF-8) result fills the slot.
        Users of different SVDs or processor versions never share a
        slot.  An exception of the processor propagates unchanged and
        leaves the cache as it was.
        """
        entry = self._entry(entry)
        if entry.kind != 'svd':
            raise ProvenanceError(f'{entry.id}: a {entry.kind} input is not '
                                  'an SVD', at=entry.id)
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise ValueError(f'bad processor name {name!r}')
        if not isinstance(version, str) or not version:
            raise ValueError('processor version must be a non-empty string')
        resolved, data = self.resolve_bytes(entry, local=local)
        want = {'cache_format': CACHE_FORMAT, 'kind': 'svd',
                'catalog_id': entry.id, 'input_sha256': entry.sha256,
                'processor': name, 'processor_version': version}
        key = _sha256(_canonical(want))
        slot = self.root / 'svd' / entry.id / name / key
        artifact, record_path = slot / 'artifact', slot / 'record.json'
        rec = _read_record(record_path)
        if rec is not None and all(rec.get(k) == v for k, v in want.items()):
            cached, digest = _read_artifact(artifact)
            if cached is not None and rec.get('artifact_sha256') == digest:
                return CachedArtifact(artifact, FrozenMap(rec), False,
                                      resolved, cached)
        out = processor(data)
        if isinstance(out, str):
            out_type, out = 'text', out.encode('utf-8')
        elif isinstance(out, (bytes, bytearray, memoryview)):
            out_type, out = 'bytes', bytes(out)
        else:
            raise TypeError(f'processor {name} returned '
                            f'{type(out).__name__}, not bytes or str')
        rec = dict(want, artifact_type=out_type,
                   artifact_sha256=_sha256(out), artifact_size=len(out))
        _atomic_write(artifact, out)
        _atomic_write(record_path, _canonical(rec) + b'\n')
        return CachedArtifact(artifact, FrozenMap(rec), True, resolved, out)

    # DTS -> DTB

    def _dts_inputs(self, entry: CatalogueEntry, overlays: Sequence[str],
                    local: Mapping) -> list[tuple[ResolvedInput, bytes]]:
        order: list[CatalogueEntry] = []

        def visit(e: CatalogueEntry) -> None:
            if e in order:
                return
            order.append(e)
            for ref in e.includes:
                visit(self.catalogue.get(ref))

        visit(entry)
        for ref in tuple(entry.overlays) + tuple(overlays):
            ov = self.catalogue.get(ref)
            if ov.kind != 'overlay':
                raise ProvenanceError(f'{ref}: a {ov.kind} input is not an '
                                      'overlay', at=ref)
            visit(ov)
        staged: dict[str, str] = {}
        for e in order:
            if e.path == _TOP_NAME or staged.get(e.path, e.sha256) != \
                    e.sha256:
                raise ProvenanceError(f'{e.id}: staging path {e.path!r} is '
                                      'taken', at=e.id)
            for other in staged:
                if other.startswith(e.path + '/') or \
                        e.path.startswith(other + '/'):
                    raise ProvenanceError(f'{e.id}: staging path {e.path!r} '
                                          f'conflicts with {other!r}',
                                          at=e.id)
            staged[e.path] = e.sha256
        unknown = sorted(set(local) - {e.id for e in order})
        if unknown:
            raise ProvenanceError(f'{entry.id}: local file(s) for '
                                  f'{", ".join(unknown)}, which this build '
                                  'does not use', at=entry.id)
        return [self.resolve_bytes(e, local=local.get(e.id)) for e in order]

    def compile_dtb(self, entry: 'CatalogueEntry | str', *,
                    overlays: Sequence[str] = (),
                    include_dirs: Iterable['str | os.PathLike'] = (),
                    defines: 'Mapping[str, str | None] | Iterable[str]' = (),
                    cpp_flags: Iterable[str] = (),
                    dtc_flags: Iterable[str] = (),
                    tools: DtsTools = DtsTools(),
                    local: Mapping[str, 'str | os.PathLike'] | None = None
                    ) -> DtbArtifact:
        """
        Preprocess and compile DTS ``entry`` to a cached DTB (3.4, D19).

        ``overlays`` are catalogue ids applied after the entry's own
        overlays; ``include_dirs``, ``defines`` (``{NAME: value|None}``
        or ``"NAME[=VALUE]"`` strings) and ``cpp_flags`` go to ``cpp``
        after `CPP_BASE_FLAGS`, ``dtc_flags`` to ``dtc -@``.  ``local``
        maps a catalogue id to an explicit file for it.  Every pinned
        input is resolved and verified (`resolve`).  A hit needs the same
        key and unchanged artifact and include-directory dependencies;
        otherwise the tools run.  Tool trouble is a `DtsCompileError`.
        Reading the compiled DTB into IR is `pyqemu.dts.import_dtb`'s
        work, not this method's.
        """
        entry = self._entry(entry)
        if entry.kind != 'dts':
            raise ProvenanceError(f'{entry.id}: a {entry.kind} input is not '
                                  'a DTS', at=entry.id)
        overlays = _strs(overlays, 'overlays')
        incs = tuple(os.path.abspath(os.fspath(d)) for d in include_dirs)
        defs = _defines(defines)
        cpp_extra = _strs(cpp_flags, 'cpp_flags')
        dtc_extra = _strs(dtc_flags, 'dtc_flags')
        inputs = self._dts_inputs(entry, overlays, dict(local or {}))
        cpp = _tool_identity('cpp', tools.cpp, tools)
        dtc = _tool_identity('dtc', tools.dtc, tools)
        tool_ids = (cpp, dtc)
        ov_paths: list[str] = []
        for ref in entry.overlays + overlays:
            path = self.catalogue.get(ref).path
            if path not in ov_paths:
                ov_paths.append(path)
        components = {
            'cache_format': CACHE_FORMAT, 'kind': 'dtb',
            'catalog_id': entry.id,
            'inputs': [{'id': r.entry.id, 'kind': r.entry.kind,
                        'path': r.entry.path, 'sha256': r.sha256}
                       for r, _ in inputs],
            'overlays': ov_paths,
            'cpp_base_flags': list(CPP_BASE_FLAGS),
            'include_dirs': list(incs), 'defines': list(defs),
            'cpp_flags': list(cpp_extra), 'dtc_flags': list(dtc_extra),
            'tools': [dataclasses.asdict(t) for t in tool_ids],
        }
        key = _sha256(_canonical(components))
        slot = self.root / 'dtb' / entry.id / key
        out, record_path = slot / 'out.dtb', slot / 'record.json'
        rec = _read_record(record_path)
        resolved = tuple(r for r, _ in inputs)
        if rec is not None and rec.get('key') == key and \
                rec.get('components') == components and \
                all(isinstance(d, dict) and
                    _file_sha256(Path(str(d.get('path')))) == d.get('sha256')
                    for d in rec.get('dependencies', [None])):
            cached, digest = _read_artifact(out)
            if cached is not None and rec.get('artifact_sha256') == digest:
                return DtbArtifact(out, key, FrozenMap(rec), False, resolved,
                                   tool_ids, cached)
        dtb, deps = self._build_dtb(inputs, ov_paths, incs, defs, cpp_extra,
                                    dtc_extra, cpp, dtc, tools.timeout)
        rec = {'key': key, 'components': components, 'dependencies': deps,
               'artifact_sha256': _sha256(dtb), 'artifact_size': len(dtb)}
        _atomic_write(out, dtb)
        _atomic_write(record_path, _canonical(rec) + b'\n')
        return DtbArtifact(out, key, FrozenMap(rec), True, resolved, tool_ids,
                           dtb)

    @staticmethod
    def _build_dtb(inputs: list, overlay_paths: list[str],
                   incs: tuple[str, ...], defs: tuple[str, ...],
                   cpp_extra: tuple[str, ...], dtc_extra: tuple[str, ...],
                   cpp: ToolIdentity, dtc: ToolIdentity,
                   timeout: float) -> tuple[bytes, list[dict]]:
        with tempfile.TemporaryDirectory(prefix='pyqemu-dts-') as tmp:
            stage = Path(tmp) / 'src'
            for r, data in inputs:
                dest = stage / r.entry.path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            top = stage / _TOP_NAME
            lines = [f'#include "{inputs[0][0].entry.path}"']
            lines += [f'#include "{p}"' for p in overlay_paths]
            top.write_text('\n'.join(lines) + '\n', encoding='utf-8')
            pre, deps_file = Path(tmp) / 'pre.dts', Path(tmp) / 'deps.d'
            dtb = Path(tmp) / 'out.dtb'
            argv = [cpp.path, *CPP_BASE_FLAGS, '-MD', '-MF', str(deps_file),
                    '-MT', _DEPS_TARGET, '-I', str(stage)]
            for d in incs:
                argv += ['-I', d]
            argv += [f'-D{d}' for d in defs]
            argv += [*cpp_extra, '-o', str(pre), str(top)]
            _run(argv, 'cpp', timeout, cwd=stage)
            try:
                names = _parse_deps(deps_file.read_text(encoding='utf-8'))
            except (OSError, UnicodeDecodeError, ValueError) as e:
                raise DtsCompileError(f'cpp wrote no usable dependency file '
                                      f'{deps_file}: {e}',
                                      at=cpp.path) from e
            deps = {}
            real_stage = stage.resolve()
            for name in names:
                p = (stage / name).resolve()
                if p.is_relative_to(real_stage) or p.is_relative_to(Path(tmp)):
                    continue
                digest = _file_sha256(p)
                if digest is None:
                    raise DtsCompileError(f'cpp dependency {p} is not '
                                          'readable', at=str(p))
                deps[str(p)] = digest
            _run([dtc.path, '-@', '-I', 'dts', '-O', 'dtb', *dtc_extra,
                  '-o', str(dtb), str(pre)], 'dtc', timeout, cwd=stage)
            try:
                data = dtb.read_bytes()
            except OSError as e:
                raise DtsCompileError(f'dtc wrote no output: {e}',
                                      at=dtc.path) from e
            if not data.startswith(FDT_MAGIC):
                raise DtsCompileError('dtc output is not a flattened device '
                                      'tree (bad magic)', at=dtc.path)
        return data, [{'path': p, 'sha256': h}
                      for p, h in sorted(deps.items())]
