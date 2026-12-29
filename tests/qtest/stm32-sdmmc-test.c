/*
 * QTests for the STM32MP1 SDMMC controller
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "libqtest.h"
#include "qobject/qdict.h"

#define SDMMC_BASE       0x58007000
#define IRQ_LATCH_BASE   0x58008000
#define RAM_BASE         0x10000000
#define RAM_VIEW_BASE    0x11000000
/* the test machine's card-inserted latch and STM32MP15 GPIO port */
#define CD_LATCH         (IRQ_LATCH_BASE + 4)
#define GPIOB_BASE       0x50003000
#define GPIO_MODER       (GPIOB_BASE + 0x00)
#define GPIO_PUPDR       (GPIOB_BASE + 0x0c)
#define GPIO_IDR         (GPIOB_BASE + 0x10)
#define GPIO_ASCR        (GPIOB_BASE + 0x2c)
#define GPIO_HWCFGR10    (GPIOB_BASE + 0x3c8)
#define GPIO_VERR        (GPIOB_BASE + 0x3f4)
#define GPIO_IPIDR       (GPIOB_BASE + 0x3f8)
#define GPIO_SIDR        (GPIOB_BASE + 0x3fc)
#define CD_PIN           7

#define IMAGE_SIZE       (4 * 1024 * 1024)

#define REG(off)         (SDMMC_BASE + (off))

/* Registers */
#define SDMMC_POWER      0x000
#define SDMMC_CLKCR      0x004
#define SDMMC_ARGR       0x008
#define SDMMC_CMDR       0x00c
#define SDMMC_RESPCMDR   0x010
#define SDMMC_RESP1R     0x014
#define SDMMC_RESP2R     0x018
#define SDMMC_RESP3R     0x01c
#define SDMMC_RESP4R     0x020
#define SDMMC_DTIMER     0x024
#define SDMMC_DLENR      0x028
#define SDMMC_DCTRL      0x02c
#define SDMMC_DCNTR      0x030
#define SDMMC_STAR       0x034
#define SDMMC_ICR        0x038
#define SDMMC_MASKR      0x03c
#define SDMMC_ACKTIMER   0x040
#define SDMMC_IDMACTRLR  0x050
#define SDMMC_IDMABSIZER 0x054
#define SDMMC_IDMABASER  0x058
#define SDMMC_IDMALAR    0x064
#define SDMMC_IDMABAR    0x068
#define SDMMC_FIFOR      0x080
#define SDMMC_VERR       0x3f4
#define SDMMC_IPIDR      0x3f8
#define SDMMC_SIDR       0x3fc

/* CMDR */
#define CMDR_CMDTRANS    (1u << 6)
#define CMDR_CMDSTOP     (1u << 7)
#define CMDR_CPSMEN      (1u << 12)

/* DCTRL */
#define DCTRL_DTEN       (1u << 0)
#define DCTRL_DTDIR      (1u << 1)
#define DCTRL_BLKSIZE_512 (9u << 4)
#define DCTRL_FIFORST    (1u << 13)

/* STAR */
#define STA_CCRCFAIL     (1u << 0)
#define STA_DCRCFAIL     (1u << 1)
#define STA_CTIMEOUT     (1u << 2)
#define STA_DTIMEOUT     (1u << 3)
#define STA_TXUNDERR     (1u << 4)
#define STA_RXOVERR      (1u << 5)
#define STA_CMDREND      (1u << 6)
#define STA_CMDSENT      (1u << 7)
#define STA_DATAEND      (1u << 8)
#define STA_DBCKEND      (1u << 10)
#define STA_DABORT       (1u << 11)
#define STA_DPSMACT      (1u << 12)
#define STA_CPSMACT      (1u << 13)
#define STA_TXFIFOHE     (1u << 14)
#define STA_RXFIFOHF     (1u << 15)
#define STA_RXFIFOF      (1u << 17)
#define STA_TXFIFOE      (1u << 18)
#define STA_RXFIFOE      (1u << 19)
#define STA_IDMATE       (1u << 27)
#define STA_IDMABTC      (1u << 28)

#define STA_CMD_ERRORS   (STA_CCRCFAIL | STA_CTIMEOUT)
#define STA_DATA_ERRORS  (STA_DCRCFAIL | STA_DTIMEOUT | STA_TXUNDERR | \
                          STA_RXOVERR | STA_IDMATE)

#define STA_STATIC_ALL   0x1fe00fffu

/* IDMA */
#define IDMACTRL_IDMAEN    (1u << 0)
#define IDMACTRL_LLI       (1u << 1)
#define IDMALAR_ABR        (1u << 29)
#define IDMALAR_ULS        (1u << 30)
#define IDMALAR_ULA        (1u << 31)

static void clear_status(QTestState *qts)
{
    qtest_writel(qts, REG(SDMMC_ICR), STA_STATIC_ALL);
}

static uint32_t sdmmc_cmd(QTestState *qts, unsigned cmd, uint32_t arg,
                          unsigned waitresp, bool data)
{
    uint32_t cmdr = cmd | (waitresp << 8) | CMDR_CPSMEN;

    if (data) {
        cmdr |= CMDR_CMDTRANS;
    }
    qtest_writel(qts, REG(SDMMC_ARGR), arg);
    qtest_writel(qts, REG(SDMMC_CMDR), cmdr);
    return qtest_readl(qts, REG(SDMMC_STAR));
}

static uint32_t sdmmc_send_cmd(QTestState *qts, unsigned cmd, uint32_t arg,
                               unsigned waitresp, bool data,
                               uint32_t expect)
{
    uint32_t sta;

    clear_status(qts);
    sta = sdmmc_cmd(qts, cmd, arg, waitresp, data);
    g_assert_cmphex(sta & expect, ==, expect);
    g_assert_cmphex(sta & STA_CMD_ERRORS, ==, 0);
    g_assert_cmphex(sta & STA_DATA_ERRORS, ==, 0);
    return sta;
}

static void emmc_init(QTestState *qts)
{
    uint32_t sta;

    sta = sdmmc_send_cmd(qts, 0, 0, 0, false, STA_CMDSENT);
    g_assert_cmphex(sta & STA_CMDREND, ==, 0);

    /* CMD1, R3: voltage window set, immediate power-up */
    sdmmc_send_cmd(qts, 1, 0x40ff8080, 2, false, STA_CMDREND);

    /* CMD2, R2: CID */
    sta = sdmmc_send_cmd(qts, 2, 0, 3, false, STA_CMDREND);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_RESP1R)), !=, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_RESP4R)) & 1, ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_RESPCMDR)), ==, 0x3f);

    /* CMD3, RCA = 1 */
    sdmmc_send_cmd(qts, 3, 0x00010000, 1, false, STA_CMDREND);

    /* CMD9, R2: CSD */
    sta = sdmmc_send_cmd(qts, 9, 0x00010000, 3, false, STA_CMDREND);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_RESP1R)), !=, 0);

    /* CMD7: select the card */
    sdmmc_send_cmd(qts, 7, 0x00010000, 1, false, STA_CMDREND);

    /* CMD16: block length 512 */
    sdmmc_send_cmd(qts, 16, 512, 1, false, STA_CMDREND);
}

static void fifo_write_block(QTestState *qts, uint32_t arg,
                             const uint8_t *data)
{
    uint32_t sta;
    unsigned i;

    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), 0);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL), DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 24, arg, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_DPSMACT | STA_TXFIFOHE),
                    ==, STA_CMDREND | STA_DPSMACT | STA_TXFIFOHE);
    g_assert_cmphex(sta & STA_DATA_ERRORS, ==, 0);

    /* Byte and halfword FIFO writes are rejected (32-bit FIFO only). */
    qtest_writeb(qts, REG(SDMMC_FIFOR), 0xff);
    qtest_writew(qts, REG(SDMMC_FIFOR), 0xffff);
    for (i = 0; i < 512 / 4; i++) {
        qtest_writel(qts, REG(SDMMC_FIFOR), ldl_le_p(data + i * 4));
    }

    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_DATAEND | STA_DBCKEND),
                    ==, STA_DATAEND | STA_DBCKEND);
    g_assert_cmphex(sta & STA_DPSMACT, ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCNTR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)) & DCTRL_DTEN, ==, 0);
}

