/*
 * STM32 SDMMC controller emulation (SDMMC1/SDMMC2)
 *
 * Behaviour follows RM0436 (STM32MP157 SDMMC interface) and the register
 * set used by the Linux mmci-stm32 driver.
 *
 * RM0436 SDMMC has no card-detect input or status bit; boards report
 * card presence through a GPIO.  The named output GPIO "card-inserted"
 * (sdbus_init_card_inserted_gpio()) is high while the slot holds a card
 * with media, for the board to wire to its card-detect GPIO input.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "hw/core/clock.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "hw/sd/sd.h"
#include "hw/sd/stm32-sdmmc.h"
#include "migration/vmstate.h"
#include "qom/object.h"
#include "system/dma.h"

OBJECT_DECLARE_SIMPLE_TYPE(STM32MP1SDMMCState, STM32MP1_SDMMC)

#define STM32_SDMMC_FIFO_WORDS 16
#define STM32_SDMMC_FIFO_BYTES (STM32_SDMMC_FIFO_WORDS * 4)

/* Register offsets */
#define SDMMC_POWER       0x000
#define SDMMC_CLKCR       0x004
#define SDMMC_ARGR        0x008
#define SDMMC_CMDR        0x00c
#define SDMMC_RESPCMDR    0x010
#define SDMMC_RESP1R      0x014
#define SDMMC_RESP2R      0x018
#define SDMMC_RESP3R      0x01c
#define SDMMC_RESP4R      0x020
#define SDMMC_DTIMER      0x024
#define SDMMC_DLENR       0x028
#define SDMMC_DCTRL       0x02c
#define SDMMC_DCNTR       0x030
#define SDMMC_STAR        0x034
#define SDMMC_ICR         0x038
#define SDMMC_MASKR       0x03c
#define SDMMC_ACKTIMER    0x040
#define SDMMC_IDMACTRLR   0x050
#define SDMMC_IDMABSIZER  0x054
#define SDMMC_IDMABASER   0x058
#define SDMMC_IDMALAR     0x064
#define SDMMC_IDMABAR     0x068
#define SDMMC_FIFOR       0x080
#define SDMMC_VERR        0x3f4
#define SDMMC_IPIDR       0x3f8
#define SDMMC_SIDR        0x3fc

/* POWER */
#define POWER_MASK           0x1f

/* CLKCR */
#define CLKCR_MASK           0x003fd3ff

/* CMDR */
#define CMDR_CMDINDEX_MASK   0x3f
#define CMDR_CMDTRANS        (1u << 6)
#define CMDR_CMDSTOP         (1u << 7)
#define CMDR_WAITRESP_SHIFT  8
#define CMDR_WAITRESP_MASK   0x3
#define CMDR_CPSMEN          (1u << 12)
#define CMDR_MASK            0x1ffff

/* DCTRL */
#define DCTRL_DTEN           (1u << 0)
#define DCTRL_DTDIR          (1u << 1)
#define DCTRL_FIFORST        (1u << 13)
#define DCTRL_MASK           0x3fff
/* FIFORST is write-only and never stored in the register state. */
#define DCTRL_STATE_MASK     (DCTRL_MASK & ~DCTRL_FIFORST)

/* DLENR */
#define DLEN_MASK            0x1ffffff

/* ACKTIMER */
#define ACKTIMER_MASK        0x1ffffff

/* IDMA registers */
#define IDMACTRL_IDMAEN      (1u << 0)
#define IDMACTRL_IDMABMODE   (1u << 1)
#define IDMACTRL_MASK        0x3

#define IDMABSIZE_MASK       0x1ffe0

#define IDMABASER_MASK       (~0x3u)

#define IDMALAR_ABR          (1u << 29)
#define IDMALAR_ULS          (1u << 30)
#define IDMALAR_ULA          (1u << 31)
#define IDMALAR_OFFSET_MASK  0xfffc
#define IDMALAR_MASK         (IDMALAR_ULS | IDMALAR_ULA | IDMALAR_ABR | \
                              IDMALAR_OFFSET_MASK)

#define IDMABAR_MASK         (~0x3u)

/* STAR / ICR / MASKR bits */
#define STA_CCRCFAIL         (1u << 0)
#define STA_DCRCFAIL         (1u << 1)
#define STA_CTIMEOUT         (1u << 2)
#define STA_DTIMEOUT         (1u << 3)
#define STA_TXUNDERR         (1u << 4)
#define STA_RXOVERR          (1u << 5)
#define STA_CMDREND          (1u << 6)
#define STA_CMDSENT          (1u << 7)
#define STA_DATAEND          (1u << 8)
#define STA_DBCKEND          (1u << 10)
#define STA_DABORT           (1u << 11)
#define STA_DPSMACT          (1u << 12)
#define STA_CPSMACT          (1u << 13)
#define STA_TXFIFOHE         (1u << 14)
#define STA_RXFIFOHF         (1u << 15)
#define STA_TXFIFOF          (1u << 16)
#define STA_RXFIFOF          (1u << 17)
#define STA_TXFIFOE          (1u << 18)
#define STA_RXFIFOE          (1u << 19)
#define STA_IDMATE           (1u << 27)
#define STA_IDMABTC          (1u << 28)

