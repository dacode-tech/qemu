/*
 * Synopsys DesignWare Ethernet Quality-of-Service (DWC EQoS 4.x) MAC
 *
 * The MAC (0x0000), MTL (0x0c00) and DMA (0x1000) register blocks of a
 * DWC EQoS 4.x core in a 0x2000 window, with an embedded RTL8211F PHY
 * on the MDIO bus.  Integrations are subtypes: they set the version,
 * the hardware feature registers and the channel and queue counts.
 *
 * Model:
 * - DMA channel 0 transmits and receives through normal (not
 *   enhanced) descriptor rings: TDES/RDES "read" formats in, the
 *   write-back formats out, buffers 1 and 2, packets chained over
 *   FD..LD descriptors, the descriptor skip length (DSL, in bus-width
 *   units) and the ring length registers.  A channel runs from the
 *   current descriptor to the tail pointer, suspends on a descriptor
 *   it does not own (TBU/RBU) and resumes on a tail pointer write.
 *   RM0436 says a channel suspends when its current descriptor pointer
 *   equals the tail pointer.  TX applies that whenever it fetches.  RX
 *   applies it only when the DMA advances onto the tail: Linux stmmac
 *   refills the whole ring and writes a tail equal to the current
 *   descriptor, which hardware must read as "ring available" since
 *   Linux works on silicon (inferred; exercised without mismatch by
 *   the U-Boot and Linux network mock boot).  So an RX tail write
 *   always resumes, even when it equals the current descriptor; a
 *   guest writing tail == current to mean "nothing available" would
 *   see its owned descriptors used, which Linux and U-Boot never do.
 *   TX completes synchronously in the register write that starts it;
 *   a packet whose LD descriptor is not yet available is left
 *   untouched until a later kick.  A kick visits at most twice the ring
 *   length of descriptors.  Context descriptors are consumed without
 *   effect.  Other channels store their registers but do not run.
 * - RX: packets go through the MAC address filter (perfect MAC_Address0-3,
 *   64-bin hash, broadcast, promiscuous, pass all multicast, receive
 *   all, inverse DA; pause frames are dropped unless PCF passes them),
 *   are padded to 60 bytes, get an FCS unless ACS/CST strip it, and fill
 *   RBSZ-sized buffers.  A packet is written only when enough owned
 *   descriptors are available; otherwise RBU is set, the channel
 *   suspends and QEMU queues the packet until the tail pointer is
 *   written.  A packet larger than the whole ring is dropped.  A giant
 *   packet is dropped unless MTL_RxQ0OMR.FEP is set, then it is
 *   written with ES|GP.  RI follows RDES3.IOC; without IOC the RX
 *   interrupt watchdog (DMACxRxIWTR.RWT x (256 << RWTU) hclk cycles,
 *   on QEMU_CLOCK_VIRTUAL) sets RI.  The watchdog stops when RI is set
 *   by IOC, when RX DMA stops or halts on a bus error, when RWT is
 *   written as 0 and on reset.
 *   Reset and software reset drop the packets QEMU queued for the MAC.
 * - A DMA access that fails sets FBE with TEB/REB and halts the
 *   channel until software starts it again (ST/SR 0 -> 1) or resets.
 * - DMAMR.SWR resets MAC, MTL and DMA (not the PHY) and self-clears.
 * - One interrupt line, the OR of DMA_Interrupt_Status sources: the DMA
 *   channel interrupts (normal/abnormal summary with NIE/AIE), MTL
 *   queue interrupts and MAC interrupts.  No MAC (MACISR: PHY, PMT,
 *   LPI, timestamp, MMC) or MTL (queue underflow/overflow) event is
 *   modelled: MACISR and the MTL queue status bits stay 0, so only the
 *   DMA channels drive the line; the MAC and MTL enables are stored.
 * - No checksum offload, TSO, PTP, EEE, PMT, VLAN, L3/L4 filtering,
 *   MAC loopback or multi-queue: their registers read their reset
 *   values and writes are logged as unimplemented, or they are stored
 *   without effect.  MMC counters read as zero.
 * - MTL_RxQ_DMA_Map0/1 (0xc30/0xc34) of the generic core are not in
 *   RM0436 rev 5 nor the STM32MP157 SVD.  Linux reads and writes Map0
 *   on every open, so both read as zero and ignore writes silently
 *   (queue 0 maps to DMA channel 0 either way).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/host-utils.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/net/dwc_eqos.h"
#include "migration/vmstate.h"
#include "net/eth.h"
#include "system/address-spaces.h"
#include "system/dma.h"
#include <zlib.h> /* for crc32 */

#define R(off) (s->regs[(off) >> 2])

/* MAC */
#define MACCR           0x000
#define MACCR_RE        (1u << 0)
#define MACCR_TE        (1u << 1)
#define MACCR_LM        (1u << 12)
#define MACCR_JE        (1u << 16)
#define MACCR_JD        (1u << 17)
#define MACCR_WD        (1u << 19)
#define MACCR_ACS       (1u << 20)
#define MACCR_CST       (1u << 21)
#define MACCR_S2KP      (1u << 22)
#define MACCR_GPSLCE    (1u << 23)
#define MACECR          0x004
#define MACPFR          0x008
#define MACPFR_PR       (1u << 0)
#define MACPFR_HUC      (1u << 1)
#define MACPFR_HMC      (1u << 2)
#define MACPFR_DAIF     (1u << 3)
#define MACPFR_PM       (1u << 4)
#define MACPFR_DBF      (1u << 5)
#define MACPFR_PCF_SHIFT 6
#define MACPFR_SAIF     (1u << 8)
#define MACPFR_SAF      (1u << 9)
#define MACPFR_HPF      (1u << 10)
#define MACPFR_VTFE     (1u << 16)
#define MACPFR_IPFE     (1u << 20)
#define MACPFR_RA       (1u << 31)
#define MACHT0R         0x010
#define MACHT1R         0x014
#define MACRXQC0R       0x0a0
#define MACISR          0x0b0
#define MACIER          0x0b4
#define MACIER_MASK     0x00007039u
#define MACVR           0x110
#define MACHWF0R        0x11c
#define MACHWF3R        0x128
#define MACMDIOAR       0x200
#define MDIOAR_GB       (1u << 0)
#define MDIOAR_C45E     (1u << 1)
#define MDIOAR_GOC_SHIFT 2
#define MDIOAR_GOC_WRITE 1
#define MDIOAR_GOC_READ  3
#define MDIOAR_RDA_SHIFT 16
#define MDIOAR_PA_SHIFT  21
#define MACMDIODR       0x204
#define MACA0HR         0x300
#define MACAHR_AE       (1u << 31)
#define MACAHR_SA       (1u << 30)
#define MACA_NUM        4
/* MAC_Address4..127 of larger configurations: absent, writes ignored */
#define MACA_ABSENT_START 0x320
#define MACA_ABSENT_END   0x700
#define MMC_START       0x700
#define MMC_END         0x900
#define L3L4_START      0x900
#define L3L4_END        0xa00
#define PTP_START       0xb00
#define PTP_END         0xc00

/* MTL */
#define MTLOMR          0xc00
#define MTLISR          0xc20
#define MTLQ_BASE       0xd00
#define MTLQ_STRIDE     0x40
#define MTLQ(q, r)      (MTLQ_BASE + (q) * MTLQ_STRIDE + (r))
#define MTLQ_TXOMR      0x00
#define MTLQ_ICSR       0x2c
#define MTLQ_ICSR_STATUS 0x00010003u
#define MTLQ_ICSR_ENABLE 0x01000300u
#define MTLQ_RXOMR      0x30
#define MTLQ_RXOMR_FEP  (1u << 4)

