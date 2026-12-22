#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""
Generate the C codec of the pyqemu link schema (D52).

Reads pyqemu/link/link.proto, the normative schema of the D6 wire
contract, and writes a C header and source with one struct per message,
one set of constants per enum, and a proto3 decoder and encoder per
message.  The generated code uses the wire primitives of
net/pyqemu-link-pb.h; no protobuf runtime is involved.  The output
depends only on the .proto text (no time stamp, no absolute path) and
is a build output, never checked in.

Only the subset of proto3 that link.proto uses is accepted: ``syntax``,
``package``, top-level ``enum`` and ``message`` declarations, singular
and ``repeated`` fields of the types uint32, uint64, bool, string,
bytes, an enum or a message, and ``oneof`` groups of message fields.
Anything else (imports, options, nested declarations, maps, reserved
ranges, other scalar types, repeated scalars, scalar oneof members) is
refused with an error naming the line, so a schema change outside the
subset fails the build instead of producing a wrong codec.

Usage: pyqemu-link-codegen.py <link.proto> <out.h> <out.c>
"""

import os
import re
import sys
from typing import Dict, List, NoReturn, Optional, Tuple


SCALARS = {
    # proto type: (C type, wire type)
    'uint32': ('uint32_t', 'VARINT'),
    'uint64': ('uint64_t', 'VARINT'),
    'bool': ('bool', 'VARINT'),
    'string': ('PqlBuf', 'LEN'),
    'bytes': ('PqlBuf', 'LEN'),
}
MAX_FIELD = (1 << 29) - 1
RESERVED = range(19000, 20000)
UNSUPPORTED = ('optional', 'required', 'map', 'reserved', 'option',
               'message', 'enum', 'extensions', 'extend', 'group',
               'import', 'service')

TOKEN = re.compile(r'\s*(?:(?P<id>[A-Za-z_][A-Za-z0-9_.]*)|'
                   r'(?P<num>-?[0-9]+)|(?P<str>"[^"\n]*")|(?P<sym>[{}=;]))')


class Field:  # pylint: disable=too-few-public-methods
    """One field of a message."""

    # pylint: disable=too-many-arguments,too-many-positional-arguments
    def __init__(self, ftype: str, name: str, number: int, repeated: bool,
                 oneof: Optional[str], line: int):
        self.type = ftype
        self.name = name
        self.number = number
        self.repeated = repeated
        self.oneof = oneof
        self.line = line
        self.kind = ''          # scalar, enum or message, set by check

    @property
    def wire(self) -> str:
        """The proto wire type of the field: VARINT or LEN."""
        if self.kind == 'message':
            return 'LEN'
        if self.kind == 'enum':
            return 'VARINT'
        return SCALARS[self.type][1]


class Message:  # pylint: disable=too-few-public-methods
    """One message declaration."""

    def __init__(self, name: str, line: int):
        self.name = name
        self.line = line
        self.fields: List[Field] = []
        self.oneofs: List[str] = []


class Enum:  # pylint: disable=too-few-public-methods
    """One enum declaration."""

    def __init__(self, name: str, line: int):
        self.name = name
        self.line = line
        self.values: List[Tuple[str, int]] = []


class Parser:
    """A parser of the supported proto3 subset."""

    def __init__(self, path: str, text: str):
        self.path = path
        self.toks: List[Tuple[str, str, int]] = []
        for lineno, line in enumerate(text.splitlines(), 1):
            line = line.split('//', 1)[0]
            pos = 0
            while line[pos:].strip():
                m = TOKEN.match(line, pos)
                if m is None:
                    self.fail(lineno,
                              f'unexpected text {line[pos:].strip()!r}')
                kind = m.lastgroup or ''
                self.toks.append((kind, m.group(kind), lineno))
                pos = m.end()
        self.pos = 0
        self.enums: List[Enum] = []
        self.messages: List[Message] = []
        self.package = ''

    def fail(self, line: int, msg: str) -> NoReturn:
        """Report an error at ``line`` and exit."""
        sys.stderr.write(f'{self.path}:{line}: {msg}\n')
        sys.exit(1)

    def peek(self) -> Tuple[str, str, int]:
        """The next token, ('eof', '', line) at the end."""
        if self.pos >= len(self.toks):
            line = self.toks[-1][2] if self.toks else 0
            return ('eof', '', line)
        return self.toks[self.pos]

    def take(self, kind: str, value: Optional[str] = None) -> Tuple[str, int]:
        """Consume a token of ``kind`` (and ``value``)."""
        tok = self.peek()
        if tok[0] != kind or (value is not None and tok[1] != value):
            want = value or kind
            self.fail(tok[2], f'expected {want}, found {tok[1] or tok[0]!r}')
        self.pos += 1
        return tok[1], tok[2]

    def number(self) -> int:
        """Consume an integer."""
        text, _ = self.take('num')
        return int(text)

    def parse(self) -> None:
        """Parse the whole file."""
        self.take('id', 'syntax')
        self.take('sym', '=')
        value, line = self.take('str')
        if value != '"proto3"':
            self.fail(line, f'syntax {value}: only proto3 is supported')
        self.take('sym', ';')
        while self.peek()[0] != 'eof':
            word, line = self.take('id')
            if word == 'package':
                self.package, _ = self.take('id')
                self.take('sym', ';')
            elif word == 'enum':
                self.parse_enum(line)
            elif word == 'message':
                self.parse_message(line)
            else:
                self.fail(line, f'{word!r} is outside the supported subset')

    def parse_enum(self, line: int) -> None:
        """Parse an enum body."""
        name, _ = self.take('id')
        enum = Enum(name, line)
        self.take('sym', '{')
        while self.peek()[1] != '}':
            value, vline = self.take('id')
            if value in UNSUPPORTED:
                self.fail(vline, f'{value!r} is outside the supported subset')
            self.take('sym', '=')
            number = self.number()
            self.take('sym', ';')
            enum.values.append((value, number))
        self.take('sym', '}')
        self.enums.append(enum)

    def parse_field(self, msg: Message, oneof: Optional[str]) -> None:
        """Parse one field declaration."""
        word, line = self.take('id')
        repeated = False
        if word == 'repeated':
            if oneof is not None:
                self.fail(line, 'repeated field in a oneof')
            repeated = True
            word, line = self.take('id')
        if word in UNSUPPORTED or word == 'oneof':
            self.fail(line, f'{word!r} is outside the supported subset')
        name, _ = self.take('id')
        self.take('sym', '=')
        number = self.number()
        if self.peek()[1] != ';':
            self.fail(self.peek()[2], 'field options are not supported')
        self.take('sym', ';')
        msg.fields.append(Field(word, name, number, repeated, oneof, line))

    def parse_message(self, line: int) -> None:
        """Parse a message body."""
        name, _ = self.take('id')
        msg = Message(name, line)
        self.take('sym', '{')
        while self.peek()[1] != '}':
            if self.peek()[1] == 'oneof':
                self.take('id', 'oneof')
                group, _ = self.take('id')
                msg.oneofs.append(group)
                self.take('sym', '{')
                while self.peek()[1] != '}':
                    self.parse_field(msg, group)
                self.take('sym', '}')
            else:
                self.parse_field(msg, None)
        self.take('sym', '}')
        self.messages.append(msg)

    def check(self) -> List[Message]:
        """Validate the schema; return the messages in definition order
        (every message after the messages it contains)."""
        # pylint: disable=too-many-branches
        names: Dict[str, int] = {}
        for decl in [*self.enums, *self.messages]:
            if decl.name in names:
                self.fail(decl.line, f'{decl.name} declared twice')
            names[decl.name] = decl.line
        enums = {e.name: e for e in self.enums}
        msgs = {m.name: m for m in self.messages}
        for enum in self.enums:
            if not enum.values or enum.values[0][1] != 0:
                self.fail(enum.line, f'{enum.name}: the first value must be 0')
            seen_values = set()
            for value, number in enum.values:
                if value in seen_values:
                    self.fail(enum.line, f'{enum.name}.{value} twice')
                seen_values.add(value)
                if not -(1 << 31) <= number < (1 << 31):
                    self.fail(enum.line, f'{enum.name}.{value} out of range')
        for msg in self.messages:
            seen_numbers = set()
            seen_fields = set()
            for f in msg.fields:
                if f.number in seen_numbers or \
                   not 1 <= f.number <= MAX_FIELD or f.number in RESERVED:
                    self.fail(f.line, f'{msg.name}.{f.name}: field number '
                              f'{f.number} invalid or repeated')
                if f.name in seen_fields or f.name in msg.oneofs:
                    self.fail(f.line, f'{msg.name}.{f.name} declared twice')
                seen_numbers.add(f.number)
                seen_fields.add(f.name)
                if f.type in SCALARS:
                    f.kind = 'scalar'
                elif f.type in enums:
                    f.kind = 'enum'
                elif f.type in msgs:
                    f.kind = 'message'
                else:
                    self.fail(f.line, f'{msg.name}.{f.name}: type {f.type} '
                              f'is outside the supported subset')
                if f.repeated and f.kind != 'message':
                    self.fail(f.line, f'{msg.name}.{f.name}: repeated '
                              f'scalars are outside the supported subset')
                if f.oneof is not None and f.kind != 'message':
                    self.fail(f.line, f'{msg.name}.{f.name}: scalar oneof '
                              f'members are outside the supported subset')
        order: List[Message] = []
        state: Dict[str, int] = {}

        def visit(msg: Message, line: int) -> None:
            if state.get(msg.name) == 2:
                return
            if state.get(msg.name) == 1:
                self.fail(line, f'{msg.name} contains itself')
            state[msg.name] = 1
            for f in msg.fields:
                if f.kind == 'message':
                    visit(msgs[f.type], f.line)
            state[msg.name] = 2
            order.append(msg)

        for msg in self.messages:
            visit(msg, msg.line)
        return order


def snake(name: str) -> str:
    """CamelCase -> snake_case."""
    return re.sub(r'(?<=[a-z0-9])(?=[A-Z])', '_', name).lower()


def ctype(name: str) -> str:
    """The C type of a message."""
    return 'Pql' + name


def case_const(msg: Message, group: str, f: Optional[Field]) -> str:
    """The C constant of a oneof member (None: not set)."""
    tail = f.name.upper() if f is not None else 'NOT_SET'
    return f'PQL_{snake(msg.name).upper()}_{group.upper()}_{tail}'


class Emitter:
    """The C writer."""

    def __init__(self, parser: Parser, order: List[Message], header: str):
        self.p = parser
        self.order = order
        self.header = header

    def banner(self) -> str:
        """The comment at the top of each output."""
        return ('/*\n'
                f' * Generated from {self.p.path} by\n'
                ' * scripts/pyqemu-link-codegen.py.  Do not edit: a build '
                'output (D52).\n'
                ' *\n'
                # split so that checkpatch does not read it as this
                # script's own tag
                ' * SPDX-License-' 'Identifier: GPL-2.0-or-later\n'
                ' */\n')

    def gen_h(self) -> str:
        """The header."""
        guard = 'PYQEMU_LINK_PROTO_H'
        out = [self.banner(), f'#ifndef {guard}', f'#define {guard}', '',
               '#include "net/pyqemu-link-pb.h"', '']
        for enum in self.p.enums:
            out.append(f'/* enum {self.p.package}.{enum.name} */')
            out.append('enum {')
            for value, number in enum.values:
                out.append(f'    PQL_{value} = {number},')
            out.append('};')
            out.append(f'const char *pql_{snake(enum.name)}_name(int32_t v);')
            out.append('')
        for msg in self.order:
            out.extend(self.struct(msg))
        for msg in self.order:
            n = snake(msg.name)
            t = ctype(msg.name)
            out.append(f'void pql_{n}_clear({t} *m);')
            out.append(f'const char *pql_{n}_merge({t} *m, const uint8_t *buf,'
                       f' size_t len);')
            out.append(f'void pql_{n}_encode(const {t} *m, GByteArray *out);')
        out.extend(['', f'#endif /* {guard} */', ''])
        return '\n'.join(out)

    def struct(self, msg: Message) -> List[str]:
        """The C struct of a message."""
        t = ctype(msg.name)
        out = [f'/* message {self.p.package}.{msg.name} */',
               f'typedef struct {t} {{']
        if not msg.fields:
            out.append('    char unused;')
        for group in msg.oneofs:
            out.append('    enum {')
            out.append(f'        {case_const(msg, group, None)} = 0,')
            for f in msg.fields:
                if f.oneof == group:
                    out.append(f'        {case_const(msg, group, f)} = '
                               f'{f.number},')
            out.append(f'    }} {group}_case;')
        for f in msg.fields:
            if f.kind == 'scalar':
                out.append(f'    {SCALARS[f.type][0]} {f.name};')
            elif f.kind == 'enum':
                out.append(f'    int32_t {f.name}; /* {f.type} */')
            elif f.repeated:
                out.append(f'    {ctype(f.type)} *{f.name};')
                out.append(f'    size_t n_{f.name};')
            elif f.oneof is not None:
                out.append(f'    {ctype(f.type)} {f.name}; '
                           f'/* oneof {f.oneof} */')
            else:
                out.append(f'    bool has_{f.name};')
                out.append(f'    {ctype(f.type)} {f.name};')
        out.extend([f'}} {t};', ''])
        return out

    def gen_c(self) -> str:
        """The source."""
        out = [self.banner(), '#include "qemu/osdep.h"',
               f'#include "{self.header}"', '']
        for enum in self.p.enums:
            out.append(f'const char *pql_{snake(enum.name)}_name(int32_t v)')
            out.append('{')
            out.append('    switch (v) {')
            for value, number in enum.values:
                out.append(f'    case {number}:')
                out.append(f'        return "{value}";')
            out.append('    default:')
            out.append('        return NULL;')
            out.append('    }')
            out.append('}')
            out.append('')
        for msg in self.order:
            out.extend(self.clear(msg))
            out.extend(self.oneof_clear(msg))
            out.extend(self.merge(msg))
            out.extend(self.encode(msg))
        return '\n'.join(out)

    def clear(self, msg: Message) -> List[str]:
        """pql_<msg>_clear: free the arrays, zero the struct."""
        out = [f'void pql_{snake(msg.name)}_clear({ctype(msg.name)} *m)', '{']
        if any(f.repeated for f in msg.fields):
            out.append('    size_t i;')
            out.append('')
        for f in msg.fields:
            if f.kind != 'message':
                continue
            fn = f'pql_{snake(f.type)}_clear'
            if f.repeated:
                out.append(f'    for (i = 0; i < m->n_{f.name}; i++) {{')
                out.append(f'        {fn}(&m->{f.name}[i]);')
                out.append('    }')
                out.append(f'    g_free(m->{f.name});')
            else:
                out.append(f'    {fn}(&m->{f.name});')
        out.append('    memset(m, 0, sizeof(*m));')
        out.extend(['}', ''])
        return out

    def oneof_clear(self, msg: Message) -> List[str]:
        """Static helpers that reset a oneof group (merge calls them when
        another member of the group arrives)."""
        n = snake(msg.name)
        t = ctype(msg.name)
        out = []
        for group in msg.oneofs:
            out += [f'static void pql_{n}_clear_{group}({t} *m)', '{',
                    f'    switch (m->{group}_case) {{']
            for f in msg.fields:
                if f.oneof == group:
                    out += [f'    case {case_const(msg, group, f)}:',
                            f'        pql_{snake(f.type)}_clear('
                            f'&m->{f.name});',
                            '        break;']
            out += ['    default:', '        break;', '    }',
                    f'    m->{group}_case = {case_const(msg, group, None)};',
                    '}', '']
        return out

    def merge(self, msg: Message) -> List[str]:
        """pql_<msg>_merge: proto3 parse-and-merge of one encoded message."""
        t = ctype(msg.name)
        out = [f'const char *pql_{snake(msg.name)}_merge({t} *m, '
               f'const uint8_t *buf, size_t len)', '{']
        need_v = any(f.wire == 'VARINT' for f in msg.fields)
        need_b = any(f.wire == 'LEN' for f in msg.fields)
        out.append('    PqlReader r = { buf, buf + len };')
        out.append('    const char *err;')
        out.append('    uint32_t field;')
        out.append('    unsigned wt;')
        if need_v:
            out.append('    uint64_t v;')
        if need_b:
            out.append('    PqlBuf b;')
        if not msg.fields:
            out.append('')
            out.append('    (void)m;')
        out.append('')
        out.append('    while (r.p < r.end) {')
        out.append('        err = pql_read_tag(&r, &field, &wt);')
        out.append('        if (err) {')
        out.append('            return err;')
        out.append('        }')
        if msg.fields:
            out.append('        switch (field) {')
            for f in msg.fields:
                out.extend(self.merge_field(msg, f))
            out.append('        default:')
            out.append('            break;')
            out.append('        }')
        out.append('        /* an unknown field, or a known one of another '
                   'wire type */')
        out.append('        err = pql_skip(&r, wt);')
        out.append('        if (err) {')
        out.append('            return err;')
        out.append('        }')
        out.append('    }')
        out.append('    return NULL;')
        out.extend(['}', ''])
        return out

    def merge_field(self, msg: Message, f: Field) -> List[str]:
        """The switch case of one field in merge."""
        ind = ' ' * 16
        out = [f'        case {f.number}: /* {f.name} */',
               f'            if (wt == PQL_WT_{f.wire}) {{']
        if f.wire == 'VARINT':
            out += [f'{ind}err = pql_read_varint(&r, &v);']
        else:
            out += [f'{ind}err = pql_read_len(&r, &b);']
        out += [f'{ind}if (err) {{', f'{ind}    return err;', f'{ind}}}']
        if f.kind == 'enum':
            # proto3 enums are open int32 values; protobuf truncates
            out.append(f'{ind}m->{f.name} = (int32_t)(uint32_t)v;')
        elif f.type == 'uint32':
            out.append(f'{ind}m->{f.name} = (uint32_t)v;')
        elif f.type == 'uint64':
            out.append(f'{ind}m->{f.name} = v;')
        elif f.type == 'bool':
            out.append(f'{ind}m->{f.name} = v != 0;')
        elif f.type == 'string':
            out += [f'{ind}if (!pql_utf8_valid(b.data, b.len)) {{',
                    f'{ind}    return "string field is not valid UTF-8";',
                    f'{ind}}}',
                    f'{ind}m->{f.name} = b;']
        elif f.type == 'bytes':
            out.append(f'{ind}m->{f.name} = b;')
        else:
            sub = f'pql_{snake(f.type)}_merge'
            if f.repeated:
                cnt = f'm->n_{f.name}'
                out += [f'{ind}/* grow at 0 and at every power of two */',
                        f'{ind}if (({cnt} & ({cnt} - 1)) == 0) {{',
                        f'{ind}    m->{f.name} = g_renew({ctype(f.type)}, '
                        f'm->{f.name},',
                        f'{ind}                        '
                        f'{cnt} ? {cnt} * 2 : 1);',
                        f'{ind}}}',
                        f'{ind}memset(&m->{f.name}[{cnt}], 0, '
                        f'sizeof(m->{f.name}[0]));',
                        f'{ind}{cnt}++;',
                        f'{ind}err = {sub}(&m->{f.name}[{cnt} - 1], '
                        f'b.data, b.len);']
            elif f.oneof is not None:
                case = case_const(msg, f.oneof, f)
                out += [f'{ind}if (m->{f.oneof}_case != {case}) {{',
                        f'{ind}    /* another member was set: replace it */',
                        f'{ind}    pql_{snake(msg.name)}_clear_{f.oneof}(m);',
                        f'{ind}    m->{f.oneof}_case = {case};',
                        f'{ind}}}',
                        f'{ind}err = {sub}(&m->{f.name}, b.data, b.len);']
            else:
                out += [f'{ind}m->has_{f.name} = true;',
                        f'{ind}err = {sub}(&m->{f.name}, b.data, b.len);']
            out += [f'{ind}if (err) {{', f'{ind}    return err;', f'{ind}}}']
        out += [f'{ind}continue;', '            }', '            break;']
        return out

    def encode(self, msg: Message) -> List[str]:
        """pql_<msg>_encode: append the encoding, fields in number order,
        proto3 defaults omitted, a set oneof member always present."""
        t = ctype(msg.name)
        out = [f'void pql_{snake(msg.name)}_encode(const {t} *m, '
               f'GByteArray *out)', '{']
        subs = [f for f in msg.fields if f.kind == 'message']
        if any(f.repeated for f in subs):
            out.append('    size_t i;')
        if subs:
            out.append('    GByteArray *sub = g_byte_array_new();')
            out.append('')
        if not msg.fields:
            out.append('    (void)m;')
            out.append('    (void)out;')
        for f in sorted(msg.fields, key=lambda x: x.number):
            if f.kind == 'enum':
                out.append(f'    pql_put_varint_field(out, {f.number}, '
                           f'(uint64_t)(int64_t)m->{f.name});')
            elif f.type in ('uint32', 'uint64'):
                out.append(f'    pql_put_varint_field(out, {f.number}, '
                           f'm->{f.name});')
            elif f.type == 'bool':
                out.append(f'    pql_put_varint_field(out, {f.number}, '
                           f'm->{f.name} ? 1 : 0);')
            elif f.type in ('string', 'bytes'):
                out.append(f'    pql_put_buf_field(out, {f.number}, '
                           f'm->{f.name});')
            else:
                enc = f'pql_{snake(f.type)}_encode'
                put = ['g_byte_array_set_size(sub, 0);',
                       f'{enc}(&m->{f.name}{{IDX}}, sub);',
                       f'pql_put_bytes_field(out, {f.number}, sub->data, '
                       f'sub->len);']
                if f.repeated:
                    out.append(f'    for (i = 0; i < m->n_{f.name}; i++) {{')
                    out += ['        ' + s.replace('{IDX}', '[i]')
                            for s in put]
                    out.append('    }')
                else:
                    cond = f'm->has_{f.name}' if f.oneof is None else \
                        f'm->{f.oneof}_case == {case_const(msg, f.oneof, f)}'
                    out.append(f'    if ({cond}) {{')
                    out += ['        ' + s.replace('{IDX}', '') for s in put]
                    out.append('    }')
        if subs:
            out.append('    g_byte_array_unref(sub);')
        out.extend(['}', ''])
        return out


def main() -> None:
    """Command line entry."""
    if len(sys.argv) != 4:
        sys.stderr.write(__doc__ or '')
        sys.exit(2)
    src, out_h, out_c = sys.argv[1:]
    with open(src, encoding='utf-8') as f:
        text = f.read()
    # name the schema by a stable path, not the build's absolute one
    shown = 'pyqemu/link/' + os.path.basename(src)
    parser = Parser(shown, text)
    parser.parse()
    order = parser.check()
    emitter = Emitter(parser, order, os.path.basename(out_h))
    for path, data in ((out_h, emitter.gen_h()), (out_c, emitter.gen_c())):
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(data)


if __name__ == '__main__':
    main()
