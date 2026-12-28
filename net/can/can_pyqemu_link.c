/*
 * can-host-pyqemu-link: a QEMU CAN bus on a pyqemu link PORT_CAN port
 *
 * Fork-only (D77 O2 stage B), compiled only with --enable-pyqemu-link
 * (CONFIG_PYQEMU_LINK, default off).  A user-creatable can-host object,
 * like can-host-socketcan, that joins the can-bus of its "canbus" link
 * to one PORT_CAN port of a pyqemu link session.  The object is a peer
 * of the pyqemu link coordinator speaking the D6 wire contract
 * (pyqemu/link/link.proto and
 * .agents/knowledge/patterns/interconnect-protocol.md) over an existing
 * chardev, a socket or fd chardev, with the chardev's own TLS and
 * authorization.  It declares one inout PORT_CAN port and offers only
 * the capability port.stream: an advisory-time peer that never offers
 * time.lockstep.  The session engine follows the x-pyqemu-link netdev
 * (net/pyqemu-link.c) rule for rule; only the port kind and the frame
 * path differ.
 *
 * Frames: each CAN frame is one STREAM_DATA message whose payload is the
 * 72-byte frame of can_pyqemu_link.h (D77 O3).  A frame another client
 * of the bus sends (a CAN controller, on the vCPU under the BQL) is
 * encoded and queued at once, stamped with QEMU_CLOCK_VIRTUAL; a
 * STREAM_DATA received is decoded and handed to can_bus_client_send on
 * the main loop, also while the VM is paused (D77 O9); its lateness
 * against QEMU_CLOCK_VIRTUAL is counted as the netdev does.  A payload
 * that breaks the frame rules is ERR_MALFORMED: as an event it draws no
 * ERROR, it is dropped and counted.  No Python runs on the frame path.
 *
 * Threading: everything runs under the BQL, on the main loop (chardev
 * callbacks, the timer, the bottom halves) or in the CAN bus sender.
 * Nothing blocks: writes go to a bounded send buffer that a bottom half
 * drains with non-blocking chardev writes, resumed by a chardev watch;
 * a CAN frame that does not fit is dropped and counted, a protocol
 * frame that does not fit takes the session down.  A chardev write can
 * close the chardev re-entrantly, so every write is followed by a check
 * of the session generation.
 *
 * Lifetime: complete() (can_host_connect) checks the properties, looks
 * up the chardev and the token secret, adds a migration blocker (D77
 * O6: the link session and its peers' state cannot be migrated), then
 * the bus client joins the bus.  unparent() leaves the bus, ends the
 * session with a best-effort BYE and frees everything, also after a
 * failed complete().  A system reset does not touch the session: the
 * link is the host side of the bus, like can-host-socketcan.  All state
 * is per object; nothing is global.
 *
 * Security (D56): a build with this backend is not TCG-only; see
 * docs/system/security.rst.  Every frame is untrusted: lengths are
 * bounded before use, the header is decoded by the generated proto3
 * codec, and a malformed frame closes the transport.  A frame reaches
 * only the CAN bus of this object.
 *
 * Status: the read-only property "status" reports the session state
 * and counters as one string (the same keys as the netdev's info).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "chardev/char-fe.h"
#include "crypto/secret_common.h"
#include "migration/blocker.h"
#include "net/can_emu.h"
#include "net/can_host.h"
#include "net/can/can_pyqemu_link.h"
#include "net/pyqemu-link-proto.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qemu/main-loop.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"

OBJECT_DECLARE_SIMPLE_TYPE(CanHostPyqemuLink, CAN_HOST_PYQEMU_LINK)

/* Wire contract version 1 limits (pyqemu/link/wire.py) */
#define CPL_MAJOR               1
#define CPL_MINOR               0
#define CPL_MAX_FRAME           (256 * 1024)
#define CPL_MAX_HEADER          0xffff
#define CPL_MAX_CHUNK           (128 * 1024)
#define CPL_MAX_DETAIL          1024
#define CPL_CAP_STREAM          "port.stream"

/* PeerLink defaults (pyqemu/link/endpoint.py, peer.py) */
#define CPL_DEFAULT_HEARTBEAT_MS 1000
#define CPL_HEARTBEAT_MISSES    3
#define CPL_HANDSHAKE_MS        5000

/* Local bounds of this backend */
#define CPL_TX_DATA_MAX         (256 * 1024)
#define CPL_TX_MAX              (CPL_TX_DATA_MAX + 64 * 1024)
#define CPL_NAME_MAX            1024
#define CPL_TOKEN_MAX           4096
#define CPL_REASON_MAX          128

typedef enum CplState {
    CPL_IDLE,       /* no open transport */
    CPL_HELLO,      /* HELLO and PORTS sent, no WELCOME yet */
    CPL_UP,         /* WELCOMEd */
    CPL_DOWN,       /* ended; input ignored until the next OPENED */
} CplState;

static const char *const cpl_state_name[] = {
    [CPL_IDLE] = "idle",
    [CPL_HELLO] = "hello",
    [CPL_UP] = "up",
    [CPL_DOWN] = "down",
};

static const char *const cpl_auth_names[] = { "none", "tls", "token", NULL };

/* Per-session counters, reset when a session starts */
typedef struct CplStats {
    uint64_t tx;            /* bus frames sent as STREAM_DATA */
    uint64_t tx_dropped;    /* bus frames dropped */
    uint64_t rx;            /* STREAM_DATA handed to the bus */
    uint64_t rx_dropped;    /* received events dropped (events_dropped) */
    uint64_t malformed;     /* of those, CAN payloads breaking the rules */
    uint64_t events_late;
    uint64_t max_lateness_ns;
    uint64_t duplicate;     /* frames with an old seq, discarded */
    uint64_t unmatched;     /* responses without a request */
    uint64_t time_dropped;  /* time messages (no lockstep here) */
    uint64_t reset;         /* RESET notices (nothing to flush) */
    uint64_t ping;
    uint64_t pong;
    uint64_t error_tx;
} CplStats;

struct CanHostPyqemuLink {
    CanHostState parent;

    /* properties, fixed once connected */
    char *chardev;
    char *peer_id;
    char *port;
    char *auth;
    char *token_secret;
    uint32_t heartbeat_ms;

