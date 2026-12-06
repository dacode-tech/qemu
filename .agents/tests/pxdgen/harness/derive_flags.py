#!/usr/bin/env python3
# Local harness code (qemu:U7); not QEMU source and not pxdgen code.
# Copied from the U53 scratch /tmp/opencode/u53-probe/derive_flags.py;
# changes: importable (main() guarded), derive() helper for the harness.
"""Derive a pxdgen/clang flag set from a Meson compile_commands.json.
usage: derive_flags.py COMPDB SRCROOT TU [TU...]  (TU relative to SRCROOT)
Prints JSON: per-TU kept flags, dropped flags, and per-class merges."""
import json, os, shlex, sys

KEEP_ARG = {'-I', '-isystem', '-iquote', '-idirafter', '-include', '-imacros',
            '-D', '-U', '--sysroot', '-isysroot', '-target', '--target'}
PATH_ARG = {'-I', '-isystem', '-iquote', '-idirafter', '-include', '-imacros',
            '--sysroot', '-isysroot'}
DROP_ARG = {'-o', '-MF', '-MT', '-MQ', '-Xclang', '-x'}
DROP_FLAG = {'-c', '-MD', '-MMD', '-MP', '-pipe', '-g'}
# flags that change predefined macros (preprocessing-visible)
PP_FLAG_PREFIX = ('-std=', '-m', '-fPIE', '-fPIC', '-fpie', '-fpic',
                  '-fstack-protector', '-O', '-fno-common', '-funsigned-char',
                  '-fsigned-char', '-fshort-wchar', '-fopenmp')

def tokens(entry):
    d = entry['directory']
    toks = entry.get('arguments') or shlex.split(entry['command'])
    out = []
    for t in toks:
        if t.startswith('@'):                       # response file
            with open(os.path.join(d, t[1:])) as f:
                out += shlex.split(f.read())
        else:
            out.append(t)
    return out

def absp(d, p):
    return os.path.normpath(os.path.join(d, p))

def split(entry):
    d = entry['directory']
    src = absp(d, entry['file'])
    t = tokens(entry)[1:]                           # drop compiler argv[0]
    kept, pp, dropped = [], [], []
    i = 0
    while i < len(t):
        a = t[i]
        nxt = t[i + 1] if i + 1 < len(t) else None
        opt = val = None
        for k in sorted(KEEP_ARG, key=len, reverse=True):
            if a == k:
                opt, val = k, nxt; i += 1; break
            if a.startswith(k) and not (k in ('-I',) and False):
                rest = a[len(k):]
                if k.startswith('--') and rest.startswith('='):
                    rest = rest[1:]
                # avoid '-include' matching '-I' etc.: only single-letter
                # options and exact long ones take joined values
                if k in ('-I', '-D', '-U') or k.startswith('--') or k in ('-isystem', '-iquote', '-idirafter'):
                    opt, val = k, rest; break
        if opt:
            if opt in PATH_ARG:
                val = absp(d, val)
            kept.append((opt, val))
        elif a in DROP_ARG:
            dropped.append(a + ' ' + str(nxt)); i += 1
        elif a in DROP_FLAG:
            dropped.append(a)
        elif a == '-pthread':
            pp.append(a)                            # gcc: implies -D_REENTRANT
        elif a.startswith(PP_FLAG_PREFIX):
            pp.append(a)
        elif absp(d, a) == src:
            dropped.append('<source>')
        else:
            dropped.append(a)
        i += 1
    return src, kept, pp, dropped

def dedupe(seq):
    seen, out = set(), []
    for x in seq:
        if x not in seen:
            seen.add(x); out.append(x)
    return out

def main():
    db, root = sys.argv[1], os.path.abspath(sys.argv[2])
    want = [os.path.join(root, t) for t in sys.argv[3:]]
    entries = json.load(open(db))
    res = {}
    for w in want:
        m = [e for e in entries if absp(e['directory'], e['file']) == w]
        if len(m) != 1:
            res[os.path.relpath(w, root)] = {'error': f'{len(m)} entries'}
            continue
        src, kept, pp, dropped = split(m[0])
        res[os.path.relpath(w, root)] = {
            'output': m[0]['output'],
            'kept': [list(k) for k in dedupe(kept)],
            'kept_dups': len(kept) - len(dedupe(kept)),
            'pp': dedupe(pp), 'dropped': dropped}
    json.dump(res, sys.stdout, indent=1)

def derive(db_entries, tu_abs):
    """Kept/pp/dropped flags of the single compdb entry compiling tu_abs."""
    m = [e for e in db_entries if absp(e['directory'], e['file']) == tu_abs]
    if len(m) != 1:
        raise LookupError(f'{tu_abs}: {len(m)} compile_commands entries')
    src, kept, pp, dropped = split(m[0])
    return {'output': m[0]['output'], 'kept': [list(k) for k in dedupe(kept)],
            'pp': dedupe(pp), 'dropped': dropped}


if __name__ == '__main__':
    main()
