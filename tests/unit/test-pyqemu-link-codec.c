/*
 * The generated C codec of the pyqemu link schema (D52)
 *
 * Golden vectors: the encodings below were produced by the Python
 * protobuf runtime from pyqemu/link/link.proto (the D33 reference
 * codec); the C encoder must produce the same bytes and the C decoder
 * must read them back.  The malformed and edge-case vectors record what
 * protobuf accepts or refuses; the one deliberate difference is that
 * the C decoder refuses groups, which protobuf skips as unknown fields.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "net/pyqemu-link-proto.h"

#define BUF(s) { (const uint8_t *)(s), sizeof(s) - 1 }
#define STR(s) ((PqlBuf){ (const uint8_t *)(s), strlen(s) })

static const char golden_hello[] =
    "\x08\x01\x10\x01\x28\xb9\x60\x82\x01\x2a\x08\x01\x18\x02\x22\x02"
    "\x71\x30\x2a\x0f\x0a\x05\x74\x6f\x6b\x65\x6e\x12\x06\x73\x33\x63"
    "\x72\x00\x74\x32\x0f\x0a\x0b\x70\x6f\x72\x74\x2e\x73\x74\x72\x65"
    "\x61\x6d\x10\x01";
static const char golden_ports[] =
    "\x08\x05\x10\x02\x28\xb9\x60\xa2\x01\x0b\x0a\x09\x0a\x03\x65\x74"
    "\x68\x10\x07\x18\x03";
static const char golden_stream[] =
    "\x08\x16\x10\x07\x20\x03\x28\x85\x80\x80\x80\x80\x20\xfa\x01\x00";
static const char golden_ping[] =
    "\x08\x29\x10\x08\x18\x09\x28\x01\xaa\x02\x02\x08\x09";
static const char golden_pong[] =
    "\x08\x2a\x10\x09\x18\xac\x02\x28\x01\xb2\x02\x03\x08\xac\x02";
static const char golden_clock[] =
    "\x08\x21\x10\x0a\x28\x02\x9a\x02\x06\x08\x01\x10\x02\x18\x03";
static const char golden_bye[] =
    "\x08\x04\x10\x0b\x28\x03\x9a\x01\x10\x0a\x0e\x6e\x65\x74\x64\x65"
    "\x76\x20\x64\x65\x6c\x65\x74\x65\x64";
static const char golden_error[] =
    "\x08\x2b\x10\x0c\x18\x05\x20\x02\x28\x04\xba\x02\x24\x08\x0a\x12"
    "\x20\x4d\x53\x47\x5f\x4d\x4d\x49\x4f\x5f\x52\x45\x41\x44\x5f\x52"
    "\x45\x51\x20\x6e\x6f\x74\x20\x6e\x65\x67\x6f\x74\x69\x61\x74\x65"
    "\x64";
static const char golden_welcome[] =
    "\x08\x02\x10\x01\x8a\x01\x28\x08\x01\x1a\x0f\x0a\x0b\x70\x6f\x72"
    "\x74\x2e\x73\x74\x72\x65\x61\x6d\x10\x01\x22\x09\x0a\x03\x65\x74"
    "\x68\x10\x07\x18\x04\x32\x08\x30\x31\x32\x33\x61\x62\x63\x64";
static const char golden_refuse[] =
    "\x08\x03\x10\x01\x92\x01\x12\x08\x02\x12\x0e\x74\x6f\x6b\x65\x6e"
    "\x20\x72\x65\x6a\x65\x63\x74\x65\x64";
static const char golden_reset[] =
    "\x08\x28\x10\x03\xa2\x02\x03\x0a\x01\x72";

static bool buf_eq(PqlBuf b, const char *s, size_t len)
{
    return b.len == len && !memcmp(b.data, s, len);
}

static void check_encoding(const PqlEnvelope *env, const char *golden,
                           size_t len)
{
    GByteArray *out = g_byte_array_new();

    pql_envelope_encode(env, out);
    g_assert_cmpuint(out->len, ==, len);
    g_assert(!memcmp(out->data, golden, len));
    g_byte_array_unref(out);
}

static void decode(PqlEnvelope *env, const char *buf, size_t len)
{
    const char *err;

    memset(env, 0, sizeof(*env));
    err = pql_envelope_merge(env, (const uint8_t *)buf, len);
    g_assert_null(err);
}

static void test_hello(void)
{
    PqlCapability cap = { .name = STR("port.stream"), .version = 1 };
    PqlEnvelope env = {
        .type = PQL_MSG_HELLO, .seq = 1, .vtime_ns = 12345,
        .body_case = PQL_ENVELOPE_BODY_HELLO,
    };

    env.hello.major = 1;
    env.hello.peer_kind = PQL_PEER_QEMU;
    env.hello.peer_id = STR("q0");
    env.hello.has_auth = true;
    env.hello.auth.scheme = STR("token");
    env.hello.auth.credential = (PqlBuf)BUF("s3cr\0t");
    env.hello.caps = &cap;
    env.hello.n_caps = 1;
    check_encoding(&env, golden_hello, sizeof(golden_hello) - 1);

    decode(&env, golden_hello, sizeof(golden_hello) - 1);
    g_assert_cmpint(env.type, ==, PQL_MSG_HELLO);
    g_assert_cmpint(env.body_case, ==, PQL_ENVELOPE_BODY_HELLO);
    g_assert_cmpuint(env.vtime_ns, ==, 12345);
    g_assert_cmpint(env.hello.peer_kind, ==, PQL_PEER_QEMU);
    g_assert(buf_eq(env.hello.peer_id, "q0", 2));
    g_assert(env.hello.has_auth);
    g_assert(buf_eq(env.hello.auth.credential, "s3cr\0t", 6));
    g_assert_cmpuint(env.hello.n_caps, ==, 1);
    g_assert(buf_eq(env.hello.caps[0].name, "port.stream", 11));
    g_assert_cmpuint(env.hello.caps[0].version, ==, 1);
    pql_envelope_clear(&env);
}

static void test_ports(void)
{
    PqlPortDecl decl = {
        .name = STR("eth"), .kind = PQL_PORT_ETH, .dir = PQL_DIR_INOUT,
    };
    PqlEnvelope env = {
        .type = PQL_MSG_PORTS, .seq = 2, .vtime_ns = 12345,
        .body_case = PQL_ENVELOPE_BODY_PORTS,
    };

    env.ports.decls = &decl;
    env.ports.n_decls = 1;
    check_encoding(&env, golden_ports, sizeof(golden_ports) - 1);
}

static void test_events(void)
{
    PqlEnvelope env = {
        .type = PQL_MSG_STREAM_DATA, .seq = 7, .port = 3,
        .vtime_ns = (1ULL << 40) + 5, .body_case = PQL_ENVELOPE_BODY_STREAM,
    };

    /* an empty body arm is still written: it names the arm */
    check_encoding(&env, golden_stream, sizeof(golden_stream) - 1);
    decode(&env, golden_stream, sizeof(golden_stream) - 1);
    g_assert_cmpint(env.body_case, ==, PQL_ENVELOPE_BODY_STREAM);
    g_assert_cmpuint(env.port, ==, 3);
    g_assert_cmpuint(env.vtime_ns, ==, (1ULL << 40) + 5);

    env = (PqlEnvelope){
        .type = PQL_MSG_PING, .seq = 8, .corr_id = 9, .vtime_ns = 1,
        .body_case = PQL_ENVELOPE_BODY_PING, .ping.nonce = 9,
    };
    check_encoding(&env, golden_ping, sizeof(golden_ping) - 1);

    env = (PqlEnvelope){
        .type = PQL_MSG_PONG, .seq = 9, .corr_id = 300, .vtime_ns = 1,
        .body_case = PQL_ENVELOPE_BODY_PONG, .pong.nonce = 300,
    };
    check_encoding(&env, golden_pong, sizeof(golden_pong) - 1);
    decode(&env, golden_pong, sizeof(golden_pong) - 1);
    g_assert_cmpuint(env.pong.nonce, ==, 300);

    env = (PqlEnvelope){
        .type = PQL_MSG_CLOCK, .seq = 10, .vtime_ns = 2,
        .body_case = PQL_ENVELOPE_BODY_CLOCK,
        .clock = { .events_late = 1, .max_lateness_ns = 2,
                   .events_dropped = 3 },
    };
    check_encoding(&env, golden_clock, sizeof(golden_clock) - 1);

    env = (PqlEnvelope){
        .type = PQL_MSG_BYE, .seq = 11, .vtime_ns = 3,
        .body_case = PQL_ENVELOPE_BODY_BYE,
        .bye.reason = STR("netdev deleted"),
    };
    check_encoding(&env, golden_bye, sizeof(golden_bye) - 1);

    env = (PqlEnvelope){
        .type = PQL_MSG_ERROR, .seq = 12, .corr_id = 5, .port = 2,
        .vtime_ns = 4, .body_case = PQL_ENVELOPE_BODY_ERROR,
        .error = { .code = PQL_ERR_UNSUPPORTED,
                   .detail = STR("MSG_MMIO_READ_REQ not negotiated") },
    };
    check_encoding(&env, golden_error, sizeof(golden_error) - 1);
}