    /* set up by connect, released by disconnect */
    bool connected;
    char *id;               /* object id for messages */
    CharFrontend chr;
    uint8_t *token;
    size_t token_len;
    Error *migration_blocker;

    CplState state;
    unsigned gen;           /* bumped whenever a session starts or ends */
    unsigned disconnect_gen;
    bool closing;           /* in disconnect */
    uint64_t sessions;
    uint64_t tx_seq;
    uint64_t rx_seq;
    uint64_t next_corr;
    uint32_t port_id;       /* bound id of the port, 0 if unbound */
    bool stream_cap;        /* port.stream negotiated */
    int64_t started_ms;     /* QEMU_CLOCK_REALTIME */
    int64_t last_rx_ms;
    int64_t next_ping_ms;
    CplStats stats;
    char reason[CPL_REASON_MAX];

    QEMUTimer *timer;
    QEMUBH *flush_bh;
    QEMUBH *disconnect_bh;
    guint watch;

    GByteArray *hdr;        /* encoding scratch */
    uint8_t *txbuf;         /* CPL_TX_MAX bytes, [txhead, txtail) queued */
    size_t txhead;
    size_t txtail;
    uint8_t *rxbuf;         /* 4 + CPL_MAX_FRAME bytes, one frame */
    size_t rxhave;
    size_t rxneed;
};

static void cpl_go_down(CanHostPyqemuLink *s, bool fault, const char *fmt,
                        ...) G_GNUC_PRINTF(3, 4);

static bool cpl_live(CanHostPyqemuLink *s)
{
    return s->state == CPL_HELLO || s->state == CPL_UP;
}

static uint64_t cpl_vtime(void)
{
    int64_t t = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    return t > 0 ? t : 0;
}

static PqlBuf cpl_str(const char *str)
{
    return (PqlBuf){ (const uint8_t *)str, strlen(str) };
}

/* Copy untrusted text for a log or the status string: printable ASCII. */
static void cpl_sanitize(char *out, size_t size, PqlBuf in)
{
    size_t i, n = MIN(in.len, size - 1);

    for (i = 0; i < n; i++) {
        uint8_t c = in.data[i];

        out[i] = (c >= 0x20 && c < 0x7f) ? c : '?';
    }
    out[n] = '\0';
}

/* ---- send ---------------------------------------------------------- */

static gboolean cpl_writable(void *do_not_use, GIOCondition cond,
                             void *opaque);

/* Write as much of the send buffer as the chardev takes now. */
static void cpl_flush(CanHostPyqemuLink *s)
{
    unsigned gen = s->gen;

    while (cpl_live(s) && s->txhead < s->txtail && !s->watch) {
        int n = qemu_chr_fe_write(&s->chr, s->txbuf + s->txhead,
                                  s->txtail - s->txhead);
        int saved_errno = errno;

        if (s->gen != gen) {
            return;     /* the write ended the session (CLOSED) */
        }
        if (n > 0) {
            s->txhead += n;
            continue;
        }
        if (n < 0 && saved_errno == EAGAIN) {
            if (!s->closing) {
                /* 0 if the chardev has no watch: retried at the tick */
                s->watch = qemu_chr_fe_add_watch(&s->chr,
                                                 G_IO_OUT | G_IO_HUP,
                                                 cpl_writable, s);
            }
            return;
        }
        cpl_go_down(s, true, "transport: write failed");
        return;
    }
    if (s->txhead == s->txtail) {
        s->txhead = s->txtail = 0;
    }
}

static gboolean cpl_writable(void *do_not_use, GIOCondition cond,
                             void *opaque)
{
    CanHostPyqemuLink *s = opaque;

    s->watch = 0;
    cpl_flush(s);
    return G_SOURCE_REMOVE;
}

static void cpl_flush_bh(void *opaque)
{
    cpl_flush(opaque);
}

/*
 * Frame @env (seq stamped here) with @payload and queue it.  A CAN
 * frame (@data) is refused when the queued bytes would pass
 * CPL_TX_DATA_MAX; a protocol frame may use the reserve up to
 * CPL_TX_MAX, past which the session goes down.  Returns whether the
 * frame was queued.  The caller must recheck the state afterwards.
 */
static bool cpl_queue(CanHostPyqemuLink *s, PqlEnvelope *env,
                      const uint8_t *payload, size_t plen, bool data)
{
    size_t queued = s->txtail - s->txhead;
    size_t frame_len, total;
    uint8_t *p;

    if (!cpl_live(s)) {
        return false;
    }
    env->seq = s->tx_seq + 1;
    g_byte_array_set_size(s->hdr, 0);
    pql_envelope_encode(env, s->hdr);
    frame_len = 2 + s->hdr->len + plen;
    if (s->hdr->len > CPL_MAX_HEADER || frame_len > CPL_MAX_FRAME) {
        /* only a local bug can get here: nothing this side sends is that big */
        error_report("can-host-pyqemu-link %s: frame of %zu bytes not sent",
                     s->id, frame_len);
        return false;
    }
    total = 4 + frame_len;
    if (queued + total > (data ? CPL_TX_DATA_MAX : CPL_TX_MAX)) {
        if (!data) {
            cpl_go_down(s, true, "send buffer full: the coordinator does "
                        "not read");
        }
        return false;
    }
    if (s->txtail + total > CPL_TX_MAX) {
        memmove(s->txbuf, s->txbuf + s->txhead, queued);
        s->txhead = 0;
        s->txtail = queued;
    }
    p = s->txbuf + s->txtail;
    stl_le_p(p, frame_len);
    stw_le_p(p + 4, s->hdr->len);
    memcpy(p + 6, s->hdr->data, s->hdr->len);
    if (plen) {
        memcpy(p + 6 + s->hdr->len, payload, plen);
    }
    s->txtail += total;
    s->tx_seq++;
    qemu_bh_schedule(s->flush_bh);
    return true;
}

/* An envelope of @type with its (empty) body @body set, stamped now. */
static void cpl_env(PqlEnvelope *env, int32_t type, int body)
{
    memset(env, 0, sizeof(*env));
    env->type = type;
    env->body_case = body;
    env->vtime_ns = cpl_vtime();
}