static void fifo_read_block(QTestState *qts, uint32_t arg, uint8_t *data)
{
    uint32_t sta;
    unsigned i;

    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), 0);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 17, arg, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_DPSMACT | STA_RXFIFOHF),
                    ==, STA_CMDREND | STA_DPSMACT | STA_RXFIFOHF);
    g_assert_cmphex(sta & STA_RXFIFOF, ==, STA_RXFIFOF);
    g_assert_cmphex(sta & STA_DATA_ERRORS, ==, 0);

    /* Byte and halfword FIFO reads fault and must not consume data. */
    g_assert_cmphex(qtest_readb(qts, REG(SDMMC_FIFOR)), ==, 0);
    g_assert_cmphex(qtest_readw(qts, REG(SDMMC_FIFOR)), ==, 0);
    for (i = 0; i < 512 / 4; i++) {
        stl_le_p(data + i * 4, qtest_readl(qts, REG(SDMMC_FIFOR)));
    }

    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_DATAEND | STA_DBCKEND),
                    ==, STA_DATAEND | STA_DBCKEND);
    g_assert_cmphex(sta & STA_DPSMACT, ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCNTR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)) & DCTRL_DTEN, ==, 0);
}

static void idma_single_read(QTestState *qts, unsigned cmd, uint32_t arg,
                             uint32_t ram_addr)
{
    uint32_t sta;

    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), IDMACTRL_IDMAEN);
    qtest_writel(qts, REG(SDMMC_IDMABASER), ram_addr);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, cmd, arg, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_DATAEND | STA_DBCKEND),
                    ==, STA_CMDREND | STA_DATAEND | STA_DBCKEND);
    g_assert_cmphex(sta & (STA_DPSMACT | STA_DATA_ERRORS), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCNTR)), ==, 0);
}

static void idma_single_write(QTestState *qts, uint32_t arg,
                              uint32_t ram_addr)
{
    uint32_t sta;

    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), IDMACTRL_IDMAEN);
    qtest_writel(qts, REG(SDMMC_IDMABASER), ram_addr);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL), DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 24, arg, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_DATAEND | STA_DBCKEND),
                    ==, STA_CMDREND | STA_DATAEND | STA_DBCKEND);
    g_assert_cmphex(sta & (STA_DPSMACT | STA_DATA_ERRORS), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCNTR)), ==, 0);
}

static uint64_t ram_view_addr(uint32_t dma_addr)
{
    g_assert_cmpuint(dma_addr, >=, RAM_BASE);
    g_assert_cmpuint(dma_addr - RAM_BASE, <, 16 * 1024 * 1024);
    return RAM_VIEW_BASE + (dma_addr - RAM_BASE);
}

static void test_write_ram(QTestState *qts, uint32_t addr,
                           const void *buf, size_t len)
{
    qtest_bufwrite(qts, ram_view_addr(addr), buf, len);
}

static void test_read_ram(QTestState *qts, uint32_t addr, void *buf, size_t len)
{
    qtest_bufread(qts, ram_view_addr(addr), buf, len);
}

static void write_lli_desc(QTestState *qts, uint32_t addr, uint32_t lar,
                           uint32_t base, uint32_t size)
{
    uint8_t raw[12];

    stl_le_p(&raw[0], lar);
    stl_le_p(&raw[4], base);
    stl_le_p(&raw[8], size);
    test_write_ram(qts, addr, raw, sizeof(raw));
}

static void write_lli_desc2(QTestState *qts, uint32_t addr, uint32_t lar,
                            uint32_t base)
{
    uint8_t raw[8];

    stl_le_p(&raw[0], lar);
    stl_le_p(&raw[4], base);
    test_write_ram(qts, addr, raw, sizeof(raw));
}

static void fill_pattern(uint8_t *buf, size_t len, unsigned seed)
{
    size_t i;

    for (i = 0; i < len; i++) {
        buf[i] = (uint8_t)(seed + i * 7 + (i >> 3));
    }
}

static char *make_temp_image(const char *template)
{
    char *path = NULL;
    GError *err = NULL;
    int fd;

    fd = g_file_open_tmp(template, &path, &err);
    g_assert_no_error(err);
    g_assert_cmpint(fd, >=, 0);
    g_assert_cmpint(ftruncate(fd, IMAGE_SIZE), ==, 0);
    close(fd);
    return path;
}

static void test_registers_and_reset(void)
{
    QTestState *qts = qtest_init("-M stm32mp1-sdmmc-test -m 16M");
    uint32_t sta;

    /* Reset values (RM0436/SVD). */
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_POWER)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_CLKCR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_ARGR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_CMDR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DTIMER)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DLENR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCNTR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_STAR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_ICR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_MASKR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_ACKTIMER)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMACTRLR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABSIZER)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABASER)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMALAR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABAR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_VERR)), ==, 0x20);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IPIDR)), ==, 0x00140022);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_SIDR)), ==, 0xa3c5dd01);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

    /* Writable fields and reserved-bit masking. */
    qtest_writel(qts, REG(SDMMC_POWER), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_POWER)), ==, 0x1f);
    qtest_writel(qts, REG(SDMMC_CLKCR), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_CLKCR)), ==, 0x003fd3ff);
    qtest_writel(qts, REG(SDMMC_ARGR), 0x12345678);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_ARGR)), ==, 0x12345678);
    /* Subword accesses are rejected (all registers are 32-bit). */
    qtest_writeb(qts, REG(SDMMC_ARGR), 0xff);
    qtest_writew(qts, REG(SDMMC_ARGR), 0xffff);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_ARGR)), ==, 0x12345678);
    g_assert_cmphex(qtest_readb(qts, REG(SDMMC_ARGR)), ==, 0);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xa5a5a5a5);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DTIMER)), ==, 0xa5a5a5a5);
    qtest_writel(qts, REG(SDMMC_DLENR), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DLENR)), ==, 0x1ffffff);
    qtest_writel(qts, REG(SDMMC_ACKTIMER), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_ACKTIMER)), ==, 0x1ffffff);
    qtest_writel(qts, REG(SDMMC_DCTRL), 0x1ffe);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)), ==, 0x1ffe);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMACTRLR)), ==, 0x3);
    qtest_writel(qts, REG(SDMMC_IDMABSIZER), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABSIZER)), ==, 0x1ffe0);
    qtest_writel(qts, REG(SDMMC_IDMABASER), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABASER)), ==, 0xfffffffc);
    qtest_writel(qts, REG(SDMMC_IDMALAR), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMALAR)), ==, 0xe000fffc);
    qtest_writel(qts, REG(SDMMC_IDMABAR), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABAR)), ==, 0xfffffffc);
    qtest_writel(qts, REG(SDMMC_MASKR), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_MASKR)), ==, 0x17e6cfff);

    /* System reset restores the reset values. */
    qtest_system_reset(qts);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_POWER)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_CLKCR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_ARGR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DLENR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_STAR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_MASKR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABASER)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABAR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

    /* Command status, interrupt mask and ICR clear semantics. */
    qtest_writel(qts, REG(SDMMC_MASKR), STA_CMDSENT);
    sta = sdmmc_cmd(qts, 0, 0, 0, false);
    g_assert_cmphex(sta & STA_CMDSENT, ==, STA_CMDSENT);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_CMDR)) & CMDR_CPSMEN, ==, 0);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);

    /* Clearing an unrelated bit leaves CMDSENT and the IRQ asserted. */
    qtest_writel(qts, REG(SDMMC_ICR), STA_CMDREND);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_STAR)) & STA_CMDSENT,
                    ==, STA_CMDSENT);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);

    /* ICR clears the status flag and deasserts the masked IRQ. */
    qtest_writel(qts, REG(SDMMC_ICR), STA_CMDSENT);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_STAR)) & STA_CMDSENT, ==, 0);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

    /* A response command with no card times out; test ICR again. */
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_MASKR), STA_CTIMEOUT);
    sta = sdmmc_cmd(qts, 13, 0, 1, false);
    g_assert_cmphex(sta & STA_CTIMEOUT, ==, STA_CTIMEOUT);
    g_assert_cmphex(sta & STA_CMDREND, ==, 0);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);
    qtest_writel(qts, REG(SDMMC_MASKR), 0);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);
    qtest_writel(qts, REG(SDMMC_ICR), STA_CTIMEOUT);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_STAR)) & STA_CTIMEOUT, ==, 0);

    /* DTEN=1 starts data without a command; without a card it times out. */
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL), DCTRL_DTEN | DCTRL_BLKSIZE_512);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & STA_DTIMEOUT, ==, STA_DTIMEOUT);
    g_assert_cmphex(sta & STA_DPSMACT, ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)) & DCTRL_DTEN, ==, 0);
    clear_status(qts);

    /* CMDTRANS with DLEN=0 sends no command and clears CPSMEN. */
    qtest_writel(qts, REG(SDMMC_DLENR), 0);
    qtest_writel(qts, REG(SDMMC_DCTRL), 0);
    qtest_writel(qts, REG(SDMMC_CMDR), 24 | (1u << 8) |
                 CMDR_CMDTRANS | CMDR_CPSMEN);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_CMDREND | STA_CMDSENT | STA_CTIMEOUT |
                           STA_CCRCFAIL | STA_DPSMACT), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_CMDR)) & CMDR_CPSMEN, ==, 0);

    /* System reset de-asserts an asserted masked interrupt. */
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_MASKR), STA_CMDSENT);
    sta = sdmmc_cmd(qts, 0, 0, 0, false);
    g_assert_cmphex(sta & STA_CMDSENT, ==, STA_CMDSENT);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);
    qtest_system_reset(qts);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_STAR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_MASKR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

    qtest_quit(qts);
}