static void test_coordinator_frames(void)
{
    PqlEnvelope env;

    decode(&env, golden_welcome, sizeof(golden_welcome) - 1);
    g_assert_cmpint(env.body_case, ==, PQL_ENVELOPE_BODY_WELCOME);
    g_assert_cmpuint(env.welcome.major, ==, 1);
    g_assert_cmpuint(env.welcome.n_caps, ==, 1);
    g_assert_cmpuint(env.welcome.n_ports, ==, 1);
    g_assert(buf_eq(env.welcome.ports[0].name, "eth", 3));
    g_assert_cmpint(env.welcome.ports[0].kind, ==, PQL_PORT_ETH);
    g_assert_cmpuint(env.welcome.ports[0].id, ==, 4);
    g_assert(buf_eq(env.welcome.session_id, "0123abcd", 8));
    pql_envelope_clear(&env);

    decode(&env, golden_refuse, sizeof(golden_refuse) - 1);
    g_assert_cmpint(env.refuse.code, ==, PQL_ERR_AUTH);
    g_assert(buf_eq(env.refuse.reason, "token rejected", 14));
    pql_envelope_clear(&env);

    decode(&env, golden_reset, sizeof(golden_reset) - 1);
    g_assert_cmpint(env.type, ==, PQL_MSG_RESET);
    g_assert(buf_eq(env.reset.reason, "r", 1));
    pql_envelope_clear(&env);
}