static void cpl_send_error(CanHostPyqemuLink *s, const PqlEnvelope *req,
                           int32_t code, const char *detail)
{
    PqlEnvelope env;

    cpl_env(&env, PQL_MSG_ERROR, PQL_ENVELOPE_BODY_ERROR);
    env.corr_id = req->corr_id;
    env.port = req->port;
    env.error.code = code;
    env.error.detail = cpl_str(detail);
    env.error.detail.len = MIN(env.error.detail.len, CPL_MAX_DETAIL);
    if (cpl_queue(s, &env, NULL, 0, false)) {
        s->stats.error_tx++;
    }
}

static void cpl_send_ping(CanHostPyqemuLink *s)
{
    PqlEnvelope env;
    uint64_t vtime;

    cpl_env(&env, PQL_MSG_PING, PQL_ENVELOPE_BODY_PING);
    vtime = env.vtime_ns;
    env.corr_id = ++s->next_corr;
    env.ping.nonce = env.corr_id;
    if (!cpl_queue(s, &env, NULL, 0, false)) {
        return;
    }
    s->stats.ping++;
    /* the advisory CLOCK goes with every heartbeat PING (peer.py) */
    cpl_env(&env, PQL_MSG_CLOCK, PQL_ENVELOPE_BODY_CLOCK);
    env.vtime_ns = vtime;
    env.clock.events_late = s->stats.events_late;
    env.clock.max_lateness_ns = s->stats.max_lateness_ns;
    env.clock.events_dropped = s->stats.rx_dropped;
    cpl_queue(s, &env, NULL, 0, false);
}

/* ---- session ------------------------------------------------------- */

static void cpl_go_down(CanHostPyqemuLink *s, bool fault, const char *fmt,
                        ...)
{
    va_list ap;

    if (!cpl_live(s)) {
        return;
    }
    va_start(ap, fmt);
    vsnprintf(s->reason, sizeof(s->reason), fmt, ap);
    va_end(ap);
    s->state = CPL_DOWN;
    s->gen++;
    s->txhead = s->txtail = 0;
    s->rxhave = 0;
    s->rxneed = 4;
    g_clear_handle_id(&s->watch, g_source_remove);
    timer_del(s->timer);
    if (fault) {
        warn_report("can-host-pyqemu-link %s: session down: %s", s->id,
                    s->reason);
    }
    if (!s->closing) {
        /* not from inside a chardev callback: the chardev may be busy */
        s->disconnect_gen = s->gen;
        qemu_bh_schedule(s->disconnect_bh);
    }
}

static void cpl_disconnect_bh(void *opaque)
{
    CanHostPyqemuLink *s = opaque;

    if (s->state == CPL_DOWN && s->gen == s->disconnect_gen) {
        qemu_chr_fe_disconnect(&s->chr);
    }
}

static void cpl_start(CanHostPyqemuLink *s)
{
    PqlEnvelope env;
    PqlCapability cap = { .name = cpl_str(CPL_CAP_STREAM), .version = 1 };
    PqlPortDecl decl = {
        .name = cpl_str(s->port),
        .kind = PQL_PORT_CAN,
        .dir = PQL_DIR_INOUT,
    };

    s->gen++;
    s->state = CPL_HELLO;
    s->sessions++;
    s->tx_seq = s->rx_seq = s->next_corr = 0;
    s->port_id = 0;
    s->stream_cap = false;
    memset(&s->stats, 0, sizeof(s->stats));
    s->reason[0] = '\0';
    s->txhead = s->txtail = 0;
    s->rxhave = 0;
    s->rxneed = 4;
    s->started_ms = s->last_rx_ms = qemu_clock_get_ms(QEMU_CLOCK_REALTIME);

    cpl_env(&env, PQL_MSG_HELLO, PQL_ENVELOPE_BODY_HELLO);
    env.hello.major = CPL_MAJOR;
    env.hello.minor = CPL_MINOR;
    env.hello.peer_kind = PQL_PEER_QEMU;
    env.hello.peer_id = cpl_str(s->peer_id);
    env.hello.has_auth = true;
    env.hello.auth.scheme = cpl_str(s->auth);
    env.hello.auth.credential = (PqlBuf){ s->token, s->token_len };
    env.hello.caps = &cap;
    env.hello.n_caps = 1;
    if (!cpl_queue(s, &env, NULL, 0, false)) {
        return;
    }
    cpl_env(&env, PQL_MSG_PORTS, PQL_ENVELOPE_BODY_PORTS);
    env.ports.decls = &decl;
    env.ports.n_decls = 1;
    if (!cpl_queue(s, &env, NULL, 0, false)) {
        return;
    }
    timer_mod(s->timer, s->started_ms + CPL_HANDSHAKE_MS);
}

static void cpl_timer(void *opaque)
{
    CanHostPyqemuLink *s = opaque;
    int64_t now = qemu_clock_get_ms(QEMU_CLOCK_REALTIME);
    int64_t window;

    if (s->state == CPL_HELLO) {
        if (now - s->started_ms >= CPL_HANDSHAKE_MS) {
            cpl_go_down(s, true, "handshake timeout: no WELCOME after %d ms",
                        CPL_HANDSHAKE_MS);
        } else {
            timer_mod(s->timer, s->started_ms + CPL_HANDSHAKE_MS);
        }
        return;
    }
    if (s->state != CPL_UP || !s->heartbeat_ms) {
        return;
    }
    window = (int64_t)s->heartbeat_ms * CPL_HEARTBEAT_MISSES;
    if (now - s->last_rx_ms >= window) {
        cpl_go_down(s, true, "heartbeat: no frame received for %" PRId64
                    " ms", now - s->last_rx_ms);
        return;
    }
    if (now >= s->next_ping_ms) {
        s->next_ping_ms = now + s->heartbeat_ms;
        cpl_send_ping(s);
        if (s->state != CPL_UP) {
            return;
        }
        /* a chardev without a write watch is retried here */
        cpl_flush(s);
        if (s->state != CPL_UP) {
            return;
        }
    }
    timer_mod(s->timer, MIN(s->next_ping_ms, s->last_rx_ms + window));
}

