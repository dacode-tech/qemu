/*
 * Bosch M_CAN (release 3.2.1) CAN FD controller
 *
 * The behaviour was checked against the Bosch M_CAN User's Manual,
 * revision 3.3.1 (11.03.2023), restricted to the features of core
 * release 3.2.1 (CREL 0x32141218, as reported by the STM32MP157 SVD):
 * the 3.3 additions (CCCR.WMM/UTSU, the TSU interface, TEST.SVAL/PVAL)
 * are not modelled.  The STM32MP15 SVD, RM0436 and the behaviour the
 * Linux m_can driver expects were also used.  No code was copied from
 * other emulators.
 *
 * Modelled: the INIT/CCE configuration handshake, acceptance filtering
 * (standard and extended, range, dual, classic, XIDAM, high priority
 * messages), Rx FIFO 0/1 in blocking and overwrite mode, dedicated Rx
 * buffers, dedicated Tx buffers with a Tx FIFO or queue, the Tx event
 * FIFO, internal and external loopback, the two interrupt lines and the
 * timestamp counter.
 *
 * A transmission completes at once and is acknowledged even when no
 * other node is on the bus.  Bit timing registers are stored only.
 * Error counters, bus-off, the RAM watchdog, the timeout counter,
 * protocol exception handling, debug messages, the timestamp
 * wrap-around interrupt (IR.TSW) and the external timestamp are not
 * modelled; IR.BEC/BEU (bits 20/21, Message RAM ECC) are never set.
 *
 * Deviations from the manual:
 * - registers accept 32-bit accesses only (the manual also allows 8 and
 *   16-bit accesses; the STM32MP15 SVD declares 32-bit registers);
 * - a clock stop request (CCCR.CSR) completes the pending transmissions
 *   it can and then acknowledges at once;
 * - IR/IE/ILS keep the manual's 30-bit layout, including BEC/BEU, which
 *   the STM32MP15 SVD marks reserved in IR.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/bitops.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qapi/error.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/registerfields.h"
#include "hw/core/sysbus.h"
#include "hw/net/m_can.h"
#include "migration/vmstate.h"
#include "net/can_emu.h"
#include "system/address-spaces.h"
#include "system/memory.h"

REG32(CREL, 0x00)
REG32(ENDN, 0x04)
REG32(DBTP, 0x0c)
REG32(TEST, 0x10)
    FIELD(TEST, LBCK, 4, 1)
    FIELD(TEST, RX, 7, 1)
REG32(RWD, 0x14)
REG32(CCCR, 0x18)
    FIELD(CCCR, INIT, 0, 1)
    FIELD(CCCR, CCE, 1, 1)
    FIELD(CCCR, ASM, 2, 1)
    FIELD(CCCR, CSA, 3, 1)
    FIELD(CCCR, CSR, 4, 1)
    FIELD(CCCR, MON, 5, 1)
    FIELD(CCCR, DAR, 6, 1)
    FIELD(CCCR, TEST, 7, 1)
    FIELD(CCCR, FDOE, 8, 1)
    FIELD(CCCR, BRSE, 9, 1)
REG32(NBTP, 0x1c)
    FIELD(NBTP, NTSEG2, 0, 7)
    FIELD(NBTP, NTSEG1, 8, 8)
    FIELD(NBTP, NBRP, 16, 9)
REG32(TSCC, 0x20)
    FIELD(TSCC, TSS, 0, 2)
    FIELD(TSCC, TCP, 16, 4)
REG32(TSCV, 0x24)
REG32(TOCC, 0x28)
REG32(TOCV, 0x2c)
REG32(ECR, 0x40)
REG32(PSR, 0x44)
    FIELD(PSR, LEC, 0, 3)
    FIELD(PSR, ACT, 3, 2)
    FIELD(PSR, DLEC, 8, 3)
    FIELD(PSR, RESI, 11, 1)
    FIELD(PSR, RBRS, 12, 1)
    FIELD(PSR, RFDF, 13, 1)
    FIELD(PSR, PXE, 14, 1)
REG32(TDCR, 0x48)
REG32(IR, 0x50)
REG32(IE, 0x54)
REG32(ILS, 0x58)
REG32(ILE, 0x5c)
REG32(GFC, 0x80)
    FIELD(GFC, RRFE, 0, 1)
    FIELD(GFC, RRFS, 1, 1)
    FIELD(GFC, ANFE, 2, 2)
    FIELD(GFC, ANFS, 4, 2)
REG32(SIDFC, 0x84)
    FIELD(SIDFC, LSS, 16, 8)
REG32(XIDFC, 0x88)
    FIELD(XIDFC, LSE, 16, 7)
REG32(XIDAM, 0x90)
REG32(HPMS, 0x94)
REG32(NDAT1, 0x98)
REG32(NDAT2, 0x9c)
REG32(RXF0C, 0xa0)
REG32(RXF0S, 0xa4)
REG32(RXF0A, 0xa8)
REG32(RXBC, 0xac)
REG32(RXF1C, 0xb0)
REG32(RXF1S, 0xb4)
REG32(RXF1A, 0xb8)
REG32(RXESC, 0xbc)
    FIELD(RXESC, F0DS, 0, 3)
    FIELD(RXESC, F1DS, 4, 3)
    FIELD(RXESC, RBDS, 8, 3)
REG32(TXBC, 0xc0)
    FIELD(TXBC, NDTB, 16, 6)
    FIELD(TXBC, TFQS, 24, 6)
    FIELD(TXBC, TFQM, 30, 1)
REG32(TXFQS, 0xc4)
    FIELD(TXFQS, TFFL, 0, 6)
    FIELD(TXFQS, TFGI, 8, 5)
    FIELD(TXFQS, TFQPI, 16, 5)
    FIELD(TXFQS, TFQF, 21, 1)
REG32(TXESC, 0xc8)
    FIELD(TXESC, TBDS, 0, 3)
REG32(TXBRP, 0xcc)
REG32(TXBAR, 0xd0)
REG32(TXBCR, 0xd4)
REG32(TXBTO, 0xd8)
REG32(TXBCF, 0xdc)
REG32(TXBTIE, 0xe0)
REG32(TXBCIE, 0xe4)
REG32(TXEFC, 0xf0)
    FIELD(TXEFC, EFS, 16, 6)
    FIELD(TXEFC, EFWM, 24, 6)
REG32(TXEFS, 0xf4)
    FIELD(TXEFS, EFFL, 0, 6)
    FIELD(TXEFS, EFGI, 8, 5)
    FIELD(TXEFS, EFPI, 16, 5)
    FIELD(TXEFS, EFF, 24, 1)
    FIELD(TXEFS, TEFL, 25, 1)
REG32(TXEFA, 0xf8)

/* Rx FIFO n configuration, status and acknowledge (RXFnC/RXFnS/RXFnA) */
    FIELD(RXFC, FS, 16, 7)
    FIELD(RXFC, FWM, 24, 7)
    FIELD(RXFC, FOM, 31, 1)
    FIELD(RXFS, FFL, 0, 7)
    FIELD(RXFS, FGI, 8, 6)
    FIELD(RXFS, FPI, 16, 6)
    FIELD(RXFS, FF, 24, 1)
    FIELD(RXFS, RFL, 25, 1)

/* PSR.LEC/DLEC codes */
#define PSR_LEC_NONE        0
#define PSR_LEC_FORM        2
#define PSR_LEC_NO_CHANGE   7

/* Message RAM start addresses: word address in bits [15:2] */
#define M_CAN_SA_MASK       0xfffcU

/* NBTP reset value of the Bosch manual (500 kbit/s at 8 MHz) */
#define M_CAN_NBTP_RESET    0x06000a03U

/* M_CAN 3.2.1 core release, endianness test value */
#define M_CAN_CREL          0x32141218U
#define M_CAN_ENDN          0x87654321U

