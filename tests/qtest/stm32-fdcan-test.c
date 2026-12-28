/*
 * QTests for the Bosch M_CAN core in its STM32MP15 FDCAN integration
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qobject/qdict.h"
#include "libqtest.h"

#define MACHINE         "-M stm32mp1-fdcan-test -m 16M "
#define FDCAN_BASE(c)   ((c) ? 0x4400f000 : 0x4400e000)
#define MRAM_BASE       0x44011000
#define MRAM_SIZE       0x2800
#define IRQ_LATCH_BASE  0x44020000

/* Registers */
#define CREL    0x00
#define ENDN    0x04
#define DBTP    0x0c
#define TEST    0x10
#define CCCR    0x18
#define NBTP    0x1c
#define TSCC    0x20
#define TSCV    0x24
#define TOCC    0x28
#define TOCV    0x2c
#define PSR     0x44
#define IR      0x50
#define IE      0x54
#define ILS     0x58
#define ILE     0x5c
#define GFC     0x80
#define SIDFC   0x84
#define XIDFC   0x88
#define XIDAM   0x90
#define HPMS    0x94
#define NDAT1   0x98
#define NDAT2   0x9c
#define RXF0C   0xa0
#define RXF0S   0xa4
#define RXF0A   0xa8
#define RXBC    0xac
#define RXF1C   0xb0
#define RXF1S   0xb4
#define RXF1A   0xb8
#define RXESC   0xbc
#define TXBC    0xc0
#define TXFQS   0xc4
#define TXESC   0xc8
#define TXBRP   0xcc
#define TXBAR   0xd0
#define TXBCR   0xd4
#define TXBTO   0xd8
#define TXBCF   0xdc
#define TXBTIE  0xe0
#define TXBCIE  0xe4
#define TXEFC   0xf0
#define TXEFS   0xf4
#define TXEFA   0xf8

/* CCCR */
#define CCCR_INIT   (1u << 0)
#define CCCR_CCE    (1u << 1)
#define CCCR_ASM    (1u << 2)
#define CCCR_CSA    (1u << 3)
#define CCCR_CSR    (1u << 4)
#define CCCR_MON    (1u << 5)
#define CCCR_DAR    (1u << 6)
#define CCCR_TEST   (1u << 7)
#define CCCR_FDOE   (1u << 8)
#define CCCR_BRSE   (1u << 9)
#define CCCR_NISO   (1u << 15)

#define TEST_LBCK   (1u << 4)
#define TEST_RX     (1u << 7)

/* IR */
#define IR_RF0N     (1u << 0)
#define IR_RF0W     (1u << 1)
#define IR_RF0F     (1u << 2)
#define IR_RF0L     (1u << 3)
#define IR_RF1N     (1u << 4)
#define IR_RF1L     (1u << 7)
#define IR_HPM      (1u << 8)
#define IR_TC       (1u << 9)
#define IR_TCF      (1u << 10)
#define IR_TFE      (1u << 11)
#define IR_TEFN     (1u << 12)
#define IR_TEFW     (1u << 13)
#define IR_TEFF     (1u << 14)
#define IR_TEFL     (1u << 15)
#define IR_MRAF     (1u << 17)
#define IR_DRX      (1u << 19)
#define IR_ARA      (1u << 29)

/* Elements */
#define ESI         (1u << 31)
#define XTD         (1u << 30)
#define RTR         (1u << 29)
#define STD(id)     ((uint32_t)(id) << 18)
#define EXT(id)     (XTD | (id))
#define T1_DLC(n)   ((uint32_t)(n) << 16)
#define T1_EFC      (1u << 23)
#define T1_FDF      (1u << 21)
#define T1_BRS      (1u << 20)
#define T1_MM(n)    ((uint32_t)(n) << 24)
#define R1_ANMF     (1u << 31)
#define R1_FIDX(r1) (((r1) >> 24) & 0x7f)
#define R1_DLC(r1)  (((r1) >> 16) & 0xf)

/* Filter elements */
#define SF(sft, sfec, id1, id2) \
    (((uint32_t)(sft) << 30) | ((uint32_t)(sfec) << 27) | \
     ((uint32_t)(id1) << 16) | (id2))
#define XF0(efec, id1)  (((uint32_t)(efec) << 29) | (id1))
#define XF1(eft, id2)   (((uint32_t)(eft) << 30) | (id2))

/* Message RAM layout of one controller, relative to its slice */
#define SLICE(c)    ((c) ? 0x1400 : 0)
#define L_SF        0x000
#define L_XF        0x100
#define L_RXF0      0x200
#define L_RXF1      0x400
#define L_RXB       0x600
#define L_TXEF      0x800
#define L_TXB       0x900

/* setup() flags */
#define LB_INTERNAL 1
#define LB_EXTERNAL 2

static uint32_t rd(QTestState *qts, int c, uint32_t reg)
{
    return qtest_readl(qts, FDCAN_BASE(c) + reg);
}

static void wr(QTestState *qts, int c, uint32_t reg, uint32_t val)
{
    qtest_writel(qts, FDCAN_BASE(c) + reg, val);
}

static uint32_t mrd(QTestState *qts, uint32_t addr)
{
    return qtest_readl(qts, MRAM_BASE + addr);
}

static void mwr(QTestState *qts, uint32_t addr, uint32_t val)
{
    qtest_writel(qts, MRAM_BASE + addr, val);
}

static uint32_t irq_latch(QTestState *qts)
{
    return qtest_readl(qts, IRQ_LATCH_BASE);
}

static void config_begin(QTestState *qts, int c)
{
    uint32_t cccr = rd(qts, c, CCCR);

    wr(qts, c, CCCR, cccr | CCCR_INIT);
    wr(qts, c, CCCR, cccr | CCCR_INIT | CCCR_CCE);
    g_assert_cmphex(rd(qts, c, CCCR) & (CCCR_INIT | CCCR_CCE), ==,
                    CCCR_INIT | CCCR_CCE);
}

static void config_end(QTestState *qts, int c)
{
    wr(qts, c, CCCR, rd(qts, c, CCCR) & ~(CCCR_INIT | CCCR_CCE));
    g_assert_cmphex(rd(qts, c, CCCR) & (CCCR_INIT | CCCR_CCE), ==, 0);
}

/*
 * Standard layout: no filters (accept into FIFO 0), FIFO 0/1 of 8,
 * 8-byte elements, 4 dedicated Tx buffers and a 4-element Tx FIFO, an
 * 8-element Tx event FIFO.
 */
static void setup(QTestState *qts, int c, uint32_t base, unsigned flags)
{
    config_begin(qts, c);
    wr(qts, c, SIDFC, base + L_SF);
    wr(qts, c, XIDFC, base + L_XF);
    wr(qts, c, RXF0C, (base + L_RXF0) | (8 << 16));
    wr(qts, c, RXF1C, (base + L_RXF1) | (8 << 16));
    wr(qts, c, RXBC, base + L_RXB);
    wr(qts, c, TXEFC, (base + L_TXEF) | (8 << 16));
    wr(qts, c, TXBC, (base + L_TXB) | (4 << 16) | (4 << 24));
    if (flags) {
        wr(qts, c, CCCR, rd(qts, c, CCCR) | CCCR_TEST |
           (flags & LB_INTERNAL ? CCCR_MON : 0));
        wr(qts, c, TEST, TEST_LBCK);
    }
    config_end(qts, c);
    wr(qts, c, IR, 0xffffffff);
}

