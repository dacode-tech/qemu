/*
 * QTests for the Synopsys DWC EQoS MAC in its STM32MP15 integration
 * (stm32mp1-eth) and its embedded RTL8211F PHY
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "qemu/iov.h"
#include "qobject/qdict.h"
#include "libqtest.h"
#include <fcntl.h>
#include <sys/socket.h>
#include <sys/un.h>

#define ETH_BASE        0x5800a000
#define IRQ_LATCH       0x58020000
#define STUCK_BASE      0x58030000
#define UNMAPPED        0x10000000
#define DDR             0xc0000000
#define TX_RING         (DDR + 0x0000)
#define RX_RING         (DDR + 0x1000)
#define TX_BUF          (DDR + 0x10000)
#define RX_BUF          (DDR + 0x20000)
#define RX_BUF_SLOT     0x1000
#define NIC_NAME        "stm32mp1-eth.0"

/* MAC */
#define MACCR       0x000
#define MACCR_RE    (1u << 0)
#define MACCR_TE    (1u << 1)
#define MACCR_JE    (1u << 16)
#define MACCR_JD    (1u << 17)
#define MACCR_CST   (1u << 21)
#define MACPFR      0x008
#define PFR_PR      (1u << 0)
#define PFR_HMC     (1u << 2)
#define PFR_PM      (1u << 4)
#define PFR_DBF     (1u << 5)
#define MACHT0R     0x010
#define MACHT1R     0x014
#define MACRXQC0R   0x0a0
#define MACLTCR     0x0d4
#define MACVR       0x110
#define MACHWF0R    0x11c
#define MACHWF1R    0x120
#define MACHWF2R    0x124
#define MACHWF3R    0x128
#define MDIOAR      0x200
#define MDIODR      0x204
#define MACA0HR     0x300
#define MACA0LR     0x304
#define MACA1HR     0x308
#define MACA1LR     0x30c
#define MMC_TXPKT   0x768
#define MACTSCR     0xb00
#define MTLRXQ0OMR  0xd30
#define MTLQ0ICSR   0xd2c
#define RXQOMR_FEP  (1u << 4)
#define DMAMR       0x1000
#define DMAISR      0x1008
#define DMADSR      0x100c
/* channel 0 */
#define C0CR        0x1100
#define C0TXCR      0x1104
#define C0RXCR      0x1108
#define C0TXDLAR    0x1114
#define C0RXDLAR    0x111c
#define C0TXDTPR    0x1120
#define C0RXDTPR    0x1128
#define C0TXRLR     0x112c
#define C0RXRLR     0x1130
#define C0IER       0x1134
#define C0RXIWTR    0x1138
#define C0CATXDR    0x1144
#define C0CARXDR    0x114c
#define C0SR        0x1160
#define C1RXCR      0x1188
#define C1TXCR      0x1184
#define C1TXDLAR    0x1194
#define C1TXDTPR    0x11a0
#define C1TXRLR     0x11ac
#define C1CATXDR    0x11c4
#define CR_DSL(n)   ((uint32_t)(n) << 18)

#define ST          (1u << 0)
#define SR_TI       (1u << 0)
#define SR_TBU      (1u << 2)
#define SR_RI       (1u << 6)
#define SR_RBU      (1u << 7)
#define SR_FBE      (1u << 12)
#define SR_AIS      (1u << 14)
#define SR_NIS      (1u << 15)
#define SR_TEB(sr)  (((sr) >> 16) & 7)
#define SR_REB(sr)  (((sr) >> 19) & 7)
#define IER_TIE     (1u << 0)
#define IER_RIE     (1u << 6)
#define IER_FBEE    (1u << 12)
#define IER_AIE     (1u << 14)
#define IER_NIE     (1u << 15)
#define IER_DEFAULT (IER_NIE | IER_AIE | IER_RIE | IER_TIE | IER_FBEE)

#define OWN         (1u << 31)
#define CTXT        (1u << 30)
#define FD          (1u << 29)
#define LD          (1u << 28)
#define TDES2_IOC   (1u << 31)
#define TDES3_ES    (1u << 15)
#define TDES3_JT    (1u << 14)
#define RDES3_IOC   (1u << 30)
#define RDES3_BUF2V (1u << 25)
#define RDES3_BUF1V (1u << 24)
#define RDES3_GP    (1u << 23)
#define RDES3_ES    (1u << 15)
#define RDES3_LT(d) (((d) >> 16) & 7)
#define RDES3_PL(d) ((d) & 0x7fff)

/* MDIO */
#define GOC_READ    3
#define GOC_WRITE   1

static const uint8_t our_mac[6] = { 0x02, 0x00, 0x00, 0x00, 0x00, 0x01 };
static const uint8_t peer_mac[6] = { 0x02, 0x00, 0x00, 0x00, 0x00, 0x02 };

typedef struct EthTest {
    QTestState *qts;
    int fd;         /* our end of the socket pair */
} EthTest;

static uint32_t rd(EthTest *t, uint32_t reg)
{
    return qtest_readl(t->qts, ETH_BASE + reg);
}

static void wr(EthTest *t, uint32_t reg, uint32_t val)
{
    qtest_writel(t->qts, ETH_BASE + reg, val);
}

static uint32_t mrd(EthTest *t, uint64_t addr)
{
    return qtest_readl(t->qts, addr);
}

static void mwr(EthTest *t, uint64_t addr, uint32_t val)
{
    qtest_writel(t->qts, addr, val);
}

static uint32_t irq_latch(EthTest *t)
{
    return qtest_readl(t->qts, IRQ_LATCH);
}

static void eth_start(EthTest *t, const char *extra)
{
    int sv[2];
    struct timeval tv = { .tv_sec = 5 };

    g_assert_cmpint(socketpair(AF_UNIX, SOCK_STREAM, 0, sv), ==, 0);
    g_assert_cmpint(setsockopt(sv[0], SOL_SOCKET, SO_RCVTIMEO, &tv,
                               sizeof(tv)), ==, 0);
    t->qts = qtest_initf("-M stm32mp1-eth-test -m 16M "
                         "-nic socket,fd=%d %s", sv[1], extra ? extra : "");
    close(sv[1]);
    t->fd = sv[0];
}

static void eth_stop(EthTest *t)
{
    qtest_quit(t->qts);
    close(t->fd);
}

/* ---- Host side of the link -------------------------------------------- */

static void host_send(EthTest *t, const uint8_t *buf, size_t len)
{
    uint32_t be = htonl(len);
    struct iovec iov[2] = {
        { .iov_base = &be, .iov_len = sizeof(be) },
        { .iov_base = (void *)buf, .iov_len = len },
    };

    g_assert_cmpint(iov_send(t->fd, iov, 2, 0, sizeof(be) + len), ==,
                    sizeof(be) + len);
}

/* Receive one frame; returns its length */
static size_t host_recv(EthTest *t, uint8_t *buf, size_t max)
{
    uint32_t be;
    size_t len;

    g_assert_cmpint(recv(t->fd, &be, sizeof(be), MSG_WAITALL), ==,
                    sizeof(be));
    len = ntohl(be);
    g_assert_cmpuint(len, <=, max);
    if (len) {
        g_assert_cmpint(recv(t->fd, buf, len, MSG_WAITALL), ==, len);
    }
    return len;
}

static bool host_pending(EthTest *t)
{
    uint32_t be;

    return recv(t->fd, &be, sizeof(be), MSG_DONTWAIT | MSG_PEEK) > 0;
}

/* A frame from @src to @dst of @len bytes with a counting payload */
static size_t make_frame(uint8_t *buf, const uint8_t *dst, const uint8_t *src,
                         size_t len, uint8_t seed)
{
    size_t i;

    memcpy(buf, dst, 6);
    memcpy(buf + 6, src, 6);
    buf[12] = 0x08;
    buf[13] = 0x00;
    for (i = 14; i < len; i++) {
        buf[i] = seed + i;
    }
    return len;
}

static uint32_t crc32_le_ref(const uint8_t *p, size_t len)
{
    uint32_t crc = 0xffffffff;
    size_t i;
    int b;

    for (i = 0; i < len; i++) {
        crc ^= p[i];
        for (b = 0; b < 8; b++) {
            crc = (crc >> 1) ^ (crc & 1 ? 0xedb88320 : 0);
        }
    }
    return crc;
}

static uint32_t bitrev32(uint32_t x)
{
    uint32_t r = 0;
    int i;

    for (i = 0; i < 32; i++) {
        r |= ((x >> i) & 1) << (31 - i);
    }
    return r;
}

/* ---- Device setup ------------------------------------------------------- */

static uint32_t tx_desc_addr(unsigned i)
{
    return TX_RING + i * 16;
}

static uint32_t rx_desc_addr(unsigned i)
{
    return RX_RING + i * 16;
}

static void tx_desc(EthTest *t, unsigned i, uint32_t buf, uint32_t len,
                    uint32_t tdes2, uint32_t tdes3)
{
    uint32_t a = tx_desc_addr(i);

    mwr(t, a, buf);
    mwr(t, a + 4, 0);
    mwr(t, a + 8, len | tdes2);
    mwr(t, a + 12, OWN | tdes3);
}

static void rx_desc(EthTest *t, unsigned i, bool ioc)
{
    uint32_t a = rx_desc_addr(i);

    mwr(t, a, RX_BUF + i * RX_BUF_SLOT);
    mwr(t, a + 4, 0);
    mwr(t, a + 8, 0);
    mwr(t, a + 12, OWN | RDES3_BUF1V | (ioc ? RDES3_IOC : 0));
}

