# Local harness code (qemu:U7); not QEMU source and not pxdgen code.
# Copied from the U52 scratch /tmp/opencode/u6b-probe/gen_stub.py; the
# matching logic is unchanged, wrapped in stub() so the harness can import
# it.  Builds a Cython stub naming every defined struct (sizeof) and every
# function (address-of) of one generated pxd.
import re
import sys


def stub(pxd, mod):
    with open(pxd) as f:
        lines = f.read().splitlines()
    structs, funcs = [], []
    i = 0
    while i < len(lines):
        line = lines[i]
        # qemu:U92: a C tag with no same-name typedef is declared
        # `struct X:` (Cython spells it `struct X`), a typedef'd one
        # `ctypedef struct X:`; both are named.
        m = re.match(r'^    (?:ctypedef )?struct (\w+):$', line)
        if m:
            body = []
            j = i + 1
            while j < len(lines) and lines[j].startswith('        '):
                body.append(lines[j].strip())
                j += 1
            if (body and body != ['pass']
                    and not m.group(1).startswith('pxdgen_anon')):
                structs.append(m.group(1))
            i = j
            continue
        m = re.match(r'^    (?!ctypedef|cdef|extern|#)[^()]*?\b(\w+)\((.*)\)$',
                     line)
        if m and m.group(1) not in funcs:
            funcs.append(m.group(1))
        i += 1
    out = ['# cython: language_level=3', f'cimport {mod} as m',
           'cdef size_t s = 0', 'cdef void* p = NULL']
    out += [f's += sizeof(m.{s})' for s in structs]
    out += [f'p = <void*>&m.{f}' for f in funcs]
    return '\n'.join(out) + '\n'


if __name__ == '__main__':
    sys.stdout.write(stub(sys.argv[1], sys.argv[2]))