/* Interrupt register bits */
#define IR_RF0N             BIT(0)
#define IR_RF0W             BIT(1)
#define IR_RF0F             BIT(2)
#define IR_RF0L             BIT(3)
#define IR_HPM              BIT(8)
#define IR_TC               BIT(9)
#define IR_TCF              BIT(10)
#define IR_TFE              BIT(11)
#define IR_TEFN             BIT(12)
#define IR_TEFW             BIT(13)
#define IR_TEFF             BIT(14)
#define IR_TEFL             BIT(15)
#define IR_MRAF             BIT(17)
#define IR_DRX              BIT(19)
#define IR_ARA              BIT(29)
#define IR_MASK             0x3fffffffU
/* RF1x flags are the RF0x flags shifted by 4 */
#define IR_RFN_SHIFT(n)     ((n) * 4)

/* CCCR bits writable only while INIT and CCE are set */
#define CCCR_PROT_MASK      0x0000f3e4U
/* ... of which ASM, MON and TEST may be cleared at any time */
#define CCCR_CLEAR_MASK     0x000000a4U
#define CCCR_INIT           R_CCCR_INIT_MASK
#define CCCR_CCE            R_CCCR_CCE_MASK

/* Element header bits (Rx/Tx buffer, Tx event) */
#define ELEM_ESI            BIT(31)
#define ELEM_XTD            BIT(30)
#define ELEM_RTR            BIT(29)
#define ELEM_ID_EXT_MASK    0x1fffffffU
#define ELEM_ID_STD_SHIFT   18
#define ELEM1_ANMF          BIT(31)
#define ELEM1_FIDX_SHIFT    24
#define ELEM1_MM_MASK       0xff000000U
#define ELEM1_EFC           BIT(23)
#define ELEM1_ET_TX         (1U << 22)
#define ELEM1_ET_TX_CANCEL  (2U << 22)
#define ELEM1_FDF           BIT(21)
#define ELEM1_BRS           BIT(20)
#define ELEM1_DLC_SHIFT     16

/* Filter element configuration (SFEC/EFEC) */
enum {
    FEC_DISABLE = 0,
    FEC_FIFO0 = 1,
    FEC_FIFO1 = 2,
    FEC_REJECT = 3,
    FEC_PRIO = 4,
    FEC_PRIO_FIFO0 = 5,
    FEC_PRIO_FIFO1 = 6,
    FEC_BUFFER = 7,
};

/* Filter types (SFT/EFT) */
enum {
    FT_RANGE = 0,
    FT_DUAL = 1,
    FT_CLASSIC = 2,
    FT_RANGE_NO_XIDAM = 3,
};

typedef enum MCanRxAction {
    M_CAN_RX_REJECT,
    M_CAN_RX_FIFO0,
    M_CAN_RX_FIFO1,
    M_CAN_RX_BUFFER,
    M_CAN_RX_PRIO_ONLY,
} MCanRxAction;

typedef struct MCanFilterResult {
    MCanRxAction action;
    bool matched;
    bool hpm;
    uint32_t fidx;
    uint32_t buffer;
} MCanFilterResult;

/* Data field size codes of RXESC/TXESC in bytes */
static const uint8_t m_can_ds_bytes[8] = { 8, 12, 16, 20, 24, 32, 48, 64 };

static bool m_can_test_mode(const MCanState *s)
{
    return FIELD_EX32(s->regs[R_CCCR], CCCR, TEST);
}

static bool m_can_lbck(const MCanState *s)
{
    return m_can_test_mode(s) && FIELD_EX32(s->regs[R_TEST], TEST, LBCK);
}

static bool m_can_mon(const MCanState *s)
{
    return FIELD_EX32(s->regs[R_CCCR], CCCR, MON);
}

static void m_can_update_irq(MCanState *s)
{
    uint32_t pending = s->regs[R_IR] & s->regs[R_IE];
    uint32_t ils = s->regs[R_ILS];
    uint32_t ile = s->regs[R_ILE];

    qemu_set_irq(s->irq[0], (ile & 1) && (pending & ~ils));
    qemu_set_irq(s->irq[1], (ile & 2) && (pending & ils));
}

static void m_can_mram_fail(MCanState *s, const char *what, uint32_t addr)
{
    qemu_log_mask(LOG_GUEST_ERROR,
                  "%s: message RAM %s failed at 0x%" PRIx32 "\n",
                  object_get_canonical_path_component(OBJECT(s)), what,
                  addr);
    s->regs[R_IR] |= IR_MRAF;
}

/* Read @len bytes at message RAM address @addr; zero-fill on error */
static bool m_can_mram_read(MCanState *s, uint32_t addr, void *buf,
                            unsigned len)
{
    MemTxResult r = MEMTX_DECODE_ERROR;

    if (s->mram_as) {
        r = address_space_read(s->mram_as, addr,
                               MEMTXATTRS_UNSPECIFIED, buf, len);
    }
    if (r != MEMTX_OK) {
        memset(buf, 0, len);
        m_can_mram_fail(s, "read", addr);
        return false;
    }
    return true;
}

static bool m_can_mram_write(MCanState *s, uint32_t addr, const void *buf,
                             unsigned len)
{
    MemTxResult r = MEMTX_DECODE_ERROR;

    if (s->mram_as) {
        r = address_space_write(s->mram_as, addr,
                                MEMTXATTRS_UNSPECIFIED, buf, len);
    }
    if (r != MEMTX_OK) {
        m_can_mram_fail(s, "write", addr);
        return false;
    }
    return true;
}

static bool m_can_mram_ldl(MCanState *s, uint32_t addr, uint32_t *val)
{
    uint8_t buf[4];
    bool ok = m_can_mram_read(s, addr, buf, sizeof(buf));

    *val = ldl_le_p(buf);
    return ok;
}

/* Write a two-word element header and @len data bytes (word padded) */
static bool m_can_mram_store_elem(MCanState *s, uint32_t addr,
                                  unsigned ds_bytes, uint32_t w0,
                                  uint32_t w1, const uint8_t *data,
                                  unsigned len)
{
    uint8_t buf[8 + 64] = { 0 };
    unsigned n = MIN(len, ds_bytes);

    stl_le_p(buf, w0);
    stl_le_p(buf + 4, w1);
    if (n) {
        memcpy(buf + 8, data, n);
    }
    return m_can_mram_write(s, addr, buf, 8 + ROUND_UP(n, 4));
}

/* Timestamp counter, counted in nominal bit times from the kernel clock */
static uint16_t m_can_tsc(const MCanState *s)
{
    uint32_t tscc = s->regs[R_TSCC];
    uint32_t nbtp = s->regs[R_NBTP];
    uint64_t ticks, period_ns;
    int64_t elapsed;

    if (FIELD_EX32(tscc, TSCC, TSS) != 1) {
        /* 00 and 11 hold the counter at 0; external (10) is not modelled */
        return 0;
    }
    ticks = (uint64_t)(FIELD_EX32(nbtp, NBTP, NBRP) + 1) *
            (FIELD_EX32(nbtp, NBTP, NTSEG1) +
             FIELD_EX32(nbtp, NBTP, NTSEG2) + 3) *
            (FIELD_EX32(tscc, TSCC, TCP) + 1);
    period_ns = clock_ticks_to_ns(s->kclk, ticks);
    if (!period_ns) {
        /* no kernel clock: the counter does not run */
        return 0;
    }
    elapsed = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) - s->tsc_base_ns;
    if (elapsed < 0) {
        return 0;
    }
    return ((uint64_t)elapsed / period_ns) & 0xffff;
}

static void m_can_tsc_restart(MCanState *s)
{
    s->tsc_base_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
}

/* ---- Receive ---------------------------------------------------------- */

/* A frame went through: clear LEC, or DLEC after an FD data phase */
static void m_can_psr_frame_ok(MCanState *s, bool fd_brs)
{
    if (fd_brs) {
        s->regs[R_PSR] = FIELD_DP32(s->regs[R_PSR], PSR, DLEC,
                                    PSR_LEC_NONE);
    } else {
        s->regs[R_PSR] = FIELD_DP32(s->regs[R_PSR], PSR, LEC, PSR_LEC_NONE);
    }
}

