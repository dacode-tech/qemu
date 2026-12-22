/*
 * x-pyqemu-link netdev: one Ethernet port on a pyqemu link session
 *
 * Fork-only (D49, D51-D56), compiled only with --enable-pyqemu-link
 * (CONFIG_PYQEMU_LINK, default off).  The backend is a peer of the
 * pyqemu link coordinator speaking the D6 wire contract
 * (pyqemu/link/link.proto and
 * .agents/knowledge/patterns/interconnect-protocol.md) over an existing
 * chardev (D54): a socket or fd chardev, with the chardev's own TLS and
 * authorization.  It declares one inout PORT_ETH port and offers only
 * the capability port.stream: it is an advisory-time peer and never
 * offers time.lockstep (D55).
 *
 * Each frame the guest side sends becomes one STREAM_DATA event stamped
 * with QEMU_CLOCK_VIRTUAL read under the BQL (D53); each STREAM_DATA
 * received is handed to the net layer with qemu_send_packet_async at
 * once, and its lateness against QEMU_CLOCK_VIRTUAL at that instant is
 * counted (a stamp of 0 is an unclocked sender's and is not timed).
 * The cumulative events_late, max_lateness_ns and events_dropped of
 * the session go to the coordinator in a CLOCK with every heartbeat
 * PING, as a PeerLink without a virtual-clock hook does.
 *
 * Threading: everything runs under the BQL, either on the main loop
 * (chardev callbacks, the timer, the bottom halves, the net queue's
 * sent callback) or in the caller of receive().  Nothing blocks:
 * - writes go to a bounded send buffer that a bottom half drains with
 *   non-blocking chardev writes, resumed by a chardev watch; a guest
 *   frame that does not fit is dropped and counted, a protocol frame
 *   that does not fit takes the session down (the coordinator does not
 *   read);
 * - the chardev is read whenever a session is open, also while the
 *   guest side cannot take frames, so PING is always answered; a
 *   received frame finding PQL_RX_INFLIGHT_MAX frames still queued in
 *   the net layer is dropped and counted.
 * A chardev write can close the chardev and deliver CHR_EVENT_CLOSED
 * re-entrantly, so every write is followed by a check of the session
 * generation, and the send buffer is never freed while open.
 *
 * Session lifetime: CHR_EVENT_OPENED starts a session (HELLO and PORTS,
 * seq from 1, nothing replayed); WELCOME takes it up and the link of
 * the client up; BYE, REFUSE, a framing fault, a seq gap, a heartbeat
 * timeout, a full send buffer or CHR_EVENT_CLOSED take it down and the
 * link down.  A session this side ends asks the chardev to disconnect
 * (from a bottom half): a socket chardev closes the connection, and one
 * with reconnect-ms starts the next session at its next OPENED; a
 * chardev without disconnect support (fd, pipe) stays open, and its
 * input is discarded until it closes.
 *
 * Security (D56): a build with this backend is not TCG-only; see
 * docs/system/security.rst.  Every frame is untrusted: lengths are
 * bounded before use, the header is decoded by the generated proto3
 * codec, which refuses malformed input, and a malformed frame closes
 * the transport.  A frame reaches only the net layer of this client.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "chardev/char-fe.h"
#include "clients.h"
#include "crypto/secret_common.h"
#include "net/net.h"
#include "net/pyqemu-link-proto.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qemu/main-loop.h"
#include "qemu/timer.h"

/* Wire contract version 1 limits (pyqemu/link/wire.py) */
#define PQL_MAJOR               1
#define PQL_MINOR               0
#define PQL_MAX_FRAME           (256 * 1024)
#define PQL_MAX_HEADER          0xffff
#define PQL_MAX_CHUNK           (128 * 1024)
#define PQL_MAX_DETAIL          1024
#define PQL_CAP_STREAM          "port.stream"

/* PeerLink defaults (pyqemu/link/endpoint.py, peer.py) */
#define PQL_DEFAULT_HEARTBEAT_MS 1000
#define PQL_HEARTBEAT_MISSES    3
#define PQL_HANDSHAKE_MS        5000

/* Local bounds of this backend */
#define PQL_TX_DATA_MAX         (1024 * 1024)
#define PQL_TX_MAX              (PQL_TX_DATA_MAX + 64 * 1024)
#define PQL_RX_INFLIGHT_MAX     64
#define PQL_NAME_MAX            1024
#define PQL_TOKEN_MAX           4096
#define PQL_REASON_MAX          128