/* DMA */
#define DMAMR           0x1000
#define DMAMR_SWR       (1u << 0)
#define DMAISR          0x1008
#define DMADSR          0x100c
#define DMACH_BASE      0x1100
#define DMACH_STRIDE    0x80
#define DMACH(c, r)     (DMACH_BASE + (c) * DMACH_STRIDE + (r))
#define CH_CR           0x00
#define CH_CR_DSL_SHIFT 18
#define CH_TXCR         0x04
#define CH_TXCR_ST      (1u << 0)
#define CH_RXCR         0x08
#define CH_RXCR_SR      (1u << 0)
#define CH_TXDLAR       0x14
#define CH_RXDLAR       0x1c
#define CH_TXDTPR       0x20
#define CH_RXDTPR       0x28
#define CH_TXRLR        0x2c
#define CH_RXRLR        0x30
#define CH_IER          0x34
#define CH_IER_NIE      (1u << 15)
#define CH_IER_AIE      (1u << 14)
#define CH_RXIWTR       0x38
#define CH_SFCSR        0x3c
#define CH_CATXDR       0x44
#define CH_CARXDR       0x4c
#define CH_CATXBR       0x54
#define CH_CARXBR       0x5c
#define CH_SR           0x60
#define CH_MFCR         0x6c

/* DMACxSR */
#define SR_TI           (1u << 0)
#define SR_TPS          (1u << 1)
#define SR_TBU          (1u << 2)
#define SR_RI           (1u << 6)
#define SR_RBU          (1u << 7)
#define SR_RPS          (1u << 8)
#define SR_RWT          (1u << 9)
#define SR_ETI          (1u << 10)
#define SR_ERI          (1u << 11)
#define SR_FBE          (1u << 12)
#define SR_CDE          (1u << 13)
#define SR_AIS          (1u << 14)
#define SR_NIS          (1u << 15)
#define SR_TEB_SHIFT    16
#define SR_REB_SHIFT    19
#define SR_EB_MASK      7u
#define SR_EB_WRITE     1u      /* 1: write transfer, 0: read */
#define SR_EB_DESC      2u      /* 1: descriptor access, 0: buffer */
#define SR_NORMAL       (SR_TI | SR_TBU | SR_RI | SR_ERI)
#define SR_ABNORMAL     (SR_TPS | SR_RBU | SR_RPS | SR_RWT | SR_ETI | \
                         SR_FBE | SR_CDE)
#define SR_W1C          0x0000ffffu

/* Descriptors */
#define TDES2_B1L_MASK  0x3fffu
#define TDES2_B2L_SHIFT 16
#define TDES2_VTIR_MASK (3u << 14)
#define TDES2_IOC       (1u << 31)
#define TDES3_CIC_MASK  (3u << 16)
#define TDES3_TSE       (1u << 18)
#define TDES3_SAIC_MASK (7u << 23)
#define TDES3_LD        (1u << 28)
#define TDES3_FD        (1u << 29)
#define TDES3_CTXT      (1u << 30)
#define TDES3_OWN       (1u << 31)
#define TDES3_WB_JT     (1u << 14)
#define TDES3_WB_ES     (1u << 15)
#define RDES3_BUF1V     (1u << 24)
#define RDES3_BUF2V     (1u << 25)
#define RDES3_IOC       (1u << 30)
#define RDES3_OWN       (1u << 31)
#define RDES3_WB_PL_MASK 0x7fffu
#define RDES3_WB_ES     (1u << 15)
#define RDES3_WB_LT_SHIFT 16
#define RDES3_WB_LT_TYPE 1u
#define RDES3_WB_GP     (1u << 23)
#define RDES3_WB_LD     (1u << 28)
#define RDES3_WB_FD     (1u << 29)
#define DESC_SIZE       16

#define ETH_MIN_FRAME   60
#define ETH_FCS_SIZE    4
#define ETH_TYPE_PAUSE  0x8808
/* EtherType values start here; smaller values are lengths */
#define ETH_TYPE_MIN    0x0600

/* Register kinds */
enum {
    REG_RW,         /* stored through the write mask */
    REG_RO,         /* reads the stored (reset) value; writes ignored */
    REG_STUB,       /* unimplemented: reads the reset value, logs writes */
    REG_RAZ,        /* reads as zero, writes ignored silently */
    REG_RAZ_UNIMP,  /* unimplemented: reads as zero, logs writes */
};

typedef struct DwcEqosReg {
    uint16_t offset;
    uint8_t kind;
    uint8_t flags;
    uint32_t reset;
    uint32_t wmask;
} DwcEqosReg;

/* DwcEqosReg.flags of channel registers */
#define CH_REG_TX   1   /* exists for TX channels */
#define CH_REG_RX   2   /* exists for RX channels */
#define CH_REG_ANY  (CH_REG_TX | CH_REG_RX)

/* MAC and MTL/DMA common registers (reset values: STM32MP157 SVD) */
static const DwcEqosReg dwc_eqos_regs[] = {
    { MACCR,  REG_RW, 0, 0x00008000, 0xffffff7f },
    { MACECR, REG_RW, 0, 0, 0x3f073fff },
    { MACPFR, REG_RW, 0, 0, 0x803107ff },
    { 0x00c,  REG_RW, 0, 0, 0x0000010f },     /* MACWTR */
    { MACHT0R, REG_RW, 0, 0, 0xffffffff },
    { MACHT1R, REG_RW, 0, 0, 0xffffffff },
    { 0x050,  REG_RW, 0, 0, 0xbf7fffff },     /* MACVTR */
    { 0x058,  REG_RW, 0, 0, 0x0000ffff },     /* MACVHTR */
    { 0x060,  REG_RW, 0, 0, 0x001fffff },     /* MACVIR */
    { 0x064,  REG_RW, 0, 0, 0x001fffff },     /* MACIVIR */
    { 0x070,  REG_RW, 0, 0, 0xffff00f3 },     /* MACQ0TxFCR */
    { 0x090,  REG_RW, 0, 0, 0x00000003 },     /* MACRxFCR */
    { 0x098,  REG_RO, 0, 0, 0 },              /* MACTxQPMR */
    { MACRXQC0R, REG_RW, 0, 0, 0x0000000f },
    { 0x0a4,  REG_RW, 0, 0, 0x003f7077 },     /* MACRxQC1R */
    { 0x0a8,  REG_RW, 0, 0, 0x0000ffff },     /* MACRxQC2R */
    { MACISR, REG_RO, 0, 0, 0 },
    { MACIER, REG_RW, 0, 0, MACIER_MASK },
    { 0x0b8,  REG_RO, 0, 0, 0 },              /* MACRxTxSR */
    { 0x0c0,  REG_STUB, 0, 0, 0 },            /* MACPCSR (PMT) */
    { 0x0c4,  REG_STUB, 0, 0, 0 },            /* MACRWKPFR */
    { 0x0d0,  REG_STUB, 0, 0, 0 },            /* MACLCSR (EEE) */
    { 0x0d4,  REG_STUB, 0, 0x03e80000, 0 },   /* MACLTCR */
    { 0x0d8,  REG_STUB, 0, 0, 0 },            /* MACLETR */
    { 0x0dc,  REG_RW, 0, 0, 0x00000fff },     /* MAC1USTCR */
    { 0x0f8,  REG_RW, 0, 0, 0x00000003 },     /* MACPHYCSR */
    { MACVR,  REG_RO, 0, 0, 0 },
    { 0x114,  REG_RO, 0, 0, 0 },              /* MACDR */
    { MACHWF0R, REG_RO, 0, 0, 0 },
    { 0x120,  REG_RO, 0, 0, 0 },              /* MACHWF1R */
    { 0x124,  REG_RO, 0, 0, 0 },              /* MACHWF2R */
    { MACHWF3R, REG_RO, 0, 0, 0 },
    { MACMDIOAR, REG_RW, 0, 0, 0x0fff7f1f },
    { MACMDIODR, REG_RW, 0, 0, 0xffffffff },
    { MACA0HR, REG_RW, 0, 0x8000ffff, 0x0000ffff },
    { 0x304,  REG_RW, 0, 0xffffffff, 0xffffffff },
    { 0x308,  REG_RW, 0, 0x0000ffff, 0xff00ffff },
    { 0x30c,  REG_RW, 0, 0xffffffff, 0xffffffff },
    { 0x310,  REG_RW, 0, 0x0000ffff, 0xff00ffff },
    { 0x314,  REG_RW, 0, 0xffffffff, 0xffffffff },
    { 0x318,  REG_RW, 0, 0x0000ffff, 0xff00ffff },
    { 0x31c,  REG_RW, 0, 0xffffffff, 0xffffffff },
    { MMC_START, REG_RW, 0, 0, 0x0000012e },  /* MMC_CONTROL */
    { 0x70c,  REG_RW, 0, 0, 0x0fffffff },     /* MMC_RX_INTERRUPT_MASK */
    { 0x710,  REG_RW, 0, 0, 0x0fffffff },     /* MMC_TX_INTERRUPT_MASK */
    { 0x800,  REG_RW, 0, 0, 0x3fff3fff },     /* MMC_IPC_RX_INTR_MASK */
    { 0xae0,  REG_STUB, 0, 0, 0 },            /* MACARPAR */
    { 0xb00,  REG_STUB, 0, 0x00002000, 0 },   /* MACTSCR */
    { MTLOMR, REG_RW, 0, 0, 0x00000066 },
    { MTLISR, REG_RO, 0, 0, 0 },
    { 0xc30,  REG_RAZ, 0, 0, 0 },             /* MTL_RxQ_DMA_Map0 */
    { 0xc34,  REG_RAZ, 0, 0, 0 },             /* MTL_RxQ_DMA_Map1 */
    { DMAMR,  REG_RW, 0, 0, 0x0003781c },
    { 0x1004, REG_RW, 0, 0x01010000, 0xc30330ff }, /* DMASBMR */
    { DMAISR, REG_RO, 0, 0, 0 },
    { DMADSR, REG_RO, 0, 0, 0 },
    { 0x1020, REG_RW, 0, 0, 0x000f0f0f },     /* DMAA4TxACR */
    { 0x1024, REG_RW, 0, 0, 0x030f0f0f },     /* DMAA4RxACR */
    { 0x1028, REG_RW, 0, 0, 0x00770f3f },     /* DMAA4DACR */
};