static void test_large_ram(void)
{
    const uint32_t dma_addr = 0x21000000;
    const uint32_t view_addr = RAM_VIEW_BASE + (dma_addr - RAM_BASE);
    g_autofree char *path = NULL;
    QTestState *qts;
    uint8_t pattern[512], got[512];

    path = make_temp_image("stm32-sdmmc-XXXXXX");
    qts = qtest_initf("-M stm32mp1-sdmmc-test -m 320M "
                      "-drive id=drive0,if=none,file=%s,format=raw,"
                      "auto-read-only=off "
                      "-device emmc,drive=drive0", path);
    emmc_init(qts);

    /*
     * The old fixed 0x20000000 dma_mem container silently clipped RAM above
     * that boundary.  Exercise IDMA in both directions past it.
     */
    fill_pattern(pattern, sizeof(pattern), 0x5a);
    qtest_bufwrite(qts, view_addr, pattern, sizeof(pattern));
    idma_single_write(qts, 1024, dma_addr);
    memset(got, 0, sizeof(got));
    qtest_bufwrite(qts, view_addr, got, sizeof(got));
    idma_single_read(qts, 17, 1024, dma_addr);
    qtest_bufread(qts, view_addr, got, sizeof(got));
    g_assert_cmpmem(got, sizeof(got), pattern, sizeof(pattern));

    qtest_quit(qts);
    unlink(path);
}