/* ---- receive ------------------------------------------------------- */

/* The Envelope body arm of a v1 message type, or -1 (wire.py ARM). */
static int cpl_arm(int32_t type)
{
    switch (type) {
    case PQL_MSG_HELLO: return PQL_ENVELOPE_BODY_HELLO;
    case PQL_MSG_WELCOME: return PQL_ENVELOPE_BODY_WELCOME;
    case PQL_MSG_REFUSE: return PQL_ENVELOPE_BODY_REFUSE;
    case PQL_MSG_BYE: return PQL_ENVELOPE_BODY_BYE;
    case PQL_MSG_PORTS: return PQL_ENVELOPE_BODY_PORTS;
    case PQL_MSG_MMIO_READ_REQ: return PQL_ENVELOPE_BODY_MMIO_READ_REQ;
    case PQL_MSG_MMIO_READ_RSP: return PQL_ENVELOPE_BODY_MMIO_READ_RSP;
    case PQL_MSG_MMIO_WRITE_REQ: return PQL_ENVELOPE_BODY_MMIO_WRITE_REQ;
    case PQL_MSG_MMIO_WRITE_RSP: return PQL_ENVELOPE_BODY_MMIO_WRITE_RSP;
    case PQL_MSG_MEM_READ_REQ: return PQL_ENVELOPE_BODY_MEM_READ_REQ;
    case PQL_MSG_MEM_READ_RSP: return PQL_ENVELOPE_BODY_MEM_READ_RSP;
    case PQL_MSG_MEM_WRITE_REQ: return PQL_ENVELOPE_BODY_MEM_WRITE_REQ;
    case PQL_MSG_MEM_WRITE_RSP: return PQL_ENVELOPE_BODY_MEM_WRITE_RSP;
    case PQL_MSG_GPIO_LEVEL: return PQL_ENVELOPE_BODY_GPIO_LEVEL;
    case PQL_MSG_IRQ: return PQL_ENVELOPE_BODY_IRQ;
    case PQL_MSG_STREAM_DATA: return PQL_ENVELOPE_BODY_STREAM;
    case PQL_MSG_CLAIM: return PQL_ENVELOPE_BODY_CLAIM;
    case PQL_MSG_GRANT: return PQL_ENVELOPE_BODY_GRANT;
    case PQL_MSG_WAITING: return PQL_ENVELOPE_BODY_WAITING;
    case PQL_MSG_CLOCK: return PQL_ENVELOPE_BODY_CLOCK;
    case PQL_MSG_RESET: return PQL_ENVELOPE_BODY_RESET;
    case PQL_MSG_PING: return PQL_ENVELOPE_BODY_PING;
    case PQL_MSG_PONG: return PQL_ENVELOPE_BODY_PONG;
    case PQL_MSG_ERROR: return PQL_ENVELOPE_BODY_ERROR;
    default: return -1;
    }
}

/* A request type: it expects a response (wire.py RESPONSE). */
static bool cpl_request_type(int32_t type)
{
    return type == PQL_MSG_MMIO_READ_REQ || type == PQL_MSG_MMIO_WRITE_REQ ||
           type == PQL_MSG_MEM_READ_REQ || type == PQL_MSG_MEM_WRITE_REQ ||
           type == PQL_MSG_PING;
}

/* wire.is_request: by type, or by corr_id for a type outside v1. */
static bool cpl_is_request(const PqlEnvelope *env)
{
    if (cpl_arm(env->type) < 0) {
        return env->corr_id != 0;
    }
    return cpl_request_type(env->type);
}

/* Validate a decoded message (wire.check); 0 or an ErrorCode. */
static int32_t cpl_check(const PqlEnvelope *env, size_t plen,
                         char *detail, size_t size)
{
    const char *name = pql_msg_type_name(env->type);
    int32_t t = env->type;

    if (cpl_arm(t) < 0) {
        snprintf(detail, size, "unknown message type %" PRId32, t);
        return PQL_ERR_UNSUPPORTED;
    }
    if ((int)env->body_case != cpl_arm(t)) {
        snprintf(detail, size, "%s with another body", name);
        return PQL_ERR_MALFORMED;
    }
    if (plen && t != PQL_MSG_MEM_READ_RSP && t != PQL_MSG_MEM_WRITE_REQ &&
        t != PQL_MSG_STREAM_DATA) {
        snprintf(detail, size, "%s carries no payload", name);
        return PQL_ERR_MALFORMED;
    }
    if (cpl_request_type(t) && !env->corr_id) {
        snprintf(detail, size, "%s without corr_id", name);
        return PQL_ERR_MALFORMED;
    }
    switch (t) {
    case PQL_MSG_MMIO_READ_REQ:
    case PQL_MSG_MMIO_WRITE_REQ: {
        uint32_t sz = t == PQL_MSG_MMIO_READ_REQ ? env->mmio_read_req.size
                                                 : env->mmio_write_req.size;

        if (sz != 1 && sz != 2 && sz != 4 && sz != 8) {
            snprintf(detail, size, "access size %" PRIu32, sz);
            return PQL_ERR_MALFORMED;
        }
        if (t == PQL_MSG_MMIO_WRITE_REQ && sz < 8 &&
            env->mmio_write_req.value >> (8 * sz)) {
            snprintf(detail, size, "value wider than %" PRIu32 " bytes", sz);
            return PQL_ERR_MALFORMED;
        }
        break;
    }
    case PQL_MSG_MEM_READ_REQ:
        if (!env->mem_read_req.len || env->mem_read_req.len > CPL_MAX_CHUNK) {
            snprintf(detail, size, "length %" PRIu32, env->mem_read_req.len);
            return PQL_ERR_MALFORMED;
        }
        break;
    case PQL_MSG_MEM_WRITE_REQ:
    case PQL_MSG_STREAM_DATA:
        if (!plen || plen > CPL_MAX_CHUNK) {
            snprintf(detail, size, "payload of %zu bytes", plen);
            return PQL_ERR_MALFORMED;
        }
        break;
    default:
        break;
    }
    return 0;
}