typedef enum PqlState {
    PQL_IDLE,       /* no open transport */
    PQL_HELLO,      /* HELLO and PORTS sent, no WELCOME yet */
    PQL_UP,         /* WELCOMEd */
    PQL_DOWN,       /* ended; input ignored until the next OPENED */
} PqlState;

static const char *const pql_state_name[] = {
    [PQL_IDLE] = "idle",
    [PQL_HELLO] = "hello",
    [PQL_UP] = "up",
    [PQL_DOWN] = "down",
};

/* Per-session counters, reset when a session starts */
typedef struct PqlStats {
    uint64_t tx;            /* guest frames sent as STREAM_DATA */
    uint64_t tx_dropped;    /* guest frames dropped */
    uint64_t rx;            /* STREAM_DATA handed to the net layer */
    uint64_t rx_dropped;    /* received events dropped (events_dropped) */
    uint64_t events_late;
    uint64_t max_lateness_ns;
    uint64_t duplicate;     /* frames with an old seq, discarded */
    uint64_t unmatched;     /* responses without a request */
    uint64_t time_dropped;  /* time messages (no lockstep here) */
    uint64_t ping;
    uint64_t pong;
    uint64_t error_tx;
} PqlStats;

typedef struct PyqemuLinkState {
    NetClientState nc;
    CharFrontend chr;
    char *peer_id;
    char *port;
    const char *auth;
    uint8_t *token;
    size_t token_len;
    uint32_t heartbeat_ms;

    PqlState state;
    unsigned gen;           /* bumped whenever a session starts or ends */
    unsigned disconnect_gen;
    bool closing;           /* in cleanup */
    uint64_t sessions;
    uint64_t tx_seq;
    uint64_t rx_seq;
    uint64_t next_corr;
    uint32_t port_id;       /* bound id of the port, 0 if unbound */
    bool stream_cap;        /* port.stream negotiated */
    int64_t started_ms;     /* QEMU_CLOCK_REALTIME */
    int64_t last_rx_ms;
    int64_t next_ping_ms;
    PqlStats stats;
    char reason[PQL_REASON_MAX];

    QEMUTimer *timer;
    QEMUBH *flush_bh;
    QEMUBH *disconnect_bh;
    guint watch;

    GByteArray *hdr;        /* encoding scratch */
    uint8_t *txbuf;         /* PQL_TX_MAX bytes, [txhead, txtail) queued */
    size_t txhead;
    size_t txtail;
    uint8_t *rxbuf;         /* 4 + PQL_MAX_FRAME bytes, one frame */
    size_t rxhave;
    size_t rxneed;
    unsigned rx_inflight;   /* frames queued in the net layer */
} PyqemuLinkState;

static void pql_go_down(PyqemuLinkState *s, bool fault, const char *fmt, ...)
    G_GNUC_PRINTF(3, 4);

static bool pql_live(PyqemuLinkState *s)
{
    return s->state == PQL_HELLO || s->state == PQL_UP;
}

static uint64_t pql_vtime(void)
{
    int64_t t = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    return t > 0 ? t : 0;
}

static PqlBuf pql_str(const char *str)
{
    return (PqlBuf){ (const uint8_t *)str, strlen(str) };
}

/* Copy untrusted text for a log or the info string: printable ASCII. */
static void pql_sanitize(char *out, size_t size, PqlBuf in)
{
    size_t i, n = MIN(in.len, size - 1);

    for (i = 0; i < n; i++) {
        uint8_t c = in.data[i];

        out[i] = (c >= 0x20 && c < 0x7f) ? c : '?';
    }
    out[n] = '\0';
}

static void pql_update_info(PyqemuLinkState *s)
{
    const PqlStats *st = &s->stats;

    /* the peer-chosen names last: the string is cut at 255 bytes */
    qemu_set_info_str(&s->nc,
                      "state=%s sessions=%" PRIu64 " port_id=%" PRIu32
                      " tx=%" PRIu64 " tx_drop=%" PRIu64
                      " rx=%" PRIu64 " rx_drop=%" PRIu64
                      " late=%" PRIu64 " max_late_ns=%" PRIu64
                      " ping=%" PRIu64 " pong=%" PRIu64
                      " err_tx=%" PRIu64 " dup=%" PRIu64
                      " time_drop=%" PRIu64 " unmatched=%" PRIu64
                      " peer=%s port=%s%s%s",
                      pql_state_name[s->state], s->sessions, s->port_id,
                      st->tx, st->tx_dropped, st->rx, st->rx_dropped,
                      st->events_late, st->max_lateness_ns, st->ping,
                      st->pong, st->error_tx, st->duplicate,
                      st->time_dropped, st->unmatched, s->peer_id, s->port,
                      s->reason[0] ? " reason=" : "", s->reason);
}