/*
 * Software reset, then program the MAC for @our_mac, ring lengths
 * @ntx/@nrx and RX buffer size @rbsz; TX and RX DMA are started with
 * the tails at the ring bases (nothing available yet).
 */
static void setup(EthTest *t, unsigned ntx, unsigned nrx, unsigned rbsz,
                  uint32_t maccr)
{
    wr(t, DMAMR, 1);
    g_assert_cmphex(rd(t, DMAMR), ==, 0);
    wr(t, C0TXRLR, ntx - 1);
    wr(t, C0RXRLR, nrx - 1);
    wr(t, C0TXDLAR, TX_RING);
    wr(t, C0RXDLAR, RX_RING);
    wr(t, C0TXDTPR, TX_RING);
    wr(t, C0RXDTPR, RX_RING);
    wr(t, C0IER, IER_DEFAULT);
    wr(t, MACA0HR, our_mac[4] | (our_mac[5] << 8));
    wr(t, MACA0LR, our_mac[0] | (our_mac[1] << 8) | (our_mac[2] << 16) |
       ((uint32_t)our_mac[3] << 24));
    wr(t, MACRXQC0R, 2);
    wr(t, C0TXCR, ST);
    wr(t, C0RXCR, (rbsz << 1) | ST);
    wr(t, MACCR, maccr | MACCR_TE | MACCR_RE);
}

/*
 * Like setup(), but the MAC receiver (RXQ0EN, RE) is enabled before RX
 * DMA starts, with descriptor 0 owned by the DMA: a packet still queued
 * in QEMU would be delivered at once on the SR write.
 */
static void setup_receiver_first(EthTest *t)
{
    wr(t, DMAMR, 1);
    wr(t, C0RXRLR, 1);
    wr(t, C0RXDLAR, RX_RING);
    wr(t, C0IER, IER_DEFAULT);
    wr(t, MACA0HR, our_mac[4] | (our_mac[5] << 8));
    wr(t, MACA0LR, our_mac[0] | (our_mac[1] << 8) | (our_mac[2] << 16) |
       ((uint32_t)our_mac[3] << 24));
    wr(t, MACRXQC0R, 2);
    wr(t, MACCR, MACCR_CST | MACCR_TE | MACCR_RE);
    rx_desc(t, 0, true);
    wr(t, C0RXDTPR, rx_desc_addr(1));
    wr(t, C0RXCR, (1536 << 1) | ST);
}

static void wait_rx_owner(EthTest *t, unsigned i)
{
    unsigned n;

    for (n = 0; n < 5000; n++) {
        if (!(mrd(t, rx_desc_addr(i) + 12) & OWN)) {
            return;
        }
        g_usleep(1000);
    }
    g_assert_not_reached();
}

static void wait_status(EthTest *t, uint32_t bits)
{
    unsigned n;

    for (n = 0; n < 5000; n++) {
        if ((rd(t, C0SR) & bits) == bits) {
            return;
        }
        g_usleep(1000);
    }
    g_assert_not_reached();
}

static uint16_t mdio_read(EthTest *t, unsigned pa, unsigned reg)
{
    wr(t, MDIOAR, (pa << 21) | (reg << 16) | (GOC_READ << 2) | 1);
    /* the frame completes at once: GB is clear */
    g_assert_cmphex(rd(t, MDIOAR) & 1, ==, 0);
    return rd(t, MDIODR) & 0xffff;
}

static void mdio_write(EthTest *t, unsigned pa, unsigned reg, uint16_t val)
{
    wr(t, MDIODR, val);
    wr(t, MDIOAR, (pa << 21) | (reg << 16) | (GOC_WRITE << 2) | 1);
    g_assert_cmphex(rd(t, MDIOAR) & 1, ==, 0);
}

static uint16_t phy_read_paged(EthTest *t, uint16_t page, unsigned reg)
{
    uint16_t val;

    mdio_write(t, 0, 0x1f, page);
    val = mdio_read(t, 0, reg);
    mdio_write(t, 0, 0x1f, 0);
    return val;
}

/* ---- Tests -------------------------------------------------------------- */

static void test_reset_values(void)
{
    EthTest t;

    eth_start(&t, NULL);
    g_assert_cmphex(rd(&t, MACVR), ==, 0x4042);
    g_assert_cmphex(rd(&t, MACHWF0R), ==, 0x000c0027);
    /* no TX/RX checksum offload, no timestamps */
    g_assert_cmphex(rd(&t, MACHWF0R) & ((1 << 14) | (1 << 16) | (1 << 12)),
                    ==, 0);
    g_assert_cmphex(rd(&t, MACHWF1R), ==, 0x11141945);
    g_assert_cmphex(rd(&t, MACHWF2R), ==, 0x41040041);
    g_assert_cmphex(rd(&t, MACHWF3R), ==, 0);
    g_assert_cmphex(rd(&t, MACCR), ==, 0x00008000);
    g_assert_cmphex(rd(&t, MACA0HR), ==, 0x8000ffff);
    g_assert_cmphex(rd(&t, MACA0LR), ==, 0xffffffff);
    g_assert_cmphex(rd(&t, MACA1HR), ==, 0x0000ffff);
    g_assert_cmphex(rd(&t, MACLTCR), ==, 0x03e80000);
    g_assert_cmphex(rd(&t, MACTSCR), ==, 0x00002000);
    g_assert_cmphex(rd(&t, MTLRXQ0OMR), ==, 0x00700000);
    g_assert_cmphex(rd(&t, DMAMR), ==, 0);
    g_assert_cmphex(rd(&t, DMAISR), ==, 0);
    g_assert_cmphex(rd(&t, DMADSR), ==, 0);
    g_assert_cmphex(rd(&t, C0SR), ==, 0);
    g_assert_cmphex(rd(&t, MMC_TXPKT), ==, 0);
    /* channel 1 is TX only */
    wr(&t, C1RXCR, 0xffffffff);
    g_assert_cmphex(rd(&t, C1RXCR), ==, 0);
    wr(&t, C1TXCR, 0x10);
    g_assert_cmphex(rd(&t, C1TXCR), ==, 0x10);
    /* read-only and unimplemented registers keep their value */
    wr(&t, MACVR, 0);
    g_assert_cmphex(rd(&t, MACVR), ==, 0x4042);
    wr(&t, MACTSCR, 0x1);
    g_assert_cmphex(rd(&t, MACTSCR), ==, 0x00002000);
    /* MTL_RxQ_DMA_Map0 (absent from RM0436) reads as zero */
    wr(&t, 0xc30, 0x00000101);
    g_assert_cmphex(rd(&t, 0xc30), ==, 0);
    /* MAC_Address0 AE is read-only */
    wr(&t, MACA0HR, 0x1234);
    g_assert_cmphex(rd(&t, MACA0HR), ==, 0x80001234);
    g_assert_cmphex(irq_latch(&t), ==, 0);
    eth_stop(&t);
}

static void test_swr(void)
{
    EthTest t;

    eth_start(&t, NULL);
    wr(&t, MACCR, 0x8003);
    wr(&t, MACA0LR, 0x12345678);
    wr(&t, C0IER, IER_DEFAULT);
    wr(&t, C0TXDLAR, TX_RING);
    mdio_write(&t, 0, 0x1f, 0xd08);
    wr(&t, DMAMR, 1);
    g_assert_cmphex(rd(&t, DMAMR), ==, 0);
    g_assert_cmphex(rd(&t, MACCR), ==, 0x8000);
    g_assert_cmphex(rd(&t, MACA0LR), ==, 0xffffffff);
    g_assert_cmphex(rd(&t, C0IER), ==, 0);
    g_assert_cmphex(rd(&t, C0TXDLAR), ==, 0);
    g_assert_cmphex(rd(&t, C0CATXDR), ==, 0);
    /* the PHY is outside the MAC: SWR keeps its page */
    g_assert_cmphex(mdio_read(&t, 0, 0x1f), ==, 0xd08);
    eth_stop(&t);
}