static void test_fifo_and_idma_transfers(void)
{
    char *path = NULL;
    QTestState *qts;
    uint8_t pattern0[512], pattern1[512], got[512];
    uint8_t ext_csd[512];
    uint8_t buf0[256], buf1[256];
    uint32_t desc_addr, ram_addr;
    uint32_t lar0, lar1, sta;
    GError *err = NULL;
    int fd;

    fd = g_file_open_tmp("stm32-sdmmc-XXXXXX", &path, &err);
    g_assert_no_error(err);
    g_assert_cmpint(fd, >=, 0);
    g_assert_cmpint(ftruncate(fd, IMAGE_SIZE), ==, 0);
    close(fd);

    qts = qtest_initf("-M stm32mp1-sdmmc-test -m 16M "
                      "-drive id=drive0,if=none,file=%s,format=raw,"
                      "auto-read-only=off "
                      "-device emmc,drive=drive0", path);
    emmc_init(qts);

    /* FIFO write and read back through the controller. */
    fill_pattern(pattern0, sizeof(pattern0), 0x11);
    fifo_write_block(qts, 0, pattern0);
    memset(got, 0, sizeof(got));
    fifo_read_block(qts, 0, got);
    g_assert_cmpmem(got, sizeof(got), pattern0, sizeof(pattern0));

    /* EXT_CSD (CMD8) through IDMA single buffer, from QEMU's eMMC. */
    idma_single_read(qts, 8, 0, RAM_BASE + 0x1000);
    test_read_ram(qts, RAM_BASE + 0x1000, ext_csd, sizeof(ext_csd));
    g_assert_cmphex(ext_csd[192], ==, 5);      /* EXT_CSD_REV */
    g_assert_cmphex(ext_csd[194], ==, 2);      /* EXT_CSD_STRUCTURE */
    g_assert_cmphex(ext_csd[196], ==, 0x3);    /* EXT_CSD_CARD_TYPE */
    g_assert_cmphex(ext_csd[212], ==, 0x00);   /* SEC_CNT = 8192 */
    g_assert_cmphex(ext_csd[213], ==, 0x20);
    g_assert_cmphex(ext_csd[214], ==, 0x00);
    g_assert_cmphex(ext_csd[215], ==, 0x00);

    /* CMD6 (eMMC switch) is handled by QEMU's eMMC model. */
    sdmmc_send_cmd(qts, 6, 0x03b30000, 1, false, STA_CMDREND);

    /* IDMA single-buffer write (block 1), then single-buffer read. */
    fill_pattern(pattern1, sizeof(pattern1), 0x42);
    test_write_ram(qts, RAM_BASE + 0x1800, pattern1, sizeof(pattern1));
    idma_single_write(qts, 512, RAM_BASE + 0x1800);
    memset(got, 0, sizeof(got));
    idma_single_read(qts, 17, 512, RAM_BASE + 0x1a00);
    test_read_ram(qts, RAM_BASE + 0x1a00, got, sizeof(got));
    g_assert_cmpmem(got, sizeof(got), pattern1, sizeof(pattern1));

    /* IDMA linked-list read: two 256-byte buffers, ULA set on the first. */
    desc_addr = RAM_BASE + 0x2000;
    lar0 = 12 | IDMALAR_ULA | IDMALAR_ULS | IDMALAR_ABR;
    lar1 = 24 | IDMALAR_ULS | IDMALAR_ABR;
    write_lli_desc(qts, desc_addr, lar0, RAM_BASE + 0x3000, 256);
    write_lli_desc(qts, desc_addr + 12, lar1, RAM_BASE + 0x3100, 256);
    memset(buf0, 0, sizeof(buf0));
    memset(buf1, 0, sizeof(buf1));
    test_write_ram(qts, RAM_BASE + 0x3000, buf0, sizeof(buf0));
    test_write_ram(qts, RAM_BASE + 0x3100, buf1, sizeof(buf1));

    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMABAR), desc_addr);
    qtest_writel(qts, REG(SDMMC_IDMALAR), lar0);
    qtest_writel(qts, REG(SDMMC_IDMABASER), RAM_BASE + 0x3000);
    qtest_writel(qts, REG(SDMMC_IDMABSIZER), 256);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), IDMACTRL_IDMAEN | IDMACTRL_LLI);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 17, 512, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_DATAEND | STA_DBCKEND |
                           STA_IDMABTC),
                    ==, STA_CMDREND | STA_DATAEND | STA_DBCKEND |
                    STA_IDMABTC);
    g_assert_cmphex(sta & (STA_DPSMACT | STA_DATA_ERRORS), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMALAR)), ==, lar1);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABASER)),
                    ==, RAM_BASE + 0x3100);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABSIZER)), ==, 256);
    test_read_ram(qts, RAM_BASE + 0x3000, got, 256);
    g_assert_cmpmem(got, 256, pattern1, 256);
    test_read_ram(qts, RAM_BASE + 0x3100, got, 256);
    g_assert_cmpmem(got, 256, pattern1 + 256, 256);

    /* IDMA linked-list write: two 256-byte buffers to block 2. */
    desc_addr = RAM_BASE + 0x2200;
    write_lli_desc(qts, desc_addr, lar0, RAM_BASE + 0x4000, 256);
    write_lli_desc(qts, desc_addr + 12, lar1, RAM_BASE + 0x4100, 256);
    fill_pattern(buf0, sizeof(buf0), 0x73);
    fill_pattern(buf1, sizeof(buf1), 0x9b);
    test_write_ram(qts, RAM_BASE + 0x4000, buf0, sizeof(buf0));
    test_write_ram(qts, RAM_BASE + 0x4100, buf1, sizeof(buf1));

    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMABAR), desc_addr);
    qtest_writel(qts, REG(SDMMC_IDMALAR), lar0);
    qtest_writel(qts, REG(SDMMC_IDMABASER), RAM_BASE + 0x4000);
    qtest_writel(qts, REG(SDMMC_IDMABSIZER), 256);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), IDMACTRL_IDMAEN | IDMACTRL_LLI);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL), DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 24, 1024, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_DATAEND | STA_DBCKEND |
                           STA_IDMABTC),
                    ==, STA_CMDREND | STA_DATAEND | STA_DBCKEND |
                    STA_IDMABTC);
    g_assert_cmphex(sta & (STA_DPSMACT | STA_DATA_ERRORS), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMALAR)), ==, lar1);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABASER)),
                    ==, RAM_BASE + 0x4100);

    /* Read block 2 back through IDMA single buffer. */
    ram_addr = RAM_BASE + 0x1c00;
    idma_single_read(qts, 17, 1024, ram_addr);
    test_read_ram(qts, ram_addr, got, 256);
    g_assert_cmpmem(got, 256, buf0, 256);
    test_read_ram(qts, ram_addr + 256, got, 256);
    g_assert_cmpmem(got, 256, buf1, 256);

    /*
     * ULS=0: the next linked-list item is 2 words and keeps the previous
     * 256-byte size; the sentinel third word must not be loaded.
     */
    desc_addr = RAM_BASE + 0x2600;
    write_lli_desc2(qts, desc_addr + 12, 24 | IDMALAR_ABR,
                    RAM_BASE + 0x3700);
    {
        uint8_t sentinel[4];

        stl_le_p(sentinel, 0x1000);
        test_write_ram(qts, desc_addr + 20, sentinel, sizeof(sentinel));
    }
    memset(buf0, 0, sizeof(buf0));
    memset(buf1, 0, sizeof(buf1));
    test_write_ram(qts, RAM_BASE + 0x3600, buf0, sizeof(buf0));
    test_write_ram(qts, RAM_BASE + 0x3700, buf1, sizeof(buf1));
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMABAR), desc_addr);
    qtest_writel(qts, REG(SDMMC_IDMALAR),
                 12 | IDMALAR_ULA | IDMALAR_ABR);
    qtest_writel(qts, REG(SDMMC_IDMABASER), RAM_BASE + 0x3600);
    qtest_writel(qts, REG(SDMMC_IDMABSIZER), 256);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), IDMACTRL_IDMAEN | IDMACTRL_LLI);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 17, 512, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_DATAEND | STA_DBCKEND |
                           STA_IDMABTC),
                    ==, STA_CMDREND | STA_DATAEND | STA_DBCKEND |
                    STA_IDMABTC);
    g_assert_cmphex(sta & (STA_DPSMACT | STA_DATA_ERRORS), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABSIZER)), ==, 256);
    test_read_ram(qts, RAM_BASE + 0x3600, got, 256);
    g_assert_cmpmem(got, 256, pattern1, 256);
    test_read_ram(qts, RAM_BASE + 0x3700, got, 256);
    g_assert_cmpmem(got, 256, pattern1 + 256, 256);

    /*
     * ULS=1: the next descriptor changes the buffer size from the initial
     * 128-byte IDMABSIZER to 384 bytes.  Ignoring ULS would keep 128 and
     * abort the transfer after the second 128-byte chunk.
     */
    desc_addr = RAM_BASE + 0x2a00;
    lar0 = 12 | IDMALAR_ULA | IDMALAR_ULS | IDMALAR_ABR;
    lar1 = 24 | IDMALAR_ULA | IDMALAR_ABR;
    write_lli_desc(qts, desc_addr, lar0, RAM_BASE + 0x3800, 128);
    write_lli_desc(qts, desc_addr + 12, lar1, RAM_BASE + 0x3900, 384);
    memset(got, 0, sizeof(got));
    test_write_ram(qts, RAM_BASE + 0x3800, got, 128);
    test_write_ram(qts, RAM_BASE + 0x3900, got, 384);
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMABAR), desc_addr);
    qtest_writel(qts, REG(SDMMC_IDMALAR), lar0);
    qtest_writel(qts, REG(SDMMC_IDMABASER), RAM_BASE + 0x3800);
    qtest_writel(qts, REG(SDMMC_IDMABSIZER), 128);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), IDMACTRL_IDMAEN | IDMACTRL_LLI);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 17, 512, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_DATAEND | STA_DBCKEND |
                           STA_IDMABTC),
                    ==, STA_CMDREND | STA_DATAEND | STA_DBCKEND |
                    STA_IDMABTC);
    g_assert_cmphex(sta & (STA_DPSMACT | STA_DATA_ERRORS), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABSIZER)), ==, 384);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMALAR)), ==, lar1);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMABASER)),
                    ==, RAM_BASE + 0x3900);
    test_read_ram(qts, RAM_BASE + 0x3800, got, 128);
    g_assert_cmpmem(got, 128, pattern1, 128);
    test_read_ram(qts, RAM_BASE + 0x3900, got, 384);
    g_assert_cmpmem(got, 384, pattern1 + 128, 384);

    /* Next linked-list item with ABR=0 is an IDMA transfer error. */
    desc_addr = RAM_BASE + 0x2800;
    lar0 = 12 | IDMALAR_ULA | IDMALAR_ULS;
    write_lli_desc(qts, desc_addr + 12, 24 | IDMALAR_ULS,
                   RAM_BASE + 0x3700, 256);
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMABAR), desc_addr);
    qtest_writel(qts, REG(SDMMC_IDMALAR), lar0);
    qtest_writel(qts, REG(SDMMC_IDMABASER), RAM_BASE + 0x3600);
    qtest_writel(qts, REG(SDMMC_IDMABSIZER), 256);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), IDMACTRL_IDMAEN | IDMACTRL_LLI);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 17, 0, 1, true);
    g_assert_cmphex(sta & (STA_IDMATE | STA_RXOVERR),
                    ==, STA_IDMATE | STA_RXOVERR);
    g_assert_cmphex(sta & STA_IDMABTC, ==, STA_IDMABTC);
    g_assert_cmphex(sta & (STA_DATAEND | STA_DPSMACT), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCNTR)), ==, 256);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMACTRLR)) &
                    IDMACTRL_IDMAEN, ==, 0);

    /* DMA access outside the dma-memory address space reports IDMATE. */
    emmc_init(qts);
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), IDMACTRL_IDMAEN);
    qtest_writel(qts, REG(SDMMC_IDMABASER), 0x20000000);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 17, 0, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_IDMATE | STA_RXOVERR),
                    ==, STA_CMDREND | STA_IDMATE | STA_RXOVERR);
    g_assert_cmphex(sta & (STA_DATAEND | STA_DPSMACT), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCNTR)), ==, 512);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMACTRLR)) &
                    IDMACTRL_IDMAEN, ==, 0);

    /* Write-path IDMA bus fault reports TXUNDERR. */
    emmc_init(qts);
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), IDMACTRL_IDMAEN);
    qtest_writel(qts, REG(SDMMC_IDMABASER), 0x20000000);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL), DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 24, 0, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_IDMATE | STA_TXUNDERR),
                    ==, STA_CMDREND | STA_IDMATE | STA_TXUNDERR);
    g_assert_cmphex(sta & (STA_DATAEND | STA_DPSMACT), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCNTR)), ==, 512);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_IDMACTRLR)) &
                    IDMACTRL_IDMAEN, ==, 0);

    /* Data command accepted by the card but card not in data state. */
    emmc_init(qts);
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), 0);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 17, IMAGE_SIZE, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_DTIMEOUT),
                    ==, STA_CMDREND | STA_DTIMEOUT);
    g_assert_cmphex(sta & (STA_DATAEND | STA_DPSMACT | STA_IDMATE), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCNTR)), ==, 512);

    /* Active FIFO transfer: DLENR/FIFORST are ignored, CMDSTOP aborts. */
    emmc_init(qts);
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), 0);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 1024);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 18, 0, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_DPSMACT | STA_RXFIFOHF),
                    ==, STA_CMDREND | STA_DPSMACT | STA_RXFIFOHF);
    qtest_writel(qts, REG(SDMMC_DLENR), 0x123);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DLENR)), ==, 1024);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512 | DCTRL_FIFORST);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & STA_DPSMACT, ==, STA_DPSMACT);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)) & DCTRL_FIFORST, ==, 0);
    qtest_writel(qts, REG(SDMMC_CMDR),
                 12 | CMDR_CMDSTOP | (1u << 8) | CMDR_CPSMEN);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_CMDREND | STA_DABORT),
                    ==, STA_CMDREND | STA_DABORT);
    g_assert_cmphex(sta & (STA_DATAEND | STA_DPSMACT), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)) & DCTRL_DTEN, ==, 0);

    /*
     * A CMDR write while DCTRL.DTEN is active must be suppressed: no command
     * is sent and CPSMEN is cleared.  Send CMD17 without CMDTRANS so the card
     * enters sending-data state, then start the transfer with DTEN alone.
     */
    emmc_init(qts);
    clear_status(qts);
    sdmmc_send_cmd(qts, 17, 512, 1, false, STA_CMDREND);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), 0);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_DTEN | DCTRL_BLKSIZE_512);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_DPSMACT | STA_RXFIFOHF),
                    ==, STA_DPSMACT | STA_RXFIFOHF);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)) & DCTRL_DTEN,
                    ==, DCTRL_DTEN);
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_CMDR), CMDR_CPSMEN);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_CMDSENT | STA_CMDREND | STA_CTIMEOUT |
                           STA_CCRCFAIL), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_CMDR)) & CMDR_CPSMEN, ==, 0);
    g_assert_cmphex(sta & STA_DPSMACT, ==, STA_DPSMACT);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)) & DCTRL_DTEN,
                    ==, DCTRL_DTEN);
    qtest_system_reset(qts);

    qtest_quit(qts);
    unlink(path);
    g_free(path);
}

