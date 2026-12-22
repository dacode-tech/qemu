/*
 * Protobuf wire primitives of the x-pyqemu-link codec
 *
 * The generated codec of pyqemu/link/link.proto (D52,
 * scripts/pyqemu-link-codegen.py) is built on these helpers.  They
 * implement the proto3 binary wire format only: varints, tags,
 * length-delimited fields and the skipping of unknown fields.  There is
 * no schema here; the schema lives in link.proto alone.
 *
 * Decoding never allocates for strings and bytes: a PqlBuf points into
 * the buffer being decoded, which must outlive the decoded message.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef NET_PYQEMU_LINK_PB_H
#define NET_PYQEMU_LINK_PB_H

/* proto wire types */
#define PQL_WT_VARINT 0
#define PQL_WT_I64    1
#define PQL_WT_LEN    2
#define PQL_WT_SGROUP 3
#define PQL_WT_EGROUP 4
#define PQL_WT_I32    5

/* A string or bytes value: borrowed, not NUL-terminated. */
typedef struct PqlBuf {
    const uint8_t *data;
    size_t len;
} PqlBuf;

/* A decoding cursor over [p, end). */
typedef struct PqlReader {
    const uint8_t *p;
    const uint8_t *end;
} PqlReader;

/*
 * The readers return NULL on success, else a static description of the
 * fault; the cursor is then unspecified.
 */
const char *pql_read_varint(PqlReader *r, uint64_t *v);
const char *pql_read_tag(PqlReader *r, uint32_t *field, unsigned *wt);
const char *pql_read_len(PqlReader *r, PqlBuf *out);
const char *pql_skip(PqlReader *r, unsigned wt);

/* Well-formed UTF-8 (RFC 3629: no overlong forms, no surrogates). */
bool pql_utf8_valid(const uint8_t *s, size_t len);

/* Encoders; a field at its proto3 default (0, empty) is omitted. */
void pql_put_varint(GByteArray *out, uint64_t v);
void pql_put_varint_field(GByteArray *out, uint32_t field, uint64_t v);
void pql_put_buf_field(GByteArray *out, uint32_t field, PqlBuf b);
/* A length-delimited field written even when empty (a submessage). */
void pql_put_bytes_field(GByteArray *out, uint32_t field,
                         const uint8_t *data, size_t len);

#endif /* NET_PYQEMU_LINK_PB_H */