static void test_mdio_phy(void)
{
    EthTest t;
    uint16_t bmsr;

    eth_start(&t, NULL);
    g_assert_cmphex(mdio_read(&t, 0, 2), ==, 0x001c);
    g_assert_cmphex(mdio_read(&t, 0, 3), ==, 0xc916);
    /* no PHY at another address */
    g_assert_cmphex(mdio_read(&t, 1, 2), ==, 0xffff);
    g_assert_cmphex(mdio_read(&t, 0, 0), ==, 0x1140);
    bmsr = mdio_read(&t, 0, 1);
    g_assert_cmphex(bmsr & 0x7949, ==, 0x7949);
    g_assert_cmphex(bmsr & 0x0024, ==, 0x0024);  /* link, AN complete */
    g_assert_cmphex(mdio_read(&t, 0, 9), ==, 0x0200);
    g_assert_cmphex(mdio_read(&t, 0, 10) & 0x0800, ==, 0x0800);
    g_assert_cmphex(mdio_read(&t, 0, 5) & 0x01e0, ==, 0x01e0);
    g_assert_cmphex(mdio_read(&t, 0, 15), ==, 0x3000);
    /* PHYSR: link, full duplex, 1000 Mb/s */
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x12), ==, 0x002c);
    /* paged registers */
    mdio_write(&t, 0, 0x1f, 0xd08);
    mdio_write(&t, 0, 0x11, 0x0100);
    mdio_write(&t, 0, 0x15, 0x0008);
    g_assert_cmphex(mdio_read(&t, 0, 0x11), ==, 0x0100);
    g_assert_cmphex(mdio_read(&t, 0, 0x1f), ==, 0xd08);
    mdio_write(&t, 0, 0x1f, 0);
    g_assert_cmphex(mdio_read(&t, 0, 0x11), ==, 0);
    g_assert_cmphex(phy_read_paged(&t, 0xd08, 0x15), ==, 0x0008);
    /* page 0 maps 0x18-0x1e to page 0xa43 */
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x19), ==, 0x0001);
    mdio_write(&t, 0, 0x18, 0x2100);
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x18), ==, 0x2100);
    /* an unmodelled page reads 0 */
    g_assert_cmphex(phy_read_paged(&t, 0xbcd, 0x10), ==, 0);
    /* advertise 10/100 only: 100/full */
    mdio_write(&t, 0, 9, 0);
    mdio_write(&t, 0, 0, 0x1340);
    g_assert_cmphex(mdio_read(&t, 0, 0), ==, 0x1140);
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x12), ==, 0x001c);
    /* forced 10/half */
    mdio_write(&t, 0, 0, 0x0000);
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x12), ==, 0x0004);
    g_assert_cmphex(mdio_read(&t, 0, 1) & 0x20, ==, 0);
    /* power down: no link */
    mdio_write(&t, 0, 0, 0x0800);
    g_assert_cmphex(mdio_read(&t, 0, 1) & 4, ==, 0);
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x12), ==, 0);
    /* soft reset restores the defaults */
    mdio_write(&t, 0, 0, 0x8000);
    g_assert_cmphex(mdio_read(&t, 0, 0), ==, 0x1140);
    g_assert_cmphex(mdio_read(&t, 0, 9), ==, 0x0200);
    /* INSR latched the link changes and clears on read */
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x1d) & 0x10, ==, 0x10);
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x1d), ==, 0);
    /* BMSR latched the link low; the second read sees it up */
    mdio_read(&t, 0, 1);
    g_assert_cmphex(mdio_read(&t, 0, 1) & 4, ==, 4);
    /* Clause 45 frames have no answer */
    wr(&t, MDIOAR, (0 << 21) | (1 << 16) | (GOC_READ << 2) | 2 | 1);
    g_assert_cmphex(rd(&t, MDIOAR) & 1, ==, 0);
    g_assert_cmphex(rd(&t, MDIODR) & 0xffff, ==, 0xffff);
    eth_stop(&t);

    eth_start(&t, "-global stm32mp1-eth.phy-addr=3");
    g_assert_cmphex(mdio_read(&t, 3, 3), ==, 0xc916);
    g_assert_cmphex(mdio_read(&t, 0, 3), ==, 0xffff);
    eth_stop(&t);
}

static void set_link(EthTest *t, bool up)
{
    qtest_qmp_assert_success(t->qts, "{ 'execute': 'set_link', "
                             "'arguments': { 'name': %s, 'up': %i } }",
                             NIC_NAME, up);
}

static void wait_link(EthTest *t, bool up)
{
    unsigned n;

    for (n = 0; n < 5000; n++) {
        if (!!(mdio_read(t, 0, 1) & 4) == up) {
            return;
        }
        g_usleep(1000);
    }
    g_assert_not_reached();
}

static int accept_retry(int lfd)
{
    int64_t deadline = g_get_monotonic_time() + 5 * G_TIME_SPAN_SECOND;

    for (;;) {
        int fd = accept(lfd, NULL, NULL);

        if (fd >= 0) {
            return fd;
        }
        g_assert_true(errno == EAGAIN || errno == EWOULDBLOCK);
        g_assert_cmpint(g_get_monotonic_time(), <, deadline);
        g_usleep(1000);
    }
}

/*
 * A NIC whose backend starts link-down starts link-down too (net core
 * rule, D94), even though the backend is created before the NIC.  Here
 * the backend is the generic "stream" client netdev: it starts
 * link-down, the NIC (and its RTL8211F) realizes down, the stream
 * connection brings both up, and closing it takes both down again.
 */
static void test_link_down_stream(void)
{
    EthTest t;
    GError *gerr = NULL;
    g_autofree char *tmpdir = g_dir_make_tmp("stm32-eth-stream-XXXXXX",
                                             &gerr);
    g_autofree char *path = NULL;
    struct sockaddr_un addr;
    int lfd, cfd, flags;

    g_assert_no_error(gerr);
    path = g_build_filename(tmpdir, "stream.sock", NULL);
    g_assert_cmpuint(strlen(path), <, sizeof(addr.sun_path));
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    g_strlcpy(addr.sun_path, path, sizeof(addr.sun_path));
    /*
     * Leave no directory until we are ready to listen: the stream
     * client fails to connect and retries, so its link stays down
     * while the NIC realizes and while the PHY is polled below.
     */
    g_assert_cmpint(g_rmdir(tmpdir), ==, 0);

    t.qts = qtest_initf("-M stm32mp1-eth-test -m 16M "
                        "-netdev stream,id=n0,server=off,addr.type=unix,"
                        "addr.path=%s,reconnect-ms=50 -net nic,netdev=n0",
                        path);
    setup(&t, 4, 4, 1536, MACCR_CST);
    /* the peer is the idle stream netdev: the NIC starts link-down */
    g_assert_cmphex(mdio_read(&t, 0, 1) & 4, ==, 0);
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x12), ==, 0);

    /* the retry connects: the stream netdev and the NIC come up */
    g_assert_cmpint(g_mkdir(tmpdir, 0700), ==, 0);
    lfd = socket(AF_UNIX, SOCK_STREAM, 0);
    g_assert_cmpint(lfd, >=, 0);
    flags = fcntl(lfd, F_GETFL, 0);
    g_assert_cmpint(flags, >=, 0);
    g_assert_cmpint(fcntl(lfd, F_SETFL, flags | O_NONBLOCK), ==, 0);
    g_assert_cmpint(bind(lfd, (struct sockaddr *)&addr, sizeof(addr)), ==, 0);
    g_assert_cmpint(listen(lfd, 1), ==, 0);
    wait_link(&t, true);
    cfd = accept_retry(lfd);
    /* the path and directory are no longer needed once connected */
    unlink(path);
    g_rmdir(tmpdir);
    close(lfd);
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x12), ==, 0x002c);

    /* closing the connection takes both down; the retry cannot connect */
    close(cfd);
    wait_link(&t, false);
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x12), ==, 0);

    qtest_quit(t.qts);
}

static void test_link_down(void)
{
    EthTest t;
    uint8_t frame[64];

    eth_start(&t, NULL);
    setup(&t, 4, 4, 1536, MACCR_CST);
    g_assert_cmphex(mdio_read(&t, 0, 1) & 4, ==, 4);
    set_link(&t, false);
    g_assert_cmphex(mdio_read(&t, 0, 1) & 0x24, ==, 0);
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x12), ==, 0);
    /* a packet sent without link is lost */
    make_frame(frame, peer_mac, our_mac, 60, 1);
    qtest_memwrite(t.qts, TX_BUF, frame, 60);
    tx_desc(&t, 0, TX_BUF, 60, 0, FD | LD);
    wr(&t, C0TXDTPR, tx_desc_addr(1));
    g_assert_cmphex(mrd(&t, tx_desc_addr(0) + 12) & OWN, ==, 0);
    g_assert_false(host_pending(&t));
    set_link(&t, true);
    /* latched low until read */
    g_assert_cmphex(mdio_read(&t, 0, 1) & 4, ==, 0);
    g_assert_cmphex(mdio_read(&t, 0, 1) & 4, ==, 4);
    g_assert_cmphex(phy_read_paged(&t, 0xa43, 0x12), ==, 0x002c);
    eth_stop(&t);
}

static void test_tx(void)
{
    EthTest t;
    uint8_t frame[200], got[256];
    size_t len;

    eth_start(&t, NULL);
    setup(&t, 4, 4, 1536, 0);
    make_frame(frame, peer_mac, our_mac, 200, 7);
    qtest_memwrite(t.qts, TX_BUF, frame, 120);
    qtest_memwrite(t.qts, TX_BUF + 0x1000, frame + 120, 80);
    tx_desc(&t, 0, TX_BUF, 120, 0, FD);
    tx_desc(&t, 1, TX_BUF + 0x1000, 80, TDES2_IOC, LD);

    /* TE clear: the DMA holds the packet */
    wr(&t, MACCR, rd(&t, MACCR) & ~MACCR_TE);
    wr(&t, C0TXDTPR, tx_desc_addr(2));
    g_assert_false(host_pending(&t));
    g_assert_cmphex(mrd(&t, tx_desc_addr(0) + 12) & OWN, ==, OWN);
    g_assert_cmphex(rd(&t, DMADSR) & 0xf000, ==, 0x6000);
    wr(&t, MACCR, rd(&t, MACCR) | MACCR_TE);

    len = host_recv(&t, got, sizeof(got));
    g_assert_cmpuint(len, ==, 200);
    g_assert_cmpmem(got, len, frame, 200);
    g_assert_cmphex(mrd(&t, tx_desc_addr(0) + 12), ==, FD);
    g_assert_cmphex(mrd(&t, tx_desc_addr(1) + 12), ==, LD);
    g_assert_cmphex(rd(&t, C0CATXDR), ==, tx_desc_addr(2));
    g_assert_cmphex(rd(&t, C0SR), ==, SR_TI | SR_NIS);
    g_assert_cmphex(rd(&t, DMAISR), ==, 1);
    g_assert_cmphex(irq_latch(&t), ==, 1);
    /* W1C: writing 0 keeps, writing the bits clears */
    wr(&t, C0SR, 0);
    g_assert_cmphex(rd(&t, C0SR), ==, SR_TI | SR_NIS);
    wr(&t, C0SR, SR_TI | SR_NIS);
    g_assert_cmphex(rd(&t, C0SR), ==, 0);
    g_assert_cmphex(irq_latch(&t), ==, 0);

    /* the ring wraps; a context descriptor is consumed */
    tx_desc(&t, 2, TX_BUF, 60, 0, FD | LD);
    tx_desc(&t, 3, TX_BUF, 60, 0, CTXT);
    tx_desc(&t, 0, TX_BUF, 60, 0, FD | LD);
    wr(&t, C0TXDTPR, tx_desc_addr(1));
    g_assert_cmpuint(host_recv(&t, got, sizeof(got)), ==, 60);
    g_assert_cmpuint(host_recv(&t, got, sizeof(got)), ==, 60);
    g_assert_false(host_pending(&t));
    g_assert_cmphex(mrd(&t, tx_desc_addr(3) + 12), ==, CTXT);
    g_assert_cmphex(rd(&t, C0CATXDR), ==, tx_desc_addr(1));
    /* packets without IOC raise nothing */
    g_assert_cmphex(rd(&t, C0SR), ==, 0);

    /* IER masks the line, not the status */
    wr(&t, C0IER, IER_DEFAULT & ~IER_TIE);
    tx_desc(&t, 1, TX_BUF, 60, TDES2_IOC, FD | LD);
    wr(&t, C0TXDTPR, tx_desc_addr(2));
    g_assert_cmpuint(host_recv(&t, got, sizeof(got)), ==, 60);
    g_assert_cmphex(rd(&t, C0SR), ==, SR_TI);
    g_assert_cmphex(irq_latch(&t), ==, 0);
    wr(&t, C0IER, IER_DEFAULT);
    g_assert_cmphex(rd(&t, C0SR), ==, SR_TI | SR_NIS);
    g_assert_cmphex(irq_latch(&t), ==, 1);

    /* stopping TX sets TPS */
    wr(&t, C0TXCR, 0);
    g_assert_cmphex(rd(&t, C0SR) & 2, ==, 2);
    g_assert_cmphex(rd(&t, DMADSR) & 0xf000, ==, 0);
    eth_stop(&t);
}