/* MTL queue registers, relative to MTLQ(q, 0) */
static const DwcEqosReg dwc_eqos_queue_regs[] = {
    { MTLQ_TXOMR, REG_RW, 0, 0, 0x01ff003e },
    { 0x04, REG_RO, 0, 0, 0 },                /* TxQUR */
    { 0x08, REG_RO, 0, 0, 0 },                /* TxQDR */
    { 0x10, REG_RW, 0, 0, 0x0000007c },       /* TxQECR */
    { 0x14, REG_RO, 0, 0, 0 },                /* TxQESR */
    { 0x18, REG_RW, 0, 0, 0x001fffff },       /* TxQQWR */
    { 0x1c, REG_RW, 0, 0, 0x00003fff },       /* TxQSSCR */
    { 0x20, REG_RW, 0, 0, 0x1fffffff },       /* TxQHCR */
    { 0x24, REG_RW, 0, 0, 0x1fffffff },       /* TxQLCR */
    { MTLQ_ICSR, REG_RW, 0, 0, MTLQ_ICSR_ENABLE },
    { MTLQ_RXOMR, REG_RW, 0, 0x00700000, 0x0001c7fb },
    { 0x34, REG_RO, 0, 0, 0 },                /* RxQMPOCR */
    { 0x38, REG_RO, 0, 0, 0 },                /* RxQDR */
    { 0x3c, REG_RO, 0, 0, 0 },                /* RxQCR */
};

/* DMA channel registers, relative to DMACH(c, 0) */
static const DwcEqosReg dwc_eqos_chan_regs[] = {
    { CH_CR,     REG_RW, CH_REG_ANY, 0, 0x001d3fff },
    { CH_TXCR,   REG_RW, CH_REG_TX,  0, 0x0f3f101f },
    { CH_RXCR,   REG_RW, CH_REG_RX,  0, 0x8f3f7fff },
    { CH_TXDLAR, REG_RW, CH_REG_TX,  0, 0xfffffff8 },
    { CH_RXDLAR, REG_RW, CH_REG_RX,  0, 0xfffffff8 },
    { CH_TXDTPR, REG_RW, CH_REG_TX,  0, 0xfffffff8 },
    { CH_RXDTPR, REG_RW, CH_REG_RX,  0, 0xfffffff8 },
    { CH_TXRLR,  REG_RW, CH_REG_TX,  0, 0x000003ff },
    { CH_RXRLR,  REG_RW, CH_REG_RX,  0, 0x000003ff },
    { CH_IER,    REG_RW, CH_REG_ANY, 0, 0x0000ffc7 },
    { CH_RXIWTR, REG_RW, CH_REG_RX,  0, 0x000300ff },
    { CH_SFCSR,  REG_RW, CH_REG_ANY, 0, 0x000f0003 },
    { CH_CATXDR, REG_RO, CH_REG_TX,  0, 0 },
    { CH_CARXDR, REG_RO, CH_REG_RX,  0, 0 },
    { CH_CATXBR, REG_RO, CH_REG_TX,  0, 0 },
    { CH_CARXBR, REG_RO, CH_REG_RX,  0, 0 },
    { CH_SR,     REG_RW, CH_REG_ANY, 0, 0 },
    { CH_MFCR,   REG_RO, CH_REG_ANY, 0, 0 },
};

static const DwcEqosReg dwc_eqos_reg_absent = { 0, REG_RAZ, 0, 0, 0 };
static const DwcEqosReg dwc_eqos_reg_unimp = { 0, REG_RAZ_UNIMP, 0, 0, 0 };

static const DwcEqosReg *dwc_eqos_find(const DwcEqosReg *table, size_t n,
                                       hwaddr offset)
{
    size_t i;

    for (i = 0; i < n; i++) {
        if (table[i].offset == offset) {
            return &table[i];
        }
    }
    return NULL;
}

/* The register at @offset, or NULL for a reserved offset */
static const DwcEqosReg *dwc_eqos_reg(DwcEqosState *s, hwaddr offset)
{
    DwcEqosClass *dc = DWC_EQOS_GET_CLASS(s);
    const DwcEqosReg *r;
    unsigned n;

    r = dwc_eqos_find(dwc_eqos_regs, ARRAY_SIZE(dwc_eqos_regs), offset);
    if (r) {
        return r;
    }
    if (offset >= MACA_ABSENT_START && offset < MACA_ABSENT_END) {
        return &dwc_eqos_reg_absent;
    }
    if (offset >= MMC_START && offset < MMC_END) {
        /* MMC counters and interrupt status read as zero */
        return &dwc_eqos_reg_absent;
    }
    if ((offset >= L3L4_START && offset < L3L4_END) ||
        (offset >= PTP_START && offset < PTP_END)) {
        return &dwc_eqos_reg_unimp;
    }
    if (offset >= MTLQ_BASE && offset < DMAMR) {
        n = (offset - MTLQ_BASE) / MTLQ_STRIDE;
        if (n >= dc->num_queues) {
            return NULL;
        }
        return dwc_eqos_find(dwc_eqos_queue_regs,
                             ARRAY_SIZE(dwc_eqos_queue_regs),
                             (offset - MTLQ_BASE) % MTLQ_STRIDE);
    }
    if (offset >= DMACH_BASE && offset < DWC_EQOS_MMIO_SIZE) {
        n = (offset - DMACH_BASE) / DMACH_STRIDE;
        r = dwc_eqos_find(dwc_eqos_chan_regs, ARRAY_SIZE(dwc_eqos_chan_regs),
                          (offset - DMACH_BASE) % DMACH_STRIDE);
        if (!r) {
            return NULL;
        }
        if (((r->flags & CH_REG_TX) && n < dc->num_tx_channels) ||
            ((r->flags & CH_REG_RX) && n < dc->num_rx_channels)) {
            return r;
        }
    }
    return NULL;
}