/* Store into Rx FIFO @n; return the put index or -1 if not stored */
static int m_can_rx_fifo_store(MCanState *s, unsigned n, uint32_t r0,
                               uint32_t r1, const uint8_t *data,
                               unsigned len)
{
    unsigned c = n ? R_RXF1C : R_RXF0C;
    unsigned st = c + 1;
    uint32_t cfg = s->regs[c];
    uint32_t stat = s->regs[st];
    unsigned size = MIN(FIELD_EX32(cfg, RXFC, FS), 64);
    unsigned wm = FIELD_EX32(cfg, RXFC, FWM);
    unsigned ds = m_can_ds_bytes[n ? FIELD_EX32(s->regs[R_RXESC], RXESC, F1DS)
                                   : FIELD_EX32(s->regs[R_RXESC], RXESC,
                                                F0DS)];
    unsigned fill = FIELD_EX32(stat, RXFS, FFL);
    unsigned gi = FIELD_EX32(stat, RXFS, FGI);
    unsigned pi = FIELD_EX32(stat, RXFS, FPI);
    unsigned shift = IR_RFN_SHIFT(n);
    bool overwrite = false;
    uint32_t addr;
    int idx;

    if (!size) {
        /* no FIFO configured: the message is discarded */
        return -1;
    }
    if (gi >= size || pi >= size || fill > size) {
        gi = pi = fill = 0;
    }
    if (fill == size) {
        if (!FIELD_EX32(cfg, RXFC, FOM)) {
            stat = FIELD_DP32(stat, RXFS, RFL, 1);
            s->regs[st] = stat;
            s->regs[R_IR] |= IR_RF0L << shift;
            return -1;
        }
        /* overwrite mode: replace the oldest element */
        overwrite = true;
    }
    addr = (cfg & M_CAN_SA_MASK) + pi * (8 + ds);
    m_can_mram_store_elem(s, addr, ds, r0, r1, data, len);
    idx = pi;
    pi = (pi + 1) % size;
    if (overwrite) {
        gi = (gi + 1) % size;
    } else {
        fill++;
    }
    s->regs[R_IR] |= IR_RF0N << shift;
    if (fill == size) {
        s->regs[R_IR] |= IR_RF0F << shift;
    }
    if (!overwrite && wm && wm <= 64 && fill == wm) {
        s->regs[R_IR] |= IR_RF0W << shift;
    }
    stat = FIELD_DP32(stat, RXFS, FFL, fill);
    stat = FIELD_DP32(stat, RXFS, FGI, gi);
    stat = FIELD_DP32(stat, RXFS, FPI, pi);
    stat = FIELD_DP32(stat, RXFS, FF, fill == size);
    s->regs[st] = stat;
    return idx;
}

static void m_can_rx_fifo_ack(MCanState *s, unsigned n, uint32_t ai)
{
    unsigned c = n ? R_RXF1C : R_RXF0C;
    unsigned st = c + 1;
    uint32_t stat = s->regs[st];
    unsigned size = MIN(FIELD_EX32(s->regs[c], RXFC, FS), 64);
    unsigned fill = FIELD_EX32(stat, RXFS, FFL);
    unsigned gi = FIELD_EX32(stat, RXFS, FGI);
    unsigned count;

    ai &= 0x3f;
    if (!size || !fill || ai >= size || gi >= size || fill > size) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: Rx FIFO %u acknowledge %u with nothing to "
                      "acknowledge\n",
                      object_get_canonical_path_component(OBJECT(s)), n, ai);
        return;
    }
    count = (ai + size - gi) % size + 1;
    if (count > fill) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: Rx FIFO %u acknowledge index %u beyond the fill "
                      "level\n",
                      object_get_canonical_path_component(OBJECT(s)), n, ai);
        return;
    }
    stat = FIELD_DP32(stat, RXFS, FGI, (ai + 1) % size);
    stat = FIELD_DP32(stat, RXFS, FFL, fill - count);
    stat = FIELD_DP32(stat, RXFS, FF, 0);
    s->regs[st] = stat;
}

static bool m_can_std_filter_match(uint32_t sft, uint32_t id, uint32_t id1,
                                   uint32_t id2)
{
    switch (sft) {
    case FT_RANGE:
        return id1 <= id && id <= id2;
    case FT_DUAL:
        return id == id1 || id == id2;
    case FT_CLASSIC:
        return (id & id2) == (id1 & id2);
    default:
        return false;
    }
}

static bool m_can_rx_buffer_locked(const MCanState *s, unsigned buffer)
{
    unsigned ndat = buffer < 32 ? R_NDAT1 : R_NDAT2;

    return s->regs[ndat] & BIT(buffer % 32);
}

/*
 * Apply an element configuration whose ID matched; true ends the scan.
 * An element for an Rx buffer whose New Data flag is still set does not
 * match, and filtering continues with the next element.
 */
static bool m_can_filter_apply(MCanState *s, uint32_t fec, uint32_t id2,
                               uint32_t fidx, MCanFilterResult *res)
{
    if (fec == FEC_BUFFER && !((id2 >> 9) & 3) &&
        m_can_rx_buffer_locked(s, id2 & 0x3f)) {
        return false;
    }
    res->matched = true;
    res->fidx = fidx;
    switch (fec) {
    case FEC_FIFO0:
    case FEC_PRIO_FIFO0:
        res->action = M_CAN_RX_FIFO0;
        break;
    case FEC_FIFO1:
    case FEC_PRIO_FIFO1:
        res->action = M_CAN_RX_FIFO1;
        break;
    case FEC_PRIO:
        res->action = M_CAN_RX_PRIO_ONLY;
        break;
    case FEC_BUFFER:
        if ((id2 >> 9) & 3) {
            qemu_log_mask(LOG_UNIMP,
                          "%s: debug message filters are not implemented\n",
                          object_get_canonical_path_component(OBJECT(s)));
            res->action = M_CAN_RX_REJECT;
        } else {
            res->action = M_CAN_RX_BUFFER;
            res->buffer = id2 & 0x3f;
        }
        break;
    case FEC_REJECT:
    default:
        res->action = M_CAN_RX_REJECT;
        break;
    }
    res->hpm = fec >= FEC_PRIO && fec <= FEC_PRIO_FIFO1;
    return true;
}

static bool m_can_filter_std(MCanState *s, uint32_t id, MCanFilterResult *res)
{
    uint32_t sidfc = s->regs[R_SIDFC];
    uint32_t base = sidfc & M_CAN_SA_MASK;
    unsigned n = MIN(FIELD_EX32(sidfc, SIDFC, LSS), 128);
    unsigned i;

    for (i = 0; i < n; i++) {
        uint32_t w, sft, sfec, id1, id2;

        if (!m_can_mram_ldl(s, base + i * 4, &w)) {
            return false;
        }
        sft = w >> 30;
        sfec = (w >> 27) & 7;
        id1 = (w >> 16) & 0x7ff;
        id2 = w & 0x7ff;
        if (sfec == FEC_DISABLE) {
            continue;
        }
        if ((sfec == FEC_BUFFER ? id == id1 :
             m_can_std_filter_match(sft, id, id1, id2)) &&
            m_can_filter_apply(s, sfec, id2, i, res)) {
            return true;
        }
    }
    return true;
}

static bool m_can_filter_ext(MCanState *s, uint32_t id, MCanFilterResult *res)
{
    uint32_t xidfc = s->regs[R_XIDFC];
    uint32_t base = xidfc & M_CAN_SA_MASK;
    uint32_t masked = id & s->regs[R_XIDAM];
    unsigned n = MIN(FIELD_EX32(xidfc, XIDFC, LSE), 64);
    unsigned i;

    for (i = 0; i < n; i++) {
        uint32_t f0, f1, eft, efec, id1, id2;
        bool match;

        if (!m_can_mram_ldl(s, base + i * 8, &f0) ||
            !m_can_mram_ldl(s, base + i * 8 + 4, &f1)) {
            return false;
        }
        efec = f0 >> 29;
        id1 = f0 & ELEM_ID_EXT_MASK;
        eft = f1 >> 30;
        id2 = f1 & ELEM_ID_EXT_MASK;
        if (efec == FEC_DISABLE) {
            continue;
        }
        if (efec == FEC_BUFFER) {
            match = masked == id1;
        } else if (eft == FT_RANGE_NO_XIDAM) {
            match = id1 <= id && id <= id2;
        } else {
            match = m_can_std_filter_match(eft, masked, id1, id2);
        }
        if (match && m_can_filter_apply(s, efec, id2, i, res)) {
            return true;
        }
    }
    return true;
}