/* Static flags, cleared by writing the same bit to SDMMC_ICR */
#define STA_STATIC_MASK      (0x00000fffu | 0x1fe00000u)

#define MASKR_MASK           (0x00000fffu | (1u << 14) | (1u << 15) | \
                              (1u << 17) | (1u << 18) | 0x07e00000u | \
                              (1u << 28))

struct STM32MP1SDMMCState {
    SysBusDevice parent_obj;

    MemoryRegion iomem;
    SDBus sdbus;
    qemu_irq irq;
    /*
     * Kernel clock "kclk" (sdmmc_ker_ck): while it is connected and
     * stopped, the CPSM and DPSM do not start (see stm32_sdmmc_clocked)
     */
    Clock *kclk;

    /* Optional DMA address-space override (link "dma-memory") */
    MemoryRegion *dma_mr;
    AddressSpace dma_as;

    uint32_t power;
    uint32_t clkcr;
    uint32_t arg;
    uint32_t cmd;
    uint32_t respcmd;
    uint32_t resp[4];
    uint32_t dtimer;
    uint32_t dlen;
    uint32_t dctrl;
    uint32_t dcnt;
    uint32_t sta;
    uint32_t mask;
    uint32_t acktimer;
    uint32_t idmactrl;
    uint32_t idmabsize;
    uint32_t idmabase;
    uint32_t idmalar;
    uint32_t idmabar;

    uint8_t fifo[STM32_SDMMC_FIFO_BYTES];
    uint32_t fifo_len;
    bool data_active;
    bool data_read;
    uint32_t data_host_done;
    uint32_t data_card_done;
};

static AddressSpace *stm32_sdmmc_dma_as(STM32MP1SDMMCState *s)
{
    return s->dma_mr ? &s->dma_as : &address_space_memory;
}

/*
 * Whether the command and data path state machines run: the kernel
 * clock is running, or not connected at all (a board without RCC gating
 * keeps the controller free-running).
 */
static bool stm32_sdmmc_clocked(STM32MP1SDMMCState *s)
{
    return !clock_has_source(s->kclk) || clock_is_enabled(s->kclk);
}

static uint32_t stm32_sdmmc_status(STM32MP1SDMMCState *s)
{
    uint32_t sta = s->sta;

    if (s->cmd & CMDR_CPSMEN) {
        /* a command waiting for the kernel clock */
        sta |= STA_CPSMACT;
    }

    if (s->data_active) {
        sta |= STA_DPSMACT;
        if (s->data_read) {
            if (s->fifo_len == 0) {
                sta |= STA_RXFIFOE;
            }
            if (s->fifo_len >= STM32_SDMMC_FIFO_BYTES / 2) {
                sta |= STA_RXFIFOHF;
            }
            if (s->fifo_len >= STM32_SDMMC_FIFO_BYTES) {
                sta |= STA_RXFIFOF;
            }
        } else {
            if (s->fifo_len == 0) {
                sta |= STA_TXFIFOE;
            }
            if (s->fifo_len <= STM32_SDMMC_FIFO_BYTES / 2) {
                sta |= STA_TXFIFOHE;
            }
            if (s->fifo_len >= STM32_SDMMC_FIFO_BYTES) {
                sta |= STA_TXFIFOF;
            }
        }
    }

    return sta;
}

static void stm32_sdmmc_update_irq(STM32MP1SDMMCState *s)
{
    qemu_set_irq(s->irq, (stm32_sdmmc_status(s) & s->mask) != 0);
}

static void stm32_sdmmc_data_abort(STM32MP1SDMMCState *s, uint32_t sta,
                                   uint32_t remaining)
{
    s->sta |= sta;
    s->sta &= STA_STATIC_MASK;
    if (sta & STA_IDMATE) {
        /* RM0436: an IDMA error disables subsequent IDMA transfers */
        s->idmactrl &= ~IDMACTRL_IDMAEN;
    }
    s->dcnt = remaining;
    s->data_active = false;
    s->fifo_len = 0;
    s->dctrl &= ~(DCTRL_DTEN | DCTRL_FIFORST);
}