/* ---- Interrupts ------------------------------------------------------ */

static bool dwc_eqos_chan_irq(DwcEqosState *s, unsigned ch)
{
    uint32_t sr = R(DMACH(ch, CH_SR));
    uint32_t ier = R(DMACH(ch, CH_IER));

    return ((sr & ier & SR_NORMAL) && (ier & CH_IER_NIE)) ||
           ((sr & ier & SR_ABNORMAL) && (ier & CH_IER_AIE));
}

static uint32_t dwc_eqos_mtlisr(DwcEqosState *s)
{
    DwcEqosClass *dc = DWC_EQOS_GET_CLASS(s);
    uint32_t val = 0;
    unsigned q;

    for (q = 0; q < dc->num_queues; q++) {
        uint32_t icsr = R(MTLQ(q, MTLQ_ICSR));

        if (icsr & (icsr >> 8) & MTLQ_ICSR_STATUS) {
            val |= 1u << q;
        }
    }
    return val;
}

static uint32_t dwc_eqos_dmaisr(DwcEqosState *s)
{
    DwcEqosClass *dc = DWC_EQOS_GET_CLASS(s);
    unsigned nch = MAX(dc->num_tx_channels, dc->num_rx_channels);
    uint32_t val = 0;
    unsigned ch;

    for (ch = 0; ch < nch; ch++) {
        if (dwc_eqos_chan_irq(s, ch)) {
            val |= 1u << ch;
        }
    }
    if (dwc_eqos_mtlisr(s)) {
        val |= 1u << 16;
    }
    if (R(MACISR) & R(MACIER) & MACIER_MASK) {
        val |= 1u << 17;
    }
    return val;
}

static void dwc_eqos_update_irq(DwcEqosState *s)
{
    qemu_set_irq(s->irq, dwc_eqos_dmaisr(s) != 0);
}

/* Set the summary bits of the enabled channel status */
static void dwc_eqos_chan_summary(DwcEqosState *s, unsigned ch)
{
    uint32_t sr = R(DMACH(ch, CH_SR));
    uint32_t ier = R(DMACH(ch, CH_IER));

    if (sr & ier & SR_NORMAL) {
        sr |= SR_NIS;
    }
    if (sr & ier & SR_ABNORMAL) {
        sr |= SR_AIS;
    }
    R(DMACH(ch, CH_SR)) = sr;
}

static void dwc_eqos_chan_status(DwcEqosState *s, unsigned ch, uint32_t bits)
{
    R(DMACH(ch, CH_SR)) |= bits;
    dwc_eqos_chan_summary(s, ch);
    dwc_eqos_update_irq(s);
}

/* A failed DMA access: fatal bus error, the channel halts */
static void dwc_eqos_bus_error(DwcEqosState *s, bool rx, uint32_t eb,
                               uint32_t addr)
{
    unsigned shift = rx ? SR_REB_SHIFT : SR_TEB_SHIFT;

    qemu_log_mask(LOG_GUEST_ERROR, "%s: %s DMA %s of %s at 0x%08" PRIx32
                  " failed: fatal bus error\n", TYPE_DWC_EQOS,
                  rx ? "RX" : "TX", eb & SR_EB_WRITE ? "write" : "read",
                  eb & SR_EB_DESC ? "descriptor" : "buffer", addr);
    if (rx) {
        s->rx_halted = true;
        timer_del(s->rx_wdt);
    } else {
        s->tx_halted = true;
    }
    R(DMACH(0, CH_SR)) &= ~(SR_EB_MASK << shift);
    R(DMACH(0, CH_SR)) |= eb << shift;
    dwc_eqos_chan_status(s, 0, SR_FBE);
}

/* ---- DMA helpers ----------------------------------------------------- */

static AddressSpace *dwc_eqos_as(DwcEqosState *s)
{
    return s->dma_mr ? &s->dma_as : &address_space_memory;
}

static bool dwc_eqos_dma_read(DwcEqosState *s, uint32_t addr, void *buf,
                              size_t len)
{
    return dma_memory_read(dwc_eqos_as(s), addr, buf, len,
                           MEMTXATTRS_UNSPECIFIED) == MEMTX_OK;
}

static bool dwc_eqos_dma_write(DwcEqosState *s, uint32_t addr,
                               const void *buf, size_t len)
{
    return dma_memory_write(dwc_eqos_as(s), addr, buf, len,
                            MEMTXATTRS_UNSPECIFIED) == MEMTX_OK;
}

static bool dwc_eqos_desc_read(DwcEqosState *s, uint32_t addr,
                               uint32_t d[4])
{
    unsigned i;

    if (!dwc_eqos_dma_read(s, addr, d, DESC_SIZE)) {
        return false;
    }
    for (i = 0; i < 4; i++) {
        d[i] = le32_to_cpu(d[i]);
    }
    return true;
}

static unsigned dwc_eqos_ring_len(DwcEqosState *s, unsigned ch, bool rx)
{
    return (R(DMACH(ch, rx ? CH_RXRLR : CH_TXRLR)) & 0x3ff) + 1;
}

/* The descriptor after @addr in the ring of channel @ch */
static uint32_t dwc_eqos_desc_next(DwcEqosState *s, unsigned ch, bool rx,
                                   uint32_t addr)
{
    DwcEqosClass *dc = DWC_EQOS_GET_CLASS(s);
    uint32_t base = R(DMACH(ch, rx ? CH_RXDLAR : CH_TXDLAR));
    uint32_t dsl = (R(DMACH(ch, CH_CR)) >> CH_CR_DSL_SHIFT) & 7;
    uint32_t stride = DESC_SIZE + dsl * dc->bus_width;

    if (addr < base ||
        (addr - base) / stride + 1 >= dwc_eqos_ring_len(s, ch, rx)) {
        return base;
    }
    return addr + stride;
}

/* ---- Transmit -------------------------------------------------------- */

static unsigned dwc_eqos_tx_limit(DwcEqosState *s)
{
    uint32_t cr = R(MACCR);

    if (cr & MACCR_JD) {
        return DWC_EQOS_MAX_FRAME - 1;
    }
    return cr & MACCR_JE ? 10240 : 2048;
}

/*
 * Append a TX buffer to the packet.  Returns false on a DMA error
 * (reported); a packet over @limit only sets @jabber.
 */
static bool dwc_eqos_tx_buf(DwcEqosState *s, uint32_t addr, unsigned len,
                            unsigned *total, unsigned limit, bool *jabber)
{
    if (!len || *jabber) {
        return true;
    }
    if (*total + len > limit) {
        *jabber = true;
        return true;
    }
    if (!dwc_eqos_dma_read(s, addr, s->tx_frame + *total, len)) {
        dwc_eqos_bus_error(s, false, 0, addr);
        return false;
    }
    *total += len;
    return true;
}

/*
 * Transmit the packet (or consume the context descriptor) at the
 * current descriptor of channel 0.  Returns true when one was consumed
 * and the channel goes on.
 */