/* ---- send ---------------------------------------------------------- */

static gboolean pql_writable(void *do_not_use, GIOCondition cond,
                             void *opaque);

/* Write as much of the send buffer as the chardev takes now. */
static void pql_flush(PyqemuLinkState *s)
{
    unsigned gen = s->gen;

    while (pql_live(s) && s->txhead < s->txtail && !s->watch) {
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
                                                 pql_writable, s);
            }
            return;
        }
        pql_go_down(s, true, "transport: write failed");
        return;
    }
    if (s->txhead == s->txtail) {
        s->txhead = s->txtail = 0;
    }
}

static gboolean pql_writable(void *do_not_use, GIOCondition cond,
                             void *opaque)
{
    PyqemuLinkState *s = opaque;

    s->watch = 0;
    pql_flush(s);
    return G_SOURCE_REMOVE;
}

static void pql_flush_bh(void *opaque)
{
    pql_flush(opaque);
}

/*
 * Frame @env (seq stamped here) with @payload and queue it.  A guest
 * frame (@data) is refused when the queued bytes would pass
 * PQL_TX_DATA_MAX; a protocol frame may use the reserve up to
 * PQL_TX_MAX, past which the session goes down.  Returns whether the
 * frame was queued.  The caller must recheck the state afterwards.
 */