static void stm32_sdmmc_data_done(STM32MP1SDMMCState *s)
{
    s->sta |= STA_DATAEND | STA_DBCKEND;
    s->dcnt = 0;
    s->data_active = false;
    s->fifo_len = 0;
    s->dctrl &= ~(DCTRL_DTEN | DCTRL_FIFORST);
}

static bool stm32_sdmmc_dma_chunk(STM32MP1SDMMCState *s, uint64_t addr,
                                  uint32_t len)
{
    AddressSpace *as = stm32_sdmmc_dma_as(s);
    MemTxAttrs attrs = MEMTXATTRS_UNSPECIFIED;
    g_autofree uint8_t *buf = g_malloc0(len);
    MemTxResult res;

    if (s->data_read) {
        sdbus_read_data(&s->sdbus, buf, len);
        res = dma_memory_write(as, addr, buf, len, attrs);
    } else {
        res = dma_memory_read(as, addr, buf, len, attrs);
        if (res == MEMTX_OK) {
            sdbus_write_data(&s->sdbus, buf, len);
        }
    }

    return res == MEMTX_OK;
}

static uint32_t stm32_sdmmc_idma_errbits(STM32MP1SDMMCState *s)
{
    return STA_IDMATE | (s->data_read ? STA_RXOVERR : STA_TXUNDERR);
}

static void stm32_sdmmc_dma_single(STM32MP1SDMMCState *s)
{
    uint64_t base = s->idmabase & IDMABASER_MASK;
    uint32_t remaining = s->dlen;
    uint64_t offset = 0;

    while (remaining > 0) {
        uint32_t chunk = MIN(remaining, 64 * 1024u);

        if (!stm32_sdmmc_dma_chunk(s, base + offset, chunk)) {
            stm32_sdmmc_data_abort(s, stm32_sdmmc_idma_errbits(s), remaining);
            return;
        }
        offset += chunk;
        remaining -= chunk;
        s->data_host_done += chunk;
        s->data_card_done += chunk;
        s->dcnt = remaining;
    }

    stm32_sdmmc_data_done(s);
}

static bool stm32_sdmmc_dma_load_desc(STM32MP1SDMMCState *s, bool load_size)
{
    AddressSpace *as = stm32_sdmmc_dma_as(s);
    MemTxAttrs attrs = MEMTXATTRS_UNSPECIFIED;
    uint64_t desc_addr;
    uint8_t raw[8];
    uint32_t next_lar, next_base;

    desc_addr = (s->idmabar & IDMABAR_MASK) +
                (s->idmalar & IDMALAR_OFFSET_MASK);
    if (dma_memory_read(as, desc_addr, raw, sizeof(raw), attrs) != MEMTX_OK) {
        return false;
    }
    next_lar = ldl_le_p(&raw[0]);
    next_base = ldl_le_p(&raw[4]);
    if (!(next_lar & IDMALAR_ABR)) {
        return false;
    }
    if (load_size) {
        uint8_t raw_size[4];

        if (dma_memory_read(as, desc_addr + 8, raw_size, sizeof(raw_size),
                            attrs) != MEMTX_OK) {
            return false;
        }
        s->idmabsize = ldl_le_p(raw_size) & IDMABSIZE_MASK;
    }
    s->idmalar = next_lar & IDMALAR_MASK;
    s->idmabase = next_base & IDMABASER_MASK;
    return true;
}

static void stm32_sdmmc_dma_lli(STM32MP1SDMMCState *s)
{
    uint32_t remaining = s->dlen;

    while (remaining > 0) {
        uint32_t bufsize = s->idmabsize & IDMABSIZE_MASK;
        uint32_t chunk;
        uint64_t base;
        bool uls, ula;

        if (bufsize == 0) {
            stm32_sdmmc_data_abort(s, stm32_sdmmc_idma_errbits(s), remaining);
            return;
        }
        chunk = MIN(remaining, bufsize);
        base = s->idmabase & IDMABASER_MASK;
        if (!stm32_sdmmc_dma_chunk(s, base, chunk)) {
            stm32_sdmmc_data_abort(s, stm32_sdmmc_idma_errbits(s), remaining);
            return;
        }
        remaining -= chunk;
        s->data_host_done += chunk;
        s->data_card_done += chunk;
        s->dcnt = remaining;

        if (chunk < bufsize) {
            break;
        }

        uls = (s->idmalar & IDMALAR_ULS) != 0;
        ula = (s->idmalar & IDMALAR_ULA) != 0;
        if (remaining == 0) {
            if (ula) {
                s->sta |= STA_IDMABTC;
            }
            break;
        }
        if (!ula) {
            stm32_sdmmc_data_abort(s, stm32_sdmmc_idma_errbits(s), remaining);
            return;
        }
        s->sta |= STA_IDMABTC;
        if (!stm32_sdmmc_dma_load_desc(s, uls)) {
            stm32_sdmmc_data_abort(s, stm32_sdmmc_idma_errbits(s), remaining);
            return;
        }
    }

    stm32_sdmmc_data_done(s);
}