/* Offsets in the stm32mp1-sdmmc VMState section after the id string. */
#define SDMMC_VMS_OFF_DLEN            40
#define SDMMC_VMS_OFF_DCTRL           44
#define SDMMC_VMS_OFF_DCNTR           48
#define SDMMC_VMS_OFF_IDMACTRL        64
#define SDMMC_VMS_OFF_IDMABSIZE       68
#define SDMMC_VMS_OFF_IDMABASE        72
#define SDMMC_VMS_OFF_IDMALAR         76
#define SDMMC_VMS_OFF_IDMABAR         80
#define SDMMC_VMS_OFF_FIFO_LEN        84
#define SDMMC_VMS_OFF_DATA_ACTIVE     152
#define SDMMC_VMS_OFF_DATA_READ       153
#define SDMMC_VMS_OFF_DATA_HOST_DONE  154
#define SDMMC_VMS_OFF_DATA_CARD_DONE  158

#define SDMMC_MIGRATION_TIMEOUT_US    (30 * G_USEC_PER_SEC)

typedef struct SDMMCPatch {
    size_t off;
    unsigned width;
    uint32_t val;
} SDMMCPatch;

typedef struct SDMMCMalformedCase {
    const char *name;
    SDMMCPatch patches[5];
} SDMMCMalformedCase;

static const SDMMCMalformedCase sdmmc_malformed_cases[] = {
    { "fifo-len-overflow",
      { { SDMMC_VMS_OFF_FIFO_LEN, 4, 65 } } },
    { "dlen-overflow",
      { { SDMMC_VMS_OFF_DLEN, 4, 0x2000000 } } },
    { "host-done-overflow",
      { { SDMMC_VMS_OFF_DATA_HOST_DONE, 4, 513 } } },
    { "card-done-overflow",
      { { SDMMC_VMS_OFF_DATA_CARD_DONE, 4, 513 } } },
    { "active-zero-dlen",
      { { SDMMC_VMS_OFF_DLEN, 4, 0 },
        { SDMMC_VMS_OFF_DATA_ACTIVE, 1, 1 } } },
    { "active-dcnt-mismatch",
      { { SDMMC_VMS_OFF_DATA_ACTIVE, 1, 1 },
        { SDMMC_VMS_OFF_DCNTR, 4, 100 } } },
    { "idmactrl-reserved",
      { { SDMMC_VMS_OFF_IDMACTRL, 4, 4 } } },
    { "idmabsize-reserved",
      { { SDMMC_VMS_OFF_IDMABSIZE, 4, 1 } } },
    { "idmabase-reserved",
      { { SDMMC_VMS_OFF_IDMABASE, 4, 1 } } },
    { "idmalar-reserved",
      { { SDMMC_VMS_OFF_IDMALAR, 4, IDMALAR_ABR | 1 } } },
    { "idmabar-reserved",
      { { SDMMC_VMS_OFF_IDMABAR, 4, 1 } } },
    { "dctrl-reserved",
      { { SDMMC_VMS_OFF_DCTRL, 4, DCTRL_BLKSIZE_512 | (1u << 14) } } },
    { "dctrl-fiforst",
      { { SDMMC_VMS_OFF_DCTRL, 4, DCTRL_BLKSIZE_512 | DCTRL_FIFORST } } },
    { "fifo-read-mismatch",
      { { SDMMC_VMS_OFF_DATA_ACTIVE, 1, 1 },
        { SDMMC_VMS_OFF_DATA_READ, 1, 1 },
        { SDMMC_VMS_OFF_FIFO_LEN, 4, 50 },
        { SDMMC_VMS_OFF_DATA_CARD_DONE, 4, 100 } } },
    { "fifo-write-mismatch",
      { { SDMMC_VMS_OFF_DATA_ACTIVE, 1, 1 },
        { SDMMC_VMS_OFF_FIFO_LEN, 4, 50 },
        { SDMMC_VMS_OFF_DATA_HOST_DONE, 4, 100 } } },
    { "inactive-fifo",
      { { SDMMC_VMS_OFF_FIFO_LEN, 4, 1 } } },
};

static void sdmmc_migration_wait(QTestState *qts, const char *expected)
{
    gint64 deadline = g_get_monotonic_time() + SDMMC_MIGRATION_TIMEOUT_US;
    g_autofree char *last_status = g_strdup("none");

    while (true) {
        QDict *ret = qtest_qmp_assert_success_ref(qts,
                                                 "{ 'execute': 'query-migrate' }");
        const char *status = qdict_get_try_str(ret, "status");
        const char *err = qdict_get_try_str(ret, "error-desc");

        if (status && g_str_equal(status, expected)) {
            qobject_unref(ret);
            return;
        }
        if (status && (g_str_equal(status, "completed") ||
                       g_str_equal(status, "failed") ||
                       g_str_equal(status, "cancelled"))) {
            g_printerr("Migration status is %s, expected %s%s%s\n",
                       status, expected,
                       err ? ", error: " : "", err ? err : "");
            qobject_unref(ret);
            g_assert_not_reached();
        }
        g_free(last_status);
        last_status = g_strdup(status ? status : "none");
        qobject_unref(ret);
        if (g_get_monotonic_time() >= deadline) {
            g_printerr("Timed out waiting for migration status '%s' "
                       "(last status: '%s')\n", expected, last_status);
            g_assert_not_reached();
        }
        g_usleep(5000);
    }
}

static void sdmmc_migration_assert_post_load_failed(QTestState *qts)
{
    QDict *ret;
    const char *desc;

    ret = qtest_qmp_assert_success_ref(qts, "{ 'execute': 'query-migrate' }");
    g_assert(qdict_haskey(ret, "error-desc"));
    desc = qdict_get_str(ret, "error-desc");
    g_assert_nonnull(strstr(desc,
                            "post load hook failed for: stm32mp1-sdmmc"));
    qobject_unref(ret);
}

/* Locate the binary device section, not the VMState description text. */
static char *sdmmc_stream_find_device(char *stream, gsize len,
                                      const char *name)
{
    gsize name_len = strlen(name);
    gsize i;

    if (len < name_len + 8) {
        return NULL;
    }
    for (i = 0; i + name_len + 8 <= len; i++) {
        if (memcmp(stream + i, name, name_len) == 0 &&
            memcmp(stream + i + name_len + 4, "\0\0\0\1", 4) == 0) {
            return stream + i;
        }
    }

    return NULL;
}