static void tx_elem(QTestState *qts, int c, uint32_t base, unsigned idx,
                    uint32_t t0, uint32_t t1, uint32_t d0, uint32_t d1)
{
    uint32_t addr = base + L_TXB + idx * 16;

    mwr(qts, addr, t0);
    mwr(qts, addr + 4, t1);
    mwr(qts, addr + 8, d0);
    mwr(qts, addr + 12, d1);
}

static void tx(QTestState *qts, int c, uint32_t t0, uint32_t t1, uint32_t d0)
{
    tx_elem(qts, c, SLICE(c), 0, t0, t1 | T1_DLC(4), d0, 0);
    wr(qts, c, TXBAR, 1);
    g_assert_cmphex(rd(qts, c, TXBRP), ==, 0);
}

static uint32_t rxf_addr(int c, unsigned fifo, unsigned idx)
{
    return SLICE(c) + (fifo ? L_RXF1 : L_RXF0) + idx * 16;
}

static unsigned rxf_fill(QTestState *qts, int c, unsigned fifo)
{
    return rd(qts, c, fifo ? RXF1S : RXF0S) & 0x7f;
}

/* Reset values shared by the M_CAN core and the STM32MP1 integration */
static void check_common_reset_values(QTestState *qts, int c)
{
    g_assert_cmphex(rd(qts, c, CREL), ==, 0x32141218);
    g_assert_cmphex(rd(qts, c, ENDN), ==, 0x87654321);
    g_assert_cmphex(rd(qts, c, DBTP), ==, 0x00000a33);
    g_assert_cmphex(rd(qts, c, TEST), ==, 0);
    g_assert_cmphex(rd(qts, c, CCCR), ==, 1);
    g_assert_cmphex(rd(qts, c, TOCC), ==, 0xffff0000);
    g_assert_cmphex(rd(qts, c, TOCV), ==, 0x0000ffff);
    g_assert_cmphex(rd(qts, c, PSR), ==, 0x00000707);
    g_assert_cmphex(rd(qts, c, XIDAM), ==, 0x1fffffff);
    g_assert_cmphex(rd(qts, c, IR), ==, 0);
    g_assert_cmphex(rd(qts, c, TXFQS), ==, 0);
    g_assert_cmphex(rd(qts, c, TXEFS), ==, 0);
}

/* Read @reg expecting a reserved address: zero and IR.ARA */
static void check_reserved(QTestState *qts, int c, uint32_t reg)
{
    g_assert_cmphex(rd(qts, c, reg), ==, 0);
    g_assert_cmphex(rd(qts, c, IR), ==, IR_ARA);
    wr(qts, c, IR, IR_ARA);
}

static void test_reset_values(void)
{
    QTestState *qts = qtest_init(MACHINE);
    int c;

    for (c = 0; c < 2; c++) {
        check_common_reset_values(qts, c);
        /* the STM32MP157x SVD value; the Bosch manual gives 0x06000a03 */
        g_assert_cmphex(rd(qts, c, NBTP), ==, 0x00000a33);
        check_reserved(qts, c, 0x08);
        check_reserved(qts, c, 0x1fc);
        /* outside the M_CAN map: zero, no ARA */
        g_assert_cmphex(rd(qts, c, 0x3fc), ==, 0);
        g_assert_cmphex(rd(qts, c, IR), ==, 0);
    }
    /* TTCAN stubs on FDCAN1 only */
    g_assert_cmphex(rd(qts, 0, 0x108), ==, 0x00010000);
    g_assert_cmphex(rd(qts, 0, 0x12c), ==, 0x00000080);
    g_assert_cmphex(rd(qts, 0, 0x138), ==, 0x003f0000);
    g_assert_cmphex(rd(qts, 0, 0x300), ==, 0);
    wr(qts, 0, 0x108, 0);
    g_assert_cmphex(rd(qts, 0, 0x108), ==, 0x00010000);
    g_assert_cmphex(rd(qts, 0, IR), ==, 0);
    check_reserved(qts, 1, 0x108);
    check_reserved(qts, 1, 0x12c);
    g_assert_cmphex(rd(qts, 1, 0x300), ==, 0);
    g_assert_cmphex(irq_latch(qts), ==, 0);
    qtest_quit(qts);
}

static void test_reset_values_core(void)
{
    QTestState *qts = qtest_init(MACHINE "-machine generic-m-can=on");
    int c;

    for (c = 0; c < 2; c++) {
        check_common_reset_values(qts, c);
        /* the Bosch M_CAN User's Manual value */
        g_assert_cmphex(rd(qts, c, NBTP), ==, 0x06000a03);
        /* the bare core has no TTCAN registers */
        check_reserved(qts, c, 0x108);
    }
    qtest_quit(qts);
}

static void test_init_cce(void)
{
    QTestState *qts = qtest_init(MACHINE);

    /* protected registers ignore writes without CCE */
    wr(qts, 0, NBTP, 0x12345678);
    g_assert_cmphex(rd(qts, 0, NBTP), ==, 0x00000a33);
    wr(qts, 0, CCCR, CCCR_INIT | CCCR_NISO);
    g_assert_cmphex(rd(qts, 0, CCCR), ==, CCCR_INIT);

    /* CCE requires INIT; then the protected bits are writable */
    wr(qts, 0, CCCR, CCCR_INIT | CCCR_CCE);
    g_assert_cmphex(rd(qts, 0, CCCR), ==, CCCR_INIT | CCCR_CCE);
    wr(qts, 0, CCCR, CCCR_INIT | CCCR_CCE | CCCR_NISO | CCCR_FDOE);
    g_assert_cmphex(rd(qts, 0, CCCR), ==,
                    CCCR_INIT | CCCR_CCE | CCCR_NISO | CCCR_FDOE);
    wr(qts, 0, NBTP, 0x12345678);
    g_assert_cmphex(rd(qts, 0, NBTP), ==, 0x12345678);
    wr(qts, 0, DBTP, 0xffffffff);
    g_assert_cmphex(rd(qts, 0, DBTP), ==, 0x009f1fff);

    /* TEST is writable only with CCCR.TEST; RX reads recessive */
    wr(qts, 0, TEST, TEST_LBCK);
    g_assert_cmphex(rd(qts, 0, TEST), ==, 0);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) | CCCR_TEST);
    wr(qts, 0, TEST, 0xffffffff);
    g_assert_cmphex(rd(qts, 0, TEST), ==, 0xf0);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_TEST);
    g_assert_cmphex(rd(qts, 0, TEST), ==, 0);

    /* clearing INIT clears CCE and keeps the configuration */
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_INIT);
    g_assert_cmphex(rd(qts, 0, CCCR), ==, CCCR_NISO | CCCR_FDOE);
    /* PSR.ACT reads idle once the node runs */
    g_assert_cmphex(rd(qts, 0, PSR), ==, 0x0000070f);
    wr(qts, 0, CCCR, CCCR_INIT | CCCR_CCE);
    g_assert_cmphex(rd(qts, 0, CCCR), ==, CCCR_INIT | CCCR_NISO | CCCR_FDOE);

    /* setting CCE resets the FIFO status */
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_INIT);
    setup(qts, 0, 0, LB_INTERNAL);
    tx(qts, 0, STD(0x10), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 1);
    g_assert_cmphex(rd(qts, 0, TXBTO), ==, 1);
    g_assert_cmphex(rd(qts, 0, TXEFS), ==, 0);
    config_begin(qts, 0);
    g_assert_cmphex(rd(qts, 0, RXF0S), ==, 0);
    g_assert_cmphex(rd(qts, 0, TXBTO), ==, 0);
    config_end(qts, 0);

    /* MON and TEST can be cleared while running, but not set */
    g_assert_cmphex(rd(qts, 0, CCCR) & (CCCR_MON | CCCR_TEST), ==,
                    CCCR_MON | CCCR_TEST);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_MON);
    g_assert_cmphex(rd(qts, 0, CCCR) & CCCR_MON, ==, 0);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) | CCCR_MON);
    g_assert_cmphex(rd(qts, 0, CCCR) & CCCR_MON, ==, 0);

    /* TXBAR and TXBCR are ignored while CCE is set */
    config_begin(qts, 0);
    tx_elem(qts, 0, 0, 0, STD(0x11), 0, 0, 0);
    wr(qts, 0, TXBAR, 1);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 0);
    wr(qts, 0, TXBCR, 1);
    g_assert_cmphex(rd(qts, 0, TXBCF), ==, 0);
    config_end(qts, 0);
    g_assert_cmphex(rd(qts, 0, TXBTO), ==, 0);

    /* clock stop sets INIT and CSA; INIT is held while CSR is set */
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) | CCCR_CSR);
    g_assert_cmphex(rd(qts, 0, CCCR) & (CCCR_INIT | CCCR_CSR | CCCR_CSA),
                    ==, CCCR_INIT | CCCR_CSR | CCCR_CSA);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_INIT);
    g_assert_true(rd(qts, 0, CCCR) & CCCR_INIT);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_CSR);
    g_assert_cmphex(rd(qts, 0, CCCR) & (CCCR_INIT | CCCR_CSR | CCCR_CSA),
                    ==, CCCR_INIT);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_INIT);

    /* bad accesses are rejected, not fatal */
    qtest_writeb(qts, FDCAN_BASE(0) + IE, 0xff);
    g_assert_cmphex(rd(qts, 0, IE), ==, 0);
    wr(qts, 0, CREL, 0);
    g_assert_cmphex(rd(qts, 0, CREL), ==, 0x32141218);
    qtest_quit(qts);
}