static void stm32_sdmmc_fifo_consume(STM32MP1SDMMCState *s, uint32_t n)
{
    if (n >= s->fifo_len) {
        s->fifo_len = 0;
        return;
    }
    memmove(s->fifo, s->fifo + n, s->fifo_len - n);
    s->fifo_len -= n;
}

static void stm32_sdmmc_fifo_fill(STM32MP1SDMMCState *s)
{
    uint32_t remaining, space, n;

    if (!s->data_active || !s->data_read) {
        return;
    }
    remaining = s->dlen - s->data_card_done;
    space = STM32_SDMMC_FIFO_BYTES - s->fifo_len;
    if (remaining == 0 || space == 0 || !sdbus_data_ready(&s->sdbus)) {
        return;
    }
    n = MIN(remaining, space);
    sdbus_read_data(&s->sdbus, s->fifo + s->fifo_len, n);
    s->fifo_len += n;
    s->data_card_done += n;
}

static void stm32_sdmmc_fifo_drain(STM32MP1SDMMCState *s)
{
    while (s->fifo_len > 0 && s->data_card_done < s->dlen) {
        uint32_t n;

        if (!sdbus_receive_ready(&s->sdbus)) {
            break;
        }
        n = MIN(s->fifo_len, s->dlen - s->data_card_done);
        sdbus_write_data(&s->sdbus, s->fifo, n);
        s->data_card_done += n;
        stm32_sdmmc_fifo_consume(s, n);
    }
}

static uint32_t stm32_sdmmc_fifo_read(STM32MP1SDMMCState *s)
{
    uint32_t value = 0;
    uint32_t n, i;

    if (!s->data_active || !s->data_read || s->fifo_len == 0) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: unexpected FIFO read\n", __func__);
        return 0;
    }

    n = MIN(s->fifo_len, 4);
    for (i = 0; i < n; i++) {
        value |= (uint32_t)s->fifo[i] << (i * 8);
    }
    stm32_sdmmc_fifo_consume(s, n);
    s->data_host_done += n;
    s->dcnt = s->dlen - s->data_host_done;
    stm32_sdmmc_fifo_fill(s);
    if (s->data_host_done == s->dlen) {
        stm32_sdmmc_data_done(s);
    }
    return value;
}

static void stm32_sdmmc_fifo_write(STM32MP1SDMMCState *s, uint32_t value)
{
    uint32_t remaining, n, i;

    if (!s->data_active || s->data_read) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: unexpected FIFO write\n", __func__);
        return;
    }

    remaining = s->dlen - s->data_host_done;
    if (remaining == 0) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: FIFO write after end of transfer\n", __func__);
        return;
    }
    n = MIN(remaining, 4);
    if (s->fifo_len + n > STM32_SDMMC_FIFO_BYTES) {
        qemu_log_mask(LOG_GUEST_ERROR, "%s: FIFO overflow\n", __func__);
        return;
    }
    for (i = 0; i < n; i++) {
        s->fifo[s->fifo_len + i] = (value >> (i * 8)) & 0xff;
    }
    s->fifo_len += n;
    s->data_host_done += n;
    s->dcnt = s->dlen - s->data_host_done;
    stm32_sdmmc_fifo_drain(s);
    if (s->data_host_done == s->dlen && s->data_card_done == s->dlen &&
        s->fifo_len == 0) {
        stm32_sdmmc_data_done(s);
    }
}

static void stm32_sdmmc_start_data(STM32MP1SDMMCState *s)
{
    if (s->data_active || !stm32_sdmmc_clocked(s)) {
        /* without the kernel clock DTEN stays set until it runs */
        return;
    }
    if (s->dlen == 0) {
        s->dctrl &= ~(DCTRL_DTEN | DCTRL_FIFORST);
        return;
    }

    s->data_read = (s->dctrl & DCTRL_DTDIR) != 0;
    s->fifo_len = 0;
    s->data_host_done = 0;
    s->data_card_done = 0;
    s->dcnt = s->dlen;
    s->data_active = true;

    if (s->data_read) {
        if (!sdbus_data_ready(&s->sdbus)) {
            stm32_sdmmc_data_abort(s, STA_DTIMEOUT, s->dlen);
            return;
        }
    } else {
        if (!sdbus_receive_ready(&s->sdbus)) {
            stm32_sdmmc_data_abort(s, STA_DTIMEOUT, s->dlen);
            return;
        }
    }

    if (s->idmactrl & IDMACTRL_IDMAEN) {
        if (s->idmactrl & IDMACTRL_IDMABMODE) {
            stm32_sdmmc_dma_lli(s);
        } else {
            stm32_sdmmc_dma_single(s);
        }
        return;
    }

    if (s->data_read) {
        stm32_sdmmc_fifo_fill(s);
    }
}