static void test_migration_malformed(void)
{
    QTestState *src, *dst;
    g_autofree char *path = NULL;
    g_autofree char *uri = NULL;
    g_autofree char *stream = NULL;
    char *fields;
    gsize len;
    GError *err = NULL;
    size_t i, p;
    int fd;

    fd = g_file_open_tmp("stm32-sdmmc-stream-XXXXXX", &path, &err);
    g_assert_no_error(err);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    uri = g_strdup_printf("file:%s", path);

    src = qtest_init("-M stm32mp1-sdmmc-test -m 16M");
    qtest_writel(src, REG(SDMMC_DLENR), 512);
    qtest_writel(src, REG(SDMMC_DCTRL), DCTRL_BLKSIZE_512);
    qtest_qmp_assert_success(src, "{ 'execute': 'migrate', "
                             "'arguments': { 'uri': %s } }", uri);
    qtest_qmp_eventwait(src, "STOP");
    sdmmc_migration_wait(src, "completed");
    qtest_quit(src);

    g_assert(g_file_get_contents(path, &stream, &len, NULL));
    fields = sdmmc_stream_find_device(stream, len, "stm32mp1-sdmmc");
    g_assert_nonnull(fields);
    fields += strlen("stm32mp1-sdmmc") + 8;
    g_assert_cmpuint((gsize)(fields - stream) + 162, <=, len);
    g_assert_cmphex(ldl_be_p(fields + SDMMC_VMS_OFF_DLEN), ==, 512);
    g_assert_cmphex(ldl_be_p(fields + SDMMC_VMS_OFF_DCTRL), ==,
                    DCTRL_BLKSIZE_512);
    g_assert_cmphex(ldl_be_p(fields + SDMMC_VMS_OFF_DCNTR), ==, 0);
    g_assert_cmphex(ldl_be_p(fields + SDMMC_VMS_OFF_FIFO_LEN), ==, 0);
    g_assert_cmphex((uint8_t)fields[SDMMC_VMS_OFF_DATA_ACTIVE], ==, 0);
    g_assert_cmphex((uint8_t)fields[SDMMC_VMS_OFF_DATA_READ], ==, 0);
    g_assert_cmphex(ldl_be_p(fields + SDMMC_VMS_OFF_DATA_HOST_DONE), ==, 0);
    g_assert_cmphex(ldl_be_p(fields + SDMMC_VMS_OFF_DATA_CARD_DONE), ==, 0);

    for (i = 0; i < G_N_ELEMENTS(sdmmc_malformed_cases); i++) {
        const SDMMCMalformedCase *c = &sdmmc_malformed_cases[i];
        g_autofree char *mut = g_memdup2(stream, len);

        g_test_message("malformed stream case: %s", c->name);
        for (p = 0; p < G_N_ELEMENTS(c->patches) && c->patches[p].width;
             p++) {
            char *at = mut + (size_t)(fields - stream) + c->patches[p].off;

            if (c->patches[p].width == 1) {
                *at = c->patches[p].val;
            } else {
                stl_be_p(at, c->patches[p].val);
            }
        }
        g_assert(g_file_set_contents(path, mut, len, NULL));

        dst = qtest_init("-M stm32mp1-sdmmc-test -m 16M -incoming defer");
        qtest_qmp_assert_success(dst, "{ 'execute': 'migrate-incoming', "
                                 "'arguments': { 'uri': %s, "
                                 "'exit-on-error': false } }", uri);
        sdmmc_migration_wait(dst, "failed");
        sdmmc_migration_assert_post_load_failed(dst);
        qtest_quit(dst);
    }

    unlink(path);
}

static void test_migration(void)
{
    QTestState *src, *dst;
    g_autofree char *tmpdir = NULL;
    g_autofree char *sock = NULL;
    g_autofree char *uri = NULL;
    GError *err = NULL;
    uint32_t sta;

    tmpdir = g_dir_make_tmp("stm32-sdmmc-mig-XXXXXX", &err);
    g_assert_no_error(err);
    g_assert_nonnull(tmpdir);
    sock = g_build_filename(tmpdir, "mig.sock", NULL);
    uri = g_strdup_printf("unix:%s", sock);

    src = qtest_init("-M stm32mp1-sdmmc-test -m 16M");
    qtest_writel(src, REG(SDMMC_DTIMER), 0x12345678);
    qtest_writel(src, REG(SDMMC_DLENR), 0x1234);
    qtest_writel(src, REG(SDMMC_DCTRL), DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    qtest_writel(src, REG(SDMMC_IDMABSIZER), 256);
    qtest_writel(src, REG(SDMMC_IDMABASER), RAM_BASE + 0x5000);
    qtest_writel(src, REG(SDMMC_IDMABAR), RAM_BASE + 0x5200);
    qtest_writel(src, REG(SDMMC_IDMALAR), 12 | IDMALAR_ULS | IDMALAR_ABR);
    qtest_writel(src, REG(SDMMC_IDMACTRLR), 0);
    clear_status(src);
    qtest_writel(src, REG(SDMMC_MASKR), STA_CMDSENT);
    sta = sdmmc_cmd(src, 0, 0, 0, false);
    g_assert_cmphex(sta & STA_CMDSENT, ==, STA_CMDSENT);
    qtest_writel(src, REG(SDMMC_ARGR), 0xdeadbeef);
    g_assert_cmphex(qtest_readl(src, IRQ_LATCH_BASE), ==, 1);

    dst = qtest_initf("-M stm32mp1-sdmmc-test -m 16M -incoming %s", uri);
    qtest_qmp_assert_success(src, "{ 'execute': 'migrate', "
                             "'arguments': { 'uri': %s } }", uri);
    qtest_qmp_eventwait(src, "STOP");
    qtest_qmp_eventwait(dst, "RESUME");

    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_ARGR)), ==, 0xdeadbeef);
    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_DTIMER)), ==, 0x12345678);
    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_DLENR)), ==, 0x1234);
    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_DCTRL)),
                    ==, DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_IDMABSIZER)), ==, 256);
    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_IDMABASER)),
                    ==, RAM_BASE + 0x5000);
    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_IDMABAR)),
                    ==, RAM_BASE + 0x5200);
    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_IDMALAR)),
                    ==, 12 | IDMALAR_ULS | IDMALAR_ABR);
    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_STAR)) & STA_CMDSENT,
                    ==, STA_CMDSENT);
    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_MASKR)),
                    ==, STA_CMDSENT);
    /* post_load must re-drive the masked IRQ line. */
    g_assert_cmphex(qtest_readl(dst, IRQ_LATCH_BASE), ==, 1);

    qtest_quit(src);
    qtest_quit(dst);
    unlink(sock);
    g_rmdir(tmpdir);
}

static void migrate_active_fifo(bool is_read)
{
    g_autofree char *src_path = NULL;
    g_autofree char *dst_path = NULL;
    g_autofree char *tmpdir = NULL;
    g_autofree char *sock = NULL;
    g_autofree char *uri = NULL;
    QTestState *src, *dst;
    uint8_t pattern[512];
    uint32_t sta;
    GError *err = NULL;
    unsigned i;

    src_path = make_temp_image("stm32-sdmmc-src-XXXXXX");
    dst_path = make_temp_image("stm32-sdmmc-dst-XXXXXX");
    src = qtest_initf("-M stm32mp1-sdmmc-test -m 16M "
                      "-drive id=drive0,if=none,file=%s,format=raw,"
                      "auto-read-only=off "
                      "-device emmc,drive=drive0", src_path);
    emmc_init(src);
    fill_pattern(pattern, sizeof(pattern), is_read ? 0x37 : 0x6b);

    clear_status(src);
    qtest_writel(src, REG(SDMMC_IDMACTRLR), 0);
    qtest_writel(src, REG(SDMMC_DTIMER), 0xffffffff);
    if (is_read) {
        fifo_write_block(src, 0, pattern);
        clear_status(src);
        qtest_writel(src, REG(SDMMC_DLENR), 1024);
        qtest_writel(src, REG(SDMMC_DCTRL),
                     DCTRL_DTDIR | DCTRL_BLKSIZE_512);
        sta = sdmmc_cmd(src, 18, 0, 1, true);
        g_assert_cmphex(sta & (STA_CMDREND | STA_DPSMACT | STA_RXFIFOF),
                        ==, STA_CMDREND | STA_DPSMACT | STA_RXFIFOF);
        g_assert_cmphex(qtest_readl(src, REG(SDMMC_DCNTR)), ==, 1024);
    } else {
        qtest_writel(src, REG(SDMMC_DLENR), 1024);
        qtest_writel(src, REG(SDMMC_DCTRL), DCTRL_BLKSIZE_512);
        sta = sdmmc_cmd(src, 25, 0, 1, true);
        g_assert_cmphex(sta & (STA_CMDREND | STA_DPSMACT | STA_TXFIFOHE),
                        ==, STA_CMDREND | STA_DPSMACT | STA_TXFIFOHE);
        for (i = 0; i < 4; i++) {
            qtest_writel(src, REG(SDMMC_FIFOR),
                         ldl_le_p(pattern + i * 4));
        }
        g_assert_cmphex(qtest_readl(src, REG(SDMMC_DCNTR)), ==, 1008);
    }

    tmpdir = g_dir_make_tmp("stm32-sdmmc-active-XXXXXX", &err);
    g_assert_no_error(err);
    sock = g_build_filename(tmpdir, "mig.sock", NULL);
    uri = g_strdup_printf("unix:%s", sock);

    dst = qtest_initf("-M stm32mp1-sdmmc-test -m 16M "
                      "-drive id=drive0,if=none,file=%s,format=raw,"
                      "auto-read-only=off "
                      "-device emmc,drive=drive0 -incoming %s",
                      dst_path, uri);
    qtest_qmp_assert_success(src, "{ 'execute': 'migrate', "
                             "'arguments': { 'uri': %s } }", uri);
    qtest_qmp_eventwait(src, "STOP");
    sdmmc_migration_wait(src, "completed");
    qtest_qmp_eventwait(dst, "RESUME");

    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_DLENR)), ==, 1024);
    sta = qtest_readl(dst, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_DPSMACT | STA_DATA_ERRORS), ==, STA_DPSMACT);
    if (is_read) {
        g_assert_cmphex(qtest_readl(dst, REG(SDMMC_DCTRL)),
                        ==, DCTRL_DTDIR | DCTRL_BLKSIZE_512);
        g_assert_cmphex(qtest_readl(dst, REG(SDMMC_DCNTR)), ==, 1024);
        g_assert_cmphex(sta & STA_RXFIFOF, ==, STA_RXFIFOF);
        g_assert_cmphex(qtest_readl(dst, REG(SDMMC_FIFOR)),
                        ==, ldl_le_p(pattern));
        g_assert_cmphex(qtest_readl(dst, REG(SDMMC_DCNTR)), ==, 1020);
    } else {
        g_assert_cmphex(qtest_readl(dst, REG(SDMMC_DCTRL)),
                        ==, DCTRL_BLKSIZE_512);
        g_assert_cmphex(qtest_readl(dst, REG(SDMMC_DCNTR)), ==, 1008);
        qtest_writel(dst, REG(SDMMC_FIFOR), ldl_le_p(pattern + 16));
        g_assert_cmphex(qtest_readl(dst, REG(SDMMC_DCNTR)), ==, 1004);
    }

    qtest_quit(src);
    qtest_quit(dst);
    unlink(sock);
    g_rmdir(tmpdir);
    unlink(src_path);
    unlink(dst_path);
}