static void m_can_rx_frame(MCanState *s, const qemu_can_frame *frame)
{
    uint32_t cccr = s->regs[R_CCCR];
    uint32_t gfc = s->regs[R_GFC];
    bool fd = frame->flags & QEMU_CAN_FRMF_TYPE_FD;
    bool ext = frame->can_id & QEMU_CAN_EFF_FLAG;
    bool rtr = !fd && (frame->can_id & QEMU_CAN_RTR_FLAG);
    MCanFilterResult res = { .action = M_CAN_RX_REJECT };
    uint32_t id, r0, r1, dlc, anf;
    unsigned len;
    int idx = -1;

    if (frame->can_id & QEMU_CAN_ERR_FLAG) {
        return;
    }
    if (fd && !FIELD_EX32(cccr, CCCR, FDOE)) {
        /* a classic CAN node sees a form error and drops the frame */
        s->regs[R_PSR] = FIELD_DP32(s->regs[R_PSR], PSR, LEC, PSR_LEC_FORM);
        return;
    }
    m_can_psr_frame_ok(s, fd && (frame->flags & QEMU_CAN_FRMF_BRS));

    id = ext ? frame->can_id & QEMU_CAN_EFF_MASK
             : frame->can_id & QEMU_CAN_SFF_MASK;
    if (fd) {
        dlc = can_len2dlc(MIN(frame->can_dlc, 64));
        len = can_dlc2len(dlc);
        /* RBRS and RESI describe the last FD frame, set with RFDF */
        s->regs[R_PSR] = FIELD_DP32(s->regs[R_PSR], PSR, RFDF, 1);
        s->regs[R_PSR] = FIELD_DP32(s->regs[R_PSR], PSR, RBRS,
                                    !!(frame->flags & QEMU_CAN_FRMF_BRS));
        s->regs[R_PSR] = FIELD_DP32(s->regs[R_PSR], PSR, RESI,
                                    !!(frame->flags & QEMU_CAN_FRMF_ESI));
    } else {
        dlc = MIN(frame->can_dlc, 8);
        len = rtr ? 0 : dlc;
    }

    r0 = ext ? ELEM_XTD | id : id << ELEM_ID_STD_SHIFT;
    if (rtr) {
        r0 |= ELEM_RTR;
    }
    if (fd && (frame->flags & QEMU_CAN_FRMF_ESI)) {
        r0 |= ELEM_ESI;
    }
    r1 = (dlc << ELEM1_DLC_SHIFT) | m_can_tsc(s);
    if (fd) {
        r1 |= ELEM1_FDF;
        if (frame->flags & QEMU_CAN_FRMF_BRS) {
            r1 |= ELEM1_BRS;
        }
    }

    if (rtr && (ext ? FIELD_EX32(gfc, GFC, RRFE)
                    : FIELD_EX32(gfc, GFC, RRFS))) {
        return;
    }
    if (!(ext ? m_can_filter_ext(s, id, &res)
              : m_can_filter_std(s, id, &res))) {
        /* the filter list could not be read */
        return;
    }
    if (!res.matched) {
        anf = ext ? FIELD_EX32(gfc, GFC, ANFE) : FIELD_EX32(gfc, GFC, ANFS);
        res.action = anf == 0 ? M_CAN_RX_FIFO0 :
                     anf == 1 ? M_CAN_RX_FIFO1 : M_CAN_RX_REJECT;
        r1 |= ELEM1_ANMF;
    } else {
        r1 |= (res.fidx & 0x7f) << ELEM1_FIDX_SHIFT;
    }

    switch (res.action) {
    case M_CAN_RX_FIFO0:
    case M_CAN_RX_FIFO1:
        idx = m_can_rx_fifo_store(s, res.action == M_CAN_RX_FIFO1, r0, r1,
                                  frame->data, len);
        break;
    case M_CAN_RX_BUFFER: {
        unsigned ndat = res.buffer < 32 ? R_NDAT1 : R_NDAT2;
        unsigned ds = m_can_ds_bytes[FIELD_EX32(s->regs[R_RXESC], RXESC,
                                                RBDS)];
        uint32_t addr = (s->regs[R_RXBC] & M_CAN_SA_MASK) +
                        res.buffer * (8 + ds);

        if (m_can_mram_store_elem(s, addr, ds, r0, r1, frame->data, len)) {
            s->regs[ndat] |= BIT(res.buffer % 32);
            s->regs[R_IR] |= IR_DRX;
        }
        break;
    }
    case M_CAN_RX_PRIO_ONLY:
    case M_CAN_RX_REJECT:
        break;
    }

    if (res.hpm) {
        uint32_t msi;

        if (res.action == M_CAN_RX_PRIO_ONLY) {
            msi = 0;
        } else if (idx < 0) {
            msi = 1;
        } else {
            msi = res.action == M_CAN_RX_FIFO1 ? 3 : 2;
        }
        s->regs[R_HPMS] = (idx < 0 ? 0 : idx) | (msi << 6) |
                          ((res.fidx & 0x7f) << 8) | (ext ? BIT(15) : 0);
        s->regs[R_IR] |= IR_HPM;
    }
}

static bool m_can_bus_can_receive(CanBusClientState *client)
{
    MCanState *s = container_of(client, MCanState, bus_client);

    /* internal loopback (LBCK with MON) disconnects the Rx input */
    return !FIELD_EX32(s->regs[R_CCCR], CCCR, INIT) &&
           !(m_can_lbck(s) && m_can_mon(s));
}

static ssize_t m_can_bus_receive(CanBusClientState *client,
                                 const qemu_can_frame *frames,
                                 size_t frames_cnt)
{
    MCanState *s = container_of(client, MCanState, bus_client);
    size_t i;

    for (i = 0; i < frames_cnt; i++) {
        m_can_rx_frame(s, &frames[i]);
    }
    m_can_update_irq(s);
    return 1;
}

static CanBusClientInfo m_can_bus_client_info = {
    .can_receive = m_can_bus_can_receive,
    .receive = m_can_bus_receive,
};

/* ---- Transmit --------------------------------------------------------- */

static unsigned m_can_tx_ndtb(const MCanState *s)
{
    return MIN(FIELD_EX32(s->regs[R_TXBC], TXBC, NDTB), 32);
}

static unsigned m_can_tx_tfqs(const MCanState *s)
{
    return MIN(FIELD_EX32(s->regs[R_TXBC], TXBC, TFQS),
               32 - m_can_tx_ndtb(s));
}

static uint32_t m_can_tx_mask(unsigned first, unsigned count)
{
    if (!count) {
        return 0;
    }
    return MAKE_64BIT_MASK(first, count);
}

static uint32_t m_can_tx_cfg_mask(const MCanState *s)
{
    return m_can_tx_mask(0, m_can_tx_ndtb(s) + m_can_tx_tfqs(s));
}

static bool m_can_tx_fifo_mode(const MCanState *s)
{
    return !FIELD_EX32(s->regs[R_TXBC], TXBC, TFQM);
}

/* Buffers of the Tx FIFO or queue section */
static uint32_t m_can_tx_fq_mask(const MCanState *s)
{
    return m_can_tx_mask(m_can_tx_ndtb(s), m_can_tx_tfqs(s));
}

static unsigned m_can_tx_fifo_next(const MCanState *s, unsigned idx)
{
    unsigned ndtb = m_can_tx_ndtb(s);
    unsigned size = m_can_tx_tfqs(s);

    return ndtb + (idx - ndtb + 1) % size;
}