static void test_filters(void)
{
    QTestState *qts = qtest_init(MACHINE);
    uint32_t r1;

    setup(qts, 0, 0, LB_INTERNAL);
    mwr(qts, L_SF + 0, SF(0, 2, 0x100, 0x10f));     /* range -> FIFO1 */
    mwr(qts, L_SF + 4, SF(1, 1, 0x200, 0x210));     /* dual -> FIFO0 */
    mwr(qts, L_SF + 8, SF(2, 2, 0x300, 0x7f0));     /* classic -> FIFO1 */
    mwr(qts, L_SF + 12, SF(1, 3, 0x400, 0x400));    /* reject */
    mwr(qts, L_SF + 16, SF(1, 4, 0x500, 0x500));    /* priority only */
    mwr(qts, L_SF + 20, SF(1, 6, 0x600, 0x600));    /* priority, FIFO1 */
    mwr(qts, L_SF + 24, SF(1, 0, 0x700, 0x700));    /* disabled element */
    mwr(qts, L_SF + 28, SF(3, 1, 0x700, 0x700));    /* disabled type */
    mwr(qts, L_XF + 0, XF0(1, 0x1234500));           /* dual, XIDAM */
    mwr(qts, L_XF + 4, XF1(1, 0x1abcd00));
    mwr(qts, L_XF + 8, XF0(2, 0x0000100));           /* range, no XIDAM */
    mwr(qts, L_XF + 12, XF1(3, 0x00001ff));
    mwr(qts, L_XF + 16, XF0(1, 0x0000200));          /* classic */
    mwr(qts, L_XF + 20, XF1(2, 0x1fffffff));
    mwr(qts, L_XF + 24, XF0(2, 0x0300000));          /* range, XIDAM */
    mwr(qts, L_XF + 28, XF1(0, 0x03000ff));
    mwr(qts, L_XF + 32, XF0(5, 0x0400000));          /* priority, FIFO0 */
    mwr(qts, L_XF + 36, XF1(1, 0x0400000));
    config_begin(qts, 0);
    wr(qts, 0, SIDFC, L_SF | (8 << 16));
    wr(qts, 0, XIDFC, L_XF | (5 << 16));
    wr(qts, 0, XIDAM, 0x1fffff00);
    /* reject non-matching standard and standard remote frames */
    wr(qts, 0, GFC, (2 << 4) | (1 << 2) | (1 << 1));
    config_end(qts, 0);

    tx(qts, 0, STD(0x105), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 1), ==, 1);
    g_assert_cmphex(mrd(qts, rxf_addr(0, 1, 0)), ==, STD(0x105));
    r1 = mrd(qts, rxf_addr(0, 1, 0) + 4);
    g_assert_cmpuint(R1_FIDX(r1), ==, 0);
    g_assert_false(r1 & R1_ANMF);
    g_assert_cmpuint(R1_DLC(r1), ==, 4);

    tx(qts, 0, STD(0x210), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 1);
    g_assert_cmpuint(R1_FIDX(mrd(qts, rxf_addr(0, 0, 0) + 4)), ==, 1);
    tx(qts, 0, STD(0x208), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 1);

    tx(qts, 0, STD(0x30a), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 1), ==, 2);
    g_assert_cmpuint(R1_FIDX(mrd(qts, rxf_addr(0, 1, 1) + 4)), ==, 2);

    tx(qts, 0, STD(0x400), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0) + rxf_fill(qts, 0, 1), ==, 3);
    g_assert_false(rd(qts, 0, IR) & IR_HPM);

    tx(qts, 0, STD(0x500), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0) + rxf_fill(qts, 0, 1), ==, 3);
    g_assert_true(rd(qts, 0, IR) & IR_HPM);
    g_assert_cmphex(rd(qts, 0, HPMS), ==, 4 << 8);
    wr(qts, 0, IR, IR_HPM);

    tx(qts, 0, STD(0x600), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 1), ==, 3);
    g_assert_true(rd(qts, 0, IR) & IR_HPM);
    /* BIDX 2, MSI FIFO1, FIDX 5, standard list */
    g_assert_cmphex(rd(qts, 0, HPMS), ==, 2 | (3 << 6) | (5 << 8));

    tx(qts, 0, STD(0x700), 0, 0);
    tx(qts, 0, STD(0x105) | RTR, 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0) + rxf_fill(qts, 0, 1), ==, 4);

    /* extended: dual with XIDAM -> FIFO0 */
    tx(qts, 0, EXT(0x12345ab), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 2);
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 1)), ==, EXT(0x12345ab));
    g_assert_cmpuint(R1_FIDX(mrd(qts, rxf_addr(0, 0, 1) + 4)), ==, 0);
    /* range without XIDAM -> FIFO1, filter 1 */
    tx(qts, 0, EXT(0x00001ab), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 1), ==, 4);
    g_assert_cmpuint(R1_FIDX(mrd(qts, rxf_addr(0, 1, 3) + 4)), ==, 1);
    /* the masked ID 0x200 matches the classic filter 2 */
    tx(qts, 0, EXT(0x0000277), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 3);
    g_assert_cmpuint(R1_FIDX(mrd(qts, rxf_addr(0, 0, 2) + 4)), ==, 2);
    /* range with XIDAM -> FIFO1, filter 3 */
    tx(qts, 0, EXT(0x03000ab), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 1), ==, 5);
    g_assert_cmpuint(R1_FIDX(mrd(qts, rxf_addr(0, 1, 4) + 4)), ==, 3);
    /* extended priority filter: HPMS BIDX 3, MSI FIFO0, FIDX 4, FLST */
    wr(qts, 0, IR, IR_HPM);
    tx(qts, 0, EXT(0x04000ab), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 4);
    g_assert_true(rd(qts, 0, IR) & IR_HPM);
    g_assert_cmphex(rd(qts, 0, HPMS), ==, 3 | (2 << 6) | (4 << 8) |
                    (1u << 15));
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 3)), ==, EXT(0x04000ab));
    /* non-matching extended frame -> FIFO1 (ANFE) with ANMF */
    tx(qts, 0, EXT(0x1fffffff), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 1), ==, 6);
    g_assert_true(mrd(qts, rxf_addr(0, 1, 5) + 4) & R1_ANMF);
    /* extended remote frames are not rejected (RRFE clear) */
    tx(qts, 0, EXT(0x1fffffff) | RTR, 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 1), ==, 7);
    g_assert_cmphex(mrd(qts, rxf_addr(0, 1, 6)), ==, EXT(0x1fffffff) | RTR);
    qtest_quit(qts);
}