static void test_migration_active_fifo(void)
{
    migrate_active_fifo(true);
    migrate_active_fifo(false);
}

static void test_dma_memory_fallback(void)
{
    char *path = NULL;
    QTestState *qts;
    uint8_t ext_csd[512];
    uint32_t sta;
    GError *err = NULL;
    int fd;

    fd = g_file_open_tmp("stm32-sdmmc-XXXXXX", &path, &err);
    g_assert_no_error(err);
    g_assert_cmpint(fd, >=, 0);
    g_assert_cmpint(ftruncate(fd, IMAGE_SIZE), ==, 0);
    close(fd);

    qts = qtest_initf("-M stm32mp1-sdmmc-test,dma-memory=off -m 16M "
                      "-drive id=drive0,if=none,file=%s,format=raw,"
                      "auto-read-only=off "
                      "-device emmc,drive=drive0", path);
    emmc_init(qts);

    /*
     * With no dma-memory link the controller uses system memory, where the
     * test RAM alias lives at RAM_VIEW_BASE.
     */
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), IDMACTRL_IDMAEN);
    qtest_writel(qts, REG(SDMMC_IDMABASER), RAM_VIEW_BASE + 0x1000);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 8, 0, 1, true);
    g_assert_cmphex(sta & (STA_CMDREND | STA_DATAEND | STA_DBCKEND),
                    ==, STA_CMDREND | STA_DATAEND | STA_DBCKEND);
    g_assert_cmphex(sta & (STA_DPSMACT | STA_DATA_ERRORS), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCNTR)), ==, 0);
    memset(ext_csd, 0, sizeof(ext_csd));
    qtest_bufread(qts, RAM_VIEW_BASE + 0x1000, ext_csd, sizeof(ext_csd));
    g_assert_cmphex(ext_csd[192], ==, 5);
    g_assert_cmphex(ext_csd[194], ==, 2);

    qtest_quit(qts);
    unlink(path);
    g_free(path);
}

static void test_quit_with_active_transfer(void)
{
    char *path = NULL;
    QTestState *qts;
    uint32_t sta;
    GError *err = NULL;
    int fd;

    fd = g_file_open_tmp("stm32-sdmmc-XXXXXX", &path, &err);
    g_assert_no_error(err);
    g_assert_cmpint(fd, >=, 0);
    g_assert_cmpint(ftruncate(fd, IMAGE_SIZE), ==, 0);
    close(fd);

    qts = qtest_initf("-M stm32mp1-sdmmc-test -m 16M "
                      "-drive id=drive0,if=none,file=%s,format=raw,"
                      "auto-read-only=off "
                      "-device emmc,drive=drive0", path);
    emmc_init(qts);
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), 0);
    qtest_writel(qts, REG(SDMMC_MASKR), STA_RXFIFOHF);
    qtest_writel(qts, REG(SDMMC_DLENR), 1024);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    sta = sdmmc_cmd(qts, 18, 0, 1, true);
    g_assert_cmphex(sta & STA_DPSMACT, ==, STA_DPSMACT);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);

    /*
     * qtest_quit() kills the QEMU process and does not unrealize devices, so
     * stm32_sdmmc_unrealize() and address_space_destroy() are not exercised
     * here.  This only checks process exit with an active FIFO transfer and
     * an asserted IRQ.
     */
    qtest_quit(qts);
    unlink(path);
    g_free(path);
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
    g_assert_null(strstr(out, "stm32mp1-sdmmc-test"));
}

/*
 * A connected, stopped kernel clock (RCC gate closed): a command is not
 * sent (CPSMEN stays set, CPSMACT reads 1) and DTEN does not start the
 * DPSM; a system reset drops them.  An unconnected clock runs freely,
 * which every other test relies on.
 */
static void test_kclk_gated(void)
{
    QTestState *qts = qtest_init("-M stm32mp1-sdmmc-test,kclk-gated=on "
                                 "-m 16M");
    uint32_t sta;

    qtest_writel(qts, REG(SDMMC_CMDR), CMDR_CPSMEN);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_CMDSENT | STA_CMDREND | STA_CTIMEOUT), ==, 0);
    g_assert_cmphex(sta & STA_CPSMACT, ==, STA_CPSMACT);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_CMDR)), ==, CMDR_CPSMEN);

    qtest_system_reset(qts);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_STAR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_CMDR)), ==, 0);

    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_BLKSIZE_512 | DCTRL_DTDIR | DCTRL_DTEN);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_DPSMACT | STA_DTIMEOUT), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)) & DCTRL_DTEN,
                    ==, DCTRL_DTEN);
    qtest_quit(qts);
}

/* The test machine's kclk-hz: set the source clock, get the input. */
static uint32_t kclk_hz_get(QTestState *qts)
{
    QDict *r = qtest_qmp(qts, "{ 'execute': 'qom-get', 'arguments': "
                         "{ 'path': '/machine', 'property': 'kclk-hz' } }");
    uint32_t hz = qdict_get_uint(r, "return");

    qobject_unref(r);
    return hz;
}

static void kclk_hz_set(QTestState *qts, uint32_t hz)
{
    qtest_qmp_assert_success(qts, "{ 'execute': 'qom-set', 'arguments': "
                             "{ 'path': '/machine', 'property': 'kclk-hz', "
                             "'value': %u } }", hz);
}

/*
 * Starting the kernel clock runs what waited for it: a pending command
 * without CMDTRANS and a pending DTEN together (the DPSM times out, the
 * card having no data), then a pending CMDTRANS read by IDMA.
 */