/* Answer a request with ERROR, drop anything else (peer.py _fail). */
static void cpl_fail(CanHostPyqemuLink *s, const PqlEnvelope *env,
                     int32_t code, const char *detail)
{
    if (cpl_is_request(env)) {
        cpl_send_error(s, env, code, detail);
    } else {
        s->stats.rx_dropped++;
    }
}

/* Apply one STREAM_DATA of the bound port: one CAN frame to the bus. */
static void cpl_stream(CanHostPyqemuLink *s, const PqlEnvelope *env,
                       const uint8_t *payload, size_t plen)
{
    qemu_can_frame frame;
    const char *err;
    uint64_t applied;

    err = can_pql_frame_decode(payload, plen, &frame);
    if (err) {
        /* ERR_MALFORMED on an event: dropped and counted, no ERROR */
        s->stats.malformed++;
        cpl_fail(s, env, PQL_ERR_MALFORMED, err);
        return;
    }
    /* lateness at the application instant (D46, D53) */
    applied = cpl_vtime();
    if (env->vtime_ns > 0 && applied > env->vtime_ns) {
        uint64_t late = applied - env->vtime_ns;

        s->stats.events_late++;
        s->stats.max_lateness_ns = MAX(s->stats.max_lateness_ns, late);
    }
    s->stats.rx++;
    /* delivered while the VM is paused too (D77 O9) */
    can_bus_client_send(&s->parent.bus_client, &frame, 1);
}

/* A port message (peer.py _serve). */
static void cpl_serve(CanHostPyqemuLink *s, const PqlEnvelope *env,
                      const uint8_t *payload, size_t plen)
{
    char detail[64];

    if (!s->port_id || env->port != s->port_id) {
        snprintf(detail, sizeof(detail), "port id %" PRIu32, env->port);
        cpl_fail(s, env, PQL_ERR_UNKNOWN_PORT, detail);
        return;
    }
    if (env->type != PQL_MSG_STREAM_DATA || !s->stream_cap) {
        /* port.stream is the only capability this side offers */
        snprintf(detail, sizeof(detail), "%s not negotiated",
                 pql_msg_type_name(env->type));
        cpl_fail(s, env, PQL_ERR_UNSUPPORTED, detail);
        return;
    }
    cpl_stream(s, env, payload, plen);
}

/* Before WELCOME (peer.py _handshake). */
static void cpl_handshake(CanHostPyqemuLink *s, const PqlEnvelope *env)
{
    const PqlWelcome *w = &env->welcome;
    char text[CPL_REASON_MAX];
    uint32_t port_id = 0;
    bool stream_cap = false;
    size_t i;

    if (env->type == PQL_MSG_REFUSE &&
        env->body_case == PQL_ENVELOPE_BODY_REFUSE) {
        const char *code = pql_error_code_name(env->refuse.code);

        cpl_sanitize(text, sizeof(text), env->refuse.reason);
        cpl_go_down(s, true, "refused: %s: %s", code ? code : "ERR_?", text);
        return;
    }
    if (env->type != PQL_MSG_WELCOME ||
        env->body_case != PQL_ENVELOPE_BODY_WELCOME) {
        s->stats.rx_dropped++;
        return;
    }
    if (w->major != CPL_MAJOR || w->minor > CPL_MINOR) {
        cpl_go_down(s, true, "WELCOME version %" PRIu32 ".%" PRIu32
                    " for HELLO %d.%d", w->major, w->minor, CPL_MAJOR,
                    CPL_MINOR);
        return;
    }
    for (i = 0; i < w->n_caps; i++) {
        const PqlCapability *cap = &w->caps[i];

        if (stream_cap || cap->version != 1 ||
            cap->name.len != strlen(CPL_CAP_STREAM) ||
            memcmp(cap->name.data, CPL_CAP_STREAM, cap->name.len)) {
            cpl_sanitize(text, sizeof(text), cap->name);
            cpl_go_down(s, true, "WELCOME capability %s/%" PRIu32
                        " was not offered", text, cap->version);
            return;
        }
        stream_cap = true;
    }
    for (i = 0; i < w->n_ports; i++) {
        const PqlPortBinding *b = &w->ports[i];

        if (port_id || !b->id || b->kind != PQL_PORT_CAN ||
            b->name.len != strlen(s->port) ||
            memcmp(b->name.data, s->port, b->name.len)) {
            cpl_sanitize(text, sizeof(text), b->name);
            cpl_go_down(s, true, "WELCOME binding %s/%" PRIu32 " is invalid",
                        text, b->id);
            return;
        }
        port_id = b->id;
    }
    s->port_id = port_id;
    s->stream_cap = stream_cap;
    s->state = CPL_UP;
    s->last_rx_ms = qemu_clock_get_ms(QEMU_CLOCK_REALTIME);
    s->next_ping_ms = s->last_rx_ms + s->heartbeat_ms;
    if (s->heartbeat_ms) {
        timer_mod(s->timer, s->next_ping_ms);
    } else {
        timer_del(s->timer);
    }
}