static void stm32_sdmmc_do_command(STM32MP1SDMMCState *s)
{
    SDRequest req;
    uint8_t rsp[16];
    size_t rlen;
    unsigned waitresp = (s->cmd >> CMDR_WAITRESP_SHIFT) & CMDR_WAITRESP_MASK;
    bool error = false;

    req.cmd = s->cmd & CMDR_CMDINDEX_MASK;
    req.arg = s->arg;
    req.crc = 0;
    rlen = sdbus_do_command(&s->sdbus, &req, rsp, sizeof(rsp));

    if (waitresp == 0) {
        s->sta |= STA_CMDSENT;
    } else {
        size_t expected = waitresp == 3 ? 16 : 4;

        if (rlen == 0) {
            s->sta |= STA_CTIMEOUT;
            error = true;
        } else if (rlen != expected) {
            s->sta |= STA_CCRCFAIL;
            error = true;
        } else {
            s->resp[0] = ldl_be_p(&rsp[0]);
            if (rlen == 16) {
                s->resp[1] = ldl_be_p(&rsp[4]);
                s->resp[2] = ldl_be_p(&rsp[8]);
                s->resp[3] = ldl_be_p(&rsp[12]) & ~1u;
            } else {
                s->resp[1] = 0;
                s->resp[2] = 0;
                s->resp[3] = 0;
            }
            if (rlen == 16 || req.cmd == 1 || req.cmd == 41) {
                s->respcmd = 0x3f;
            } else {
                s->respcmd = req.cmd;
            }
            s->sta |= STA_CMDREND;
        }
    }

    s->cmd &= ~CMDR_CPSMEN;

    if (s->cmd & CMDR_CMDSTOP) {
        if (s->data_active) {
            s->sta |= STA_DABORT;
            s->data_active = false;
            s->fifo_len = 0;
            s->dctrl &= ~(DCTRL_DTEN | DCTRL_FIFORST);
        }
        return;
    }

    if ((s->cmd & CMDR_CMDTRANS) && !error) {
        stm32_sdmmc_start_data(s);
    }
}

static void stm32_sdmmc_write_cmd(STM32MP1SDMMCState *s, uint32_t value)
{
    value &= CMDR_MASK;
    if (!(value & CMDR_CPSMEN)) {
        s->cmd = value;
        return;
    }

    if (s->dctrl & DCTRL_DTEN) {
        /*
         * RM0436: when DTEN is set no command is transferred and CPSMEN
         * is cleared to 0.
         */
        s->cmd = value & ~CMDR_CPSMEN;
        return;
    }

    if ((value & CMDR_CMDTRANS) && s->dlen == 0) {
        /* RM0436: no command and no data with DLEN == 0 */
        s->cmd = value & ~CMDR_CPSMEN;
        s->dctrl &= ~(DCTRL_DTEN | DCTRL_FIFORST);
        return;
    }

    s->cmd = value;
    if (!stm32_sdmmc_clocked(s)) {
        /* CPSMEN stays set: the command is sent when the clock runs */
        return;
    }
    stm32_sdmmc_do_command(s);
}

static void stm32_sdmmc_kclk_update(void *opaque, ClockEvent event)
{
    STM32MP1SDMMCState *s = opaque;

    if (!stm32_sdmmc_clocked(s)) {
        return;
    }
    /*
     * Both state machines waited for the clock.  The command goes first:
     * with CMDTRANS it starts the data transfer itself, which then either
     * runs (data_active) or ends and clears DTEN, so the DPSM is started
     * below only if DTEN still waits.
     */
    if (s->cmd & CMDR_CPSMEN) {
        stm32_sdmmc_do_command(s);
    }
    if ((s->dctrl & DCTRL_DTEN) && !s->data_active) {
        stm32_sdmmc_start_data(s);
    }
    stm32_sdmmc_update_irq(s);
}