static void test_kclk_release(void)
{
    g_autofree char *path = make_temp_image("stm32-sdmmc-XXXXXX");
    QTestState *qts;
    uint8_t pattern[512], got[512];
    uint32_t sta;

    qts = qtest_initf("-M stm32mp1-sdmmc-test,kclk-gated=on -m 16M "
                      "-drive id=drive0,if=none,file=%s,format=raw,"
                      "auto-read-only=off "
                      "-device emmc,drive=drive0", path);
    g_assert_cmpuint(kclk_hz_get(qts), ==, 0);

    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_ARGR), 0);
    qtest_writel(qts, REG(SDMMC_CMDR), CMDR_CPSMEN);
    qtest_writel(qts, REG(SDMMC_DTIMER), 0xffffffff);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL),
                 DCTRL_BLKSIZE_512 | DCTRL_DTDIR | DCTRL_DTEN);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_CPSMACT | STA_CMDSENT | STA_DTIMEOUT |
                           STA_DPSMACT), ==, STA_CPSMACT);

    kclk_hz_set(qts, 1000);
    g_assert_cmpuint(kclk_hz_get(qts), ==, 1000);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_CPSMACT | STA_CMDSENT | STA_DTIMEOUT |
                           STA_DPSMACT), ==, STA_CMDSENT | STA_DTIMEOUT);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_CMDR)) & CMDR_CPSMEN, ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(SDMMC_DCTRL)) & DCTRL_DTEN, ==, 0);

    /* a block on the card, then a gated IDMA read of it */
    emmc_init(qts);
    fill_pattern(pattern, sizeof(pattern), 0x77);
    test_write_ram(qts, RAM_BASE + 0x1000, pattern, sizeof(pattern));
    idma_single_write(qts, 512, RAM_BASE + 0x1000);
    kclk_hz_set(qts, 0);
    clear_status(qts);
    qtest_writel(qts, REG(SDMMC_IDMACTRLR), IDMACTRL_IDMAEN);
    qtest_writel(qts, REG(SDMMC_IDMABASER), RAM_BASE + 0x2000);
    qtest_writel(qts, REG(SDMMC_DLENR), 512);
    qtest_writel(qts, REG(SDMMC_DCTRL), DCTRL_DTDIR | DCTRL_BLKSIZE_512);
    qtest_writel(qts, REG(SDMMC_ARGR), 512);
    qtest_writel(qts, REG(SDMMC_CMDR),
                 17 | (1u << 8) | CMDR_CMDTRANS | CMDR_CPSMEN);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_CPSMACT | STA_CMDREND | STA_DATAEND),
                    ==, STA_CPSMACT);
    kclk_hz_set(qts, 2000);
    sta = qtest_readl(qts, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_CPSMACT | STA_CMDREND | STA_DATAEND |
                           STA_DBCKEND | STA_DPSMACT | STA_DATA_ERRORS),
                    ==, STA_CMDREND | STA_DATAEND | STA_DBCKEND);
    test_read_ram(qts, RAM_BASE + 0x2000, got, sizeof(got));
    g_assert_cmpmem(got, sizeof(got), pattern, sizeof(pattern));

    qtest_quit(qts);
    unlink(path);
}

/*
 * The "kclk" subsection: a destination started with a running clock
 * takes the source's stopped clock and its pending command, which runs
 * once the destination's clock source changes.
 */
static void test_kclk_migration(void)
{
    QTestState *src, *dst;
    g_autofree char *tmpdir = NULL;
    g_autofree char *sock = NULL;
    g_autofree char *uri = NULL;
    GError *err = NULL;
    uint32_t sta;

    tmpdir = g_dir_make_tmp("stm32-sdmmc-mig-XXXXXX", &err);
    g_assert_no_error(err);
    sock = g_build_filename(tmpdir, "mig.sock", NULL);
    uri = g_strdup_printf("unix:%s", sock);

    src = qtest_init("-M stm32mp1-sdmmc-test,kclk-gated=on -m 16M");
    clear_status(src);
    qtest_writel(src, REG(SDMMC_CMDR), CMDR_CPSMEN);
    dst = qtest_initf("-M stm32mp1-sdmmc-test,kclk-gated=on,kclk-hz=1000 "
                      "-m 16M -incoming %s", uri);
    g_assert_cmpuint(kclk_hz_get(dst), ==, 1000);
    qtest_qmp_assert_success(src, "{ 'execute': 'migrate', "
                             "'arguments': { 'uri': %s } }", uri);
    qtest_qmp_eventwait(src, "STOP");
    qtest_qmp_eventwait(dst, "RESUME");

    g_assert_cmpuint(kclk_hz_get(dst), ==, 0);
    g_assert_cmphex(qtest_readl(dst, REG(SDMMC_CMDR)), ==, CMDR_CPSMEN);
    sta = qtest_readl(dst, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_CPSMACT | STA_CMDSENT), ==, STA_CPSMACT);
    kclk_hz_set(dst, 2000);
    sta = qtest_readl(dst, REG(SDMMC_STAR));
    g_assert_cmphex(sta & (STA_CPSMACT | STA_CMDSENT), ==, STA_CMDSENT);

    qtest_quit(dst);
    qtest_quit(src);
    unlink(sock);
    g_rmdir(tmpdir);
}

/* The card-inserted latch and PB7 (active low) agree with @present. */
static void assert_card_detect(QTestState *qts, bool present)
{
    g_assert_cmphex(qtest_readl(qts, CD_LATCH), ==, present);
    g_assert_cmphex(qtest_readl(qts, GPIO_IDR) & (1u << CD_PIN), ==,
                    present ? 0 : 1u << CD_PIN);
}

/*
 * The SDBus "card-inserted" output follows the card's media: high with a
 * card, low once it is ejected, high again on a new medium, and re-driven
 * after a system reset.  The machine wires it inverted to PB7 of an
 * STM32MP15 GPIO port, so IDR bit 7 reads 0 with a card, 1 without.
 */
static void test_card_detect(void)
{
    g_autofree char *path = NULL;
    QTestState *qts;

    path = make_temp_image("stm32-sdmmc-XXXXXX");
    qts = qtest_initf("-M stm32mp1-sdmmc-test -m 16M "
                      "-drive id=drive0,if=none,file=%s,format=raw "
                      "-device sd-card,drive=drive0,id=card0", path);
    assert_card_detect(qts, true);

    qtest_qmp_assert_success(qts, "{ 'execute': 'eject', 'arguments': "
                             "{ 'id': 'card0', 'force': true } }");
    assert_card_detect(qts, false);
    qtest_system_reset(qts);
    assert_card_detect(qts, false);

    qtest_qmp_assert_success(qts, "{ 'execute': 'blockdev-change-medium', "
                             "'arguments': { 'id': 'card0', "
                             "'filename': %s, 'format': 'raw' } }", path);
    assert_card_detect(qts, true);
    qtest_system_reset(qts);
    assert_card_detect(qts, true);

    qtest_quit(qts);
    unlink(path);
}

/* An empty slot: card-inserted low, PB7 high, also after a reset. */
static void test_card_detect_empty(void)
{
    QTestState *qts = qtest_init("-M stm32mp1-sdmmc-test -m 16M");

    assert_card_detect(qts, false);
    qtest_system_reset(qts);
    assert_card_detect(qts, false);
    qtest_quit(qts);
}

/* The STM32MP15 GPIO port: reset values, no ASCR, ID registers (SVD). */
static void test_mp15_gpio_registers(void)
{
    QTestState *qts = qtest_init("-M stm32mp1-sdmmc-test -m 16M");

    g_assert_cmphex(qtest_readl(qts, GPIO_MODER), ==, 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, GPIO_PUPDR), ==, 0);
    qtest_writel(qts, GPIO_ASCR, 0xffff);
    g_assert_cmphex(qtest_readl(qts, GPIO_ASCR), ==, 0);
    g_assert_cmphex(qtest_readl(qts, GPIO_HWCFGR10), ==, 0x00011240);
    g_assert_cmphex(qtest_readl(qts, GPIO_VERR), ==, 0x00000040);
    g_assert_cmphex(qtest_readl(qts, GPIO_IPIDR), ==, 0x000f0002);
    g_assert_cmphex(qtest_readl(qts, GPIO_SIDR), ==, 0xa3c5dd01);
    qtest_writel(qts, GPIO_SIDR, 0);
    g_assert_cmphex(qtest_readl(qts, GPIO_SIDR), ==, 0xa3c5dd01);
    qtest_quit(qts);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    qtest_add_func("/stm32-sdmmc/machine-hidden-from-help",
                   test_machine_hidden_from_help);
    qtest_add_func("/stm32-sdmmc/registers-reset",
                   test_registers_and_reset);
    qtest_add_func("/stm32-sdmmc/large-ram",
                   test_large_ram);
    qtest_add_func("/stm32-sdmmc/fifo-idma",
                   test_fifo_and_idma_transfers);
    qtest_add_func("/stm32-sdmmc/migration",
                   test_migration);
    qtest_add_func("/stm32-sdmmc/migration-malformed",
                   test_migration_malformed);
    qtest_add_func("/stm32-sdmmc/migration-active-fifo",
                   test_migration_active_fifo);
    qtest_add_func("/stm32-sdmmc/dma-memory-fallback",
                   test_dma_memory_fallback);
    qtest_add_func("/stm32-sdmmc/quit-active",
                   test_quit_with_active_transfer);
    qtest_add_func("/stm32-sdmmc/kclk-gated",
                   test_kclk_gated);
    qtest_add_func("/stm32-sdmmc/kclk-release",
                   test_kclk_release);
    qtest_add_func("/stm32-sdmmc/kclk-migration",
                   test_kclk_migration);
    qtest_add_func("/stm32-sdmmc/card-detect",
                   test_card_detect);
    qtest_add_func("/stm32-sdmmc/card-detect-empty",
                   test_card_detect_empty);
    qtest_add_func("/stm32-sdmmc/mp15-gpio-registers",
                   test_mp15_gpio_registers);
    return g_test_run();
}