static bool dwc_eqos_tx_packet(DwcEqosState *s, unsigned ring_len,
                               unsigned *budget)
{
    uint32_t start = R(DMACH(0, CH_CATXDR));
    uint32_t tail = R(DMACH(0, CH_TXDTPR));
    uint32_t addr = start, last_buf = R(DMACH(0, CH_CATXBR));
    unsigned limit = dwc_eqos_tx_limit(s);
    unsigned n = 0, len = 0, i;
    bool ioc = false, jabber = false, drop = false, error = false;
    uint32_t d[4], wb;

    for (;;) {
        if (addr == tail) {
            /* suspended; a packet without its LD waits for a later kick */
            return false;
        }
        if (*budget == 0) {
            qemu_log_mask(LOG_GUEST_ERROR, "%s: TX descriptor budget of a "
                          "kick exhausted at 0x%08" PRIx32 "\n",
                          TYPE_DWC_EQOS, addr);
            return false;
        }
        (*budget)--;
        if (!dwc_eqos_desc_read(s, addr, d)) {
            dwc_eqos_bus_error(s, false, SR_EB_DESC, addr);
            return false;
        }
        if (!(d[3] & TDES3_OWN)) {
            dwc_eqos_chan_status(s, 0, SR_TBU);
            return false;
        }
        if (d[3] & TDES3_CTXT) {
            if (n == 0) {
                /* context descriptor: MSS, VLAN or timestamp, ignored */
                d[3] = cpu_to_le32(d[3] & ~TDES3_OWN);
                if (!dwc_eqos_dma_write(s, addr + 12, &d[3], 4)) {
                    dwc_eqos_bus_error(s, false, SR_EB_DESC | SR_EB_WRITE,
                                       addr);
                    return false;
                }
                R(DMACH(0, CH_CATXDR)) = dwc_eqos_desc_next(s, 0, false,
                                                            addr);
                return true;
            }
            qemu_log_mask(LOG_GUEST_ERROR, "%s: TX context descriptor "
                          "inside a packet at 0x%08" PRIx32 "\n",
                          TYPE_DWC_EQOS, addr);
            drop = error = true;
        } else {
            if (n == 0 && !(d[3] & TDES3_FD)) {
                qemu_log_mask(LOG_GUEST_ERROR, "%s: TX packet starts "
                              "without FD at 0x%08" PRIx32 "\n",
                              TYPE_DWC_EQOS, addr);
            }
            if (d[3] & TDES3_TSE) {
                qemu_log_mask(LOG_UNIMP, "%s: TCP segmentation offload\n",
                              TYPE_DWC_EQOS);
                drop = true;
            }
            if ((d[3] & (TDES3_CIC_MASK | TDES3_SAIC_MASK)) ||
                (d[2] & TDES2_VTIR_MASK)) {
                qemu_log_mask(LOG_UNIMP, "%s: TX checksum, address or "
                              "VLAN insertion\n", TYPE_DWC_EQOS);
            }
            if (!dwc_eqos_tx_buf(s, d[0], d[2] & TDES2_B1L_MASK, &len,
                                 limit, &jabber) ||
                !dwc_eqos_tx_buf(s, d[1],
                                 (d[2] >> TDES2_B2L_SHIFT) & TDES2_B1L_MASK,
                                 &len, limit, &jabber)) {
                return false;
            }
            if (d[2] & TDES2_B1L_MASK) {
                last_buf = d[0];
            }
            if ((d[2] >> TDES2_B2L_SHIFT) & TDES2_B1L_MASK) {
                last_buf = d[1];
            }
            ioc |= d[2] & TDES2_IOC;
        }
        n++;
        addr = dwc_eqos_desc_next(s, 0, false, addr);
        if (d[3] & TDES3_LD) {
            break;
        }
        if (n >= ring_len) {
            qemu_log_mask(LOG_GUEST_ERROR, "%s: TX packet without LD "
                          "fills the whole ring\n", TYPE_DWC_EQOS);
            drop = error = true;
            break;
        }
    }

    if (jabber) {
        qemu_log_mask(LOG_GUEST_ERROR, "%s: TX packet over %u bytes "
                      "dropped (jabber timeout)\n", TYPE_DWC_EQOS, limit);
    } else if (!drop && rtl8211f_phy_link_ok(&s->phy)) {
        qemu_send_packet(qemu_get_queue(s->nic), s->tx_frame, len);
    }

    /* close the descriptors; status in the last one */
    addr = start;
    for (i = 0; i < n; i++) {
        wb = 0;
        if (i == 0) {
            wb |= TDES3_FD;
        }
        if (i == n - 1) {
            wb |= TDES3_LD;
            if (jabber) {
                wb |= TDES3_WB_ES | TDES3_WB_JT;
            } else if (error) {
                wb |= TDES3_WB_ES;
            }
        }
        wb = cpu_to_le32(wb);
        if (!dwc_eqos_dma_write(s, addr + 12, &wb, 4)) {
            dwc_eqos_bus_error(s, false, SR_EB_DESC | SR_EB_WRITE, addr);
            return false;
        }
        addr = dwc_eqos_desc_next(s, 0, false, addr);
    }
    R(DMACH(0, CH_CATXDR)) = addr;
    R(DMACH(0, CH_CATXBR)) = last_buf;
    if (ioc) {
        dwc_eqos_chan_status(s, 0, SR_TI);
    }
    return true;
}

static void dwc_eqos_tx(DwcEqosState *s)
{
    unsigned ring_len, budget;

    if (s->in_tx || s->tx_halted || !(R(DMACH(0, CH_TXCR)) & CH_TXCR_ST) ||
        !(R(MACCR) & MACCR_TE)) {
        return;
    }
    s->in_tx = true;
    ring_len = dwc_eqos_ring_len(s, 0, false);
    budget = 2 * ring_len;
    while (!s->tx_halted && dwc_eqos_tx_packet(s, ring_len, &budget)) {
        /* next packet */
    }
    s->in_tx = false;
    dwc_eqos_update_irq(s);
}

/* ---- Receive --------------------------------------------------------- */

static bool dwc_eqos_rx_enabled(DwcEqosState *s)
{
    return (R(MACCR) & MACCR_RE) && (R(MACRXQC0R) & 3);
}

static bool dwc_eqos_can_receive(NetClientState *nc)
{
    DwcEqosState *s = qemu_get_nic_opaque(nc);

    if (!dwc_eqos_rx_enabled(s)) {
        /* the MAC drops the packet */
        return true;
    }
    return (R(DMACH(0, CH_RXCR)) & CH_RXCR_SR) && !s->rx_halted &&
           !s->rx_suspended;
}

static void dwc_eqos_flush(DwcEqosState *s)
{
    if (s->nic && dwc_eqos_can_receive(qemu_get_queue(s->nic))) {
        qemu_flush_queued_packets(qemu_get_queue(s->nic));
    }
}

static bool dwc_eqos_hash_match(DwcEqosState *s, const uint8_t *da)
{
    unsigned bin = revbit32(~net_crc32_le(da, ETH_ALEN)) >> 26;

    return (R(MACHT0R + (bin >> 5) * 4) >> (bin & 31)) & 1;
}

static bool dwc_eqos_perfect_match(DwcEqosState *s, const uint8_t *da)
{
    unsigned i, b;

    for (i = 0; i < MACA_NUM; i++) {
        uint32_t hr = R(MACA0HR + i * 8);
        uint32_t lr = R(MACA0HR + i * 8 + 4);
        uint32_t mbc = i ? (hr >> 24) & 0x3f : 0;
        uint8_t addr[ETH_ALEN] = {
            lr, lr >> 8, lr >> 16, lr >> 24, hr, hr >> 8,
        };
        bool match = true;

        if (i && !(hr & MACAHR_AE)) {
            continue;
        }
        if (hr & MACAHR_SA) {
            /* a source address filter entry */
            continue;
        }
        for (b = 0; b < ETH_ALEN; b++) {
            if (!(mbc & (1u << b)) && addr[b] != da[b]) {
                match = false;
                break;
            }
        }
        if (match) {
            return true;
        }
    }
    return false;
}

static bool dwc_eqos_filter(DwcEqosState *s, const uint8_t *buf, size_t size)
{
    uint32_t pfr = R(MACPFR);
    unsigned pcf = (pfr >> MACPFR_PCF_SHIFT) & 3;
    bool hash, match;

    if (size < ETH_HLEN) {
        return false;
    }
    if (lduw_be_p(buf + 12) == ETH_TYPE_PAUSE && pcf < 2) {
        return false;
    }
    if (pfr & (MACPFR_PR | MACPFR_RA)) {
        return true;
    }
    if (is_broadcast_ether_addr(buf)) {
        return !(pfr & MACPFR_DBF);
    }
    if (is_multicast_ether_addr(buf)) {
        if (pfr & MACPFR_PM) {
            return true;
        }
        hash = pfr & MACPFR_HMC;
    } else {
        hash = pfr & MACPFR_HUC;
    }
    if (hash) {
        match = dwc_eqos_hash_match(s, buf) ||
                ((pfr & MACPFR_HPF) && dwc_eqos_perfect_match(s, buf));
    } else {
        match = dwc_eqos_perfect_match(s, buf);
    }
    return (pfr & MACPFR_DAIF) ? !match : match;
}