static uint64_t stm32_sdmmc_read(void *opaque, hwaddr offset, unsigned size)
{
    STM32MP1SDMMCState *s = opaque;

    if (offset >= SDMMC_FIFOR &&
        offset < SDMMC_FIFOR + STM32_SDMMC_FIFO_WORDS * 4) {
        uint32_t val = stm32_sdmmc_fifo_read(s);

        stm32_sdmmc_update_irq(s);
        return val;
    }

    switch (offset) {
    case SDMMC_POWER:
        return s->power;
    case SDMMC_CLKCR:
        return s->clkcr;
    case SDMMC_ARGR:
        return s->arg;
    case SDMMC_CMDR:
        return s->cmd;
    case SDMMC_RESPCMDR:
        return s->respcmd;
    case SDMMC_RESP1R:
        return s->resp[0];
    case SDMMC_RESP2R:
        return s->resp[1];
    case SDMMC_RESP3R:
        return s->resp[2];
    case SDMMC_RESP4R:
        return s->resp[3];
    case SDMMC_DTIMER:
        return s->dtimer;
    case SDMMC_DLENR:
        return s->dlen;
    case SDMMC_DCTRL:
        return s->dctrl;
    case SDMMC_DCNTR:
        return s->dcnt;
    case SDMMC_STAR:
        return stm32_sdmmc_status(s);
    case SDMMC_ICR:
        return 0;
    case SDMMC_MASKR:
        return s->mask;
    case SDMMC_ACKTIMER:
        return s->acktimer;
    case SDMMC_IDMACTRLR:
        return s->idmactrl;
    case SDMMC_IDMABSIZER:
        return s->idmabsize;
    case SDMMC_IDMABASER:
        return s->idmabase;
    case SDMMC_IDMALAR:
        return s->idmalar;
    case SDMMC_IDMABAR:
        return s->idmabar;
    case SDMMC_VERR:
        return 0x20;
    case SDMMC_IPIDR:
        return 0x00140022;
    case SDMMC_SIDR:
        return 0xa3c5dd01;
    default:
        qemu_log_mask(LOG_GUEST_ERROR,
                      "stm32-sdmmc: bad read offset 0x%" HWADDR_PRIx "\n",
                      offset);
        return 0;
    }
}

static void stm32_sdmmc_write(void *opaque, hwaddr offset,
                              uint64_t value, unsigned size)
{
    STM32MP1SDMMCState *s = opaque;
    uint32_t val = value;

    if (offset >= SDMMC_FIFOR &&
        offset < SDMMC_FIFOR + STM32_SDMMC_FIFO_WORDS * 4) {
        stm32_sdmmc_fifo_write(s, val);
        stm32_sdmmc_update_irq(s);
        return;
    }

    switch (offset) {
    case SDMMC_POWER:
        s->power = val & POWER_MASK;
        break;
    case SDMMC_CLKCR:
        s->clkcr = val & CLKCR_MASK;
        break;
    case SDMMC_ARGR:
        s->arg = val;
        break;
    case SDMMC_CMDR:
        stm32_sdmmc_write_cmd(s, val);
        break;
    case SDMMC_DTIMER:
        if (!s->data_active) {
            s->dtimer = val;
        }
        break;
    case SDMMC_DLENR:
        if (!s->data_active) {
            s->dlen = val & DLEN_MASK;
        }
        break;
    case SDMMC_DCTRL:
        if (s->data_active) {
            /*
             * RM0436: FIFORST only affects a held or errored FIFO with
             * IDMA disabled.  Errored transfers end immediately here and
             * transfer hold is not modelled, so ignore it while active.
             */
            break;
        }
        s->dctrl = val & DCTRL_STATE_MASK;
        if (s->dctrl & DCTRL_DTEN) {
            stm32_sdmmc_start_data(s);
        }
        break;
    case SDMMC_ICR:
        s->sta &= ~(val & STA_STATIC_MASK);
        break;
    case SDMMC_MASKR:
        s->mask = val & MASKR_MASK;
        break;
    case SDMMC_ACKTIMER:
        s->acktimer = val & ACKTIMER_MASK;
        break;
    case SDMMC_IDMACTRLR:
        if (!s->data_active) {
            s->idmactrl = val & IDMACTRL_MASK;
        }
        break;
    case SDMMC_IDMABSIZER:
        if (!s->data_active) {
            s->idmabsize = val & IDMABSIZE_MASK;
        }
        break;
    case SDMMC_IDMABASER:
        s->idmabase = val & IDMABASER_MASK;
        break;
    case SDMMC_IDMALAR:
        if (!s->data_active) {
            s->idmalar = val & IDMALAR_MASK;
        }
        break;
    case SDMMC_IDMABAR:
        if (!s->data_active) {
            s->idmabar = val & IDMABAR_MASK;
        }
        break;
    case SDMMC_STAR:
    case SDMMC_RESPCMDR:
    case SDMMC_RESP1R:
    case SDMMC_RESP2R:
    case SDMMC_RESP3R:
    case SDMMC_RESP4R:
    case SDMMC_DCNTR:
    case SDMMC_VERR:
    case SDMMC_IPIDR:
    case SDMMC_SIDR:
        qemu_log_mask(LOG_GUEST_ERROR,
                      "stm32-sdmmc: write to read-only offset "
                      "0x%" HWADDR_PRIx "\n", offset);
        break;
    default:
        qemu_log_mask(LOG_GUEST_ERROR,
                      "stm32-sdmmc: bad write offset 0x%" HWADDR_PRIx "\n",
                      offset);
        break;
    }

    stm32_sdmmc_update_irq(s);
}