static void test_tx_partial(void)
{
    EthTest t;
    uint8_t frame[100], got[128];

    eth_start(&t, NULL);
    setup(&t, 4, 4, 1536, 0);
    make_frame(frame, peer_mac, our_mac, 100, 3);
    qtest_memwrite(t.qts, TX_BUF, frame, 100);
    /* FD available, LD not yet: nothing is consumed */
    tx_desc(&t, 0, TX_BUF, 50, 0, FD);
    tx_desc(&t, 1, TX_BUF + 50, 50, 0, LD);
    wr(&t, C0TXDTPR, tx_desc_addr(1));
    g_assert_false(host_pending(&t));
    g_assert_cmphex(mrd(&t, tx_desc_addr(0) + 12) & OWN, ==, OWN);
    g_assert_cmphex(rd(&t, C0CATXDR), ==, tx_desc_addr(0));
    wr(&t, C0TXDTPR, tx_desc_addr(2));
    g_assert_cmpuint(host_recv(&t, got, sizeof(got)), ==, 100);
    g_assert_cmpmem(got, 100, frame, 100);
    /* a descriptor the DMA does not own: TBU */
    wr(&t, C0TXDTPR, tx_desc_addr(3));
    g_assert_cmphex(rd(&t, C0SR) & SR_TBU, ==, SR_TBU);
    g_assert_cmphex(rd(&t, C0CATXDR), ==, tx_desc_addr(2));
    eth_stop(&t);
}

static void test_rx(void)
{
    EthTest t;
    uint8_t frame[100], got[128];
    uint32_t d3;

    eth_start(&t, NULL);
    setup(&t, 4, 4, 64, MACCR_CST);
    rx_desc(&t, 0, true);
    rx_desc(&t, 1, true);
    rx_desc(&t, 2, true);
    rx_desc(&t, 3, true);
    wr(&t, C0RXDTPR, rx_desc_addr(4));
    g_assert_cmphex(rd(&t, DMADSR) & 0xf00, ==, 0x300);

    /* 100 bytes over two 64-byte buffers */
    make_frame(frame, our_mac, peer_mac, 100, 9);
    host_send(&t, frame, 100);
    wait_rx_owner(&t, 1);
    d3 = mrd(&t, rx_desc_addr(0) + 12);
    g_assert_cmphex(d3 & (OWN | FD | LD), ==, FD);
    d3 = mrd(&t, rx_desc_addr(1) + 12);
    g_assert_cmphex(d3 & (OWN | FD | LD | RDES3_ES), ==, LD);
    g_assert_cmpuint(RDES3_PL(d3), ==, 100);
    g_assert_cmpuint(RDES3_LT(d3), ==, 1);
    qtest_memread(t.qts, RX_BUF, got, 64);
    qtest_memread(t.qts, RX_BUF + RX_BUF_SLOT, got + 64, 36);
    g_assert_cmpmem(got, 100, frame, 100);
    g_assert_cmphex(rd(&t, C0CARXDR), ==, rx_desc_addr(2));
    g_assert_cmphex(rd(&t, C0SR), ==, SR_RI | SR_NIS);
    g_assert_cmphex(irq_latch(&t), ==, 1);
    wr(&t, C0SR, SR_RI | SR_NIS);
    g_assert_cmphex(irq_latch(&t), ==, 0);

    /* a runt is padded to 60 bytes; without CST the FCS is appended */
    wr(&t, MACCR, rd(&t, MACCR) & ~MACCR_CST);
    make_frame(frame, our_mac, peer_mac, 20, 1);
    host_send(&t, frame, 20);
    wait_rx_owner(&t, 2);
    d3 = mrd(&t, rx_desc_addr(2) + 12);
    g_assert_cmphex(d3 & (FD | LD), ==, FD | LD);
    g_assert_cmpuint(RDES3_PL(d3), ==, 64);
    qtest_memread(t.qts, RX_BUF + 2 * RX_BUF_SLOT, got, 64);
    g_assert_cmpmem(got, 20, frame, 20);
    g_assert_cmphex(got[20] | got[59], ==, 0);
    g_assert_cmphex((uint32_t)ldl_le_p(got + 60), ==,
                    (uint32_t)~crc32_le_ref(got, 60));
    eth_stop(&t);
}

static void test_rx_watchdog(void)
{
    EthTest t;
    uint8_t frame[60];

    eth_start(&t, NULL);
    setup(&t, 4, 4, 1536, MACCR_CST);
    /* 10 units of 256 hclk cycles at 256 MHz: 10 us */
    wr(&t, C0RXIWTR, 10);
    rx_desc(&t, 0, false);
    rx_desc(&t, 1, false);
    wr(&t, C0RXDTPR, rx_desc_addr(2));
    make_frame(frame, our_mac, peer_mac, 60, 2);
    host_send(&t, frame, 60);
    wait_rx_owner(&t, 0);
    g_assert_cmphex(rd(&t, C0SR), ==, 0);
    g_assert_cmphex(irq_latch(&t), ==, 0);
    qtest_clock_step(t.qts, 9000);
    g_assert_cmphex(rd(&t, C0SR), ==, 0);
    qtest_clock_step(t.qts, 1000);
    g_assert_cmphex(rd(&t, C0SR), ==, SR_RI | SR_NIS);
    g_assert_cmphex(irq_latch(&t), ==, 1);
    wr(&t, C0SR, 0xffff);

    /* without a watchdog count, a packet without IOC raises nothing */
    wr(&t, C0RXIWTR, 0);
    host_send(&t, frame, 60);
    wait_rx_owner(&t, 1);
    qtest_clock_step(t.qts, 1000000);
    g_assert_cmphex(rd(&t, C0SR), ==, 0);

    /* RWTU = 1: units of 512 cycles, 20 us */
    wr(&t, C0RXIWTR, (1 << 16) | 10);
    rx_desc(&t, 2, false);
    rx_desc(&t, 3, false);
    rx_desc(&t, 0, false);
    wr(&t, C0RXDTPR, rx_desc_addr(1));
    host_send(&t, frame, 60);
    wait_rx_owner(&t, 2);
    qtest_clock_step(t.qts, 19000);
    g_assert_cmphex(rd(&t, C0SR), ==, 0);
    qtest_clock_step(t.qts, 1000);
    g_assert_cmphex(rd(&t, C0SR), ==, SR_RI | SR_NIS);
    wr(&t, C0SR, 0xffff);

    /* writing RWT = 0 stops a running watchdog */
    host_send(&t, frame, 60);
    wait_rx_owner(&t, 3);
    qtest_clock_step(t.qts, 5000);
    wr(&t, C0RXIWTR, 0);
    qtest_clock_step(t.qts, 1000000);
    g_assert_cmphex(rd(&t, C0SR), ==, 0);

    /* stopping RX DMA stops it too */
    wr(&t, C0RXIWTR, 10);
    host_send(&t, frame, 60);
    wait_rx_owner(&t, 0);
    wr(&t, C0RXCR, rd(&t, C0RXCR) & ~ST);
    qtest_clock_step(t.qts, 1000000);
    g_assert_cmphex(rd(&t, C0SR) & SR_RI, ==, 0);
    eth_stop(&t);
}

