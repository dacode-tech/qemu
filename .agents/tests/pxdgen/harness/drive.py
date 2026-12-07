# Local harness code (qemu:U7); not QEMU source and not pxdgen code.
# Adapted from the U53 scratch driver /tmp/opencode/u53-probe/drive_m.py.
#
# Runs the pinned pxdgen fork in-process with the pinned libclang Python
# bindings, without modifying the fork and without writing bytecode into
# it.  Environment:
#   PXDGEN_FORK        fork checkout (src/ and scripts/ are put on sys.path)
#   PXDGEN_CLANG_PY    directory holding the matching clang Python bindings
#   PXDGEN_TRACE       optional file; receives the generation trace
#   PXDGEN_TRACE_ROOTS optional "TOKEN=path:TOKEN=path" normalisation map
#
# The generation trace records every insertion into a Namespace's
# forward_declarations / project_imports dicts, in order, as
#   <FWD|IMP> <label> <new|dup> <cursor kind> <name> <location>
# The label is the pxdgen debug label ("Forward_Decl 0", "Imported 2", ...)
# of the insertion site.  It is read from the inserted Requirement's
# `label` (fork R3 onwards); for a value without one it falls back to the
# `+Label` debug print next to the insertion line in the fork's cursors.py,
# read at run time, so no fork edit is needed.  Insertion
# order is the output order, so this is the trace the U8 refactor stages
# must keep identical.
import multiprocessing
import os
import re
import sys

multiprocessing.set_start_method('fork', force=True)

FORK = os.environ['PXDGEN_FORK']
sys.path[:0] = [os.environ['PXDGEN_CLANG_PY'],
                os.path.join(FORK, 'src'), os.path.join(FORK, 'scripts')]

import _pxdgen  # noqa: E402
import pxdgen.cursors as cursors  # noqa: E402

TRACE = os.environ.get('PXDGEN_TRACE')
ROOTS = []
for item in filter(None, os.environ.get('PXDGEN_TRACE_ROOTS', '').split(':')):
    tok, path = item.split('=', 1)
    ROOTS.append((path, tok))
ROOTS.sort(key=lambda r: len(r[0]), reverse=True)

INSERT_RE = re.compile(r'self\.(forward_declarations|project_imports)\[.*\]\s*=')
LABEL_RE = re.compile(r'\+((?:Forward_Decl|Imported|Import) [\d.]+)')


def label_map(path):
    """Map insertion line numbers in cursors.py to the nearest debug label."""
    with open(path) as f:
        lines = f.read().splitlines()
    out = {}
    for i, line in enumerate(lines):
        if line.lstrip().startswith('#') or not INSERT_RE.search(line):
            continue
        for j in range(i, max(i - 14, -1), -1):
            if lines[j].lstrip().startswith('def '):
                break
            m = LABEL_RE.search(lines[j])
            if m:
                out[i + 1] = m.group(1)
                break
    return out


def norm(s):
    for path, tok in ROOTS:
        s = s.replace(path, tok)
    return s


def emit(text):
    with open(TRACE, 'a') as f:
        f.write(norm(text) + '\n')


if TRACE:
    LABELS = label_map(cursors.__file__)
    CURSORS_FILE = cursors.__file__

    def describe(key):
        cur = getattr(key, 'cursor', key)
        try:
            loc = cur.location
            where = (f'{loc.file.name}:{loc.line}:{loc.column}'
                     if loc and loc.file else '<nofile>')
        except Exception:
            where = '<noloc>'
        name = getattr(key, 'name', None) or getattr(cur, 'spelling', '?')
        kind = getattr(getattr(cur, 'kind', None), 'name', '?')
        return f'{kind} {name} {where}'

    class RecDict(dict):
        tag = '?'

        def __setitem__(self, key, value):
            new = key not in self
            super().__setitem__(key, value)
            fr = sys._getframe(1)
            if fr.f_code.co_filename == CURSORS_FILE:
                # Since R4 one emitter inserts for every site; the value is
                # the Requirement, which carries the same label.
                label = (getattr(value, 'label', None)
                         or LABELS.get(fr.f_lineno, fr.f_code.co_name))
            else:
                label = 'external'
            label = label.replace(' ', '_')
            emit(f"{self.tag} {label} {'new' if new else 'dup'} "
                 f"{describe(key)}")

    orig_fill = cursors.Namespace._fill_declarations

    def fill(self, *args, **kwargs):
        for attr, tag in (('forward_declarations', 'FWD'),
                          ('project_imports', 'IMP')):
            d = getattr(self, attr, None)
            if type(d) is dict:
                r = RecDict(d)
                r.tag = tag
                setattr(self, attr, r)
        if kwargs.get('depth') == 0:
            emit(f"ROOT {describe(kwargs.get('cursor'))}")
        return orig_fill(self, *args, **kwargs)

    cursors.Namespace._fill_declarations = fill

sys.argv = ['pxdgen'] + sys.argv[1:]
_pxdgen.main()