/* Keep the FIFO indices inside the section; move get to the oldest */
static void m_can_tx_fifo_sync(MCanState *s)
{
    unsigned ndtb = m_can_tx_ndtb(s);
    unsigned size = m_can_tx_tfqs(s);
    uint32_t pending = s->regs[R_TXBRP] & m_can_tx_fq_mask(s);
    unsigned i;

    if (!size) {
        s->tx_fifo_gi = s->tx_fifo_pi = 0;
        return;
    }
    if (s->tx_fifo_pi < ndtb || s->tx_fifo_pi >= ndtb + size) {
        s->tx_fifo_pi = ndtb;
    }
    if (s->tx_fifo_gi < ndtb || s->tx_fifo_gi >= ndtb + size) {
        s->tx_fifo_gi = s->tx_fifo_pi;
    }
    if (!pending) {
        s->tx_fifo_gi = s->tx_fifo_pi;
        return;
    }
    for (i = 0; i < size && !(pending & BIT(s->tx_fifo_gi)); i++) {
        s->tx_fifo_gi = m_can_tx_fifo_next(s, s->tx_fifo_gi);
    }
}

static uint32_t m_can_txfqs(MCanState *s)
{
    unsigned ndtb = m_can_tx_ndtb(s);
    unsigned size = m_can_tx_tfqs(s);
    uint32_t pending = s->regs[R_TXBRP] & m_can_tx_fq_mask(s);
    unsigned fill = ctpop32(pending);
    uint32_t v = 0;
    unsigned i;

    if (!size) {
        return 0;
    }
    if (m_can_tx_fifo_mode(s)) {
        /*
         * The free level is the distance from the put to the get index:
         * cancelling an element other than the oldest leaves both
         * unchanged.
         */
        m_can_tx_fifo_sync(s);
        if (pending) {
            fill = (s->tx_fifo_pi + size - s->tx_fifo_gi) % size;
            fill = fill ? fill : size;
        }
        v = FIELD_DP32(v, TXFQS, TFFL, size - fill);
        v = FIELD_DP32(v, TXFQS, TFGI, s->tx_fifo_gi);
        v = FIELD_DP32(v, TXFQS, TFQPI, s->tx_fifo_pi);
    } else {
        for (i = ndtb; i < ndtb + size && (pending & BIT(i)); i++) {
            continue;
        }
        v = FIELD_DP32(v, TXFQS, TFQPI, i < ndtb + size ? i : 0);
    }
    return FIELD_DP32(v, TXFQS, TFQF, fill == size);
}

static uint32_t m_can_tx_elem_bytes(const MCanState *s)
{
    return 8 + m_can_ds_bytes[FIELD_EX32(s->regs[R_TXESC], TXESC, TBDS)];
}

static uint32_t m_can_tx_elem_addr(const MCanState *s, unsigned idx)
{
    return (s->regs[R_TXBC] & M_CAN_SA_MASK) + idx * m_can_tx_elem_bytes(s);
}

/* Arbitration key of a Tx element header: lower wins */
static uint32_t m_can_arb_key(uint32_t t0)
{
    uint32_t rtr = !!(t0 & ELEM_RTR);

    if (t0 & ELEM_XTD) {
        uint32_t id = t0 & ELEM_ID_EXT_MASK;

        return ((id >> 18) << 21) | BIT(20) | BIT(19) |
               ((id & 0x3ffff) << 1) | rtr;
    }
    return (((t0 >> ELEM_ID_STD_SHIFT) & 0x7ff) << 21) | (rtr << 20);
}

/* Pick the pending buffer that wins the internal arbitration */
static int m_can_tx_pick(MCanState *s)
{
    uint32_t pending = s->regs[R_TXBRP];
    uint32_t fq = m_can_tx_fq_mask(s);
    uint32_t key, best_key = UINT32_MAX;
    int best = -1;
    unsigned i;

    if (m_can_tx_fifo_mode(s) && (pending & fq)) {
        m_can_tx_fifo_sync(s);
        /* only the oldest FIFO element competes */
        pending = (pending & ~fq) | BIT(s->tx_fifo_gi);
    }
    for (i = 0; i < 32; i++) {
        uint32_t t0;

        if (!(pending & BIT(i))) {
            continue;
        }
        if (!m_can_mram_ldl(s, m_can_tx_elem_addr(s, i), &t0)) {
            return i;
        }
        key = m_can_arb_key(t0);
        if (best < 0 || key < best_key) {
            best = i;
            best_key = key;
        }
    }
    return best;
}

static void m_can_tx_event_store(MCanState *s, uint32_t e0, uint32_t e1)
{
    uint32_t cfg = s->regs[R_TXEFC];
    uint32_t stat = s->regs[R_TXEFS];
    unsigned size = MIN(FIELD_EX32(cfg, TXEFC, EFS), 32);
    unsigned wm = FIELD_EX32(cfg, TXEFC, EFWM);
    unsigned fill = FIELD_EX32(stat, TXEFS, EFFL);
    unsigned gi = FIELD_EX32(stat, TXEFS, EFGI);
    unsigned pi = FIELD_EX32(stat, TXEFS, EFPI);
    uint8_t buf[8];

    if (!size) {
        return;
    }
    if (gi >= size || pi >= size || fill > size) {
        gi = pi = fill = 0;
    }
    if (fill == size) {
        s->regs[R_TXEFS] = FIELD_DP32(stat, TXEFS, TEFL, 1);
        s->regs[R_IR] |= IR_TEFL;
        return;
    }
    stl_le_p(buf, e0);
    stl_le_p(buf + 4, e1);
    m_can_mram_write(s, (cfg & M_CAN_SA_MASK) + pi * 8, buf, sizeof(buf));
    pi = (pi + 1) % size;
    fill++;
    s->regs[R_IR] |= IR_TEFN;
    if (fill == size) {
        s->regs[R_IR] |= IR_TEFF;
    }
    if (wm && wm <= 32 && fill == wm) {
        s->regs[R_IR] |= IR_TEFW;
    }
    stat = FIELD_DP32(stat, TXEFS, EFFL, fill);
    stat = FIELD_DP32(stat, TXEFS, EFGI, gi);
    stat = FIELD_DP32(stat, TXEFS, EFPI, pi);
    stat = FIELD_DP32(stat, TXEFS, EFF, fill == size);
    s->regs[R_TXEFS] = stat;
}

static void m_can_tx_event_ack(MCanState *s, uint32_t ai)
{
    uint32_t stat = s->regs[R_TXEFS];
    unsigned size = MIN(FIELD_EX32(s->regs[R_TXEFC], TXEFC, EFS), 32);
    unsigned fill = FIELD_EX32(stat, TXEFS, EFFL);
    unsigned gi = FIELD_EX32(stat, TXEFS, EFGI);
    unsigned count;

    ai &= 0x1f;
    if (!size || !fill || ai >= size || gi >= size || fill > size) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: Tx event FIFO acknowledge %u with nothing to "
                      "acknowledge\n",
                      object_get_canonical_path_component(OBJECT(s)), ai);
        return;
    }
    count = (ai + size - gi) % size + 1;
    if (count > fill) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: Tx event FIFO acknowledge index %u beyond the "
                      "fill level\n",
                      object_get_canonical_path_component(OBJECT(s)), ai);
        return;
    }
    stat = FIELD_DP32(stat, TXEFS, EFGI, (ai + 1) % size);
    stat = FIELD_DP32(stat, TXEFS, EFFL, fill - count);
    stat = FIELD_DP32(stat, TXEFS, EFF, 0);
    s->regs[R_TXEFS] = stat;
}