static void test_rx_fifos(void)
{
    QTestState *qts = qtest_init(MACHINE);
    unsigned i;

    setup(qts, 0, 0, LB_INTERNAL);
    config_begin(qts, 0);
    /* FIFO0: 4 elements, watermark 3, blocking */
    wr(qts, 0, RXF0C, L_RXF0 | (4 << 16) | (3 << 24));
    config_end(qts, 0);

    for (i = 0; i < 2; i++) {
        tx(qts, 0, STD(0x10 + i), 0, i);
    }
    g_assert_cmphex(rd(qts, 0, IR) & (IR_RF0N | IR_RF0W | IR_RF0F), ==,
                    IR_RF0N);
    tx(qts, 0, STD(0x12), 0, 2);
    g_assert_cmphex(rd(qts, 0, IR) & (IR_RF0W | IR_RF0F), ==, IR_RF0W);
    tx(qts, 0, STD(0x13), 0, 3);
    g_assert_true(rd(qts, 0, IR) & IR_RF0F);
    /* full: fill 4, get 0, put 0, F0F */
    g_assert_cmphex(rd(qts, 0, RXF0S), ==, 4 | (1 << 24));
    tx(qts, 0, STD(0x14), 0, 4);
    g_assert_true(rd(qts, 0, IR) & IR_RF0L);
    g_assert_cmphex(rd(qts, 0, RXF0S), ==, 4 | (1 << 24) | (1 << 25));
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 0)), ==, STD(0x10));
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 3) + 8), ==, 3);

    /* acknowledge two elements, then wrap */
    wr(qts, 0, RXF0A, 1);
    g_assert_cmphex(rd(qts, 0, RXF0S), ==, 2 | (2 << 8) | (1 << 25));
    tx(qts, 0, STD(0x20), 0, 0x20);
    tx(qts, 0, STD(0x21), 0, 0x21);
    g_assert_cmphex(rd(qts, 0, RXF0S), ==,
                    4 | (2 << 8) | (2 << 16) | (1 << 24) | (1 << 25));
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 0)), ==, STD(0x20));
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 1) + 8), ==, 0x21);
    /* acknowledge everything; an empty FIFO ignores an acknowledge */
    wr(qts, 0, RXF0A, 1);
    g_assert_cmphex(rd(qts, 0, RXF0S) & 0x3f3f7f, ==, (2 << 8) | (2 << 16));
    wr(qts, 0, RXF0A, 0);
    g_assert_cmphex(rd(qts, 0, RXF0S) & 0x3f3f7f, ==, (2 << 8) | (2 << 16));
    /* an acknowledge beyond the fill level is ignored */
    tx(qts, 0, STD(0x22), 0, 0x22);
    wr(qts, 0, RXF0A, 0);
    g_assert_cmphex(rd(qts, 0, RXF0S) & 0x3f3f7f, ==,
                    1 | (2 << 8) | (3 << 16));
    wr(qts, 0, RXF0A, 2);
    g_assert_cmphex(rd(qts, 0, RXF0S) & 0x3f3f7f, ==, (3 << 8) | (3 << 16));

    /* FIFO1: 2 elements in overwrite mode */
    config_begin(qts, 0);
    wr(qts, 0, RXF1C, L_RXF1 | (2 << 16) | (1u << 31));
    wr(qts, 0, GFC, 1 << 4);
    config_end(qts, 0);
    tx(qts, 0, STD(0x30), 0, 0x30);
    tx(qts, 0, STD(0x31), 0, 0x31);
    tx(qts, 0, STD(0x32), 0, 0x32);
    g_assert_false(rd(qts, 0, IR) & IR_RF1L);
    g_assert_true(rd(qts, 0, IR) & IR_RF1N);
    /* fill 2, get 1, put 1, full */
    g_assert_cmphex(rd(qts, 0, RXF1S), ==,
                    2 | (1 << 8) | (1 << 16) | (1 << 24));
    g_assert_cmphex(mrd(qts, rxf_addr(0, 1, 0) + 8), ==, 0x32);
    g_assert_cmphex(mrd(qts, rxf_addr(0, 1, 1) + 8), ==, 0x31);

    /* a FIFO outside the message RAM fails the access with MRAF */
    config_begin(qts, 0);
    wr(qts, 0, RXF0C, 0xfffc | (4 << 16));
    wr(qts, 0, GFC, 0);
    config_end(qts, 0);
    tx(qts, 0, STD(0x40), 0, 0);
    g_assert_true(rd(qts, 0, IR) & IR_MRAF);
    qtest_quit(qts);
}

static void test_rx_buffers(void)
{
    QTestState *qts = qtest_init(MACHINE);
    uint32_t buf3 = L_RXB + 3 * 16;
    uint32_t buf33 = L_RXB + 33 * 16;

    setup(qts, 0, 0, LB_INTERNAL);
    mwr(qts, L_SF, SF(0, 7, 0x123, 3));
    mwr(qts, L_SF + 4, SF(1, 2, 0x123, 0x123));
    mwr(qts, L_XF, XF0(7, 0x1234567));
    mwr(qts, L_XF + 4, XF1(0, 33));
    config_begin(qts, 0);
    wr(qts, 0, SIDFC, L_SF | (2 << 16));
    wr(qts, 0, XIDFC, L_XF | (1 << 16));
    config_end(qts, 0);

    tx(qts, 0, STD(0x123), 0, 0x11);
    g_assert_cmphex(rd(qts, 0, NDAT1), ==, 1u << 3);
    g_assert_true(rd(qts, 0, IR) & IR_DRX);
    g_assert_cmphex(mrd(qts, buf3), ==, STD(0x123));
    g_assert_cmphex(mrd(qts, buf3 + 8), ==, 0x11);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 0);
    /* locked while NDAT is set: filtering goes on to filter 1, FIFO 1 */
    tx(qts, 0, STD(0x123), 0, 0x22);
    g_assert_cmphex(mrd(qts, buf3 + 8), ==, 0x11);
    g_assert_cmpuint(rxf_fill(qts, 0, 1), ==, 1);
    g_assert_cmphex(mrd(qts, rxf_addr(0, 1, 0) + 8), ==, 0x22);
    g_assert_cmpuint(R1_FIDX(mrd(qts, rxf_addr(0, 1, 0) + 4)), ==, 1);
    wr(qts, 0, NDAT1, 1u << 3);
    g_assert_cmphex(rd(qts, 0, NDAT1), ==, 0);
    tx(qts, 0, STD(0x123), 0, 0x33);
    g_assert_cmphex(mrd(qts, buf3 + 8), ==, 0x33);

    tx(qts, 0, EXT(0x1234567), 0, 0x44);
    g_assert_cmphex(rd(qts, 0, NDAT2), ==, 1u << 1);
    g_assert_cmphex(mrd(qts, buf33), ==, EXT(0x1234567));
    g_assert_cmphex(mrd(qts, buf33 + 8), ==, 0x44);
    qtest_quit(qts);
}