/* Send @frame, then a marker accepted by the filter; true if @frame came */
static bool filter_passes(EthTest *t, const uint8_t *dst, unsigned *slot)
{
    uint8_t frame[64], got[64];
    unsigned i = *slot;

    rx_desc(t, i % 4, true);
    rx_desc(t, (i + 1) % 4, true);
    wr(t, C0RXDTPR, rx_desc_addr((i + 2) % 4));
    make_frame(frame, dst, peer_mac, 64, 0x40);
    host_send(t, frame, 64);
    make_frame(frame, our_mac, peer_mac, 64, 0x80);
    host_send(t, frame, 64);
    wait_rx_owner(t, i % 4);
    qtest_memread(t->qts, RX_BUF + (i % 4) * RX_BUF_SLOT, got, 64);
    if (got[20] == (uint8_t)(0x40 + 20)) {
        /* the frame came; consume the marker too */
        wait_rx_owner(t, (i + 1) % 4);
        *slot = i + 2;
        return true;
    }
    g_assert_cmphex(got[20], ==, (uint8_t)(0x80 + 20));
    *slot = i + 1;
    return false;
}

static void test_filter(void)
{
    static const uint8_t other[6] = { 0x02, 0, 0, 0, 0, 0x99 };
    static const uint8_t bcast[6] = { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff };
    static const uint8_t mcast[6] = { 0x33, 0x33, 0, 0, 0, 0x01 };
    static const uint8_t mcast2[6] = { 0x01, 0x00, 0x5e, 0, 0, 0x01 };
    EthTest t;
    unsigned slot = 0, bin;

    eth_start(&t, NULL);
    setup(&t, 4, 4, 1536, MACCR_CST);
    g_assert_false(filter_passes(&t, other, &slot));
    g_assert_true(filter_passes(&t, our_mac, &slot));
    g_assert_true(filter_passes(&t, bcast, &slot));
    wr(&t, MACPFR, PFR_DBF);
    g_assert_false(filter_passes(&t, bcast, &slot));
    wr(&t, MACPFR, 0);
    g_assert_false(filter_passes(&t, mcast, &slot));
    /* 64-bin hash */
    bin = bitrev32(~crc32_le_ref(mcast, 6)) >> 26;
    g_assert_cmpuint(bin, !=, bitrev32(~crc32_le_ref(mcast2, 6)) >> 26);
    wr(&t, bin < 32 ? MACHT0R : MACHT1R, 1u << (bin & 31));
    g_assert_false(filter_passes(&t, mcast, &slot));
    wr(&t, MACPFR, PFR_HMC);
    g_assert_true(filter_passes(&t, mcast, &slot));
    g_assert_false(filter_passes(&t, mcast2, &slot));
    wr(&t, MACPFR, PFR_PM);
    g_assert_true(filter_passes(&t, mcast2, &slot));
    /* perfect filter entry 1 */
    wr(&t, MACPFR, 0);
    wr(&t, MACA1HR, (1u << 31) | other[4] | (other[5] << 8));
    wr(&t, MACA1LR, other[0] | (other[1] << 8) | (other[2] << 16) |
       ((uint32_t)other[3] << 24));
    g_assert_true(filter_passes(&t, other, &slot));
    wr(&t, MACA1HR, 0);
    g_assert_false(filter_passes(&t, other, &slot));
    wr(&t, MACPFR, PFR_PR);
    g_assert_true(filter_passes(&t, other, &slot));
    eth_stop(&t);
}

static void test_rbu_backpressure(void)
{
    EthTest t;
    uint8_t frame[64], got[64];

    eth_start(&t, NULL);
    setup(&t, 4, 2, 1536, MACCR_CST);
    rx_desc(&t, 0, true);
    wr(&t, C0RXDTPR, rx_desc_addr(1));
    make_frame(frame, our_mac, peer_mac, 64, 0x10);
    host_send(&t, frame, 64);
    make_frame(frame, our_mac, peer_mac, 64, 0x20);
    host_send(&t, frame, 64);
    wait_rx_owner(&t, 0);
    /* the second packet finds the tail: RBU, the channel suspends */
    wait_status(&t, SR_RBU);
    g_assert_cmphex(rd(&t, DMADSR) & 0xf00, ==, 0x400);
    g_assert_cmphex(rd(&t, C0SR) & SR_AIS, ==, 0);  /* RBUE disabled */
    /* refill: the queued packet is delivered on the tail write */
    wr(&t, C0SR, 0xffff);
    rx_desc(&t, 1, true);
    wr(&t, C0RXDTPR, rx_desc_addr(0));
    wait_rx_owner(&t, 1);
    qtest_memread(t.qts, RX_BUF + RX_BUF_SLOT, got, 64);
    g_assert_cmphex(got[20], ==, (uint8_t)(0x20 + 20));
    g_assert_cmphex(rd(&t, C0CARXDR), ==, rx_desc_addr(0));
    /* a descriptor the DMA does not own also suspends the channel */
    wr(&t, C0RXDTPR, rx_desc_addr(1));
    host_send(&t, frame, 64);
    wait_status(&t, SR_RBU);
    eth_stop(&t);
}

static void test_reset_mid_dma(void)
{
    EthTest t;
    uint8_t frame[64], got[64];

    eth_start(&t, NULL);
    setup(&t, 4, 2, 1536, MACCR_CST);
    /*
     * RX: a packet without IOC arms the 10 us watchdog, the next one
     * waits for a descriptor; TX: a packet without LD
     */
    wr(&t, C0RXIWTR, 10);
    rx_desc(&t, 0, false);
    wr(&t, C0RXDTPR, rx_desc_addr(1));
    make_frame(frame, our_mac, peer_mac, 64, 0x2f);
    host_send(&t, frame, 64);
    wait_rx_owner(&t, 0);
    make_frame(frame, our_mac, peer_mac, 64, 0x30);
    host_send(&t, frame, 64);
    wait_status(&t, SR_RBU);
    g_assert_cmphex(rd(&t, C0SR) & SR_RI, ==, 0);
    tx_desc(&t, 0, TX_BUF, 60, 0, FD);
    wr(&t, C0TXDTPR, tx_desc_addr(1));
    wr(&t, C0IER, IER_DEFAULT | (1 << 7));
    g_assert_cmphex(irq_latch(&t), ==, 1);

    qtest_qmp_assert_success(t.qts, "{ 'execute': 'system_reset' }");
    qtest_qmp_eventwait(t.qts, "RESET");
    g_assert_cmphex(irq_latch(&t), ==, 0);
    g_assert_cmphex(rd(&t, C0SR), ==, 0);
    g_assert_cmphex(rd(&t, C0TXCR), ==, 0);
    g_assert_cmphex(rd(&t, DMADSR), ==, 0);
    g_assert_cmphex(rd(&t, MACCR), ==, 0x8000);
    g_assert_cmphex(mdio_read(&t, 0, 0), ==, 0x1140);
    qtest_clock_step(t.qts, 1000000);
    g_assert_cmphex(rd(&t, C0SR), ==, 0);
    g_assert_false(host_pending(&t));

    /*
     * The reset dropped the packet queued before it: with the receiver
     * enabled before RX DMA, the next packet is the first to arrive.
     */
    setup_receiver_first(&t);
    make_frame(frame, our_mac, peer_mac, 64, 0x31);
    host_send(&t, frame, 64);
    wait_rx_owner(&t, 0);
    qtest_memread(t.qts, RX_BUF, got, 64);
    g_assert_cmphex(got[20], ==, (uint8_t)(0x31 + 20));
    eth_stop(&t);
}

static void test_swr_mid_dma(void)
{
    EthTest t;
    uint8_t frame[64], got[64];

    eth_start(&t, NULL);
    setup(&t, 4, 2, 1536, MACCR_CST);
    wr(&t, C0RXIWTR, 10);
    rx_desc(&t, 0, false);
    wr(&t, C0RXDTPR, rx_desc_addr(1));
    make_frame(frame, our_mac, peer_mac, 64, 0x40);
    host_send(&t, frame, 64);
    wait_rx_owner(&t, 0);
    make_frame(frame, our_mac, peer_mac, 64, 0x41);
    host_send(&t, frame, 64);
    wait_status(&t, SR_RBU);

    /* SWR stops the armed watchdog and drops the queued packet */
    wr(&t, DMAMR, 1);
    qtest_clock_step(t.qts, 1000000);
    g_assert_cmphex(rd(&t, C0SR), ==, 0);
    g_assert_cmphex(irq_latch(&t), ==, 0);
    setup_receiver_first(&t);
    make_frame(frame, our_mac, peer_mac, 64, 0x42);
    host_send(&t, frame, 64);
    wait_rx_owner(&t, 0);
    qtest_memread(t.qts, RX_BUF, got, 64);
    g_assert_cmphex(got[20], ==, (uint8_t)(0x42 + 20));
    eth_stop(&t);
}

/*
 * The Linux stmmac RX sequence: the tail starts past the end of the
 * ring; each refill writes a tail equal to the current descriptor.
 */
static void test_rx_linux_refill(void)
{
    EthTest t;
    uint8_t frame[64], got[64];
    unsigned i, cur = 0;

    eth_start(&t, NULL);
    setup(&t, 4, 4, 1536, MACCR_CST);
    for (i = 0; i < 4; i++) {
        rx_desc(&t, i, true);
    }
    wr(&t, C0RXDTPR, rx_desc_addr(4));
    for (i = 0; i < 6; i++) {
        make_frame(frame, our_mac, peer_mac, 64, 0x10 * i);
        host_send(&t, frame, 64);
        wait_rx_owner(&t, cur);
        qtest_memread(t.qts, RX_BUF + cur * RX_BUF_SLOT, got, 64);
        g_assert_cmpmem(got, 64, frame, 64);
        wr(&t, C0SR, SR_RI | SR_NIS);
        /* refill the used descriptor; the tail is the next one */
        rx_desc(&t, cur, true);
        cur = (cur + 1) % 4;
        g_assert_cmphex(rd(&t, C0CARXDR), ==, rx_desc_addr(cur));
        wr(&t, C0RXDTPR, rx_desc_addr(cur));
        g_assert_cmphex(rd(&t, C0SR) & SR_RBU, ==, 0);
        g_assert_cmphex(rd(&t, DMADSR) & 0xf00, ==, 0x300);
    }

    /*
     * The DMA advancing onto the tail suspends: U-Boot style, the tail
     * is the last descriptor handed over
     */
    wr(&t, C0RXDTPR, rx_desc_addr((cur + 1) % 4));
    make_frame(frame, our_mac, peer_mac, 64, 0x77);
    host_send(&t, frame, 64);
    wait_rx_owner(&t, cur);
    host_send(&t, frame, 64);
    wait_status(&t, SR_RBU);
    g_assert_cmphex(mrd(&t, rx_desc_addr((cur + 1) % 4) + 12) & OWN, ==,
                    OWN);
    g_assert_cmphex(rd(&t, DMADSR) & 0xf00, ==, 0x400);
    wr(&t, C0RXDTPR, rx_desc_addr((cur + 2) % 4));
    wait_rx_owner(&t, (cur + 1) % 4);
    eth_stop(&t);
}