/* Transmit buffer @idx: it is acknowledged at once (virtual ACK) */
static void m_can_tx_buffer(MCanState *s, unsigned idx)
{
    uint32_t cccr = s->regs[R_CCCR];
    uint32_t addr = m_can_tx_elem_addr(s, idx);
    unsigned ds = m_can_tx_elem_bytes(s) - 8;
    qemu_can_frame frame = { 0 };
    uint32_t t0, t1, e0, e1, dlc, bit = BIT(idx);
    bool fdf, brs, rtr;
    unsigned len, n;

    if (!m_can_mram_ldl(s, addr, &t0) || !m_can_mram_ldl(s, addr + 4, &t1)) {
        /* the element cannot be read: drop the request */
        s->regs[R_TXBRP] &= ~bit;
        return;
    }
    dlc = (t1 >> ELEM1_DLC_SHIFT) & 0xf;
    /*
     * FDF and BRS count only with CCCR.FDOE (and BRSE); RTR sends a
     * classic remote frame even when FDF is set.
     */
    rtr = t0 & ELEM_RTR;
    fdf = !rtr && (t1 & ELEM1_FDF) && FIELD_EX32(cccr, CCCR, FDOE);
    brs = fdf && (t1 & ELEM1_BRS) && FIELD_EX32(cccr, CCCR, BRSE);

    if (t0 & ELEM_XTD) {
        frame.can_id = (t0 & ELEM_ID_EXT_MASK) | QEMU_CAN_EFF_FLAG;
    } else {
        frame.can_id = (t0 >> ELEM_ID_STD_SHIFT) & QEMU_CAN_SFF_MASK;
    }
    if (fdf) {
        frame.flags = QEMU_CAN_FRMF_TYPE_FD;
        if (brs) {
            frame.flags |= QEMU_CAN_FRMF_BRS;
        }
        if (t0 & ELEM_ESI) {
            frame.flags |= QEMU_CAN_FRMF_ESI;
        }
        len = can_dlc2len(dlc);
        frame.can_dlc = len;
    } else {
        frame.can_dlc = MIN(dlc, 8);
        len = rtr ? 0 : frame.can_dlc;
        if (rtr) {
            frame.can_id |= QEMU_CAN_RTR_FLAG;
        }
    }
    /* bytes beyond the configured data field are sent as 0xcc */
    n = MIN(len, ds);
    if (n) {
        m_can_mram_read(s, addr + 8, frame.data, n);
    }
    if (len > n) {
        memset(frame.data + n, 0xcc, len - n);
    }

    /* internal loopback (LBCK with MON) keeps the frame off the bus */
    if (!(m_can_lbck(s) && m_can_mon(s)) && s->bus_client.bus) {
        can_bus_client_send(&s->bus_client, &frame, 1);
    }
    if (m_can_lbck(s)) {
        m_can_rx_frame(s, &frame);
    }
    m_can_psr_frame_ok(s, brs);

    s->regs[R_TXBRP] &= ~bit;
    s->regs[R_TXBTO] |= bit;
    if (s->regs[R_TXBTIE] & bit) {
        s->regs[R_IR] |= IR_TC;
    }
    if (t1 & ELEM1_EFC) {
        /* E0 reports the frame as sent: ESI exists in FD frames only */
        e0 = fdf ? t0 : t0 & ~ELEM_ESI;
        /* in DAR mode every transmission is "in spite of cancellation" */
        e1 = (t1 & ELEM1_MM_MASK) | (dlc << ELEM1_DLC_SHIFT) | m_can_tsc(s) |
             (FIELD_EX32(cccr, CCCR, DAR) ? ELEM1_ET_TX_CANCEL : ELEM1_ET_TX);
        if (fdf) {
            e1 |= ELEM1_FDF;
        }
        if (brs) {
            e1 |= ELEM1_BRS;
        }
        m_can_tx_event_store(s, e0, e1);
    }
    if (bit & m_can_tx_fq_mask(s)) {
        if (m_can_tx_fifo_mode(s)) {
            m_can_tx_fifo_sync(s);
        }
        if (!(s->regs[R_TXBRP] & m_can_tx_fq_mask(s))) {
            s->regs[R_IR] |= IR_TFE;
        }
    }
}

static bool m_can_tx_allowed(const MCanState *s)
{
    uint32_t cccr = s->regs[R_CCCR];

    return !FIELD_EX32(cccr, CCCR, INIT) && !FIELD_EX32(cccr, CCCR, ASM) &&
           !(m_can_mon(s) && !m_can_lbck(s));
}

static void m_can_tx_process(MCanState *s)
{
    unsigned i;

    for (i = 0; i < 32 && s->regs[R_TXBRP] && m_can_tx_allowed(s); i++) {
        int idx = m_can_tx_pick(s);

        if (idx < 0) {
            break;
        }
        m_can_tx_buffer(s, idx);
    }
}

static void m_can_txbar_write(MCanState *s, uint32_t val)
{
    uint32_t fq = m_can_tx_fq_mask(s);
    uint32_t added;
    unsigned i;

    val &= m_can_tx_cfg_mask(s);
    if (s->regs[R_CCCR] & CCCR_CCE) {
        qemu_log_mask(LOG_GUEST_ERROR, "%s: TXBAR write ignored while "
                      "CCCR.CCE is set\n",
                      object_get_canonical_path_component(OBJECT(s)));
        return;
    }
    if (m_can_mon(s) && !m_can_lbck(s)) {
        /* bus monitoring holds TXBRP in reset: no transmission */
        return;
    }
    added = val & ~s->regs[R_TXBRP];
    if (!added) {
        return;
    }
    if (m_can_tx_fifo_mode(s) && (added & fq)) {
        m_can_tx_fifo_sync(s);
        for (i = 0; i < ctpop32(added & fq); i++) {
            s->tx_fifo_pi = m_can_tx_fifo_next(s, s->tx_fifo_pi);
        }
    }
    s->regs[R_TXBTO] &= ~added;
    s->regs[R_TXBCF] &= ~added;
    s->regs[R_TXBRP] |= added;
    if (m_can_tx_fifo_mode(s)) {
        m_can_tx_fifo_sync(s);
    }
    m_can_tx_process(s);
}

/*
 * Cancel requests.  No transmission is ever in flight, so a pending
 * request is cancelled at once; a buffer without a pending request
 * reports a finished cancellation immediately too.  Cancelling the
 * oldest Tx FIFO element moves the get index to the next pending one.
 */
static void m_can_txbcr_write(MCanState *s, uint32_t val)
{
    uint32_t cancel = val & m_can_tx_cfg_mask(s);

    if (s->regs[R_CCCR] & CCCR_CCE) {
        qemu_log_mask(LOG_GUEST_ERROR, "%s: TXBCR write ignored while "
                      "CCCR.CCE is set\n",
                      object_get_canonical_path_component(OBJECT(s)));
        return;
    }
    if (!cancel) {
        return;
    }
    s->regs[R_TXBRP] &= ~cancel;
    s->regs[R_TXBCF] |= cancel;
    if (s->regs[R_TXBCIE] & cancel) {
        s->regs[R_IR] |= IR_TCF;
    }
    if (m_can_tx_fifo_mode(s)) {
        m_can_tx_fifo_sync(s);
    }
}

/* ---- Registers -------------------------------------------------------- */

/* Clear the status the M_CAN resets when CCE is set */
static void m_can_cce_reset(MCanState *s)
{
    s->regs[R_HPMS] = 0;
    s->regs[R_RXF0S] = 0;
    s->regs[R_RXF1S] = 0;
    s->regs[R_TXBRP] = 0;
    s->regs[R_TXBTO] = 0;
    s->regs[R_TXBCF] = 0;
    s->regs[R_TXEFS] = 0;
    s->tx_fifo_gi = s->tx_fifo_pi = m_can_tx_ndtb(s);
}

static void m_can_cccr_write(MCanState *s, uint32_t val)
{
    uint32_t old = s->regs[R_CCCR];
    uint32_t new = old;

    if ((old & CCCR_INIT) && (old & CCCR_CCE)) {
        new = (new & ~CCCR_PROT_MASK) | (val & CCCR_PROT_MASK);
    } else {
        /* ASM, MON and TEST can be cleared at any time */
        new &= ~(CCCR_CLEAR_MASK & ~val);
    }
    if (old & CCCR_INIT) {
        new = (new & ~CCCR_CCE) | (val & CCCR_CCE);
    }
    new = (new & ~(CCCR_INIT | R_CCCR_CSR_MASK)) |
          (val & (CCCR_INIT | R_CCCR_CSR_MASK));
    if (new & R_CCCR_CSR_MASK) {
        /*
         * Clock stop: the pending requests complete first, then INIT
         * and CSA are set; INIT stays set while CSR is.
         */
        if (!(old & (CCCR_INIT | R_CCCR_CSR_MASK))) {
            m_can_tx_process(s);
        }
        new |= CCCR_INIT | R_CCCR_CSA_MASK;
    } else {
        new &= ~R_CCCR_CSA_MASK;
    }
    if (!(new & CCCR_INIT)) {
        /* CCE is cleared together with INIT */
        new &= ~CCCR_CCE;
    }
    s->regs[R_CCCR] = new;
    if (!FIELD_EX32(new, CCCR, TEST)) {
        s->regs[R_TEST] = 0;
    }
    if ((new & CCCR_CCE) && !(old & CCCR_CCE)) {
        m_can_cce_reset(s);
    }
    if (!(new & CCCR_INIT)) {
        m_can_tx_process(s);
    }
}