/* Largest packet (with FCS) received without a giant packet error */
static unsigned dwc_eqos_rx_limit(DwcEqosState *s, const uint8_t *buf)
{
    uint32_t cr = R(MACCR);

    if (cr & MACCR_WD) {
        return DWC_EQOS_MAX_FRAME - 1;
    }
    if (cr & MACCR_JE) {
        return 9018;
    }
    if (cr & MACCR_S2KP) {
        return 2000;
    }
    if (cr & MACCR_GPSLCE) {
        return R(MACECR) & 0x3fff;
    }
    return lduw_be_p(buf + 12) == ETH_P_VLAN ? 1522 : 1518;
}

static void dwc_eqos_rx_wdt_expired(void *opaque)
{
    DwcEqosState *s = opaque;

    dwc_eqos_chan_status(s, 0, SR_RI);
}

static void dwc_eqos_rx_wdt_arm(DwcEqosState *s)
{
    uint32_t iwtr = R(DMACH(0, CH_RXIWTR));
    uint64_t ticks = (uint64_t)(iwtr & 0xff) * (256u << ((iwtr >> 16) & 3));
    uint64_t ns;

    if (!ticks || timer_pending(s->rx_wdt)) {
        return;
    }
    /* an unclocked core counts at 1 GHz */
    ns = clock_is_enabled(s->hclk) ? clock_ticks_to_ns(s->hclk, ticks)
                                   : ticks;
    timer_mod(s->rx_wdt, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + ns);
}

static ssize_t dwc_eqos_receive(NetClientState *nc, const uint8_t *buf,
                                size_t size)
{
    DwcEqosState *s = qemu_get_nic_opaque(nc);
    DwcEqosClass *dc = DWC_EQOS_GET_CLASS(s);
    uint32_t tail = R(DMACH(0, CH_RXDTPR));
    uint32_t addr, last_buf = R(DMACH(0, CH_CARXBR));
    unsigned ring_len, rbsz, flen, cap, off, n, i, b;
    bool type, giant, ioc = false;
    uint32_t d[4], wb[4];

    if (!dwc_eqos_rx_enabled(s) || !rtl8211f_phy_link_ok(&s->phy)) {
        return size;
    }
    if (!dwc_eqos_can_receive(nc)) {
        return 0;
    }
    if (size > DWC_EQOS_MAX_FRAME - ETH_FCS_SIZE ||
        !dwc_eqos_filter(s, buf, size)) {
        return size;
    }

    memcpy(s->rx_frame, buf, size);
    flen = size;
    if (flen < ETH_MIN_FRAME) {
        memset(s->rx_frame + flen, 0, ETH_MIN_FRAME - flen);
        flen = ETH_MIN_FRAME;
    }
    giant = flen + ETH_FCS_SIZE > dwc_eqos_rx_limit(s, buf);
    if (giant && !(R(MTLQ(0, MTLQ_RXOMR)) & MTLQ_RXOMR_FEP)) {
        return size;
    }
    type = lduw_be_p(buf + 12) >= ETH_TYPE_MIN;
    if (!(R(MACCR) & (type ? MACCR_CST : MACCR_ACS))) {
        stl_le_p(s->rx_frame + flen, crc32(0, s->rx_frame, flen));
        flen += ETH_FCS_SIZE;
    }

    rbsz = ((R(DMACH(0, CH_RXCR)) >> 1) & 0x3fff) & ~(dc->bus_width - 1);
    if (!rbsz) {
        qemu_log_mask(LOG_GUEST_ERROR, "%s: RX buffer size is 0, packet "
                      "dropped\n", TYPE_DWC_EQOS);
        return size;
    }
    ring_len = dwc_eqos_ring_len(s, 0, true);

    /* enough owned descriptors for the whole packet? */
    addr = R(DMACH(0, CH_CARXDR));
    for (n = 0, cap = 0; cap < flen; n++) {
        if (n >= ring_len) {
            qemu_log_mask(LOG_GUEST_ERROR, "%s: RX packet of %u bytes "
                          "larger than the ring, dropped\n",
                          TYPE_DWC_EQOS, flen);
            return size;
        }
        /* the DMA stops when it advances onto the tail (see above) */
        if (n ? addr == tail : s->rx_at_tail) {
            s->rx_suspended = true;
            dwc_eqos_chan_status(s, 0, SR_RBU);
            return 0;
        }
        if (!dwc_eqos_desc_read(s, addr, d)) {
            dwc_eqos_bus_error(s, true, SR_EB_DESC, addr);
            return 0;
        }
        if (!(d[3] & RDES3_OWN)) {
            s->rx_suspended = true;
            dwc_eqos_chan_status(s, 0, SR_RBU);
            return 0;
        }
        cap += (d[3] & RDES3_BUF1V ? rbsz : 0) +
               (d[3] & RDES3_BUF2V ? rbsz : 0);
        addr = dwc_eqos_desc_next(s, 0, true, addr);
    }

    addr = R(DMACH(0, CH_CARXDR));
    for (i = 0, off = 0; i < n; i++) {
        if (!dwc_eqos_desc_read(s, addr, d)) {
            dwc_eqos_bus_error(s, true, SR_EB_DESC, addr);
            return size;
        }
        ioc |= d[3] & RDES3_IOC;
        for (b = 0; b < 2 && off < flen; b++) {
            uint32_t baddr = b ? d[2] : d[0];
            unsigned chunk = MIN(rbsz, flen - off);

            if (!(d[3] & (b ? RDES3_BUF2V : RDES3_BUF1V))) {
                continue;
            }
            if (!dwc_eqos_dma_write(s, baddr, s->rx_frame + off, chunk)) {
                dwc_eqos_bus_error(s, true, SR_EB_WRITE, baddr);
                return size;
            }
            off += chunk;
            last_buf = baddr;
        }
        wb[0] = wb[1] = wb[2] = 0;
        wb[3] = i == 0 ? RDES3_WB_FD : 0;
        if (i == n - 1) {
            wb[3] |= RDES3_WB_LD | (flen & RDES3_WB_PL_MASK);
            if (type) {
                wb[3] |= RDES3_WB_LT_TYPE << RDES3_WB_LT_SHIFT;
            }
            if (giant) {
                wb[3] |= RDES3_WB_ES | RDES3_WB_GP;
            }
        }
        wb[3] = cpu_to_le32(wb[3]);
        if (!dwc_eqos_dma_write(s, addr, wb, DESC_SIZE)) {
            dwc_eqos_bus_error(s, true, SR_EB_DESC | SR_EB_WRITE, addr);
            return size;
        }
        addr = dwc_eqos_desc_next(s, 0, true, addr);
    }
    R(DMACH(0, CH_CARXDR)) = addr;
    R(DMACH(0, CH_CARXBR)) = last_buf;
    s->rx_at_tail = addr == tail;

    if (ioc) {
        timer_del(s->rx_wdt);
        dwc_eqos_chan_status(s, 0, SR_RI);
    } else {
        dwc_eqos_rx_wdt_arm(s);
    }
    return size;
}

static void dwc_eqos_set_link(NetClientState *nc)
{
    DwcEqosState *s = qemu_get_nic_opaque(nc);

    rtl8211f_phy_set_link(&s->phy, !nc->link_down);
}

/* ---- MDIO ------------------------------------------------------------ */