static uint32_t txef_e1(QTestState *qts, unsigned idx)
{
    return mrd(qts, L_TXEF + idx * 8 + 4);
}

static void test_tx_buffers(void)
{
    QTestState *qts = qtest_init(MACHINE);

    setup(qts, 0, 0, LB_INTERNAL);
    /* 4 dedicated buffers, 4-element FIFO starting at buffer 4 */
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 4 | (4 << 8) | (4 << 16));

    /* hold the requests with INIT */
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) | CCCR_INIT);
    tx_elem(qts, 0, 0, 0, STD(0x300), T1_EFC | T1_MM(1), 0, 0);
    tx_elem(qts, 0, 0, 1, STD(0x100), T1_EFC | T1_MM(2), 0, 0);
    tx_elem(qts, 0, 0, 2, STD(0x200), T1_EFC | T1_MM(3), 0, 0);
    tx_elem(qts, 0, 0, 4, STD(0x050), T1_EFC | T1_MM(4), 0, 0);
    tx_elem(qts, 0, 0, 5, STD(0x010), T1_EFC | T1_MM(5), 0, 0);
    wr(qts, 0, TXBTIE, 0xff);
    wr(qts, 0, TXBCIE, 0xff);
    wr(qts, 0, TXBAR, 0x7);
    wr(qts, 0, TXBAR, 1 << 4);
    wr(qts, 0, TXBAR, 1 << 5);
    /* buffers outside the configuration are ignored */
    wr(qts, 0, TXBAR, 1u << 31);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 0x37);
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 2 | (4 << 8) | (6 << 16));

    wr(qts, 0, TXBCR, 1 << 2);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 0x33);
    g_assert_cmphex(rd(qts, 0, TXBCF), ==, 1 << 2);
    g_assert_true(rd(qts, 0, IR) & IR_TCF);

    /* release: FIFO head first in ID order, then the dedicated buffers */
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_INIT);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 0);
    g_assert_cmphex(rd(qts, 0, TXBTO), ==, 0x33);
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 4 | (6 << 8) | (6 << 16));
    g_assert_cmphex(rd(qts, 0, IR) & (IR_TC | IR_TFE), ==, IR_TC | IR_TFE);
    g_assert_cmphex(rd(qts, 0, TXEFS) & 0x3f, ==, 4);
    g_assert_cmphex(txef_e1(qts, 0) >> 24, ==, 4);
    g_assert_cmphex(txef_e1(qts, 1) >> 24, ==, 5);
    g_assert_cmphex(txef_e1(qts, 2) >> 24, ==, 2);
    g_assert_cmphex(txef_e1(qts, 3) >> 24, ==, 1);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 4);
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 0)), ==, STD(0x050));

    /* a new request clears TXBTO/TXBCF of the buffer */
    tx_elem(qts, 0, 0, 2, STD(0x200), 0, 0, 0);
    wr(qts, 0, TXBAR, 1 << 2);
    g_assert_cmphex(rd(qts, 0, TXBTO), ==, 0x37);
    g_assert_cmphex(rd(qts, 0, TXBCF), ==, 0);

    /* Tx queue: the put index is the first free queue buffer */
    config_begin(qts, 0);
    wr(qts, 0, TXBC, L_TXB | (4 << 16) | (4 << 24) | (1u << 30));
    config_end(qts, 0);
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 4 << 16);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) | CCCR_INIT);
    wr(qts, 0, TXBAR, (1 << 4) | (1 << 5));
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 6 << 16);
    wr(qts, 0, TXBAR, (1 << 6) | (1 << 7));
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 1 << 21);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_INIT);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 0);
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 4 << 16);

    /* bus monitoring without loopback does not transmit */
    config_begin(qts, 0);
    wr(qts, 0, CCCR, (rd(qts, 0, CCCR) | CCCR_MON) & ~CCCR_TEST);
    config_end(qts, 0);
    wr(qts, 0, TXBAR, 1);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 0);
    g_assert_cmphex(rd(qts, 0, TXBTO), ==, 0);
    qtest_quit(qts);
}

static void test_tx_event_fifo(void)
{
    QTestState *qts = qtest_init(MACHINE);

    setup(qts, 0, 0, LB_INTERNAL);
    config_begin(qts, 0);
    wr(qts, 0, TXEFC, L_TXEF | (2 << 16) | (1 << 24));
    config_end(qts, 0);

    tx(qts, 0, EXT(0x1abcdef), T1_EFC | T1_MM(0x11), 0);
    g_assert_cmphex(rd(qts, 0, IR) & (IR_TEFN | IR_TEFW | IR_TEFF), ==,
                    IR_TEFN | IR_TEFW);
    g_assert_cmphex(mrd(qts, L_TXEF), ==, EXT(0x1abcdef));
    /* MM, ET "Tx event", DLC 4 */
    g_assert_cmphex(mrd(qts, L_TXEF + 4) & 0xffff0000, ==,
                    T1_MM(0x11) | (1 << 22) | T1_DLC(4));
    tx(qts, 0, STD(0x12), T1_MM(0x12), 0);
    g_assert_cmphex(rd(qts, 0, TXEFS) & 0x3f, ==, 1);
    tx(qts, 0, STD(0x13), T1_EFC | T1_MM(0x13), 0);
    g_assert_true(rd(qts, 0, IR) & IR_TEFF);
    g_assert_cmphex(rd(qts, 0, TXEFS), ==, 2 | (1 << 24));
    tx(qts, 0, STD(0x14), T1_EFC | T1_MM(0x14), 0);
    g_assert_true(rd(qts, 0, IR) & IR_TEFL);
    g_assert_cmphex(rd(qts, 0, TXEFS), ==, 2 | (1 << 24) | (1 << 25));
    g_assert_cmphex(mrd(qts, L_TXEF + 12) >> 24, ==, 0x13);

    wr(qts, 0, TXEFA, 0);
    g_assert_cmphex(rd(qts, 0, TXEFS), ==, 1 | (1 << 8) | (1 << 25));
    tx(qts, 0, STD(0x15), T1_EFC | T1_MM(0x15), 0);
    g_assert_cmphex(rd(qts, 0, TXEFS), ==,
                    2 | (1 << 8) | (1 << 16) | (1 << 24) | (1 << 25));
    g_assert_cmphex(mrd(qts, L_TXEF + 4) >> 24, ==, 0x15);
    qtest_quit(qts);
}