static void cpl_dispatch(CanHostPyqemuLink *s, const PqlEnvelope *env,
                         const uint8_t *payload, size_t plen)
{
    char detail[96];
    int32_t code;

    switch (env->type) {
    case PQL_MSG_PING: {
        PqlEnvelope rsp;

        cpl_env(&rsp, PQL_MSG_PONG, PQL_ENVELOPE_BODY_PONG);
        rsp.corr_id = env->corr_id;
        rsp.pong.nonce = env->ping.nonce;
        cpl_queue(s, &rsp, NULL, 0, false);
        return;
    }
    case PQL_MSG_PONG:
        if (env->body_case == PQL_ENVELOPE_BODY_PONG) {
            s->stats.pong++;
            return;
        }
        break;
    case PQL_MSG_BYE:
        cpl_sanitize(detail, sizeof(detail), env->bye.reason);
        cpl_go_down(s, false, "bye received: %s", detail);
        return;
    default:
        break;
    }
    if (s->state == CPL_HELLO) {
        cpl_handshake(s, env);
        return;
    }
    code = cpl_check(env, plen, detail, sizeof(detail));
    if (code) {
        cpl_fail(s, env, code, detail);
        return;
    }
    switch (env->type) {
    case PQL_MSG_MMIO_READ_RSP:
    case PQL_MSG_MMIO_WRITE_RSP:
    case PQL_MSG_MEM_READ_RSP:
    case PQL_MSG_MEM_WRITE_RSP:
    case PQL_MSG_PONG:
    case PQL_MSG_ERROR:
        /* this side's only requests are heartbeat PINGs */
        s->stats.unmatched++;
        break;
    case PQL_MSG_CLAIM:
    case PQL_MSG_GRANT:
    case PQL_MSG_WAITING:
    case PQL_MSG_CLOCK:
        /* advisory only (D55): no time.lockstep, no time messages */
        s->stats.time_dropped++;
        break;
    case PQL_MSG_RESET:
        /* a partner lifecycle notice (D57): a CAN bus holds no state */
        s->stats.reset++;
        break;
    case PQL_MSG_MMIO_READ_REQ:
    case PQL_MSG_MMIO_WRITE_REQ:
    case PQL_MSG_MEM_READ_REQ:
    case PQL_MSG_MEM_WRITE_REQ:
    case PQL_MSG_GPIO_LEVEL:
    case PQL_MSG_IRQ:
    case PQL_MSG_STREAM_DATA:
        cpl_serve(s, env, payload, plen);
        break;
    default:
        snprintf(detail, sizeof(detail), "%s not served",
                 pql_msg_type_name(env->type));
        cpl_fail(s, env, PQL_ERR_UNSUPPORTED, detail);
        break;
    }
}

/* One complete frame in rxbuf. */
static void cpl_frame(CanHostPyqemuLink *s)
{
    uint32_t frame_len = s->rxneed - 4;
    uint16_t hdr_len = lduw_le_p(s->rxbuf + 4);
    PqlEnvelope env = { 0 };
    const char *err;

    if (hdr_len > frame_len - 2) {
        cpl_go_down(s, true, "framing fault: hdr_len %u over frame_len %"
                    PRIu32, hdr_len, frame_len);
        return;
    }
    err = pql_envelope_merge(&env, s->rxbuf + 6, hdr_len);
    if (err) {
        pql_envelope_clear(&env);
        cpl_go_down(s, true, "framing fault: header does not decode: %s",
                    err);
        return;
    }
    s->last_rx_ms = qemu_clock_get_ms(QEMU_CLOCK_REALTIME);
    if (env.seq <= s->rx_seq) {
        s->stats.duplicate++;
    } else if (env.seq != s->rx_seq + 1) {
        cpl_go_down(s, true, "seq gap: %" PRIu64 " after %" PRIu64,
                    env.seq, s->rx_seq);
    } else {
        s->rx_seq = env.seq;
        cpl_dispatch(s, &env, s->rxbuf + 6 + hdr_len,
                     frame_len - 2 - hdr_len);
    }
    pql_envelope_clear(&env);
}

static int cpl_can_read(void *opaque)
{
    CanHostPyqemuLink *s = opaque;

    if (cpl_live(s)) {
        return s->rxneed - s->rxhave;
    }
    /* a session that ended discards input until the transport closes */
    return s->state == CPL_DOWN ? 4096 : 0;
}

static void cpl_read(void *opaque, const uint8_t *buf, int size)
{
    CanHostPyqemuLink *s = opaque;
    unsigned gen = s->gen;

    while (size > 0 && cpl_live(s) && s->gen == gen) {
        size_t n = MIN((size_t)size, s->rxneed - s->rxhave);

        memcpy(s->rxbuf + s->rxhave, buf, n);
        s->rxhave += n;
        buf += n;
        size -= n;
        if (s->rxhave < s->rxneed) {
            continue;
        }
        if (s->rxneed == 4) {
            uint32_t frame_len = ldl_le_p(s->rxbuf);

            if (frame_len < 2 || frame_len > CPL_MAX_FRAME) {
                cpl_go_down(s, true, "framing fault: frame_len %" PRIu32,
                            frame_len);
                return;
            }
            s->rxneed = 4 + frame_len;
            continue;
        }
        cpl_frame(s);
        if (s->gen != gen) {
            return;
        }
        s->rxhave = 0;
        s->rxneed = 4;
    }
}

static void cpl_chr_event(void *opaque, QEMUChrEvent event)
{
    CanHostPyqemuLink *s = opaque;

    switch (event) {
    case CHR_EVENT_OPENED:
        if (s->closing) {
            break;
        }
        cpl_go_down(s, true, "transport reopened");
        cpl_start(s);
        break;
    case CHR_EVENT_CLOSED:
        cpl_go_down(s, false, "transport closed");
        s->state = CPL_IDLE;
        break;
    case CHR_EVENT_BREAK:
    case CHR_EVENT_MUX_IN:
    case CHR_EVENT_MUX_OUT:
    case CHR_EVENT_RESIZE:
        break;
    }
}

/* ---- the CAN bus client -------------------------------------------- */

static bool cpl_can_receive(CanBusClientState *client)
{
    /* the bus never waits for the link: a frame that cannot go is dropped */
    return true;
}

/* Frames another bus client sent: one STREAM_DATA each, or dropped. */
static ssize_t cpl_receive(CanBusClientState *client,
                           const qemu_can_frame *frames, size_t frames_cnt)
{
    CanHostState *ch = container_of(client, CanHostState, bus_client);
    CanHostPyqemuLink *s = CAN_HOST_PYQEMU_LINK(ch);
    uint8_t payload[CAN_PQL_FRAME_SIZE];
    ssize_t sent = 0;
    size_t i;

    for (i = 0; i < frames_cnt; i++) {
        PqlEnvelope env;

        if (s->state != CPL_UP || !s->port_id || !s->stream_cap ||
            can_pql_frame_encode(&frames[i], payload)) {
            s->stats.tx_dropped++;
            continue;
        }
        /* D53: QEMU_CLOCK_VIRTUAL, read here under the BQL */
        cpl_env(&env, PQL_MSG_STREAM_DATA, PQL_ENVELOPE_BODY_STREAM);
        env.port = s->port_id;
        if (cpl_queue(s, &env, payload, sizeof(payload), true)) {
            s->stats.tx++;
            sent = 1;
        } else {
            s->stats.tx_dropped++;
        }
    }
    return sent;
}