static void dwc_eqos_mdio(DwcEqosState *s)
{
    uint32_t ar = R(MACMDIOAR);
    unsigned pa = (ar >> MDIOAR_PA_SHIFT) & 0x1f;
    unsigned rda = (ar >> MDIOAR_RDA_SHIFT) & 0x1f;
    unsigned goc = (ar >> MDIOAR_GOC_SHIFT) & 3;
    uint32_t data = 0xffff;

    if (!(ar & MDIOAR_GB)) {
        return;
    }
    if (ar & MDIOAR_C45E) {
        qemu_log_mask(LOG_UNIMP, "%s: Clause 45 MDIO frame\n",
                      TYPE_DWC_EQOS);
    } else if (pa == s->phy_addr) {
        if (goc == MDIOAR_GOC_READ) {
            data = rtl8211f_phy_read(&s->phy, rda);
        } else if (goc == MDIOAR_GOC_WRITE) {
            rtl8211f_phy_write(&s->phy, rda, R(MACMDIODR) & 0xffff);
        } else {
            qemu_log_mask(LOG_GUEST_ERROR, "%s: MDIO operation %u\n",
                          TYPE_DWC_EQOS, goc);
        }
    }
    if (goc == MDIOAR_GOC_READ) {
        R(MACMDIODR) = (R(MACMDIODR) & 0xffff0000) | data;
    }
    /* the MDIO frame completes at once */
    R(MACMDIOAR) &= ~MDIOAR_GB;
}

/* ---- Registers ------------------------------------------------------- */

static void dwc_eqos_reset_regs(DwcEqosState *s)
{
    DwcEqosClass *dc = DWC_EQOS_GET_CLASS(s);
    size_t i;
    unsigned q;

    memset(s->regs, 0, sizeof(s->regs));
    for (i = 0; i < ARRAY_SIZE(dwc_eqos_regs); i++) {
        R(dwc_eqos_regs[i].offset) = dwc_eqos_regs[i].reset;
    }
    for (q = 0; q < dc->num_queues; q++) {
        for (i = 0; i < ARRAY_SIZE(dwc_eqos_queue_regs); i++) {
            R(MTLQ(q, dwc_eqos_queue_regs[i].offset)) =
                dwc_eqos_queue_regs[i].reset;
        }
    }
    R(MACVR) = dc->macvr;
    for (i = 0; i < 4; i++) {
        R(MACHWF0R + i * 4) = dc->hwf[i];
    }
    s->rx_suspended = false;
    s->rx_at_tail = false;
    s->tx_halted = false;
    s->rx_halted = false;
    if (s->rx_wdt) {
        timer_del(s->rx_wdt);
    }
    if (s->nic) {
        /* the MTL FIFOs are emptied: drop what QEMU queued for the MAC */
        qemu_flush_or_purge_queued_packets(qemu_get_queue(s->nic), true);
    }
}

static uint64_t dwc_eqos_read(void *opaque, hwaddr offset, unsigned size)
{
    DwcEqosState *s = opaque;
    const DwcEqosReg *r = dwc_eqos_reg(s, offset);
    uint32_t val, tps = 0, rps = 0;

    if (!r) {
        qemu_log_mask(LOG_GUEST_ERROR, "%s: read of reserved offset 0x%"
                      HWADDR_PRIx "\n", TYPE_DWC_EQOS, offset);
        return 0;
    }
    switch (offset) {
    case MTLISR:
        return dwc_eqos_mtlisr(s);
    case DMAISR:
        return dwc_eqos_dmaisr(s);
    case DMADSR:
        /* TPS: 0 stopped, 6 suspended; RPS: 0 stopped, 3 waiting, 4 susp */
        if ((R(DMACH(0, CH_TXCR)) & CH_TXCR_ST) && !s->tx_halted) {
            tps = 6;
        }
        if ((R(DMACH(0, CH_RXCR)) & CH_RXCR_SR) && !s->rx_halted) {
            rps = s->rx_suspended ? 4 : 3;
        }
        val = (rps << 8) | (tps << 12);
        if (DWC_EQOS_GET_CLASS(s)->num_tx_channels > 1 &&
            (R(DMACH(1, CH_TXCR)) & CH_TXCR_ST)) {
            val |= 6u << 20;
        }
        return val;
    default:
        break;
    }
    if (r->kind == REG_RAZ || r->kind == REG_RAZ_UNIMP) {
        return 0;
    }
    return R(offset);
}

static void dwc_eqos_write_chan(DwcEqosState *s, unsigned ch, hwaddr rel,
                                uint32_t old, uint32_t val)
{
    uint32_t now = R(DMACH(ch, rel));

    switch (rel) {
    case CH_TXCR:
        if ((old & CH_TXCR_ST) && !(now & CH_TXCR_ST)) {
            dwc_eqos_chan_status(s, ch, SR_TPS);
        }
        if (ch != 0) {
            if (now & CH_TXCR_ST) {
                qemu_log_mask(LOG_UNIMP, "%s: TX DMA channel %u\n",
                              TYPE_DWC_EQOS, ch);
            }
            break;
        }
        if (!(old & CH_TXCR_ST) && (now & CH_TXCR_ST)) {
            s->tx_halted = false;
            dwc_eqos_tx(s);
        }
        break;
    case CH_RXCR:
        if ((old & CH_RXCR_SR) && !(now & CH_RXCR_SR)) {
            timer_del(s->rx_wdt);
            dwc_eqos_chan_status(s, ch, SR_RPS);
        }
        if (!(old & CH_RXCR_SR) && (now & CH_RXCR_SR)) {
            s->rx_halted = false;
            s->rx_suspended = false;
            dwc_eqos_flush(s);
        }
        break;
    case CH_TXDLAR:
        /* the list address is the next descriptor to fetch */
        R(DMACH(ch, CH_CATXDR)) = now;
        break;
    case CH_RXDLAR:
        R(DMACH(ch, CH_CARXDR)) = now;
        s->rx_at_tail = false;
        break;
    case CH_TXDTPR:
        if (ch == 0) {
            dwc_eqos_tx(s);
        }
        break;
    case CH_RXDTPR:
        /*
         * Resume, also for a tail equal to the current descriptor
         * (Linux stmmac refill; see the top of the file).
         */
        s->rx_suspended = false;
        s->rx_at_tail = false;
        dwc_eqos_flush(s);
        break;
    case CH_RXIWTR:
        if (!(now & 0xff)) {
            timer_del(s->rx_wdt);
        }
        break;
    case CH_IER:
        dwc_eqos_chan_summary(s, ch);
        dwc_eqos_update_irq(s);
        break;
    case CH_SR:
        now = old & ~(val & SR_W1C);
        if (!(now & SR_FBE)) {
            now &= ~((SR_EB_MASK << SR_TEB_SHIFT) |
                     (SR_EB_MASK << SR_REB_SHIFT));
        }
        R(DMACH(ch, CH_SR)) = now;
        dwc_eqos_chan_summary(s, ch);
        dwc_eqos_update_irq(s);
        break;
    default:
        break;
    }
}