typedef struct Vector {
    const char *name;
    const char *data;
    size_t len;
    bool ok;            /* what protobuf does, except for groups */
} Vector;

#define V(n, s, ok) { n, s, sizeof(s) - 1, ok }

static const Vector vectors[] = {
    V("varint of 11 bytes", "\x10\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff"
      "\x01", false),
    V("varint of 10 bytes", "\x10\xff\xff\xff\xff\xff\xff\xff\xff\xff\x7f",
      true),
    V("field 0", "\x00\x01", false),
    /* protobuf skips a group; the D6 contract has none: refused */
    V("group", "\x0b\x0c", false),
    V("wire type 6", "\x0e\x00", false),
    V("wire type 7", "\x0f\x00", false),
    V("length past the end", "\x82\x01\x05" "ab", false),
    V("truncated varint", "\x10", false),
    V("tag over 32 bits", "\xf8\xff\xff\xff\xff\x01\x00", false),
    V("unknown fields of every wire type",
      "\xa0\x06\x05\xa1\x06" "12345678" "\xa2\x06\x02" "ab" "\xa5\x06" "1234"
      "\x08\x16", true),
    V("known field of another wire type", "\x0a\x01x\x08\x16", true),
    V("overlong UTF-8", "\x82\x01\x04\x22\x02\xc0\x80", false),
    V("UTF-8 surrogate", "\x82\x01\x05\x22\x03\xed\xa0\x80", false),
    V("UTF-8 NUL", "\x82\x01\x03\x22\x01\x00", true),
    V("UTF-8 4 bytes", "\x82\x01\x06\x22\x04\xf0\x9f\x98\x80", true),
    V("UTF-8 above U+10FFFF", "\x82\x01\x06\x22\x04\xf4\x90\x80\x80", false),
    V("bytes are not UTF-8 checked", "\x82\x01\x05\x2a\x03\x12\x01\xff",
      true),
    V("submessage length past its end", "\x82\x01\x03\x22\x05" "a", false),
};

static void test_vectors(void)
{
    size_t i;

    for (i = 0; i < ARRAY_SIZE(vectors); i++) {
        PqlEnvelope env = { 0 };
        const char *err = pql_envelope_merge(&env,
                                             (const uint8_t *)vectors[i].data,
                                             vectors[i].len);

        if (vectors[i].ok != (err == NULL)) {
            g_test_message("%s: %s", vectors[i].name, err ? err : "accepted");
        }
        g_assert_true(vectors[i].ok == (err == NULL));
        pql_envelope_clear(&env);
    }
}