static void test_dsl(void)
{
    EthTest t;
    uint8_t frame[100], got[128];
    unsigned i;

    eth_start(&t, NULL);
    setup(&t, 4, 4, 1536, MACCR_CST);
    /* skip 2 x 64-bit words: descriptors 32 bytes apart */
    wr(&t, C0CR, CR_DSL(2));
    g_assert_cmphex(rd(&t, C0CR), ==, CR_DSL(2));

    /* TX: a decoy owned descriptor in the skipped words is not used */
    make_frame(frame, peer_mac, our_mac, 100, 5);
    qtest_memwrite(t.qts, TX_BUF, frame, 100);
    for (i = 0; i < 2; i++) {
        mwr(&t, TX_RING + i * 32, TX_BUF);
        mwr(&t, TX_RING + i * 32 + 4, 0);
        mwr(&t, TX_RING + i * 32 + 8, 60 + i * 10);
        mwr(&t, TX_RING + i * 32 + 12, OWN | FD | LD);
    }
    mwr(&t, TX_RING + 16, TX_BUF);
    mwr(&t, TX_RING + 24, 30);
    mwr(&t, TX_RING + 28, OWN | FD | LD);
    wr(&t, C0TXDTPR, TX_RING + 64);
    g_assert_cmpuint(host_recv(&t, got, sizeof(got)), ==, 60);
    g_assert_cmpuint(host_recv(&t, got, sizeof(got)), ==, 70);
    g_assert_cmpmem(got, 70, frame, 70);
    g_assert_false(host_pending(&t));
    g_assert_cmphex(mrd(&t, TX_RING + 28), ==, OWN | FD | LD);
    g_assert_cmphex(mrd(&t, TX_RING + 32 + 12), ==, FD | LD);
    g_assert_cmphex(rd(&t, C0CATXDR), ==, TX_RING + 64);

    /* RX: the same skip; the ring of 4 wraps after RX_RING + 96 */
    for (i = 0; i < 4; i++) {
        mwr(&t, RX_RING + i * 32, RX_BUF + i * RX_BUF_SLOT);
        mwr(&t, RX_RING + i * 32 + 12, OWN | RDES3_BUF1V | RDES3_IOC);
        /* a decoy in the skipped words */
        mwr(&t, RX_RING + i * 32 + 16, RX_BUF + 3 * RX_BUF_SLOT);
        mwr(&t, RX_RING + i * 32 + 28, OWN | RDES3_BUF1V);
    }
    wr(&t, C0RXDTPR, RX_RING + 128);
    make_frame(frame, our_mac, peer_mac, 64, 0x21);
    host_send(&t, frame, 64);
    make_frame(frame, our_mac, peer_mac, 64, 0x22);
    host_send(&t, frame, 64);
    for (i = 0; i < 5000 && (mrd(&t, RX_RING + 32 + 12) & OWN); i++) {
        g_usleep(1000);
    }
    g_assert_cmphex(mrd(&t, RX_RING + 12) & (OWN | FD | LD), ==, FD | LD);
    g_assert_cmphex(mrd(&t, RX_RING + 32 + 12) & (OWN | FD | LD), ==,
                    FD | LD);
    g_assert_cmphex(mrd(&t, RX_RING + 28), ==, OWN | RDES3_BUF1V);
    qtest_memread(t.qts, RX_BUF + RX_BUF_SLOT, got, 64);
    g_assert_cmpmem(got, 64, frame, 64);
    g_assert_cmphex(rd(&t, C0CARXDR), ==, RX_RING + 64);
    eth_stop(&t);
}

/* One descriptor with both buffers, for TX and RX */
static void test_two_buffers(void)
{
    EthTest t;
    uint8_t frame[100], got[128];
    uint32_t d3;

    eth_start(&t, NULL);
    setup(&t, 4, 4, 64, MACCR_CST);
    make_frame(frame, peer_mac, our_mac, 100, 0x33);
    qtest_memwrite(t.qts, TX_BUF, frame, 40);
    qtest_memwrite(t.qts, TX_BUF + 0x800, frame + 40, 60);
    mwr(&t, tx_desc_addr(0), TX_BUF);
    mwr(&t, tx_desc_addr(0) + 4, TX_BUF + 0x800);
    mwr(&t, tx_desc_addr(0) + 8, 40 | (60 << 16));
    mwr(&t, tx_desc_addr(0) + 12, OWN | FD | LD);
    wr(&t, C0TXDTPR, tx_desc_addr(1));
    g_assert_cmpuint(host_recv(&t, got, sizeof(got)), ==, 100);
    g_assert_cmpmem(got, 100, frame, 100);

    /* RX: 100 bytes in one descriptor, 64 in buffer 1 and 36 in 2 */
    mwr(&t, rx_desc_addr(0), RX_BUF);
    mwr(&t, rx_desc_addr(0) + 8, RX_BUF + 0x800);
    mwr(&t, rx_desc_addr(0) + 12,
        OWN | RDES3_BUF1V | RDES3_BUF2V | RDES3_IOC);
    wr(&t, C0RXDTPR, rx_desc_addr(4));
    make_frame(frame, our_mac, peer_mac, 100, 0x44);
    host_send(&t, frame, 100);
    wait_rx_owner(&t, 0);
    d3 = mrd(&t, rx_desc_addr(0) + 12);
    g_assert_cmphex(d3 & (FD | LD | RDES3_ES), ==, FD | LD);
    g_assert_cmpuint(RDES3_PL(d3), ==, 100);
    qtest_memread(t.qts, RX_BUF, got, 64);
    qtest_memread(t.qts, RX_BUF + 0x800, got + 64, 36);
    g_assert_cmpmem(got, 100, frame, 100);
    g_assert_cmphex(rd(&t, C0CARXDR), ==, rx_desc_addr(1));
    eth_stop(&t);
}

/* DMA channel 1 stores its TX registers but does not transmit */
static void test_chan1_tx(void)
{
    EthTest t;

    eth_start(&t, NULL);
    setup(&t, 4, 4, 1536, MACCR_CST);
    tx_desc(&t, 0, TX_BUF, 60, TDES2_IOC, FD | LD);
    wr(&t, C1TXRLR, 3);
    wr(&t, C1TXDLAR, TX_RING);
    wr(&t, C1TXCR, ST);
    wr(&t, C1TXDTPR, tx_desc_addr(1));
    g_assert_cmphex(rd(&t, C1TXDTPR), ==, tx_desc_addr(1));
    g_assert_cmphex(rd(&t, C1CATXDR), ==, TX_RING);
    g_assert_cmphex(rd(&t, DMADSR) & 0xf00000, ==, 0x600000);
    g_assert_false(host_pending(&t));
    g_assert_cmphex(mrd(&t, tx_desc_addr(0) + 12) & OWN, ==, OWN);
    g_assert_cmphex(rd(&t, DMAISR), ==, 0);
    eth_stop(&t);
}

/*
 * Ring length registers hold the count minus one: a ring of length 0
 * cannot be programmed, 1 is the shortest.
 */
static void test_ring_len_one(void)
{
    EthTest t;
    uint8_t frame[64], got[64];

    eth_start(&t, NULL);
    setup(&t, 1, 1, 1536, MACCR_CST);
    /* TX: a one-descriptor ring wraps onto itself and stops on TBU */
    tx_desc(&t, 0, TX_BUF, 60, TDES2_IOC, FD | LD);
    wr(&t, C0TXDTPR, tx_desc_addr(1));
    g_assert_cmpuint(host_recv(&t, got, sizeof(got)), ==, 60);
    g_assert_false(host_pending(&t));
    g_assert_cmphex(rd(&t, C0CATXDR), ==, tx_desc_addr(0));
    g_assert_cmphex(rd(&t, C0SR) & (SR_TI | SR_TBU), ==, SR_TI | SR_TBU);
    /* tail == current: nothing happens */
    tx_desc(&t, 0, TX_BUF, 60, 0, FD | LD);
    wr(&t, C0TXDTPR, tx_desc_addr(0));
    g_assert_false(host_pending(&t));
    g_assert_cmphex(mrd(&t, tx_desc_addr(0) + 12) & OWN, ==, OWN);
    wr(&t, C0TXDTPR, tx_desc_addr(1));
    g_assert_cmpuint(host_recv(&t, got, sizeof(got)), ==, 60);

    /* RX: one descriptor, refilled each time */
    make_frame(frame, our_mac, peer_mac, 64, 0x50);
    rx_desc(&t, 0, true);
    wr(&t, C0RXDTPR, rx_desc_addr(1));
    host_send(&t, frame, 64);
    wait_rx_owner(&t, 0);
    g_assert_cmphex(rd(&t, C0CARXDR), ==, rx_desc_addr(0));
    rx_desc(&t, 0, true);
    wr(&t, C0RXDTPR, rx_desc_addr(1));
    host_send(&t, frame, 64);
    wait_rx_owner(&t, 0);
    eth_stop(&t);
}