static void dwc_eqos_write(void *opaque, hwaddr offset, uint64_t value,
                           unsigned size)
{
    DwcEqosState *s = opaque;
    const DwcEqosReg *r = dwc_eqos_reg(s, offset);
    uint32_t val = value, old;

    if (!r) {
        qemu_log_mask(LOG_GUEST_ERROR, "%s: write to reserved offset 0x%"
                      HWADDR_PRIx "\n", TYPE_DWC_EQOS, offset);
        return;
    }
    switch (r->kind) {
    case REG_RO:
        qemu_log_mask(LOG_GUEST_ERROR, "%s: write to read-only register "
                      "0x%" HWADDR_PRIx "\n", TYPE_DWC_EQOS, offset);
        return;
    case REG_STUB:
    case REG_RAZ_UNIMP:
        qemu_log_mask(LOG_UNIMP, "%s: register 0x%" HWADDR_PRIx
                      " (0x%08" PRIx32 ")\n", TYPE_DWC_EQOS, offset, val);
        return;
    case REG_RAZ:
        return;
    default:
        break;
    }

    if (offset == DMAMR && (val & DMAMR_SWR)) {
        /* software reset of MAC, MTL and DMA; completes at once */
        dwc_eqos_reset_regs(s);
        dwc_eqos_update_irq(s);
        return;
    }

    old = R(offset);
    R(offset) = (old & ~r->wmask) | (val & r->wmask);

    if (offset >= DMACH_BASE) {
        dwc_eqos_write_chan(s, (offset - DMACH_BASE) / DMACH_STRIDE,
                            (offset - DMACH_BASE) % DMACH_STRIDE, old, val);
        return;
    }
    if (offset >= MTLQ_BASE && offset < DMAMR &&
        (offset - MTLQ_BASE) % MTLQ_STRIDE == MTLQ_ICSR) {
        /* the status bits are write-1-to-clear */
        R(offset) &= ~(val & MTLQ_ICSR_STATUS);
        dwc_eqos_update_irq(s);
        return;
    }

    switch (offset) {
    case MACCR:
        if (val & MACCR_LM) {
            qemu_log_mask(LOG_UNIMP, "%s: MAC loopback\n", TYPE_DWC_EQOS);
        }
        if (!(old & MACCR_TE) && (val & MACCR_TE)) {
            dwc_eqos_tx(s);
        }
        if (!(old & MACCR_RE) && (val & MACCR_RE)) {
            dwc_eqos_flush(s);
        }
        break;
    case MACPFR:
        if (val & (MACPFR_SAIF | MACPFR_SAF | MACPFR_VTFE | MACPFR_IPFE)) {
            qemu_log_mask(LOG_UNIMP, "%s: SA, VLAN or L3/L4 filtering\n",
                          TYPE_DWC_EQOS);
        }
        break;
    case MACRXQC0R:
        dwc_eqos_flush(s);
        break;
    case MACIER:
        dwc_eqos_update_irq(s);
        break;
    case MACMDIOAR:
        dwc_eqos_mdio(s);
        break;
    default:
        break;
    }
}

static const MemoryRegionOps dwc_eqos_ops = {
    .read = dwc_eqos_read,
    .write = dwc_eqos_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 4,
        .max_access_size = 4,
        .unaligned = false,
    },
};

/* ---- Device ---------------------------------------------------------- */

static NetClientInfo dwc_eqos_net_info = {
    .type = NET_CLIENT_DRIVER_NIC,
    .size = sizeof(NICState),
    .can_receive = dwc_eqos_can_receive,
    .receive = dwc_eqos_receive,
    .link_status_changed = dwc_eqos_set_link,
};

static void dwc_eqos_reset_enter(Object *obj, ResetType type)
{
    DwcEqosState *s = DWC_EQOS(obj);

    dwc_eqos_reset_regs(s);
    rtl8211f_phy_reset(&s->phy);
}

static void dwc_eqos_reset_hold(Object *obj, ResetType type)
{
    dwc_eqos_update_irq(DWC_EQOS(obj));
}

static void dwc_eqos_init(Object *obj)
{
    DwcEqosState *s = DWC_EQOS(obj);
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);

    memory_region_init_io(&s->iomem, obj, &dwc_eqos_ops, s, TYPE_DWC_EQOS,
                          DWC_EQOS_MMIO_SIZE);
    sysbus_init_mmio(sbd, &s->iomem);
    sysbus_init_irq(sbd, &s->irq);
    s->hclk = qdev_init_clock_in(DEVICE(obj), "hclk", NULL, NULL, 0);
}

static void dwc_eqos_realize(DeviceState *dev, Error **errp)
{
    DwcEqosState *s = DWC_EQOS(dev);
    DwcEqosClass *dc = DWC_EQOS_GET_CLASS(s);

    assert(dc->num_tx_channels >= 1 &&
           dc->num_tx_channels <= DWC_EQOS_MAX_CHANNELS);
    assert(dc->num_rx_channels >= 1 &&
           dc->num_rx_channels <= DWC_EQOS_MAX_CHANNELS);
    assert(dc->num_queues >= 1 && dc->num_queues <= DWC_EQOS_MAX_QUEUES);
    assert(dc->bus_width == 4 || dc->bus_width == 8 || dc->bus_width == 16);

    if (s->phy_addr > 31) {
        error_setg(errp, "%s: 'phy-addr' %u is not an MDIO address",
                   TYPE_DWC_EQOS, s->phy_addr);
        return;
    }
    if (s->dma_mr) {
        address_space_init(&s->dma_as, s->dma_mr, "dwc-eqos-dma");
    }
    qemu_macaddr_default_if_unset(&s->conf.macaddr);
    s->nic = qemu_new_nic(&dwc_eqos_net_info, &s->conf,
                          object_get_typename(OBJECT(dev)), dev->id,
                          &dev->mem_reentrancy_guard, s);
    qemu_format_nic_info_str(qemu_get_queue(s->nic), s->conf.macaddr.a);
    s->rx_wdt = timer_new_ns(QEMU_CLOCK_VIRTUAL, dwc_eqos_rx_wdt_expired, s);
    s->phy.link = !qemu_get_queue(s->nic)->link_down;
}

static void dwc_eqos_unrealize(DeviceState *dev)
{
    DwcEqosState *s = DWC_EQOS(dev);

    timer_free(s->rx_wdt);
    s->rx_wdt = NULL;
    qemu_del_nic(s->nic);
    s->nic = NULL;
    if (s->dma_mr) {
        address_space_destroy(&s->dma_as);
    }
    qemu_irq_lower(s->irq);
}

static int dwc_eqos_post_load(void *opaque, int version_id)
{
    DwcEqosState *s = opaque;

    /*
     * The netdev link state is not migrated: take it from the PHY, as
     * e1000 and virtio-net take it from their status registers.
     */
    qemu_get_queue(s->nic)->link_down = !s->phy.link;
    /* re-drive the line: a pending interrupt must survive migration */
    dwc_eqos_update_irq(s);
    return 0;
}

static const VMStateDescription dwc_eqos_vmstate = {
    .name = TYPE_DWC_EQOS,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = dwc_eqos_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_ARRAY(regs, DwcEqosState, DWC_EQOS_NUM_REGS),
        VMSTATE_BOOL(rx_suspended, DwcEqosState),
        VMSTATE_BOOL(rx_at_tail, DwcEqosState),
        VMSTATE_BOOL(tx_halted, DwcEqosState),
        VMSTATE_BOOL(rx_halted, DwcEqosState),
        VMSTATE_TIMER_PTR(rx_wdt, DwcEqosState),
        VMSTATE_RTL8211F_PHY(phy, DwcEqosState),
        VMSTATE_CLOCK(hclk, DwcEqosState),
        VMSTATE_END_OF_LIST()
    },
};

static const Property dwc_eqos_properties[] = {
    DEFINE_NIC_PROPERTIES(DwcEqosState, conf),
    DEFINE_PROP_LINK("dma-memory", DwcEqosState, dma_mr, TYPE_MEMORY_REGION,
                     MemoryRegion *),
    DEFINE_PROP_UINT8("phy-addr", DwcEqosState, phy_addr, 0),
};

static void dwc_eqos_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);

    dc->desc = "Synopsys DWC Ethernet QoS MAC";
    dc->realize = dwc_eqos_realize;
    dc->unrealize = dwc_eqos_unrealize;
    dc->vmsd = &dwc_eqos_vmstate;
    device_class_set_props(dc, dwc_eqos_properties);
    rc->phases.enter = dwc_eqos_reset_enter;
    rc->phases.hold = dwc_eqos_reset_hold;
    set_bit(DEVICE_CATEGORY_NETWORK, dc->categories);
}

static const TypeInfo dwc_eqos_types[] = {
    {
        .name = TYPE_DWC_EQOS,
        .parent = TYPE_SYS_BUS_DEVICE,
        .instance_size = sizeof(DwcEqosState),
        .instance_init = dwc_eqos_init,
        .class_size = sizeof(DwcEqosClass),
        .class_init = dwc_eqos_class_init,
        .abstract = true,
    },
};

DEFINE_TYPES(dwc_eqos_types)