static void test_tx_event_formats(void)
{
    QTestState *qts = qtest_init(MACHINE);
    uint32_t e1;

    setup(qts, 0, 0, LB_INTERNAL);
    config_begin(qts, 0);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) | CCCR_FDOE | CCCR_DAR);
    config_end(qts, 0);

    /* FD frame with ESI: E0 reports ESI; DAR gives event type 10 */
    tx(qts, 0, STD(0x21) | ESI, T1_EFC | T1_FDF | T1_MM(1), 0);
    g_assert_cmphex(mrd(qts, L_TXEF), ==, STD(0x21) | ESI);
    e1 = mrd(qts, L_TXEF + 4);
    g_assert_cmphex(e1 & 0xffff0000, ==,
                    T1_MM(1) | (2 << 22) | T1_FDF | T1_DLC(4));
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 0)), ==, STD(0x21) | ESI);

    /* a classic frame has no ESI */
    tx(qts, 0, STD(0x22) | ESI, T1_EFC | T1_MM(2), 0);
    g_assert_cmphex(mrd(qts, L_TXEF + 8), ==, STD(0x22));
    g_assert_false(mrd(qts, L_TXEF + 12) & T1_FDF);
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 1)), ==, STD(0x22));

    /* RTR sends a classic remote frame even with FDF */
    tx(qts, 0, STD(0x23) | RTR, T1_EFC | T1_FDF | T1_MM(3), 0);
    g_assert_cmphex(mrd(qts, L_TXEF + 16), ==, STD(0x23) | RTR);
    g_assert_cmphex(mrd(qts, L_TXEF + 20) & 0xffff0000, ==,
                    T1_MM(3) | (2 << 22) | T1_DLC(4));
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 2)), ==, STD(0x23) | RTR);
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 2) + 4) & 0x00ff0000, ==,
                    T1_DLC(4));
    qtest_quit(qts);
}

static void test_tx_cancel(void)
{
    QTestState *qts = qtest_init(MACHINE);
    unsigned i;

    setup(qts, 0, 0, LB_INTERNAL);
    wr(qts, 0, TXBCIE, 0xff);

    /* a buffer without a pending request finishes cancelling at once */
    wr(qts, 0, TXBCR, 1);
    g_assert_cmphex(rd(qts, 0, TXBCF), ==, 1);
    g_assert_true(rd(qts, 0, IR) & IR_TCF);

    /* Tx FIFO: three elements held by INIT */
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) | CCCR_INIT);
    for (i = 4; i < 7; i++) {
        tx_elem(qts, 0, 0, i, STD(0x40 + i), T1_EFC | T1_MM(i), 0, 0);
        wr(qts, 0, TXBAR, 1 << i);
    }
    /* an add request for a pending buffer is ignored */
    wr(qts, 0, TXBAR, 1 << 4);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 0x70);
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 1 | (4 << 8) | (7 << 16));

    /* cancelling another than the oldest keeps the indices */
    wr(qts, 0, TXBCR, 1 << 5);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 0x50);
    g_assert_cmphex(rd(qts, 0, TXBCF), ==, 0x21);
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 1 | (4 << 8) | (7 << 16));
    /* cancelling the oldest moves the get index to the next pending */
    wr(qts, 0, TXBCR, 1 << 4);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 0x40);
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 3 | (6 << 8) | (7 << 16));

    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_INIT);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 0);
    g_assert_cmphex(rd(qts, 0, TXBTO), ==, 0x40);
    g_assert_cmphex(rd(qts, 0, TXEFS) & 0x3f, ==, 1);
    g_assert_cmphex(mrd(qts, L_TXEF + 4) >> 24, ==, 6);
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 4 | (7 << 8) | (7 << 16));

    /* Tx queue: cancelling frees the buffer for the put index */
    config_begin(qts, 0);
    wr(qts, 0, TXBC, L_TXB | (4 << 16) | (4 << 24) | (1u << 30));
    config_end(qts, 0);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) | CCCR_INIT);
    wr(qts, 0, TXBAR, (1 << 4) | (1 << 5));
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 6 << 16);
    wr(qts, 0, TXBCR, 1 << 4);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 1 << 5);
    g_assert_cmphex(rd(qts, 0, TXBCF), ==, 1 << 4);
    g_assert_cmphex(rd(qts, 0, TXFQS), ==, 4 << 16);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_INIT);
    g_assert_cmphex(rd(qts, 0, TXBTO), ==, 1 << 5);
    qtest_quit(qts);
}

/* O4: a transmission without any receiver is acknowledged virtually */
static void check_virtual_ack(QTestState *qts)
{
    setup(qts, 0, 0, 0);
    wr(qts, 0, TXBTIE, 1);
    g_assert_cmphex(rd(qts, 0, PSR), ==, 0x0000070f);
    tx(qts, 0, STD(0x55), 0, 0x55);
    g_assert_cmphex(rd(qts, 0, TXBTO), ==, 1);
    g_assert_true(rd(qts, 0, IR) & IR_TC);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 0);
    /* LEC 0 (no error) after the frame, 7 again after the read */
    g_assert_cmphex(rd(qts, 0, PSR), ==, 0x00000708);
    g_assert_cmphex(rd(qts, 0, PSR), ==, 0x0000070f);
}

static void test_virtual_ack(void)
{
    QTestState *qts = qtest_init(MACHINE);

    check_virtual_ack(qts);
    qtest_quit(qts);
    /* alone on a can-bus */
    qts = qtest_init(MACHINE "-object can-bus,id=canbus "
                     "-machine canbus0=canbus");
    check_virtual_ack(qts);
    qtest_quit(qts);
}

static void test_irq_lines(void)
{
    QTestState *qts = qtest_init(MACHINE);

    setup(qts, 0, 0, LB_INTERNAL);
    wr(qts, 0, IE, IR_RF0N | IR_TC);
    wr(qts, 0, ILS, IR_TC);
    wr(qts, 0, TXBTIE, 1);
    tx(qts, 0, STD(0x1), 0, 0);
    /* lines disabled by ILE */
    g_assert_cmphex(irq_latch(qts), ==, 0);
    wr(qts, 0, ILE, 1);
    g_assert_cmphex(irq_latch(qts), ==, 1);
    wr(qts, 0, ILE, 3);
    g_assert_cmphex(irq_latch(qts), ==, 3);
    wr(qts, 0, IR, IR_RF0N);
    g_assert_cmphex(irq_latch(qts), ==, 2);
    wr(qts, 0, ILS, 0);
    g_assert_cmphex(irq_latch(qts), ==, 1);
    wr(qts, 0, IE, 0);
    g_assert_cmphex(irq_latch(qts), ==, 0);
    g_assert_cmphex(rd(qts, 0, IR), ==, IR_TC);
    wr(qts, 0, IE, IR_TC);
    g_assert_cmphex(irq_latch(qts), ==, 1);
    wr(qts, 0, IR, 0xffffffff);
    g_assert_cmphex(irq_latch(qts), ==, 0);
    /* FDCAN2 lines are the latch bits 2 and 3 */
    setup(qts, 1, SLICE(1), LB_INTERNAL);
    wr(qts, 1, IE, IR_RF0N);
    wr(qts, 1, ILS, IR_RF0N);
    wr(qts, 1, ILE, 3);
    tx(qts, 1, STD(0x2), 0, 0);
    g_assert_cmphex(irq_latch(qts), ==, 8);

    /* a system reset lowers the lines */
    qtest_system_reset(qts);
    g_assert_cmphex(irq_latch(qts), ==, 0);
    g_assert_cmphex(rd(qts, 1, CCCR), ==, 1);
    g_assert_cmphex(rd(qts, 1, IR), ==, 0);
    qtest_quit(qts);
}