static void test_dma_error(void)
{
    EthTest t;
    uint8_t got[64], frame[64];
    uint32_t sr;

    eth_start(&t, NULL);
    setup(&t, 4, 4, 1536, MACCR_CST);
    /* TX buffer outside RAM */
    tx_desc(&t, 0, UNMAPPED, 60, 0, FD | LD);
    wr(&t, C0TXDTPR, tx_desc_addr(1));
    sr = rd(&t, C0SR);
    g_assert_cmphex(sr & (SR_FBE | SR_AIS), ==, SR_FBE | SR_AIS);
    g_assert_cmphex(SR_TEB(sr), ==, 0);
    g_assert_cmphex(irq_latch(&t), ==, 1);
    g_assert_cmphex(rd(&t, DMADSR) & 0xf000, ==, 0);
    g_assert_false(host_pending(&t));
    /* clearing FBE clears TEB; restarting the channel recovers */
    wr(&t, C0SR, 0xffff);
    g_assert_cmphex(rd(&t, C0SR), ==, 0);
    tx_desc(&t, 0, TX_BUF, 60, 0, FD | LD);
    wr(&t, C0TXCR, 0);
    wr(&t, C0TXCR, ST);
    g_assert_cmpuint(host_recv(&t, got, sizeof(got)), ==, 60);

    /* TX descriptor list outside RAM */
    wr(&t, C0SR, 0xffff);
    wr(&t, C0TXCR, 0);
    wr(&t, C0TXDLAR, UNMAPPED);
    wr(&t, C0TXDTPR, UNMAPPED + 16);
    wr(&t, C0TXCR, ST);
    sr = rd(&t, C0SR);
    g_assert_cmphex(sr & SR_FBE, ==, SR_FBE);
    g_assert_cmphex(SR_TEB(sr), ==, 2);

    /* RX buffer outside RAM */
    mwr(&t, rx_desc_addr(0), UNMAPPED);
    mwr(&t, rx_desc_addr(0) + 12, OWN | RDES3_BUF1V | RDES3_IOC);
    wr(&t, C0RXDTPR, rx_desc_addr(1));
    make_frame(frame, our_mac, peer_mac, 64, 0);
    host_send(&t, frame, 64);
    wait_status(&t, SR_FBE);
    for (sr = 0; !SR_REB(rd(&t, C0SR)) && sr < 5000; sr++) {
        g_usleep(1000);
    }
    g_assert_cmphex(SR_REB(rd(&t, C0SR)), ==, 1);
    g_assert_cmphex(rd(&t, DMADSR) & 0xf00, ==, 0);
    eth_stop(&t);
}

/* An RX bus error halts RX DMA and stops a pending watchdog */
static void test_rx_wdt_bus_error(void)
{
    EthTest t;
    uint8_t frame[64];

    eth_start(&t, NULL);
    setup(&t, 4, 4, 1536, MACCR_CST);
    wr(&t, C0RXIWTR, 10);
    rx_desc(&t, 0, false);
    mwr(&t, rx_desc_addr(1), UNMAPPED);
    mwr(&t, rx_desc_addr(1) + 12, OWN | RDES3_BUF1V);
    wr(&t, C0RXDTPR, rx_desc_addr(2));
    make_frame(frame, our_mac, peer_mac, 64, 0);
    host_send(&t, frame, 64);
    wait_rx_owner(&t, 0);
    host_send(&t, frame, 64);
    wait_status(&t, SR_FBE);
    qtest_clock_step(t.qts, 1000000);
    g_assert_cmphex(rd(&t, C0SR) & SR_RI, ==, 0);
    eth_stop(&t);
}

static void test_oversized(void)
{
    EthTest t;
    static uint8_t frame[3000];
    uint8_t got[64];
    uint32_t d3;

    eth_start(&t, NULL);
    /* TX: jabber over 2048 bytes without JD/JE */
    setup(&t, 4, 2, 64, MACCR_CST);
    tx_desc(&t, 0, TX_BUF, 1500, 0, FD);
    tx_desc(&t, 1, TX_BUF, 1500, TDES2_IOC, LD);
    wr(&t, C0TXDTPR, tx_desc_addr(2));
    g_assert_false(host_pending(&t));
    g_assert_cmphex(mrd(&t, tx_desc_addr(1) + 12), ==,
                    LD | TDES3_ES | TDES3_JT);
    /* with JD the 3000-byte packet goes out */
    wr(&t, MACCR, rd(&t, MACCR) | MACCR_JD);
    tx_desc(&t, 2, TX_BUF, 1500, 0, FD);
    tx_desc(&t, 3, TX_BUF, 1500, 0, LD);
    wr(&t, C0TXDTPR, tx_desc_addr(0));
    g_assert_cmpuint(host_recv(&t, frame, sizeof(frame)), ==, 3000);

    /* RX: a packet larger than the whole ring (2 x 64 bytes) is dropped */
    rx_desc(&t, 0, true);
    rx_desc(&t, 1, true);
    wr(&t, C0RXDTPR, rx_desc_addr(2));
    make_frame(frame, our_mac, peer_mac, 200, 0x10);
    host_send(&t, frame, 200);
    make_frame(frame, our_mac, peer_mac, 64, 0x60);
    host_send(&t, frame, 64);
    wait_rx_owner(&t, 0);
    qtest_memread(t.qts, RX_BUF, got, 64);
    g_assert_cmphex(got[20], ==, (uint8_t)(0x60 + 20));
    g_assert_cmphex(mrd(&t, rx_desc_addr(1) + 12) & OWN, ==, OWN);

    /* giant packets: dropped, or forwarded with GP when FEP is set */
    setup(&t, 4, 2, 2048, MACCR_CST);
    rx_desc(&t, 0, true);
    rx_desc(&t, 1, true);
    wr(&t, C0RXDTPR, rx_desc_addr(2));
    make_frame(frame, our_mac, peer_mac, 1600, 0x10);
    host_send(&t, frame, 1600);
    make_frame(frame, our_mac, peer_mac, 64, 0x70);
    host_send(&t, frame, 64);
    wait_rx_owner(&t, 0);
    qtest_memread(t.qts, RX_BUF, got, 64);
    g_assert_cmphex(got[20], ==, (uint8_t)(0x70 + 20));
    wr(&t, MTLRXQ0OMR, rd(&t, MTLRXQ0OMR) | RXQOMR_FEP);
    make_frame(frame, our_mac, peer_mac, 1600, 0x10);
    host_send(&t, frame, 1600);
    wait_rx_owner(&t, 1);
    d3 = mrd(&t, rx_desc_addr(1) + 12);
    g_assert_cmphex(d3 & (RDES3_ES | RDES3_GP | LD), ==,
                    RDES3_ES | RDES3_GP | LD);
    g_assert_cmpuint(RDES3_PL(d3), ==, 1600);
    eth_stop(&t);
}

static void test_tx_bounded(void)
{
    EthTest t;
    uint8_t got[64];
    unsigned n = 0;

    eth_start(&t, NULL);
    setup(&t, 4, 4, 1536, MACCR_CST);
    /* descriptors that stay owned: one kick sends 2 x ring length */
    wr(&t, C0TXCR, 0);
    wr(&t, C0TXDLAR, STUCK_BASE);
    wr(&t, C0TXDTPR, STUCK_BASE + 0x100);
    wr(&t, C0TXCR, ST);
    while (host_pending(&t)) {
        g_assert_cmpuint(host_recv(&t, got, sizeof(got)), ==, 1);
        n++;
    }
    g_assert_cmpuint(n, ==, 8);
    /* the device is still alive */
    g_assert_cmphex(rd(&t, MACVR), ==, 0x4042);

    /* a ring of owned descriptors without LD is dropped as a whole */
    wr(&t, C0TXCR, 0);
    wr(&t, C0TXDLAR, TX_RING);
    tx_desc(&t, 0, TX_BUF, 60, 0, FD);
    tx_desc(&t, 1, TX_BUF, 60, 0, 0);
    tx_desc(&t, 2, TX_BUF, 60, 0, 0);
    tx_desc(&t, 3, TX_BUF, 60, 0, 0);
    wr(&t, C0TXDTPR, TX_RING + 0x100);
    wr(&t, C0TXCR, ST);
    g_assert_false(host_pending(&t));
    g_assert_cmphex(mrd(&t, tx_desc_addr(3) + 12), ==, LD | TDES3_ES);
    g_assert_cmphex(rd(&t, C0SR) & SR_TBU, ==, SR_TBU);
    eth_stop(&t);
}

typedef struct EthMigration {
    char *tmpdir;
    char *sock;
} EthMigration;

static void wait_migration(QTestState *qts)
{
    unsigned i;

    for (i = 0; i < 6000; i++) {
        QDict *rsp = qtest_qmp_assert_success_ref(qts,
                                     "{ 'execute': 'query-migrate' }");
        const char *status = qdict_get_try_str(rsp, "status");
        bool done = status && g_str_equal(status, "completed");

        g_assert_false(status && g_str_equal(status, "failed"));
        qobject_unref(rsp);
        if (done) {
            return;
        }
        g_usleep(5000);
    }
    g_assert_not_reached();
}