/* Registers writable only while CCCR.INIT and CCCR.CCE are set */
static uint32_t m_can_protected_mask(hwaddr offset)
{
    switch (offset) {
    case A_DBTP:
        return 0x009f1fff;
    case A_NBTP:
        return 0xffffff7f;
    case A_TSCC:
        return 0x000f0003;
    case A_TDCR:
        return 0x00007f7f;
    case A_GFC:
        return 0x0000003f;
    case A_SIDFC:
        return 0x00fffffc;
    case A_XIDFC:
        return 0x007ffffc;
    case A_XIDAM:
        return 0x1fffffff;
    case A_RXF0C:
    case A_RXF1C:
        return 0xff7ffffc;
    case A_RXBC:
        return 0x0000fffc;
    case A_RXESC:
        return 0x00000777;
    case A_TXBC:
        return 0x7f3ffffc;
    case A_TXESC:
        return 0x00000007;
    case A_TXEFC:
        return 0x3f3ffffc;
    default:
        return 0;
    }
}

static bool m_can_is_reg(hwaddr offset)
{
    switch (offset) {
    case A_CREL:
    case A_ENDN:
    case A_DBTP ... A_NBTP:
    case A_TSCC ... A_TOCV:
    case A_ECR ... A_TDCR:
    case A_IR ... A_ILE:
    case A_GFC ... A_XIDFC:
    case A_XIDAM ... A_TXBCIE:
    case A_TXEFC ... A_TXEFA:
        return (offset & 3) == 0;
    default:
        return false;
    }
}

static const MCanStubReg *m_can_stub_reg(MCanState *s, hwaddr offset)
{
    MCanClass *mc = M_CAN_GET_CLASS(s);

    return mc->find_stub_reg ? mc->find_stub_reg(s, offset) : NULL;
}

/*
 * An access to a reserved address of the M_CAN register map sets IR.ARA;
 * the rest of the window belongs to the integration.
 */
static void m_can_reserved_access(MCanState *s, hwaddr offset, bool write)
{
    qemu_log_mask(LOG_GUEST_ERROR,
                  "%s: %s unknown register 0x%" HWADDR_PRIx "\n",
                  object_get_canonical_path_component(OBJECT(s)),
                  write ? "write to" : "read from", offset);
    if (offset < M_CAN_CORE_SIZE && DEVICE(s)->realized) {
        s->regs[R_IR] |= IR_ARA;
        m_can_update_irq(s);
    }
}

static uint64_t m_can_read(void *opaque, hwaddr offset, unsigned size)
{
    MCanState *s = opaque;
    const MCanStubReg *stub;
    uint32_t val;

    if (offset >= 0x100 || !m_can_is_reg(offset)) {
        stub = m_can_stub_reg(s, offset);
        if (stub) {
            return stub->reset;
        }
        m_can_reserved_access(s, offset, false);
        return 0;
    }

    switch (offset) {
    case A_CREL:
        return M_CAN_CREL;
    case A_ENDN:
        return M_CAN_ENDN;
    case A_TEST:
        if (!m_can_test_mode(s)) {
            return 0;
        }
        /* the Rx input reads recessive while the bus is idle */
        return s->regs[R_TEST] | R_TEST_RX_MASK;
    case A_TSCV:
        return m_can_tsc(s);
    case A_PSR:
        val = FIELD_DP32(s->regs[R_PSR], PSR, ACT,
                         FIELD_EX32(s->regs[R_CCCR], CCCR, INIT) ? 0 : 1);
        /* a read resets the FD flags and PXE, and sets LEC/DLEC to 7 */
        s->regs[R_PSR] &= ~(R_PSR_RESI_MASK | R_PSR_RBRS_MASK |
                            R_PSR_RFDF_MASK | R_PSR_PXE_MASK);
        s->regs[R_PSR] = FIELD_DP32(s->regs[R_PSR], PSR, LEC,
                                    PSR_LEC_NO_CHANGE);
        s->regs[R_PSR] = FIELD_DP32(s->regs[R_PSR], PSR, DLEC,
                                    PSR_LEC_NO_CHANGE);
        return val;
    case A_TXFQS:
        return m_can_txfqs(s);
    default:
        return s->regs[offset >> 2];
    }
}

static void m_can_write(void *opaque, hwaddr offset, uint64_t value,
                        unsigned size)
{
    MCanState *s = opaque;
    const char *name = object_get_canonical_path_component(OBJECT(s));
    uint32_t val = value;
    uint32_t mask;

    if (!DEVICE(s)->realized) {
        qemu_log_mask(LOG_GUEST_ERROR, "%s: write to an unrealized "
                      "controller ignored\n", name);
        return;
    }
    if (offset >= 0x100 || !m_can_is_reg(offset)) {
        if (m_can_stub_reg(s, offset)) {
            qemu_log_mask(LOG_UNIMP, "%s: register 0x%" HWADDR_PRIx
                          " is not implemented\n", name, offset);
        } else {
            m_can_reserved_access(s, offset, true);
        }
        return;
    }

    mask = m_can_protected_mask(offset);
    if (mask) {
        if ((s->regs[R_CCCR] & (CCCR_INIT | CCCR_CCE)) !=
            (CCCR_INIT | CCCR_CCE)) {
            qemu_log_mask(LOG_GUEST_ERROR, "%s: write to protected register "
                          "0x%" HWADDR_PRIx " without CCCR.CCE\n",
                          name, offset);
            return;
        }
        s->regs[offset >> 2] = val & mask;
        switch (offset) {
        case A_TSCC:
            if (FIELD_EX32(val, TSCC, TSS) == 2) {
                qemu_log_mask(LOG_UNIMP, "%s: external timestamp counter "
                              "is not implemented\n", name);
            }
            m_can_tsc_restart(s);
            break;
        case A_NBTP:
            m_can_tsc_restart(s);
            break;
        case A_TXBC:
            s->tx_fifo_gi = s->tx_fifo_pi = m_can_tx_ndtb(s);
            break;
        default:
            break;
        }
        return;
    }

    switch (offset) {
    case A_TEST:
        if (!m_can_test_mode(s)) {
            qemu_log_mask(LOG_GUEST_ERROR, "%s: TEST write without "
                          "CCCR.TEST\n", name);
            return;
        }
        s->regs[R_TEST] = val & 0x70;
        break;
    case A_CCCR:
        m_can_cccr_write(s, val);
        break;
    case A_TSCV:
        m_can_tsc_restart(s);
        break;
    case A_RWD:
    case A_TOCC:
    case A_TOCV:
        qemu_log_mask(LOG_UNIMP, "%s: register 0x%" HWADDR_PRIx
                      " is not implemented\n", name, offset);
        break;
    case A_IR:
        s->regs[R_IR] &= ~val;
        break;
    case A_IE:
    case A_ILS:
        s->regs[offset >> 2] = val & IR_MASK;
        break;
    case A_ILE:
        s->regs[R_ILE] = val & 3;
        break;
    case A_NDAT1:
    case A_NDAT2:
        s->regs[offset >> 2] &= ~val;
        break;
    case A_RXF0A:
        s->regs[R_RXF0A] = val & 0x3f;
        m_can_rx_fifo_ack(s, 0, val);
        break;
    case A_RXF1A:
        s->regs[R_RXF1A] = val & 0x3f;
        m_can_rx_fifo_ack(s, 1, val);
        break;
    case A_TXBAR:
        m_can_txbar_write(s, val);
        break;
    case A_TXBCR:
        m_can_txbcr_write(s, val);
        break;
    case A_TXBTIE:
    case A_TXBCIE:
        s->regs[offset >> 2] = val;
        break;
    case A_TXEFA:
        s->regs[R_TXEFA] = val & 0x1f;
        m_can_tx_event_ack(s, val);
        break;
    default:
        qemu_log_mask(LOG_GUEST_ERROR, "%s: write to read-only register 0x%"
                      HWADDR_PRIx "\n", name, offset);
        return;
    }
    m_can_update_irq(s);
}