static void test_two_controllers(void)
{
    QTestState *qts = qtest_init(MACHINE
                                 "-object can-bus,id=canbus "
                                 "-machine canbus0=canbus,canbus1=canbus");

    setup(qts, 0, SLICE(0), 0);
    setup(qts, 1, SLICE(1), 0);

    tx(qts, 0, STD(0x123), 0, 0xdeadbeef);
    g_assert_cmpuint(rxf_fill(qts, 1, 0), ==, 1);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 0);
    g_assert_cmphex(mrd(qts, rxf_addr(1, 0, 0)), ==, STD(0x123));
    g_assert_cmphex(mrd(qts, rxf_addr(1, 0, 0) + 8), ==, 0xdeadbeef);
    g_assert_cmpuint(R1_DLC(mrd(qts, rxf_addr(1, 0, 0) + 4)), ==, 4);
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 0)), ==, 0);

    /* the other way */
    tx(qts, 1, EXT(0x1234), 0, 0x55);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 1);
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 0)), ==, EXT(0x1234));

    /* a node in INIT does not receive */
    wr(qts, 1, CCCR, rd(qts, 1, CCCR) | CCCR_INIT);
    tx(qts, 0, STD(0x124), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 1, 0), ==, 1);
    g_assert_cmphex(rd(qts, 0, TXBTO), ==, 1);
    wr(qts, 1, CCCR, rd(qts, 1, CCCR) & ~CCCR_INIT);

    /* external loopback: the bus and the sender receive */
    setup(qts, 0, SLICE(0), LB_EXTERNAL);
    tx(qts, 0, STD(0x125), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 1);
    g_assert_cmpuint(rxf_fill(qts, 1, 0), ==, 2);

    /* internal loopback: the frame stays inside FDCAN1 */
    setup(qts, 0, SLICE(0), LB_INTERNAL);
    tx(qts, 0, STD(0x126), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 1);
    g_assert_cmpuint(rxf_fill(qts, 1, 0), ==, 2);
    /* and FDCAN1 does not listen to the bus */
    tx(qts, 1, STD(0x127), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 1);
    qtest_quit(qts);
}

static void test_fd_gating(void)
{
    QTestState *qts = qtest_init(MACHINE
                                 "-object can-bus,id=canbus "
                                 "-machine canbus0=canbus,canbus1=canbus");
    uint32_t r1, rx, txb = SLICE(0) + L_TXB;
    unsigned i;
    int c;

    for (c = 0; c < 2; c++) {
        setup(qts, c, SLICE(c), 0);
        config_begin(qts, c);
        /* 64-byte data fields, two-element FIFO 0 */
        wr(qts, c, RXESC, 7);
        wr(qts, c, TXESC, 7);
        wr(qts, c, RXF0C, (SLICE(c) + L_RXF0) | (2 << 16));
        wr(qts, c, TXBC, (SLICE(c) + L_TXB) | (1 << 16));
        wr(qts, c, CCCR, rd(qts, c, CCCR) | CCCR_FDOE | CCCR_BRSE);
        config_end(qts, c);
    }
    mwr(qts, txb, STD(0x7ff));
    mwr(qts, txb + 4, T1_FDF | T1_BRS | T1_DLC(15));
    for (i = 0; i < 16; i++) {
        mwr(qts, txb + 8 + i * 4, 0x03020100 + i * 0x04040404);
    }

    wr(qts, 0, TXBAR, 1);
    rx = SLICE(1) + L_RXF0;
    r1 = mrd(qts, rx + 4);
    g_assert_cmphex(r1 & (T1_FDF | T1_BRS | 0xf0000), ==,
                    T1_FDF | T1_BRS | T1_DLC(15));
    g_assert_cmphex(mrd(qts, rx + 8 + 60), ==, 0x3f3e3d3c);
    /* PSR: REDL and RBRS, cleared by the read */
    g_assert_cmphex(rd(qts, 1, PSR) & 0x3800, ==, 0x3000);
    g_assert_cmphex(rd(qts, 1, PSR) & 0x3800, ==, 0);
    wr(qts, 1, RXF0A, 0);

    /* without BRSE the frame is sent without bit rate switch */
    config_begin(qts, 0);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_BRSE);
    config_end(qts, 0);
    wr(qts, 0, TXBAR, 1);
    rx = SLICE(1) + L_RXF0 + 72;
    r1 = mrd(qts, rx + 4);
    g_assert_cmphex(r1 & (T1_FDF | T1_BRS | 0xf0000), ==,
                    T1_FDF | T1_DLC(15));
    wr(qts, 1, RXF0A, 1);

    /* without FDOE FDF is ignored: classic frame of 8 bytes */
    config_begin(qts, 0);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) & ~CCCR_FDOE);
    config_end(qts, 0);
    wr(qts, 0, TXBAR, 1);
    rx = SLICE(1) + L_RXF0;
    r1 = mrd(qts, rx + 4);
    g_assert_cmphex(r1 & (T1_FDF | T1_BRS | 0xf0000), ==, T1_DLC(8));
    g_assert_cmphex(mrd(qts, rx + 12), ==, 0x07060504);
    g_assert_cmpuint(rxf_fill(qts, 1, 0), ==, 1);

    /* a classic receiver drops FD frames */
    config_begin(qts, 0);
    wr(qts, 0, CCCR, rd(qts, 0, CCCR) | CCCR_FDOE);
    config_end(qts, 0);
    config_begin(qts, 1);
    wr(qts, 1, CCCR, rd(qts, 1, CCCR) & ~CCCR_FDOE);
    config_end(qts, 1);
    rd(qts, 1, PSR);
    wr(qts, 0, TXBAR, 1);
    g_assert_cmpuint(rxf_fill(qts, 1, 0), ==, 0);
    g_assert_cmphex(rd(qts, 0, TXBTO), ==, 1);
    /* ... with a form error */
    g_assert_cmphex(rd(qts, 1, PSR) & 7, ==, 2);
    qtest_quit(qts);
}

static void test_timestamp(void)
{
    QTestState *qts = qtest_init(MACHINE);

    setup(qts, 0, 0, LB_INTERNAL);
    g_assert_cmphex(rd(qts, 0, TSCV), ==, 0);
    config_begin(qts, 0);
    /* 10 time quanta of one 100 ns kernel clock tick: 1 us per bit */
    wr(qts, 0, NBTP, (6 << 8) | 1);
    wr(qts, 0, TSCC, 1);
    config_end(qts, 0);
    qtest_clock_step(qts, 5000);
    g_assert_cmphex(rd(qts, 0, TSCV), ==, 5);
    tx(qts, 0, STD(1), 0, 0);
    g_assert_cmphex(mrd(qts, rxf_addr(0, 0, 0) + 4) & 0xffff, ==, 5);
    /* prescaler TCP = 1: one count per two bit times */
    config_begin(qts, 0);
    wr(qts, 0, TSCC, 1 | (1 << 16));
    config_end(qts, 0);
    qtest_clock_step(qts, 6000);
    g_assert_cmphex(rd(qts, 0, TSCV), ==, 3);
    /* a write clears the counter */
    wr(qts, 0, TSCV, 0);
    g_assert_cmphex(rd(qts, 0, TSCV), ==, 0);
    qtest_clock_step(qts, 2000);
    g_assert_cmphex(rd(qts, 0, TSCV), ==, 1);
    qtest_quit(qts);
}

static void test_mram_offset(void)
{
    QTestState *qts = qtest_init(MACHINE
                                 "-machine fdcan2-mram-offset=0x1400");

    /* FDCAN2 counts its addresses from 0x1400 of the shared RAM */
    setup(qts, 1, 0, LB_INTERNAL);
    tx_elem(qts, 1, 0x1400, 0, STD(0x42), T1_DLC(4), 0xabcd, 0);
    wr(qts, 1, TXBAR, 1);
    g_assert_cmpuint(rxf_fill(qts, 1, 0), ==, 1);
    g_assert_cmphex(mrd(qts, 0x1400 + L_RXF0), ==, STD(0x42));
    g_assert_cmphex(mrd(qts, 0x1400 + L_RXF0 + 8), ==, 0xabcd);
    g_assert_cmphex(mrd(qts, L_RXF0), ==, 0);
    /* the end of the shared RAM is the end of the FDCAN2 window */
    config_begin(qts, 1);
    wr(qts, 1, RXF0C, 0x1400 | (1 << 16));
    config_end(qts, 1);
    wr(qts, 1, TXBAR, 1);
    g_assert_true(rd(qts, 1, IR) & IR_MRAF);
    qtest_quit(qts);
}