static CanBusClientInfo cpl_bus_client_info = {
    .can_receive = cpl_can_receive,
    .receive = cpl_receive,
};

/* ---- connect / disconnect ------------------------------------------ */

static void cpl_disconnect(CanHostState *ch)
{
    CanHostPyqemuLink *s = CAN_HOST_PYQEMU_LINK(ch);

    /* also after a failed or without a connect (can_host_unparent) */
    s->closing = true;
    if (s->connected && cpl_live(s)) {
        PqlEnvelope env;

        /* best effort: one non-blocking write of what is queued */
        cpl_env(&env, PQL_MSG_BYE, PQL_ENVELOPE_BODY_BYE);
        env.bye.reason = cpl_str("can-host-pyqemu-link deleted");
        cpl_queue(s, &env, NULL, 0, false);
        cpl_flush(s);
    }
    g_clear_handle_id(&s->watch, g_source_remove);
    if (s->connected) {
        qemu_chr_fe_deinit(&s->chr, false);
    }
    s->connected = false;
    s->state = CPL_IDLE;
    if (s->migration_blocker) {
        migrate_del_blocker(&s->migration_blocker);
    }
    if (s->timer) {
        timer_free(s->timer);
        s->timer = NULL;
    }
    g_clear_pointer(&s->flush_bh, qemu_bh_delete);
    g_clear_pointer(&s->disconnect_bh, qemu_bh_delete);
    if (s->hdr) {
        g_byte_array_unref(s->hdr);
        s->hdr = NULL;
    }
    g_clear_pointer(&s->txbuf, g_free);
    g_clear_pointer(&s->rxbuf, g_free);
    if (s->token) {
        memset(s->token, 0, s->token_len);
        g_clear_pointer(&s->token, g_free);
    }
    s->token_len = 0;
    g_clear_pointer(&s->id, g_free);
}

static bool cpl_check_name(const char *what, const char *value, Error **errp)
{
    size_t len = value ? strlen(value) : 0;

    if (!len || len > CPL_NAME_MAX ||
        !pql_utf8_valid((const uint8_t *)value, len)) {
        error_setg(errp, "can-host-pyqemu-link: %s must be 1 to %d bytes "
                   "of UTF-8", what, CPL_NAME_MAX);
        return false;
    }
    return true;
}

static void cpl_connect(CanHostState *ch, Error **errp)
{
    CanHostPyqemuLink *s = CAN_HOST_PYQEMU_LINK(ch);
    Chardev *chr;

    if (!s->chardev) {
        error_setg(errp, "can-host-pyqemu-link: 'chardev' property not set");
        return;
    }
    if (!cpl_check_name("peer-id", s->peer_id, errp) ||
        !cpl_check_name("port", s->port, errp)) {
        return;
    }
    if (!s->auth) {
        error_setg(errp, "can-host-pyqemu-link: 'auth' property not set");
        return;
    }
    if (!strcmp(s->auth, "token")) {
        if (!s->token_secret) {
            error_setg(errp, "can-host-pyqemu-link: auth=token needs "
                       "token-secret");
            return;
        }
        if (qcrypto_secret_lookup(s->token_secret, &s->token, &s->token_len,
                                  errp) < 0) {
            return;
        }
        if (!s->token_len || s->token_len > CPL_TOKEN_MAX) {
            error_setg(errp, "can-host-pyqemu-link: the token must be 1 to "
                       "%d bytes", CPL_TOKEN_MAX);
            return;     /* the token is wiped by cpl_disconnect */
        }
    } else if (s->token_secret) {
        error_setg(errp, "can-host-pyqemu-link: token-secret needs "
                   "auth=token");
        return;
    }
    chr = qemu_chr_find(s->chardev);
    if (!chr) {
        error_setg(errp, "can-host-pyqemu-link: chardev \"%s\" not found",
                   s->chardev);
        return;
    }

    s->id = g_strdup(object_get_canonical_path_component(OBJECT(s)) ?: "?");
    error_setg(&s->migration_blocker,
               "can-host-pyqemu-link '%s': a pyqemu link session cannot be "
               "migrated", s->id);
    if (migrate_add_blocker(&s->migration_blocker, errp) < 0) {
        return;     /* migrate_add_blocker freed the reason */
    }
    s->state = CPL_IDLE;
    s->closing = false;
    s->rxneed = 4;
    s->hdr = g_byte_array_new();
    s->txbuf = g_malloc(CPL_TX_MAX);
    s->rxbuf = g_malloc(4 + CPL_MAX_FRAME);
    s->timer = timer_new_ms(QEMU_CLOCK_REALTIME, cpl_timer, s);
    s->flush_bh = qemu_bh_new(cpl_flush_bh, s);
    s->disconnect_bh = qemu_bh_new(cpl_disconnect_bh, s);
    if (!qemu_chr_fe_init(&s->chr, chr, errp)) {
        return;     /* cpl_disconnect releases the rest */
    }
    s->connected = true;
    ch->bus_client.info = &cpl_bus_client_info;
    /* the link carries CAN FD frames as well as classical ones */
    ch->bus_client.fd_mode = true;
    /* an open chardev delivers CHR_EVENT_OPENED, starting the session */
    qemu_chr_fe_set_handlers(&s->chr, cpl_can_read, cpl_read, cpl_chr_event,
                             NULL, s, NULL, true);
}

/* ---- properties ---------------------------------------------------- */

static bool cpl_check_not_connected(CanHostPyqemuLink *s, Error **errp)
{
    if (s->connected || s->parent.bus_client.bus) {
        error_setg(errp, "can-host-pyqemu-link: already connected");
        return false;
    }
    return true;
}

static void cpl_set_string(CanHostPyqemuLink *s, char **field,
                           const char *value, Error **errp)
{
    if (!cpl_check_not_connected(s, errp)) {
        return;
    }
    g_free(*field);
    *field = g_strdup(value);
}