static bool pql_queue(PyqemuLinkState *s, PqlEnvelope *env,
                      const uint8_t *payload, size_t plen, bool data)
{
    size_t queued = s->txtail - s->txhead;
    size_t frame_len, total;
    uint8_t *p;

    if (!pql_live(s)) {
        return false;
    }
    env->seq = s->tx_seq + 1;
    g_byte_array_set_size(s->hdr, 0);
    pql_envelope_encode(env, s->hdr);
    frame_len = 2 + s->hdr->len + plen;
    if (s->hdr->len > PQL_MAX_HEADER || frame_len > PQL_MAX_FRAME) {
        /* only a local bug can get here: nothing this side sends is that big */
        error_report("x-pyqemu-link %s: frame of %zu bytes not sent",
                     s->nc.name, frame_len);
        return false;
    }
    total = 4 + frame_len;
    if (queued + total > (data ? PQL_TX_DATA_MAX : PQL_TX_MAX)) {
        if (!data) {
            pql_go_down(s, true, "send buffer full: the coordinator does "
                        "not read");
        }
        return false;
    }
    if (s->txtail + total > PQL_TX_MAX) {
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
static void pql_env(PqlEnvelope *env, int32_t type, int body)
{
    memset(env, 0, sizeof(*env));
    env->type = type;
    env->body_case = body;
    env->vtime_ns = pql_vtime();
}

static void pql_send_error(PyqemuLinkState *s, const PqlEnvelope *req,
                           int32_t code, const char *detail)
{
    PqlEnvelope env;

    pql_env(&env, PQL_MSG_ERROR, PQL_ENVELOPE_BODY_ERROR);
    env.corr_id = req->corr_id;
    env.port = req->port;
    env.error.code = code;
    env.error.detail = pql_str(detail);
    env.error.detail.len = MIN(env.error.detail.len, PQL_MAX_DETAIL);
    if (pql_queue(s, &env, NULL, 0, false)) {
        s->stats.error_tx++;
    }
}

static void pql_send_ping(PyqemuLinkState *s)
{
    PqlEnvelope env;
    uint64_t vtime;

    pql_env(&env, PQL_MSG_PING, PQL_ENVELOPE_BODY_PING);
    vtime = env.vtime_ns;
    env.corr_id = ++s->next_corr;
    env.ping.nonce = env.corr_id;
    if (!pql_queue(s, &env, NULL, 0, false)) {
        return;
    }
    s->stats.ping++;
    /* the advisory CLOCK goes with every heartbeat PING (peer.py) */
    pql_env(&env, PQL_MSG_CLOCK, PQL_ENVELOPE_BODY_CLOCK);
    env.vtime_ns = vtime;
    env.clock.events_late = s->stats.events_late;
    env.clock.max_lateness_ns = s->stats.max_lateness_ns;
    env.clock.events_dropped = s->stats.rx_dropped;
    pql_queue(s, &env, NULL, 0, false);
}

/* ---- session ------------------------------------------------------- */

static void pql_set_link(PyqemuLinkState *s, bool up)
{
    NetClientState *nc = &s->nc;

    if (!s->closing) {
        net_client_set_link(&nc, 1, up);
    }
}

static void pql_go_down(PyqemuLinkState *s, bool fault, const char *fmt, ...)
{
    va_list ap;
    bool was_up = s->state == PQL_UP;

    if (!pql_live(s)) {
        return;
    }
    va_start(ap, fmt);
    vsnprintf(s->reason, sizeof(s->reason), fmt, ap);
    va_end(ap);
    s->state = PQL_DOWN;
    s->gen++;
    s->txhead = s->txtail = 0;
    s->rxhave = 0;
    s->rxneed = 4;
    g_clear_handle_id(&s->watch, g_source_remove);
    timer_del(s->timer);
    if (fault) {
        warn_report("x-pyqemu-link %s: session down: %s", s->nc.name,
                    s->reason);
    }
    if (was_up) {
        pql_set_link(s, false);
    }
    if (!s->closing) {
        /* not from inside a chardev callback: the chardev may be busy */
        s->disconnect_gen = s->gen;
        qemu_bh_schedule(s->disconnect_bh);
    }
    pql_update_info(s);
}

static void pql_disconnect_bh(void *opaque)
{
    PyqemuLinkState *s = opaque;

    if (s->state == PQL_DOWN && s->gen == s->disconnect_gen) {
        qemu_chr_fe_disconnect(&s->chr);
    }
}

static void pql_start(PyqemuLinkState *s)
{
    PqlEnvelope env;
    PqlCapability cap = { .name = pql_str(PQL_CAP_STREAM), .version = 1 };
    PqlPortDecl decl = {
        .name = pql_str(s->port),
        .kind = PQL_PORT_ETH,
        .dir = PQL_DIR_INOUT,
    };

    s->gen++;
    s->state = PQL_HELLO;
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

    pql_env(&env, PQL_MSG_HELLO, PQL_ENVELOPE_BODY_HELLO);
    env.hello.major = PQL_MAJOR;
    env.hello.minor = PQL_MINOR;
    env.hello.peer_kind = PQL_PEER_QEMU;
    env.hello.peer_id = pql_str(s->peer_id);
    env.hello.has_auth = true;
    env.hello.auth.scheme = pql_str(s->auth);
    env.hello.auth.credential = (PqlBuf){ s->token, s->token_len };
    env.hello.caps = &cap;
    env.hello.n_caps = 1;
    if (!pql_queue(s, &env, NULL, 0, false)) {
        return;
    }
    pql_env(&env, PQL_MSG_PORTS, PQL_ENVELOPE_BODY_PORTS);
    env.ports.decls = &decl;
    env.ports.n_decls = 1;
    if (!pql_queue(s, &env, NULL, 0, false)) {
        return;
    }
    timer_mod(s->timer, s->started_ms + PQL_HANDSHAKE_MS);
    pql_update_info(s);
}

static void pql_timer(void *opaque)
{
    PyqemuLinkState *s = opaque;
    int64_t now = qemu_clock_get_ms(QEMU_CLOCK_REALTIME);
    int64_t window;

    if (s->state == PQL_HELLO) {
        if (now - s->started_ms >= PQL_HANDSHAKE_MS) {
            pql_go_down(s, true, "handshake timeout: no WELCOME after %d ms",
                        PQL_HANDSHAKE_MS);
        } else {
            timer_mod(s->timer, s->started_ms + PQL_HANDSHAKE_MS);
        }
        return;
    }
    if (s->state != PQL_UP || !s->heartbeat_ms) {
        return;
    }
    window = (int64_t)s->heartbeat_ms * PQL_HEARTBEAT_MISSES;
    if (now - s->last_rx_ms >= window) {
        pql_go_down(s, true, "heartbeat: no frame received for %" PRId64
                    " ms", now - s->last_rx_ms);
        return;
    }
    if (now >= s->next_ping_ms) {
        s->next_ping_ms = now + s->heartbeat_ms;
        pql_send_ping(s);
        if (s->state != PQL_UP) {
            return;
        }
        /* a chardev without a write watch is retried here */
        pql_flush(s);
        if (s->state != PQL_UP) {
            return;
        }
    }
    pql_update_info(s);
    timer_mod(s->timer, MIN(s->next_ping_ms, s->last_rx_ms + window));
}

/* ---- receive ------------------------------------------------------- */

/* The Envelope body arm of a v1 message type, or -1 (wire.py ARM). */
static int pql_arm(int32_t type)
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
static bool pql_request_type(int32_t type)
{
    return type == PQL_MSG_MMIO_READ_REQ || type == PQL_MSG_MMIO_WRITE_REQ ||
           type == PQL_MSG_MEM_READ_REQ || type == PQL_MSG_MEM_WRITE_REQ ||
           type == PQL_MSG_PING;
}

/* wire.is_request: by type, or by corr_id for a type outside v1. */
static bool pql_is_request(const PqlEnvelope *env)
{
    if (pql_arm(env->type) < 0) {
        return env->corr_id != 0;
    }
    return pql_request_type(env->type);
}

/* Validate a decoded message (wire.check); 0 or an ErrorCode. */
static int32_t pql_check(const PqlEnvelope *env, size_t plen,
                         char *detail, size_t size)
{
    const char *name = pql_msg_type_name(env->type);
    int32_t t = env->type;

    if (pql_arm(t) < 0) {
        snprintf(detail, size, "unknown message type %" PRId32, t);
        return PQL_ERR_UNSUPPORTED;
    }
    if ((int)env->body_case != pql_arm(t)) {
        snprintf(detail, size, "%s with another body", name);
        return PQL_ERR_MALFORMED;
    }
    if (plen && t != PQL_MSG_MEM_READ_RSP && t != PQL_MSG_MEM_WRITE_REQ &&
        t != PQL_MSG_STREAM_DATA) {
        snprintf(detail, size, "%s carries no payload", name);
        return PQL_ERR_MALFORMED;
    }
    if (pql_request_type(t) && !env->corr_id) {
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
        if (!env->mem_read_req.len || env->mem_read_req.len > PQL_MAX_CHUNK) {
            snprintf(detail, size, "length %" PRIu32, env->mem_read_req.len);
            return PQL_ERR_MALFORMED;
        }
        break;
    case PQL_MSG_MEM_WRITE_REQ:
    case PQL_MSG_STREAM_DATA:
        if (!plen || plen > PQL_MAX_CHUNK) {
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
static void pql_fail(PyqemuLinkState *s, const PqlEnvelope *env,
                     int32_t code, const char *detail)
{
    if (pql_is_request(env)) {
        pql_send_error(s, env, code, detail);
    } else {
        s->stats.rx_dropped++;
    }
}

static void pql_rx_sent(NetClientState *nc, ssize_t len)
{
    PyqemuLinkState *s = DO_UPCAST(PyqemuLinkState, nc, nc);

    assert(s->rx_inflight > 0);
    s->rx_inflight--;
}

/* Apply one STREAM_DATA of the bound port (D46, D53: on receipt). */
static void pql_stream(PyqemuLinkState *s, const PqlEnvelope *env,
                       const uint8_t *payload, size_t plen)
{
    uint64_t applied;

    if (plen > NET_BUFSIZE || s->rx_inflight >= PQL_RX_INFLIGHT_MAX) {
        /* never applied, so never timed: only events_dropped counts it */
        s->stats.rx_dropped++;
        return;
    }
    /* lateness at the application instant (D46, D53) */
    applied = pql_vtime();
    if (env->vtime_ns > 0 && applied > env->vtime_ns) {
        uint64_t late = applied - env->vtime_ns;

        s->stats.events_late++;
        s->stats.max_lateness_ns = MAX(s->stats.max_lateness_ns, late);
    }
    s->stats.rx++;
    if (qemu_send_packet_async(&s->nc, payload, plen, pql_rx_sent) == 0) {
        s->rx_inflight++;
    }
}

/* A port message (peer.py _serve). */
static void pql_serve(PyqemuLinkState *s, const PqlEnvelope *env,
                      const uint8_t *payload, size_t plen)
{
    char detail[64];

    if (!s->port_id || env->port != s->port_id) {
        snprintf(detail, sizeof(detail), "port id %" PRIu32, env->port);
        pql_fail(s, env, PQL_ERR_UNKNOWN_PORT, detail);
        return;
    }
    if (env->type != PQL_MSG_STREAM_DATA || !s->stream_cap) {
        /* port.stream is the only capability this side offers */
        snprintf(detail, sizeof(detail), "%s not negotiated",
                 pql_msg_type_name(env->type));
        pql_fail(s, env, PQL_ERR_UNSUPPORTED, detail);
        return;
    }
    pql_stream(s, env, payload, plen);
}

/* Before WELCOME (peer.py _handshake). */
static void pql_handshake(PyqemuLinkState *s, const PqlEnvelope *env)
{
    const PqlWelcome *w = &env->welcome;
    char text[PQL_REASON_MAX];
    uint32_t port_id = 0;
    bool stream_cap = false;
    size_t i;

    if (env->type == PQL_MSG_REFUSE &&
        env->body_case == PQL_ENVELOPE_BODY_REFUSE) {
        const char *code = pql_error_code_name(env->refuse.code);

        pql_sanitize(text, sizeof(text), env->refuse.reason);
        pql_go_down(s, true, "refused: %s: %s", code ? code : "ERR_?", text);
        return;
    }
    if (env->type != PQL_MSG_WELCOME ||
        env->body_case != PQL_ENVELOPE_BODY_WELCOME) {
        s->stats.rx_dropped++;
        return;
    }
    if (w->major != PQL_MAJOR || w->minor > PQL_MINOR) {
        pql_go_down(s, true, "WELCOME version %" PRIu32 ".%" PRIu32
                    " for HELLO %d.%d", w->major, w->minor, PQL_MAJOR,
                    PQL_MINOR);
        return;
    }
    for (i = 0; i < w->n_caps; i++) {
        const PqlCapability *cap = &w->caps[i];

        if (stream_cap || cap->version != 1 ||
            cap->name.len != strlen(PQL_CAP_STREAM) ||
            memcmp(cap->name.data, PQL_CAP_STREAM, cap->name.len)) {
            pql_sanitize(text, sizeof(text), cap->name);
            pql_go_down(s, true, "WELCOME capability %s/%" PRIu32
                        " was not offered", text, cap->version);
            return;
        }
        stream_cap = true;
    }
    for (i = 0; i < w->n_ports; i++) {
        const PqlPortBinding *b = &w->ports[i];

        if (port_id || !b->id || b->kind != PQL_PORT_ETH ||
            b->name.len != strlen(s->port) ||
            memcmp(b->name.data, s->port, b->name.len)) {
            pql_sanitize(text, sizeof(text), b->name);
            pql_go_down(s, true, "WELCOME binding %s/%" PRIu32 " is invalid",
                        text, b->id);
            return;
        }
        port_id = b->id;
    }
    s->port_id = port_id;
    s->stream_cap = stream_cap;
    s->state = PQL_UP;
    s->last_rx_ms = qemu_clock_get_ms(QEMU_CLOCK_REALTIME);
    s->next_ping_ms = s->last_rx_ms + s->heartbeat_ms;
    if (s->heartbeat_ms) {
        timer_mod(s->timer, s->next_ping_ms);
    } else {
        timer_del(s->timer);
    }
    pql_set_link(s, true);
}

static void pql_dispatch(PyqemuLinkState *s, const PqlEnvelope *env,
                         const uint8_t *payload, size_t plen)
{
    char detail[96];
    int32_t code;

    switch (env->type) {
    case PQL_MSG_PING: {
        PqlEnvelope rsp;

        pql_env(&rsp, PQL_MSG_PONG, PQL_ENVELOPE_BODY_PONG);
        rsp.corr_id = env->corr_id;
        rsp.pong.nonce = env->ping.nonce;
        pql_queue(s, &rsp, NULL, 0, false);
        return;
    }
    case PQL_MSG_PONG:
        if (env->body_case == PQL_ENVELOPE_BODY_PONG) {
            s->stats.pong++;
            return;
        }
        break;
    case PQL_MSG_BYE:
        pql_sanitize(detail, sizeof(detail), env->bye.reason);
        pql_go_down(s, false, "bye received: %s", detail);
        return;
    default:
        break;
    }
    if (s->state == PQL_HELLO) {
        pql_handshake(s, env);
        return;
    }
    code = pql_check(env, plen, detail, sizeof(detail));
    if (code) {
        pql_fail(s, env, code, detail);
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
    case PQL_MSG_MMIO_READ_REQ:
    case PQL_MSG_MMIO_WRITE_REQ:
    case PQL_MSG_MEM_READ_REQ:
    case PQL_MSG_MEM_WRITE_REQ:
    case PQL_MSG_GPIO_LEVEL:
    case PQL_MSG_IRQ:
    case PQL_MSG_STREAM_DATA:
        pql_serve(s, env, payload, plen);
        break;
    default:
        snprintf(detail, sizeof(detail), "%s not served",
                 pql_msg_type_name(env->type));
        pql_fail(s, env, PQL_ERR_UNSUPPORTED, detail);
        break;
    }
}

/* One complete frame in rxbuf. */
static void pql_frame(PyqemuLinkState *s)
{
    uint32_t frame_len = s->rxneed - 4;
    uint16_t hdr_len = lduw_le_p(s->rxbuf + 4);
    PqlEnvelope env = { 0 };
    const char *err;

    if (hdr_len > frame_len - 2) {
        pql_go_down(s, true, "framing fault: hdr_len %u over frame_len %"
                    PRIu32, hdr_len, frame_len);
        return;
    }
    err = pql_envelope_merge(&env, s->rxbuf + 6, hdr_len);
    if (err) {
        pql_envelope_clear(&env);
        pql_go_down(s, true, "framing fault: header does not decode: %s",
                    err);
        return;
    }
    s->last_rx_ms = qemu_clock_get_ms(QEMU_CLOCK_REALTIME);
    if (env.seq <= s->rx_seq) {
        s->stats.duplicate++;
    } else if (env.seq != s->rx_seq + 1) {
        pql_go_down(s, true, "seq gap: %" PRIu64 " after %" PRIu64,
                    env.seq, s->rx_seq);
    } else {
        s->rx_seq = env.seq;
        pql_dispatch(s, &env, s->rxbuf + 6 + hdr_len,
                     frame_len - 2 - hdr_len);
    }
    pql_envelope_clear(&env);
}

static int pql_can_read(void *opaque)
{
    PyqemuLinkState *s = opaque;

    if (pql_live(s)) {
        return s->rxneed - s->rxhave;
    }
    /* a session that ended discards input until the transport closes */
    return s->state == PQL_DOWN ? 4096 : 0;
}

static void pql_read(void *opaque, const uint8_t *buf, int size)
{
    PyqemuLinkState *s = opaque;
    unsigned gen = s->gen;

    while (size > 0 && pql_live(s) && s->gen == gen) {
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

            if (frame_len < 2 || frame_len > PQL_MAX_FRAME) {
                pql_go_down(s, true, "framing fault: frame_len %" PRIu32,
                            frame_len);
                return;
            }
            s->rxneed = 4 + frame_len;
            continue;
        }
        pql_frame(s);
        if (s->gen != gen) {
            return;
        }
        s->rxhave = 0;
        s->rxneed = 4;
    }
    if (s->gen == gen && pql_live(s)) {
        pql_update_info(s);
    }
}

static void pql_chr_event(void *opaque, QEMUChrEvent event)
{
    PyqemuLinkState *s = opaque;

    switch (event) {
    case CHR_EVENT_OPENED:
        if (s->closing) {
            break;
        }
        pql_go_down(s, true, "transport reopened");
        pql_start(s);
        break;
    case CHR_EVENT_CLOSED:
        pql_go_down(s, false, "transport closed");
        s->state = PQL_IDLE;
        pql_update_info(s);
        break;
    case CHR_EVENT_BREAK:
    case CHR_EVENT_MUX_IN:
    case CHR_EVENT_MUX_OUT:
    case CHR_EVENT_RESIZE:
        break;
    }
}

/* ---- the net client -------------------------------------------------- */

/* A frame from the guest side: one STREAM_DATA, or dropped and counted. */
static ssize_t pql_receive(NetClientState *nc, const uint8_t *buf,
                           size_t size)
{
    PyqemuLinkState *s = DO_UPCAST(PyqemuLinkState, nc, nc);
    PqlEnvelope env;

    if (s->state != PQL_UP || !s->port_id || !s->stream_cap ||
        !size || size > NET_BUFSIZE) {
        s->stats.tx_dropped++;
    } else {
        /* D53: QEMU_CLOCK_VIRTUAL, read here under the BQL */
        pql_env(&env, PQL_MSG_STREAM_DATA, PQL_ENVELOPE_BODY_STREAM);
        env.port = s->port_id;
        if (pql_queue(s, &env, buf, size, true)) {
            s->stats.tx++;
        } else {
            s->stats.tx_dropped++;
        }
    }
    pql_update_info(s);
    /* consumed either way: the guest side never waits for the link */
    return size;
}

static void pql_cleanup(NetClientState *nc)
{
    PyqemuLinkState *s = DO_UPCAST(PyqemuLinkState, nc, nc);

    s->closing = true;
    if (pql_live(s)) {
        PqlEnvelope env;

        /* best effort: one non-blocking write of what is queued */
        pql_env(&env, PQL_MSG_BYE, PQL_ENVELOPE_BODY_BYE);
        env.bye.reason = pql_str("netdev deleted");
        pql_queue(s, &env, NULL, 0, false);
        pql_flush(s);
    }
    g_clear_handle_id(&s->watch, g_source_remove);
    qemu_purge_queued_packets(nc);
    qemu_chr_fe_deinit(&s->chr, false);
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
    g_clear_pointer(&s->peer_id, g_free);
    g_clear_pointer(&s->port, g_free);
}

static NetClientInfo net_pyqemu_link_info = {
    .type = NET_CLIENT_DRIVER_X_PYQEMU_LINK,
    .size = sizeof(PyqemuLinkState),
    .receive = pql_receive,
    .cleanup = pql_cleanup,
};

static bool pql_check_name(const char *what, const char *value, Error **errp)
{
    size_t len = strlen(value);

    if (!len || len > PQL_NAME_MAX ||
        !pql_utf8_valid((const uint8_t *)value, len)) {
        error_setg(errp, "x-pyqemu-link: %s must be 1 to %d bytes of UTF-8",
                   what, PQL_NAME_MAX);
        return false;
    }
    return true;
}

int net_init_pyqemu_link(const Netdev *netdev, const char *name,
                         NetClientState *peer, Error **errp)
{
    const NetdevXPyqemuLinkOptions *opts;
    const char *port;
    PyqemuLinkState *s;
    NetClientState *nc;
    Chardev *chr;
    uint8_t *token = NULL;
    size_t token_len = 0;

    assert(netdev->type == NET_CLIENT_DRIVER_X_PYQEMU_LINK);
    opts = &netdev->u.x_pyqemu_link;
    port = opts->port ? opts->port : "eth";

    if (!pql_check_name("peer-id", opts->peer_id, errp) ||
        !pql_check_name("port", port, errp)) {
        return -1;
    }
    if (opts->auth == NETDEV_X_PYQEMU_LINK_AUTH_TOKEN) {
        if (!opts->token_secret) {
            error_setg(errp, "x-pyqemu-link: auth=token needs token-secret");
            return -1;
        }
        if (qcrypto_secret_lookup(opts->token_secret, &token, &token_len,
                                  errp) < 0) {
            return -1;
        }
        if (!token_len || token_len > PQL_TOKEN_MAX) {
            error_setg(errp, "x-pyqemu-link: the token must be 1 to %d bytes",
                       PQL_TOKEN_MAX);
            goto err_token;
        }
    } else if (opts->token_secret) {
        error_setg(errp, "x-pyqemu-link: token-secret needs auth=token");
        return -1;
    }
    chr = qemu_chr_find(opts->chardev);
    if (!chr) {
        error_setg(errp, "x-pyqemu-link: chardev \"%s\" not found",
                   opts->chardev);
        goto err_token;
    }

    nc = qemu_new_net_client(&net_pyqemu_link_info, peer, "x-pyqemu-link",
                             name);
    s = DO_UPCAST(PyqemuLinkState, nc, nc);
    s->peer_id = g_strdup(opts->peer_id);
    s->port = g_strdup(port);
    s->auth = NetdevXPyqemuLinkAuth_str(opts->auth);
    s->token = token;
    s->token_len = token_len;
    s->heartbeat_ms = opts->has_heartbeat_ms ? opts->heartbeat_ms
                                             : PQL_DEFAULT_HEARTBEAT_MS;
    s->state = PQL_IDLE;
    s->rxneed = 4;
    s->hdr = g_byte_array_new();
    s->txbuf = g_malloc(PQL_TX_MAX);
    s->rxbuf = g_malloc(4 + PQL_MAX_FRAME);
    s->timer = timer_new_ms(QEMU_CLOCK_REALTIME, pql_timer, s);
    s->flush_bh = qemu_bh_new(pql_flush_bh, s);
    s->disconnect_bh = qemu_bh_new(pql_disconnect_bh, s);
    /* no peer yet: the link comes up with the session */
    nc->link_down = true;
    pql_update_info(s);

    if (!qemu_chr_fe_init(&s->chr, chr, errp)) {
        qemu_del_net_client(nc);
        return -1;
    }
    /* an open chardev delivers CHR_EVENT_OPENED, starting the session */
    qemu_chr_fe_set_handlers(&s->chr, pql_can_read, pql_read, pql_chr_event,
                             NULL, s, NULL, true);
    return 0;

err_token:
    if (token) {
        memset(token, 0, token_len);
        g_free(token);
    }
    return -1;
}