static void test_mram_offset_invalid(void)
{
    const char *qemu = qtest_qemu_binary(NULL);
    const char *argv[] = { qemu, "-M", "stm32mp1-fdcan-test,"
                           "fdcan2-mram-offset=0x2800", "-display", "none",
                           "-accel", "qtest", "-S", NULL };
    g_autofree char *out = NULL;
    g_autofree char *err = NULL;
    g_autoptr(GError) error = NULL;
    int status;

    g_assert_true(g_spawn_sync(NULL, (char **)argv, NULL, G_SPAWN_DEFAULT,
                               NULL, NULL, &out, &err, &status, &error));
    g_assert_no_error(error);
    g_assert_false(g_spawn_check_exit_status(status, NULL));
    g_assert_nonnull(strstr(err, "'mram-offset' 0x2800 is outside"));
}

typedef struct FdcanMigration {
    QTestState *src;
    QTestState *dst;
    char *tmpdir;
    char *sock;
} FdcanMigration;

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

static void test_migration(void)
{
    QTestState *src = qtest_init(MACHINE);
    QTestState *dst;
    GError *gerr = NULL;
    g_autofree char *tmpdir = g_dir_make_tmp("stm32-fdcan-mig-XXXXXX",
                                             &gerr);
    g_autofree char *sock = NULL;
    g_autofree char *uri = NULL;

    g_assert_no_error(gerr);
    sock = g_build_filename(tmpdir, "mig.sock", NULL);
    uri = g_strdup_printf("unix:%s", sock);

    setup(src, 0, 0, LB_INTERNAL);
    wr(src, 0, IE, IR_RF0N);
    wr(src, 0, ILE, 1);
    tx(src, 0, STD(0x77), T1_EFC | T1_MM(9), 0x1234);
    wr(src, 0, CCCR, rd(src, 0, CCCR) | CCCR_INIT);
    tx_elem(src, 0, 0, 4, STD(0x78), T1_EFC | T1_MM(10) | T1_DLC(1), 5, 0);
    wr(src, 0, TXBAR, 1 << 4);
    g_assert_cmphex(irq_latch(src), ==, 1);

    dst = qtest_initf(MACHINE "-incoming %s", uri);
    qtest_qmp_assert_success(src, "{ 'execute': 'migrate', "
                             "'arguments': { 'uri': %s } }", uri);
    qtest_qmp_eventwait(src, "STOP");
    qtest_qmp_eventwait(dst, "RESUME");
    wait_migration(src);

    g_assert_cmphex(rd(dst, 0, RXF0S), ==, 1 | (1 << 16));
    g_assert_cmphex(mrd(dst, L_RXF0 + 8), ==, 0x1234);
    g_assert_cmphex(rd(dst, 0, TXBRP), ==, 1 << 4);
    g_assert_cmphex(rd(dst, 0, TXFQS), ==, 3 | (4 << 8) | (5 << 16));
    g_assert_cmphex(rd(dst, 0, IR) & IR_RF0N, ==, IR_RF0N);
    /* the pending interrupt is raised again on the destination */
    g_assert_cmphex(irq_latch(dst), ==, 1);
    /* the pending FIFO request goes out on the destination */
    wr(dst, 0, CCCR, rd(dst, 0, CCCR) & ~CCCR_INIT);
    g_assert_cmphex(rd(dst, 0, TXBRP), ==, 0);
    g_assert_cmphex(rd(dst, 0, RXF0S) & 0x7f, ==, 2);
    g_assert_cmphex(rd(dst, 0, TXEFS) & 0x3f, ==, 2);
    g_assert_cmphex(mrd(dst, L_TXEF + 12) >> 24, ==, 10);
    g_assert_cmphex(irq_latch(dst), ==, 1);

    qtest_quit(src);
    qtest_quit(dst);
    unlink(sock);
    g_rmdir(tmpdir);
}

static void test_unrealize(void)
{
    QTestState *qts = qtest_init(MACHINE
                                 "-object can-bus,id=canbus "
                                 "-machine canbus0=canbus,canbus1=canbus");
    QDict *rsp;

    setup(qts, 0, SLICE(0), 0);
    setup(qts, 1, SLICE(1), 0);
    wr(qts, 0, IE, IR_RF0N);
    wr(qts, 0, ILE, 1);
    tx(qts, 1, STD(0x10), 0, 0);
    g_assert_cmphex(irq_latch(qts), ==, 1);

    qtest_qmp_assert_success(qts,
        "{ 'execute': 'qom-set', 'arguments': { 'path': '/machine/fdcan1',"
        " 'property': 'realized', 'value': false } }");
    rsp = qtest_qmp(qts,
        "{ 'execute': 'qom-get', 'arguments': { 'path': '/machine/fdcan1',"
        " 'property': 'realized' } }");
    g_assert_true(qdict_haskey(rsp, "return"));
    g_assert_false(qdict_get_bool(rsp, "return"));
    qobject_unref(rsp);
    g_assert_cmphex(irq_latch(qts), ==, 0);

    /* FDCAN1 left the bus and ignores writes */
    tx(qts, 1, STD(0x11), 0, 0);
    g_assert_cmpuint(rxf_fill(qts, 0, 0), ==, 1);
    wr(qts, 0, TXBAR, 1);
    g_assert_cmphex(rd(qts, 0, TXBRP), ==, 0);
    g_assert_cmphex(irq_latch(qts), ==, 0);
    qtest_quit(qts);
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
    g_assert_null(strstr(out, "stm32mp1-fdcan-test"));
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);

    qtest_add_func("/stm32-fdcan/machine-hidden-from-help",
                   test_machine_hidden_from_help);
    qtest_add_func("/stm32-fdcan/reset-values", test_reset_values);
    qtest_add_func("/stm32-fdcan/reset-values-core", test_reset_values_core);
    qtest_add_func("/stm32-fdcan/init-cce", test_init_cce);
    qtest_add_func("/stm32-fdcan/filters", test_filters);
    qtest_add_func("/stm32-fdcan/rx-fifos", test_rx_fifos);
    qtest_add_func("/stm32-fdcan/rx-buffers", test_rx_buffers);
    qtest_add_func("/stm32-fdcan/tx-buffers", test_tx_buffers);
    qtest_add_func("/stm32-fdcan/tx-event-fifo", test_tx_event_fifo);
    qtest_add_func("/stm32-fdcan/tx-event-formats", test_tx_event_formats);
    qtest_add_func("/stm32-fdcan/tx-cancel", test_tx_cancel);
    qtest_add_func("/stm32-fdcan/virtual-ack", test_virtual_ack);
    qtest_add_func("/stm32-fdcan/irq-lines", test_irq_lines);
    qtest_add_func("/stm32-fdcan/two-controllers", test_two_controllers);
    qtest_add_func("/stm32-fdcan/fd-gating", test_fd_gating);
    qtest_add_func("/stm32-fdcan/timestamp", test_timestamp);
    qtest_add_func("/stm32-fdcan/mram-offset", test_mram_offset);
    qtest_add_func("/stm32-fdcan/mram-offset-invalid",
                   test_mram_offset_invalid);
    qtest_add_func("/stm32-fdcan/migration", test_migration);
    qtest_add_func("/stm32-fdcan/unrealize", test_unrealize);

    return g_test_run();
}
