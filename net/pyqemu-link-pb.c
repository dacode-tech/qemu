/*
 * Protobuf wire primitives of the x-pyqemu-link codec
 *
 * See pyqemu-link-pb.h.  The decoder follows proto3 parsing: a varint
 * has at most ten bytes, a tag names a field number of at least 1, a
 * length never reaches past its buffer, unknown fields of wire types 0,
 * 1, 2 and 5 are skipped, and groups (wire types 3 and 4) and the
 * undefined wire types 6 and 7 are refused.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "net/pyqemu-link-pb.h"

#define PQL_MAX_VARINT 10

const char *pql_read_varint(PqlReader *r, uint64_t *v)
{
    uint64_t value = 0;
    int i;

    for (i = 0; i < PQL_MAX_VARINT; i++) {
        uint8_t byte;

        if (r->p >= r->end) {
            return "varint past the end of the buffer";
        }
        byte = *r->p++;
        /* bits past 64 in the tenth byte are dropped, as protobuf does */
        value |= (uint64_t)(byte & 0x7f) << (7 * i);
        if (!(byte & 0x80)) {
            *v = value;
            return NULL;
        }
    }
    return "varint longer than 10 bytes";
}

const char *pql_read_tag(PqlReader *r, uint32_t *field, unsigned *wt)
{
    uint64_t tag;
    const char *err = pql_read_varint(r, &tag);

    if (err) {
        return err;
    }
    if (tag > UINT32_MAX) {
        return "tag out of range";
    }
    if ((tag >> 3) == 0) {
        return "field number 0";
    }
    *field = tag >> 3;
    *wt = tag & 7;
    return NULL;
}

const char *pql_read_len(PqlReader *r, PqlBuf *out)
{
    uint64_t len;
    const char *err = pql_read_varint(r, &len);

    if (err) {
        return err;
    }
    if (len > INT32_MAX || len > (uint64_t)(r->end - r->p)) {
        return "length past the end of the buffer";
    }
    out->data = r->p;
    out->len = len;
    r->p += len;
    return NULL;
}

const char *pql_skip(PqlReader *r, unsigned wt)
{
    uint64_t v;
    PqlBuf b;

    switch (wt) {
    case PQL_WT_VARINT:
        return pql_read_varint(r, &v);
    case PQL_WT_I64:
        if (r->end - r->p < 8) {
            return "fixed64 past the end of the buffer";
        }
        r->p += 8;
        return NULL;
    case PQL_WT_LEN:
        return pql_read_len(r, &b);
    case PQL_WT_I32:
        if (r->end - r->p < 4) {
            return "fixed32 past the end of the buffer";
        }
        r->p += 4;
        return NULL;
    case PQL_WT_SGROUP:
    case PQL_WT_EGROUP:
        return "groups are not supported";
    default:
        return "invalid wire type";
    }
}

bool pql_utf8_valid(const uint8_t *s, size_t len)
{
    size_t i = 0;

    while (i < len) {
        uint8_t c = s[i];
        uint32_t cp;
        size_t n, k;

        if (c < 0x80) {
            i++;
            continue;
        } else if (c >= 0xc2 && c <= 0xdf) {
            n = 1;
            cp = c & 0x1f;
        } else if (c >= 0xe0 && c <= 0xef) {
            n = 2;
            cp = c & 0x0f;
        } else if (c >= 0xf0 && c <= 0xf4) {
            n = 3;
            cp = c & 0x07;
        } else {
            return false;
        }
        if (len - i <= n) {
            return false;
        }
        for (k = 1; k <= n; k++) {
            if ((s[i + k] & 0xc0) != 0x80) {
                return false;
            }
            cp = (cp << 6) | (s[i + k] & 0x3f);
        }
        if ((n == 2 && cp < 0x800) || (n == 3 && cp < 0x10000) ||
            cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) {
            return false;
        }
        i += n + 1;
    }
    return true;
}

void pql_put_varint(GByteArray *out, uint64_t v)
{
    uint8_t buf[PQL_MAX_VARINT];
    int n = 0;

    do {
        buf[n] = v & 0x7f;
        v >>= 7;
        if (v) {
            buf[n] |= 0x80;
        }
        n++;
    } while (v);
    g_byte_array_append(out, buf, n);
}

static void pql_put_tag(GByteArray *out, uint32_t field, unsigned wt)
{
    pql_put_varint(out, ((uint64_t)field << 3) | wt);
}

void pql_put_varint_field(GByteArray *out, uint32_t field, uint64_t v)
{
    if (v) {
        pql_put_tag(out, field, PQL_WT_VARINT);
        pql_put_varint(out, v);
    }
}

void pql_put_bytes_field(GByteArray *out, uint32_t field,
                         const uint8_t *data, size_t len)
{
    pql_put_tag(out, field, PQL_WT_LEN);
    pql_put_varint(out, len);
    if (len) {
        g_byte_array_append(out, data, len);
    }
}

void pql_put_buf_field(GByteArray *out, uint32_t field, PqlBuf b)
{
    if (b.len) {
        pql_put_bytes_field(out, field, b.data, b.len);
    }
}