static const MemoryRegionOps m_can_ops = {
    .read = m_can_read,
    .write = m_can_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 4,
        .max_access_size = 4,
        .unaligned = false,
    },
};

/* ---- Device ----------------------------------------------------------- */

static void m_can_reset_enter(Object *obj, ResetType type)
{
    MCanState *s = M_CAN(obj);
    MCanClass *mc = M_CAN_GET_CLASS(s);

    /* reset values of the M_CAN register map (Bosch manual table 1) */
    memset(s->regs, 0, sizeof(s->regs));
    s->regs[R_DBTP] = 0x00000a33;
    s->regs[R_CCCR] = CCCR_INIT;
    s->regs[R_NBTP] = mc->nbtp_reset;
    s->regs[R_TOCC] = 0xffff0000;
    s->regs[R_TOCV] = 0x0000ffff;
    s->regs[R_PSR] = 0x00000707;
    s->regs[R_XIDAM] = 0x1fffffff;
    s->tx_fifo_gi = 0;
    s->tx_fifo_pi = 0;
    m_can_tsc_restart(s);
}

static void m_can_reset_hold(Object *obj, ResetType type)
{
    m_can_update_irq(M_CAN(obj));
}

static void m_can_init(Object *obj)
{
    MCanState *s = M_CAN(obj);
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);
    unsigned i;

    memory_region_init_io(&s->iomem, obj, &m_can_ops, s, TYPE_M_CAN,
                          M_CAN_MMIO_SIZE);
    sysbus_init_mmio(sbd, &s->iomem);
    for (i = 0; i < M_CAN_NUM_IRQS; i++) {
        sysbus_init_irq(sbd, &s->irq[i]);
    }
    s->kclk = qdev_init_clock_in(DEVICE(obj), "kclk", NULL, NULL, 0);
}

/*
 * Message RAM addresses beyond @mram fail.  The background also works
 * around memory_region_get_flatview_root(): for a container whose only
 * child is a full-size alias at offset 0, it collapses the flat view
 * root onto the alias target (@mram), and the view is then rendered at
 * @mram's own address in its container (non-zero for a mapped RAM), so
 * the controller's address 0 would not reach @mram's first byte.
 */
static MemTxResult m_can_mram_unmapped_read(void *opaque, hwaddr addr,
                                            uint64_t *data, unsigned size,
                                            MemTxAttrs attrs)
{
    *data = 0;
    return MEMTX_DECODE_ERROR;
}

static MemTxResult m_can_mram_unmapped_write(void *opaque, hwaddr addr,
                                             uint64_t data, unsigned size,
                                             MemTxAttrs attrs)
{
    return MEMTX_DECODE_ERROR;
}

static const MemoryRegionOps m_can_mram_unmapped_ops = {
    .read_with_attrs = m_can_mram_unmapped_read,
    .write_with_attrs = m_can_mram_unmapped_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static void m_can_realize(DeviceState *dev, Error **errp)
{
    MCanState *s = M_CAN(dev);
    uint64_t size;

    if (!s->mram) {
        error_setg(errp, "%s: 'mram' link property not set", TYPE_M_CAN);
        return;
    }
    size = memory_region_size(s->mram);
    if (s->mram_offset >= size) {
        error_setg(errp, "%s: 'mram-offset' 0x%" PRIx64 " is outside "
                   "the message RAM", TYPE_M_CAN, s->mram_offset);
        return;
    }
    if (s->mram_alias_of) {
        if (s->mram_alias_of != s->mram ||
            s->mram_alias_offset != s->mram_offset) {
            error_setg(errp, "%s: 'mram' and 'mram-offset' cannot change "
                       "after the first realize", TYPE_M_CAN);
            return;
        }
    } else {
        memory_region_init(&s->mram_root, OBJECT(dev), "m-can-mram-view",
                           M_CAN_MRAM_SPACE);
        memory_region_init_alias(&s->mram_alias, OBJECT(dev), "m-can-mram",
                                 s->mram, s->mram_offset,
                                 MIN(size - s->mram_offset,
                                     M_CAN_MRAM_SPACE));
        memory_region_init_io(&s->mram_unmapped, OBJECT(dev),
                              &m_can_mram_unmapped_ops, s,
                              "m-can-mram-unmapped", M_CAN_MRAM_SPACE);
        memory_region_add_subregion_overlap(&s->mram_root, 0,
                                            &s->mram_unmapped, -1);
        memory_region_add_subregion(&s->mram_root, 0, &s->mram_alias);
        s->mram_alias_of = s->mram;
        s->mram_alias_offset = s->mram_offset;
    }
    s->bus_client.info = &m_can_bus_client_info;
    s->bus_client.fd_mode = true;
    if (s->canbus && can_bus_insert_client(s->canbus, &s->bus_client) < 0) {
        error_setg(errp, "%s: cannot connect to the CAN bus", TYPE_M_CAN);
        return;
    }
    s->mram_as = g_new0(AddressSpace, 1);
    address_space_init(s->mram_as, &s->mram_root, "m-can-mram");
}

static void m_can_unrealize(DeviceState *dev)
{
    MCanState *s = M_CAN(dev);
    unsigned i;

    can_bus_remove_client(&s->bus_client);
    if (s->mram_as) {
        address_space_destroy_free(s->mram_as);
        s->mram_as = NULL;
    }
    for (i = 0; i < M_CAN_NUM_IRQS; i++) {
        qemu_irq_lower(s->irq[i]);
    }
}

static int m_can_post_load(void *opaque, int version_id)
{
    MCanState *s = opaque;

    if (s->tx_fifo_gi >= 32 || s->tx_fifo_pi >= 32) {
        return -EINVAL;
    }
    /* re-drive the lines: a pending interrupt must survive migration */
    m_can_update_irq(s);
    return 0;
}

static const VMStateDescription m_can_vmstate = {
    .name = TYPE_M_CAN,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = m_can_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_ARRAY(regs, MCanState, M_CAN_NUM_REGS),
        VMSTATE_UINT32(tx_fifo_gi, MCanState),
        VMSTATE_UINT32(tx_fifo_pi, MCanState),
        VMSTATE_INT64(tsc_base_ns, MCanState),
        VMSTATE_CLOCK(kclk, MCanState),
        VMSTATE_END_OF_LIST()
    },
};

static const Property m_can_properties[] = {
    DEFINE_PROP_LINK("mram", MCanState, mram, TYPE_MEMORY_REGION,
                     MemoryRegion *),
    DEFINE_PROP_UINT64("mram-offset", MCanState, mram_offset, 0),
    DEFINE_PROP_LINK("canbus", MCanState, canbus, TYPE_CAN_BUS,
                     CanBusState *),
};

static void m_can_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    MCanClass *mc = M_CAN_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);

    dc->desc = "Bosch M_CAN CAN FD controller";
    dc->realize = m_can_realize;
    dc->unrealize = m_can_unrealize;
    dc->vmsd = &m_can_vmstate;
    device_class_set_props(dc, m_can_properties);
    rc->phases.enter = m_can_reset_enter;
    rc->phases.hold = m_can_reset_hold;
    set_bit(DEVICE_CATEGORY_NETWORK, dc->categories);
    mc->nbtp_reset = M_CAN_NBTP_RESET;
}

static const TypeInfo m_can_types[] = {
    {
        .name = TYPE_M_CAN,
        .parent = TYPE_SYS_BUS_DEVICE,
        .instance_size = sizeof(MCanState),
        .instance_init = m_can_init,
        .class_size = sizeof(MCanClass),
        .class_init = m_can_class_init,
    },
};

DEFINE_TYPES(m_can_types)