#define CPL_STR_PROP(fn, field)                                             \
static char *cpl_get_##fn(Object *obj, Error **errp)                        \
{                                                                           \
    return g_strdup(CAN_HOST_PYQEMU_LINK(obj)->field);                      \
}                                                                           \
static void cpl_set_##fn(Object *obj, const char *value, Error **errp)      \
{                                                                           \
    CanHostPyqemuLink *s = CAN_HOST_PYQEMU_LINK(obj);                       \
                                                                            \
    cpl_set_string(s, &s->field, value, errp);                              \
}

CPL_STR_PROP(chardev, chardev)
CPL_STR_PROP(peer_id, peer_id)
CPL_STR_PROP(port, port)
CPL_STR_PROP(token_secret, token_secret)

static char *cpl_get_auth(Object *obj, Error **errp)
{
    return g_strdup(CAN_HOST_PYQEMU_LINK(obj)->auth);
}

static void cpl_set_auth(Object *obj, const char *value, Error **errp)
{
    CanHostPyqemuLink *s = CAN_HOST_PYQEMU_LINK(obj);

    if (!g_strv_contains(cpl_auth_names, value)) {
        error_setg(errp, "can-host-pyqemu-link: auth must be none, tls or "
                   "token");
        return;
    }
    cpl_set_string(s, &s->auth, value, errp);
}

static void cpl_get_heartbeat(Object *obj, Visitor *v, const char *name,
                              void *opaque, Error **errp)
{
    CanHostPyqemuLink *s = CAN_HOST_PYQEMU_LINK(obj);

    visit_type_uint32(v, name, &s->heartbeat_ms, errp);
}

static void cpl_set_heartbeat(Object *obj, Visitor *v, const char *name,
                              void *opaque, Error **errp)
{
    CanHostPyqemuLink *s = CAN_HOST_PYQEMU_LINK(obj);
    uint32_t value;

    if (!cpl_check_not_connected(s, errp) ||
        !visit_type_uint32(v, name, &value, errp)) {
        return;
    }
    s->heartbeat_ms = value;
}

static char *cpl_get_status(Object *obj, Error **errp)
{
    CanHostPyqemuLink *s = CAN_HOST_PYQEMU_LINK(obj);
    const CplStats *st = &s->stats;

    /* the same keys as the x-pyqemu-link netdev's info string */
    return g_strdup_printf("state=%s sessions=%" PRIu64 " port_id=%" PRIu32
                           " tx=%" PRIu64 " tx_drop=%" PRIu64
                           " rx=%" PRIu64 " rx_drop=%" PRIu64
                           " malformed=%" PRIu64
                           " late=%" PRIu64 " max_late_ns=%" PRIu64
                           " ping=%" PRIu64 " pong=%" PRIu64
                           " err_tx=%" PRIu64 " dup=%" PRIu64
                           " time_drop=%" PRIu64 " unmatched=%" PRIu64
                           " reset=%" PRIu64 " queued=%zu%s%s",
                           cpl_state_name[s->state], s->sessions, s->port_id,
                           st->tx, st->tx_dropped, st->rx, st->rx_dropped,
                           st->malformed, st->events_late,
                           st->max_lateness_ns, st->ping, st->pong,
                           st->error_tx, st->duplicate, st->time_dropped,
                           st->unmatched, st->reset, s->txtail - s->txhead,
                           s->reason[0] ? " reason=" : "", s->reason);
}

static void cpl_instance_init(Object *obj)
{
    CanHostPyqemuLink *s = CAN_HOST_PYQEMU_LINK(obj);

    s->port = g_strdup("can");
    s->heartbeat_ms = CPL_DEFAULT_HEARTBEAT_MS;
    s->state = CPL_IDLE;
    s->rxneed = 4;
}

static void cpl_instance_finalize(Object *obj)
{
    CanHostPyqemuLink *s = CAN_HOST_PYQEMU_LINK(obj);

    /* unparent already disconnected; this only frees the properties */
    cpl_disconnect(&s->parent);
    g_free(s->chardev);
    g_free(s->peer_id);
    g_free(s->port);
    g_free(s->auth);
    g_free(s->token_secret);
}

static void cpl_class_init(ObjectClass *klass, const void *class_data)
{
    CanHostClass *chc = CAN_HOST_CLASS(klass);

    object_class_property_add_str(klass, "chardev", cpl_get_chardev,
                                  cpl_set_chardev);
    object_class_property_set_description(klass, "chardev",
        "The chardev of the link transport (a socket or fd chardev)");
    object_class_property_add_str(klass, "peer-id", cpl_get_peer_id,
                                  cpl_set_peer_id);
    object_class_property_set_description(klass, "peer-id",
        "The peer id presented in HELLO");
    object_class_property_add_str(klass, "port", cpl_get_port,
                                  cpl_set_port);
    object_class_property_set_description(klass, "port",
        "The name of the PORT_CAN port (default \"can\")");
    object_class_property_add_str(klass, "auth", cpl_get_auth,
                                  cpl_set_auth);
    object_class_property_set_description(klass, "auth",
        "Authentication scheme: none, tls or token");
    object_class_property_add_str(klass, "token-secret",
                                  cpl_get_token_secret,
                                  cpl_set_token_secret);
    object_class_property_set_description(klass, "token-secret",
        "The id of the secret object holding the token (auth=token)");
    object_class_property_add(klass, "heartbeat-ms", "uint32", NULL,
                              cpl_get_heartbeat, cpl_set_heartbeat,
                              NULL, NULL);
    object_class_property_set_description(klass, "heartbeat-ms",
        "PING interval in ms once up; 0 disables the heartbeat");
    object_class_property_add_str(klass, "status", cpl_get_status, NULL);
    object_class_property_set_description(klass, "status",
        "Session state and counters (read-only)");
    chc->connect = cpl_connect;
    chc->disconnect = cpl_disconnect;
}

static const TypeInfo cpl_info = {
    .parent = TYPE_CAN_HOST,
    .name = TYPE_CAN_HOST_PYQEMU_LINK,
    .instance_size = sizeof(CanHostPyqemuLink),
    .instance_init = cpl_instance_init,
    .instance_finalize = cpl_instance_finalize,
    .class_init = cpl_class_init,
};

static void cpl_register_types(void)
{
    type_register_static(&cpl_info);
}

type_init(cpl_register_types);