static const MemoryRegionOps stm32_sdmmc_ops = {
    .read = stm32_sdmmc_read,
    .write = stm32_sdmmc_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 4,
        .max_access_size = 4,
        .unaligned = false,
    },
    .impl = {
        .min_access_size = 4,
        .max_access_size = 4,
        .unaligned = false,
    },
};

static void stm32_sdmmc_reset(DeviceState *dev)
{
    STM32MP1SDMMCState *s = STM32MP1_SDMMC(dev);

    s->power = 0;
    s->clkcr = 0;
    s->arg = 0;
    s->cmd = 0;
    s->respcmd = 0;
    memset(s->resp, 0, sizeof(s->resp));
    s->dtimer = 0;
    s->dlen = 0;
    s->dctrl = 0;
    s->dcnt = 0;
    s->sta = 0;
    s->mask = 0;
    s->acktimer = 0;
    s->idmactrl = 0;
    s->idmabsize = 0;
    s->idmabase = 0;
    s->idmalar = 0;
    s->idmabar = 0;
    memset(s->fifo, 0, sizeof(s->fifo));
    s->fifo_len = 0;
    s->data_active = false;
    s->data_read = false;
    s->data_host_done = 0;
    s->data_card_done = 0;
    qemu_set_irq(s->irq, 0);
}

static void stm32_sdmmc_reset_hold(Object *obj, ResetType type)
{
    stm32_sdmmc_reset(DEVICE(obj));
}

static void stm32_sdmmc_reset_exit(Object *obj, ResetType type)
{
    STM32MP1SDMMCState *s = STM32MP1_SDMMC(obj);

    /*
     * The card-detect consumer (a GPIO bank) clears its input state in
     * its hold phase: re-drive the slot state only now.
     */
    sdbus_update_card_inserted(&s->sdbus);
}

static int stm32_sdmmc_post_load(void *opaque, int version_id)
{
    STM32MP1SDMMCState *s = opaque;

    if (s->fifo_len > STM32_SDMMC_FIFO_BYTES ||
        s->dlen > DLEN_MASK ||
        s->data_host_done > s->dlen ||
        s->data_card_done > s->dlen ||
        (s->idmactrl & ~IDMACTRL_MASK) ||
        (s->dctrl & ~DCTRL_STATE_MASK) ||
        (s->idmabsize & ~IDMABSIZE_MASK) ||
        (s->idmabase & ~IDMABASER_MASK) ||
        (s->idmalar & ~IDMALAR_MASK) ||
        (s->idmabar & ~IDMABAR_MASK)) {
        return -EINVAL;
    }

    if (s->data_active) {
        if (s->dlen == 0) {
            return -EINVAL;
        }
        /*
         * DCNTR tracks the host side of the active transfer; it is stale
         * while idle because DLENR can be rewritten between transfers.
         */
        if (s->dcnt != s->dlen - s->data_host_done) {
            return -EINVAL;
        }
        /*
         * fifo_len is the bytes in the FIFO, so it plus the bytes already
         * moved to/from the host or card must match the other side.
         */
        if (s->data_read) {
            if (s->data_card_done != s->data_host_done + s->fifo_len) {
                return -EINVAL;
            }
        } else if (s->data_host_done != s->data_card_done + s->fifo_len) {
            return -EINVAL;
        }
    } else if (s->fifo_len != 0) {
        return -EINVAL;
    }

    stm32_sdmmc_update_irq(s);
    return 0;
}

static bool stm32_sdmmc_kclk_needed(void *opaque)
{
    STM32MP1SDMMCState *s = opaque;

    return clock_has_source(s->kclk);
}

/*
 * No pre_load default (docs/devel/clocks.rst): the subsection is sent
 * whenever the input is connected, which is board wiring and so the same
 * on both sides; without it the destination keeps the period its own
 * clock source propagated at machine creation.
 */
static const VMStateDescription vmstate_stm32_sdmmc_kclk = {
    .name = TYPE_STM32MP1_SDMMC "/kclk",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = stm32_sdmmc_kclk_needed,
    .fields = (const VMStateField[]) {
        VMSTATE_CLOCK(kclk, STM32MP1SDMMCState),
        VMSTATE_END_OF_LIST()
    },
};