static void migrate(EthTest *src, EthTest *dst, const char *uri)
{
    qtest_qmp_assert_success(src->qts, "{ 'execute': 'migrate', "
                             "'arguments': { 'uri': %s } }", uri);
    qtest_qmp_eventwait(src->qts, "STOP");
    qtest_qmp_eventwait(dst->qts, "RESUME");
    wait_migration(src->qts);
}

/* One synchronous self-announce round, dropped on sender->link_down */
static void announce_self(EthTest *t)
{
    qtest_qmp_assert_success(t->qts, "{ 'execute': 'announce-self', "
                             "'arguments': { 'initial': 0, 'max': 0, "
                             "'rounds': 1, 'step': 0 } }");
}

static void test_migration(void)
{
    EthTest src, dst;
    GError *gerr = NULL;
    g_autofree char *tmpdir = g_dir_make_tmp("stm32-eth-mig-XXXXXX", &gerr);
    g_autofree char *sock = NULL;
    g_autofree char *uri = NULL;
    g_autofree char *incoming = NULL;
    uint8_t frame[64], got[64];

    g_assert_no_error(gerr);
    sock = g_build_filename(tmpdir, "mig.sock", NULL);
    uri = g_strdup_printf("unix:%s", sock);
    incoming = g_strdup_printf("-incoming %s", uri);

    eth_start(&src, NULL);
    setup(&src, 4, 4, 1536, MACCR_CST);
    mdio_write(&src, 0, 0x1f, 0xd08);
    mdio_write(&src, 0, 0x11, 0x0100);
    rx_desc(&src, 0, true);
    rx_desc(&src, 1, true);
    wr(&src, C0RXDTPR, rx_desc_addr(2));
    make_frame(frame, our_mac, peer_mac, 64, 0x11);
    host_send(&src, frame, 64);
    wait_rx_owner(&src, 0);
    g_assert_cmphex(irq_latch(&src), ==, 1);
    /* an armed RX watchdog */
    wr(&src, C0RXIWTR, 20);
    mwr(&src, rx_desc_addr(1) + 12, OWN | RDES3_BUF1V);
    host_send(&src, frame, 64);
    wait_rx_owner(&src, 1);
    wr(&src, C0SR, 0xffff);
    g_assert_cmphex(irq_latch(&src), ==, 0);
    wr(&src, C0IER, IER_DEFAULT);
    qtest_clock_step(src.qts, 5000);

    eth_start(&dst, incoming);
    migrate(&src, &dst, uri);

    g_assert_cmphex(rd(&dst, C0CARXDR), ==, rx_desc_addr(2));
    g_assert_cmphex(rd(&dst, MACA0HR), ==, 0x80000100);
    g_assert_cmphex(rd(&dst, C0IER), ==, IER_DEFAULT);
    g_assert_cmphex(mdio_read(&dst, 0, 0x1f), ==, 0xd08);
    g_assert_cmphex(mdio_read(&dst, 0, 0x11), ==, 0x0100);
    mdio_write(&dst, 0, 0x1f, 0);
    /* the watchdog fires on the destination */
    g_assert_cmphex(rd(&dst, C0SR), ==, 0);
    qtest_clock_step(dst.qts, 100000);
    g_assert_cmphex(rd(&dst, C0SR), ==, SR_RI | SR_NIS);
    g_assert_cmphex(irq_latch(&dst), ==, 1);
    /* and the destination keeps receiving */
    rx_desc(&dst, 2, true);
    wr(&dst, C0RXDTPR, rx_desc_addr(3));
    make_frame(frame, our_mac, peer_mac, 64, 0x22);
    host_send(&dst, frame, 64);
    wait_rx_owner(&dst, 2);
    qtest_memread(dst.qts, RX_BUF + 2 * RX_BUF_SLOT, got, 64);
    g_assert_cmpmem(got, 64, frame, 64);

    eth_stop(&src);
    eth_stop(&dst);
    unlink(sock);
    g_rmdir(tmpdir);
}

/*
 * A link set down before migration stays down on the destination,
 * also for the netdev: the self-announce after migration must not
 * leave the NIC (it did while only the PHY knew the link was down).
 *
 * NetClientState.link_down is not migrated and no QMP/QOM query
 * exposes it, so drive announce-self synchronously: the RARP leaves
 * through qemu_send_packet_raw() only if the NIC's link is up.
 * Migration's own announce also sends RARPs (first round at
 * completion, later rounds on a timer), so test the path here instead
 * of depending on when they reach the peer.
 */
static void test_migration_link_down(void)
{
    EthTest src, dst;
    GError *gerr = NULL;
    g_autofree char *tmpdir = g_dir_make_tmp("stm32-eth-mig-XXXXXX", &gerr);
    g_autofree char *sock = NULL;
    g_autofree char *uri = NULL;
    g_autofree char *incoming = NULL;
    uint8_t frame[64], got[64];

    g_assert_no_error(gerr);
    sock = g_build_filename(tmpdir, "mig.sock", NULL);
    uri = g_strdup_printf("unix:%s", sock);
    incoming = g_strdup_printf("-incoming %s", uri);

    eth_start(&src, NULL);
    setup(&src, 4, 4, 1536, MACCR_CST);
    set_link(&src, false);
    eth_start(&dst, incoming);
    migrate(&src, &dst, uri);

    g_assert_cmphex(mdio_read(&dst, 0, 1) & 4, ==, 0);
    g_assert_cmphex(phy_read_paged(&dst, 0xa43, 0x12), ==, 0);
    /* neither direction passes */
    make_frame(frame, peer_mac, our_mac, 60, 1);
    qtest_memwrite(dst.qts, TX_BUF, frame, 60);
    tx_desc(&dst, 0, TX_BUF, 60, 0, FD | LD);
    wr(&dst, C0TXDTPR, tx_desc_addr(1));
    g_assert_cmphex(mrd(&dst, tx_desc_addr(0) + 12) & OWN, ==, 0);
    /*
     * Check the netdev link state post_load restored from the PHY:
     * a synchronous announce-self is dropped on sender->link_down,
     * without depending on migration's announce timing.
     */
    announce_self(&dst);
    g_assert_false(host_pending(&dst));
    /* the link comes back with set_link on the destination */
    set_link(&dst, true);
    mdio_read(&dst, 0, 1);
    g_assert_cmphex(mdio_read(&dst, 0, 1) & 4, ==, 4);
    tx_desc(&dst, 1, TX_BUF, 60, 0, FD | LD);
    wr(&dst, C0TXDTPR, tx_desc_addr(2));
    /* skip the self-announce RARPs the destination sends once linked */
    do {
        g_assert_cmpuint(host_recv(&dst, got, sizeof(got)), ==, 60);
    } while (got[12] == 0x80 && got[13] == 0x35);
    g_assert_cmpmem(got, 60, frame, 60);

    eth_stop(&src);
    eth_stop(&dst);
    unlink(sock);
    g_rmdir(tmpdir);
}

static void test_machine_hidden_from_help(void)
{
    const char *qemu = qtest_qemu_binary(NULL);
    const char *argvc[] = { qemu, "-M", "help", NULL };
    g_autofree char *out = NULL;
    g_autofree char *err = NULL;
    g_autoptr(GError) error = NULL;
    gboolean ok;
    int status;

    ok = g_spawn_sync(NULL, (char **)argvc, NULL, G_SPAWN_DEFAULT,
                      NULL, NULL, &out, &err, &status, &error);
    g_assert_no_error(error);
    g_assert_true(ok);
    ok = g_spawn_check_exit_status(status, &error);
    g_assert_no_error(error);
    g_assert_true(ok);
    g_assert_nonnull(strstr(out, "Supported machines are:"));
    g_assert_null(strstr(out, "stm32mp1-eth-test"));
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);

    qtest_add_func("/stm32-eth/machine-hidden-from-help",
                   test_machine_hidden_from_help);
    qtest_add_func("/stm32-eth/reset-values", test_reset_values);
    qtest_add_func("/stm32-eth/swr", test_swr);
    qtest_add_func("/stm32-eth/mdio-phy", test_mdio_phy);
    qtest_add_func("/stm32-eth/link-down", test_link_down);
    qtest_add_func("/stm32-eth/link-down-stream", test_link_down_stream);
    qtest_add_func("/stm32-eth/tx", test_tx);
    qtest_add_func("/stm32-eth/tx-partial", test_tx_partial);
    qtest_add_func("/stm32-eth/rx", test_rx);
    qtest_add_func("/stm32-eth/rx-watchdog", test_rx_watchdog);
    qtest_add_func("/stm32-eth/filter", test_filter);
    qtest_add_func("/stm32-eth/rbu-backpressure", test_rbu_backpressure);
    qtest_add_func("/stm32-eth/reset-mid-dma", test_reset_mid_dma);
    qtest_add_func("/stm32-eth/swr-mid-dma", test_swr_mid_dma);
    qtest_add_func("/stm32-eth/rx-linux-refill", test_rx_linux_refill);
    qtest_add_func("/stm32-eth/dsl", test_dsl);
    qtest_add_func("/stm32-eth/two-buffers", test_two_buffers);
    qtest_add_func("/stm32-eth/chan1-tx", test_chan1_tx);
    qtest_add_func("/stm32-eth/ring-len-one", test_ring_len_one);
    qtest_add_func("/stm32-eth/dma-error", test_dma_error);
    qtest_add_func("/stm32-eth/rx-wdt-bus-error", test_rx_wdt_bus_error);
    qtest_add_func("/stm32-eth/oversized", test_oversized);
    qtest_add_func("/stm32-eth/tx-bounded", test_tx_bounded);
    qtest_add_func("/stm32-eth/migration", test_migration);
    qtest_add_func("/stm32-eth/migration-link-down",
                   test_migration_link_down);

    return g_test_run();
}