#define DECODE(env, s) decode(env, s, sizeof(s) - 1)

static void test_merge_rules(void)
{
    PqlEnvelope env;

    /* the last scalar wins */
    DECODE(&env, "\x08\x01\x08\x16\x10\x05\x10\x06");
    g_assert_cmpint(env.type, ==, PQL_MSG_STREAM_DATA);
    g_assert_cmpuint(env.seq, ==, 6);

    /* a uint32 keeps the low 32 bits; an enum is an open int32 */
    DECODE(&env, "\x20\xff\xff\xff\xff\x1f");
    g_assert_cmpuint(env.port, ==, UINT32_MAX);
    DECODE(&env, "\x08\xff\xff\xff\xff\xff\xff\xff\xff\xff\x01");
    g_assert_cmpint(env.type, ==, -1);

    /* another oneof member replaces the first (its arrays are freed) */
    DECODE(&env, "\x82\x01\x08\x22\x02q0\x32\x02\x10\x01"
           "\x9a\x01\x03\x0a\x01x");
    g_assert_cmpint(env.body_case, ==, PQL_ENVELOPE_BODY_BYE);
    g_assert_cmpuint(env.hello.n_caps, ==, 0);
    g_assert_null(env.hello.caps);
    g_assert(buf_eq(env.bye.reason, "x", 1));
    pql_envelope_clear(&env);

    /* the same member twice merges, as does a singular submessage */
    DECODE(&env, "\x82\x01\x02\x08\x01\x82\x01\x02\x10\x02");
    g_assert_cmpuint(env.hello.major, ==, 1);
    g_assert_cmpuint(env.hello.minor, ==, 2);
    DECODE(&env, "\x82\x01\x0e\x2a\x05\x0a\x03" "abc" "\x2a\x05\x12\x03" "def");
    g_assert(buf_eq(env.hello.auth.scheme, "abc", 3));
    g_assert(buf_eq(env.hello.auth.credential, "def", 3));

    /* repeated members append */
    DECODE(&env, "\x82\x01\x0c\x32\x04\x0a\x02" "aa" "\x32\x04\x0a\x02" "bb");
    g_assert_cmpuint(env.hello.n_caps, ==, 2);
    g_assert(buf_eq(env.hello.caps[1].name, "bb", 2));
    pql_envelope_clear(&env);
}

static void test_many_repeated(void)
{
    GByteArray *in = g_byte_array_new();
    GByteArray *hello = g_byte_array_new();
    PqlEnvelope env;
    int i;

    for (i = 0; i < 1000; i++) {
        pql_put_bytes_field(hello, 6, (const uint8_t *)"\x10\x01", 2);
    }
    pql_put_bytes_field(in, 16, hello->data, hello->len);
    decode(&env, (const char *)in->data, in->len);
    g_assert_cmpuint(env.hello.n_caps, ==, 1000);
    g_assert_cmpuint(env.hello.caps[999].version, ==, 1);
    pql_envelope_clear(&env);
    g_byte_array_unref(in);
    g_byte_array_unref(hello);
}

static void test_names(void)
{
    g_assert_cmpstr(pql_msg_type_name(PQL_MSG_STREAM_DATA), ==,
                    "MSG_STREAM_DATA");
    g_assert_null(pql_msg_type_name(99));
    g_assert_cmpstr(pql_error_code_name(PQL_ERR_UNSUPPORTED), ==,
                    "ERR_UNSUPPORTED");
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    g_test_add_func("/pyqemu-link-codec/hello", test_hello);
    g_test_add_func("/pyqemu-link-codec/ports", test_ports);
    g_test_add_func("/pyqemu-link-codec/events", test_events);
    g_test_add_func("/pyqemu-link-codec/coordinator-frames",
                    test_coordinator_frames);
    g_test_add_func("/pyqemu-link-codec/vectors", test_vectors);
    g_test_add_func("/pyqemu-link-codec/merge-rules", test_merge_rules);
    g_test_add_func("/pyqemu-link-codec/many-repeated", test_many_repeated);
    g_test_add_func("/pyqemu-link-codec/names", test_names);
    return g_test_run();
}