static const VMStateDescription vmstate_stm32_sdmmc = {
    .name = TYPE_STM32MP1_SDMMC,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = stm32_sdmmc_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(power, STM32MP1SDMMCState),
        VMSTATE_UINT32(clkcr, STM32MP1SDMMCState),
        VMSTATE_UINT32(arg, STM32MP1SDMMCState),
        VMSTATE_UINT32(cmd, STM32MP1SDMMCState),
        VMSTATE_UINT32(respcmd, STM32MP1SDMMCState),
        VMSTATE_UINT32_ARRAY(resp, STM32MP1SDMMCState, 4),
        VMSTATE_UINT32(dtimer, STM32MP1SDMMCState),
        VMSTATE_UINT32(dlen, STM32MP1SDMMCState),
        VMSTATE_UINT32(dctrl, STM32MP1SDMMCState),
        VMSTATE_UINT32(dcnt, STM32MP1SDMMCState),
        VMSTATE_UINT32(sta, STM32MP1SDMMCState),
        VMSTATE_UINT32(mask, STM32MP1SDMMCState),
        VMSTATE_UINT32(acktimer, STM32MP1SDMMCState),
        VMSTATE_UINT32(idmactrl, STM32MP1SDMMCState),
        VMSTATE_UINT32(idmabsize, STM32MP1SDMMCState),
        VMSTATE_UINT32(idmabase, STM32MP1SDMMCState),
        VMSTATE_UINT32(idmalar, STM32MP1SDMMCState),
        VMSTATE_UINT32(idmabar, STM32MP1SDMMCState),
        VMSTATE_UINT32(fifo_len, STM32MP1SDMMCState),
        VMSTATE_UINT8_ARRAY(fifo, STM32MP1SDMMCState,
                            STM32_SDMMC_FIFO_BYTES),
        VMSTATE_BOOL(data_active, STM32MP1SDMMCState),
        VMSTATE_BOOL(data_read, STM32MP1SDMMCState),
        VMSTATE_UINT32(data_host_done, STM32MP1SDMMCState),
        VMSTATE_UINT32(data_card_done, STM32MP1SDMMCState),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const []) {
        &vmstate_stm32_sdmmc_kclk,
        NULL
    },
};

static void stm32_sdmmc_realize(DeviceState *dev, Error **errp)
{
    STM32MP1SDMMCState *s = STM32MP1_SDMMC(dev);

    if (s->dma_mr) {
        address_space_init(&s->dma_as, s->dma_mr, "stm32-sdmmc-dma");
    }
    stm32_sdmmc_reset(dev);
}

static void stm32_sdmmc_unrealize(DeviceState *dev)
{
    STM32MP1SDMMCState *s = STM32MP1_SDMMC(dev);

    stm32_sdmmc_reset(dev);
    if (s->dma_mr) {
        address_space_destroy(&s->dma_as);
    }
}

static void stm32_sdmmc_init(Object *obj)
{
    STM32MP1SDMMCState *s = STM32MP1_SDMMC(obj);
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);

    memory_region_init_io(&s->iomem, obj, &stm32_sdmmc_ops, s,
                          TYPE_STM32MP1_SDMMC, 0x400);
    sysbus_init_mmio(sbd, &s->iomem);
    sysbus_init_irq(sbd, &s->irq);
    qbus_init(&s->sdbus, sizeof(s->sdbus), TYPE_SD_BUS, DEVICE(obj),
              "sd-bus");
    sdbus_init_card_inserted_gpio(&s->sdbus, DEVICE(obj));
    s->kclk = qdev_init_clock_in(DEVICE(obj), "kclk",
                                 stm32_sdmmc_kclk_update, s, ClockUpdate);
}

static const Property stm32_sdmmc_properties[] = {
    DEFINE_PROP_LINK("dma-memory", STM32MP1SDMMCState, dma_mr,
                     TYPE_MEMORY_REGION, MemoryRegion *),
};

static void stm32_sdmmc_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);

    dc->desc = "STM32 SDMMC controller";
    device_class_set_props(dc, stm32_sdmmc_properties);
    dc->realize = stm32_sdmmc_realize;
    dc->unrealize = stm32_sdmmc_unrealize;
    dc->vmsd = &vmstate_stm32_sdmmc;
    rc->phases.hold = stm32_sdmmc_reset_hold;
    rc->phases.exit = stm32_sdmmc_reset_exit;
    set_bit(DEVICE_CATEGORY_STORAGE, dc->categories);
    /* Reason: output IRQ should be wired up */
    dc->user_creatable = false;
}

static const TypeInfo stm32_sdmmc_info = {
    .name = TYPE_STM32MP1_SDMMC,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(STM32MP1SDMMCState),
    .instance_init = stm32_sdmmc_init,
    .class_init = stm32_sdmmc_class_init,
};

static void stm32_sdmmc_register_types(void)
{
    type_register_static(&stm32_sdmmc_info);
}

type_init(stm32_sdmmc_register_types)
