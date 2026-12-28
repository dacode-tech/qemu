/*
 * QTests for the STM32MP1 I2C v2 controller and the STPMIC1 I2C slave
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qobject/qdict.h"
#include "qobject/qlist.h"
#include "libqtest.h"

#define I2C4_BASE      0x5c002000
#define IRQ_LATCH_BASE 0x5c003000
#define REG(off)       (I2C4_BASE + (off))

/* Registers */
#define I2C_CR1      0x000
#define I2C_CR2      0x004
#define I2C_OAR1     0x008
#define I2C_OAR2     0x00c
#define I2C_TIMINGR  0x010
#define I2C_TIMEOUTR 0x014
#define I2C_ISR      0x018
#define I2C_ICR      0x01c
#define I2C_PECR     0x020
#define I2C_RXDR     0x024
#define I2C_TXDR     0x028
#define I2C_HWCFGR   0x3f0
#define I2C_VERR     0x3f4
#define I2C_IPIDR    0x3f8
#define I2C_SIDR     0x3fc

/* CR1 */
#define CR1_PE       (1u << 0)
#define CR1_TXIE     (1u << 1)
#define CR1_RXIE     (1u << 2)
#define CR1_NACKIE   (1u << 4)
#define CR1_STOPIE   (1u << 5)
#define CR1_TCIE     (1u << 6)

/* CR2 */
#define CR2_RD_WRN    (1u << 10)
#define CR2_ADD10     (1u << 11)
#define CR2_START     (1u << 13)
#define CR2_STOP      (1u << 14)
#define CR2_NBYTES(n) (((uint32_t)(n) & 0xff) << 16)
#define CR2_NBYTES_MASK 0x00ff0000u
#define CR2_RELOAD    (1u << 24)
#define CR2_AUTOEND   (1u << 25)
#define CR2_SADD7(n)  (((uint32_t)(n) & 0x7f) << 1)

/* ISR */
#define ISR_TXE      (1u << 0)
#define ISR_TXIS     (1u << 1)
#define ISR_RXNE     (1u << 2)
#define ISR_ADDR     (1u << 3)
#define ISR_NACKF    (1u << 4)
#define ISR_STOPF    (1u << 5)
#define ISR_TC       (1u << 6)
#define ISR_TCR      (1u << 7)
#define ISR_BERR     (1u << 8)
#define ISR_ARLO     (1u << 9)
#define ISR_BUSY     (1u << 15)

/* ICR */
#define ICR_ADDRCF   (1u << 3)
#define ICR_NACKCF   (1u << 4)
#define ICR_STOPCF   (1u << 5)
#define ICR_BERRCF   (1u << 8)
#define ICR_ARLOCF   (1u << 9)
#define ICR_ALL_FLAGS (ICR_ADDRCF | ICR_NACKCF | ICR_STOPCF | \
                       ICR_BERRCF | ICR_ARLOCF)

/* STPMIC1 */
#define STPMIC1_ADDR            0x33
#define STPMIC1_VERSION_SR      0x06
#define STPMIC1_MAIN_CR         0x10
#define STPMIC1_BUCK2_ACTIVE_CR 0x21
#define STPMIC1_LDO3_ACTIVE_CR  0x27
#define STPMIC1_BUCK4_STDBY_CR  0x33
#define STPMIC1_VERSION         0x21

static uint32_t i2c_isr(QTestState *qts)
{
    return qtest_readl(qts, REG(I2C_ISR));
}

static void i2c_clear_flags(QTestState *qts)
{
    qtest_writel(qts, REG(I2C_ICR), ICR_ALL_FLAGS);
}

static void i2c_wait_isr(QTestState *qts, uint32_t mask)
{
    unsigned i;

    for (i = 0; i < 1000; i++) {
        if (i2c_isr(qts) & mask) {
            return;
        }
    }
    g_assert_not_reached();
}

static void i2c_enable(QTestState *qts)
{
    qtest_writel(qts, REG(I2C_CR1), CR1_PE);
}

static void i2c_master_write(QTestState *qts, uint8_t addr,
                             const uint8_t *buf, size_t len)
{
    uint32_t cr2;
    size_t sent = 0;

    g_assert_cmpuint(len, >, 0);
    i2c_clear_flags(qts);
    cr2 = CR2_SADD7(addr) | CR2_NBYTES(MIN(len, (size_t)255));
    if (len > 255) {
        cr2 |= CR2_RELOAD;
    }
    qtest_writel(qts, REG(I2C_CR2), cr2);
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_START);

    while (sent < len) {
        size_t chunk = MIN(len - sent, (size_t)255);
        uint32_t isr;
        size_t i;

        for (i = 0; i < chunk; i++) {
            i2c_wait_isr(qts, ISR_TXIS | ISR_NACKF | ISR_BERR | ISR_ARLO);
            isr = i2c_isr(qts);
            g_assert_cmphex(isr & (ISR_NACKF | ISR_BERR | ISR_ARLO), ==, 0);
            g_assert_cmphex(isr & ISR_TXIS, ==, ISR_TXIS);
            qtest_writeb(qts, REG(I2C_TXDR), buf[sent++]);
        }
        if (sent < len) {
            size_t next = MIN(len - sent, (size_t)255);

            i2c_wait_isr(qts, ISR_TCR | ISR_NACKF | ISR_BERR | ISR_ARLO);
            isr = i2c_isr(qts);
            g_assert_cmphex(isr & ISR_TCR, ==, ISR_TCR);
            cr2 &= ~(CR2_NBYTES_MASK | CR2_RELOAD);
            cr2 |= CR2_NBYTES(next);
            if (len - sent > 255) {
                cr2 |= CR2_RELOAD;
            }
            qtest_writel(qts, REG(I2C_CR2), cr2);
        } else {
            i2c_wait_isr(qts, ISR_TC | ISR_NACKF | ISR_BERR | ISR_ARLO);
            isr = i2c_isr(qts);
            g_assert_cmphex(isr & ISR_TC, ==, ISR_TC);
            g_assert_cmphex(isr & (ISR_NACKF | ISR_BERR | ISR_ARLO), ==, 0);
        }
    }

    cr2 = qtest_readl(qts, REG(I2C_CR2));
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_STOP);
    i2c_wait_isr(qts, ISR_STOPF);
    qtest_writel(qts, REG(I2C_ICR), ICR_STOPCF);
}

static void i2c_master_read(QTestState *qts, uint8_t addr,
                            uint8_t *buf, size_t len)
{
    uint32_t cr2;
    size_t got = 0;

    g_assert_cmpuint(len, >, 0);
    i2c_clear_flags(qts);
    cr2 = CR2_SADD7(addr) | CR2_RD_WRN | CR2_NBYTES(MIN(len, (size_t)255));
    if (len > 255) {
        cr2 |= CR2_RELOAD;
    }
    qtest_writel(qts, REG(I2C_CR2), cr2);
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_START);

    while (got < len) {
        size_t chunk = MIN(len - got, (size_t)255);
        uint32_t isr;
        size_t i;

        for (i = 0; i < chunk; i++) {
            i2c_wait_isr(qts, ISR_RXNE | ISR_NACKF | ISR_BERR | ISR_ARLO);
            isr = i2c_isr(qts);
            g_assert_cmphex(isr & (ISR_NACKF | ISR_BERR | ISR_ARLO), ==, 0);
            g_assert_cmphex(isr & ISR_RXNE, ==, ISR_RXNE);
            buf[got++] = qtest_readb(qts, REG(I2C_RXDR));
        }
        if (got < len) {
            size_t next = MIN(len - got, (size_t)255);

            i2c_wait_isr(qts, ISR_TCR | ISR_NACKF | ISR_BERR | ISR_ARLO);
            isr = i2c_isr(qts);
            g_assert_cmphex(isr & ISR_TCR, ==, ISR_TCR);
            cr2 &= ~(CR2_NBYTES_MASK | CR2_RELOAD);
            cr2 |= CR2_NBYTES(next);
            if (len - got > 255) {
                cr2 |= CR2_RELOAD;
            }
            qtest_writel(qts, REG(I2C_CR2), cr2);
        } else {
            i2c_wait_isr(qts, ISR_TC | ISR_NACKF | ISR_BERR | ISR_ARLO);
            isr = i2c_isr(qts);
            g_assert_cmphex(isr & ISR_TC, ==, ISR_TC);
            g_assert_cmphex(isr & (ISR_NACKF | ISR_BERR | ISR_ARLO), ==, 0);
        }
    }

    cr2 = qtest_readl(qts, REG(I2C_CR2));
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_STOP);
    i2c_wait_isr(qts, ISR_STOPF);
    qtest_writel(qts, REG(I2C_ICR), ICR_STOPCF);
}

static void pmic_write_reg(QTestState *qts, uint8_t reg, uint8_t value)
{
    uint8_t buf[2] = { reg, value };

    i2c_master_write(qts, STPMIC1_ADDR, buf, sizeof(buf));
}

static uint8_t pmic_read_reg(QTestState *qts, uint8_t reg)
{
    uint8_t value;

    i2c_master_write(qts, STPMIC1_ADDR, &reg, 1);
    i2c_master_read(qts, STPMIC1_ADDR, &value, 1);
    return value;
}

static uint8_t pmic_read_reg_repeated(QTestState *qts, uint8_t reg)
{
    uint32_t cr2;
    uint8_t value;

    i2c_clear_flags(qts);

    /* Set the register pointer with a write, then a repeated start read. */
    cr2 = CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(1);
    qtest_writel(qts, REG(I2C_CR2), cr2);
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_START);
    i2c_wait_isr(qts, ISR_TXIS);
    qtest_writeb(qts, REG(I2C_TXDR), reg);
    i2c_wait_isr(qts, ISR_TC);

    cr2 = CR2_SADD7(STPMIC1_ADDR) | CR2_RD_WRN | CR2_NBYTES(1);
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_START);
    i2c_wait_isr(qts, ISR_RXNE);
    value = qtest_readb(qts, REG(I2C_RXDR));
    i2c_wait_isr(qts, ISR_TC);

    cr2 = qtest_readl(qts, REG(I2C_CR2));
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_STOP);
    i2c_wait_isr(qts, ISR_STOPF);
    qtest_writel(qts, REG(I2C_ICR), ICR_STOPCF);
    return value;
}

typedef struct I2CMigration {
    QTestState *src;
    QTestState *dst;
    char *tmpdir;
    char *sock;
} I2CMigration;

static void migration_start(I2CMigration *m, QTestState *src)
{
    GError *err = NULL;
    g_autofree char *uri = NULL;

    m->src = src;
    m->tmpdir = g_dir_make_tmp("stm32-i2c-mig-XXXXXX", &err);
    g_assert_no_error(err);
    g_assert_nonnull(m->tmpdir);
    m->sock = g_build_filename(m->tmpdir, "mig.sock", NULL);
    uri = g_strdup_printf("unix:%s", m->sock);
    m->dst = qtest_initf("-M stm32mp1-i2c-test -m 16M -incoming %s", uri);
    qtest_qmp_assert_success(m->src, "{ 'execute': 'migrate', "
                             "'arguments': { 'uri': %s } }", uri);
    qtest_qmp_eventwait(m->src, "STOP");
    qtest_qmp_eventwait(m->dst, "RESUME");
}

static void migration_finish(I2CMigration *m)
{
    qtest_quit(m->src);
    qtest_quit(m->dst);
    unlink(m->sock);
    g_rmdir(m->tmpdir);
    g_free(m->sock);
    g_free(m->tmpdir);
}

static void i2c_wait_migration(QTestState *qts, const char *expected)
{
    unsigned i;

    /* Allow up to 30s on a loaded ASan host. */
    for (i = 0; i < 6000; i++) {
        QDict *rsp = qtest_qmp_assert_success_ref(qts,
                                     "{ 'execute': 'query-migrate' }");
        const char *status = qdict_get_try_str(rsp, "status");

        g_assert_nonnull(status);
        if (g_str_equal(status, expected)) {
            qobject_unref(rsp);
            return;
        }
        if (!g_str_equal(status, "setup") &&
            !g_str_equal(status, "active") &&
            !g_str_equal(status, "device") &&
            !g_str_equal(status, "pre-switchover") &&
            !g_str_equal(status, "wait-unplug")) {
            const char *desc = qdict_get_try_str(rsp, "error-desc");

            g_printerr("migration status %s, expected %s: %s\n",
                       status, expected, desc ? desc : "");
            qobject_unref(rsp);
            g_assert_not_reached();
        }
        qobject_unref(rsp);
        g_usleep(5000);
    }
    g_assert_not_reached();
}

static void test_registers_and_irq(void)
{
    QTestState *qts = qtest_init("-M stm32mp1-i2c-test -m 16M");
    uint32_t cr2;
    uint8_t reg;

    /* Reset values. */
    g_assert_cmphex(qtest_readl(qts, REG(I2C_CR1)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_CR2)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_OAR1)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_OAR2)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_TIMINGR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_TIMEOUTR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_ISR)), ==, ISR_TXE);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_ICR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_PECR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_HWCFGR)), ==, 0x111);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_VERR)), ==, 0x12);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_IPIDR)), ==, 0x00130012);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_SIDR)), ==, 0xa3c5dd01);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

    /* Unimplemented offsets read as zero and ignore writes. */
    qtest_writel(qts, REG(0x100), 0xdeadbeef);
    g_assert_cmphex(qtest_readl(qts, REG(0x100)), ==, 0);

    /* Writable fields and reserved-bit masking. */
    qtest_writel(qts, REG(I2C_CR1), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_CR1)), ==, 0x00ffdfff);
    qtest_writel(qts, REG(I2C_CR1), 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_CR1)), ==, 0);
    qtest_writel(qts, REG(I2C_TIMINGR), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_TIMINGR)), ==, 0xffffffff);
    qtest_writel(qts, REG(I2C_TIMEOUTR), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_TIMEOUTR)), ==, 0x8fff9fff);
    qtest_writel(qts, REG(I2C_OAR1), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_OAR1)), ==, 0x87ff);
    qtest_writel(qts, REG(I2C_OAR2), 0xffffffff);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_OAR2)), ==, 0x87fe);
    qtest_writel(qts, REG(I2C_CR2), 0x07ff9fff);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_CR2)), ==, 0x07ff9fff);
    qtest_writel(qts, REG(I2C_CR2), 0);

    /* A system reset restores the reset values. */
    qtest_system_reset(qts);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_CR1)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_CR2)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_OAR1)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_OAR2)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_TIMINGR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_TIMEOUTR)), ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_ISR)), ==, ISR_TXE);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

    /* START/STOP while PE=0 is ignored. */
    qtest_writel(qts, REG(I2C_CR2),
                 CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(1) | CR2_START);
    g_assert_cmphex(i2c_isr(qts), ==, ISR_TXE);
    qtest_writel(qts, REG(I2C_CR2), 0);

    i2c_enable(qts);

    /* START and STOP together are rejected without touching the bus. */
    i2c_clear_flags(qts);
    qtest_writel(qts, REG(I2C_CR2),
                 CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(1) |
                 CR2_START | CR2_STOP);
    g_assert_cmphex(i2c_isr(qts), ==, ISR_TXE);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_CR2)) & CR2_START, ==, 0);
    qtest_writel(qts, REG(I2C_CR2), 0);

    /* NACK on an absent address sets NACKF and STOPF. */
    i2c_clear_flags(qts);
    qtest_writel(qts, REG(I2C_CR1), CR1_PE | CR1_NACKIE);
    qtest_writel(qts, REG(I2C_CR2),
                 CR2_SADD7(STPMIC1_ADDR + 1) | CR2_NBYTES(1) | CR2_START);
    g_assert_cmphex(i2c_isr(qts) & (ISR_NACKF | ISR_STOPF),
                    ==, ISR_NACKF | ISR_STOPF);
    g_assert_cmphex(i2c_isr(qts) & (ISR_BUSY | ISR_TXIS | ISR_RXNE), ==, 0);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);

    /*
     * BERR/ARLO are never raised by this single-master synchronous
     * model (see the file header of hw/i2c/stm32-i2c-v2.c); their
     * clear bits leave NACKF/STOPF untouched.
     */
    qtest_writel(qts, REG(I2C_ICR), ICR_BERRCF | ICR_ARLOCF);
    g_assert_cmphex(i2c_isr(qts) & (ISR_NACKF | ISR_STOPF),
                    ==, ISR_NACKF | ISR_STOPF);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);

    /* Clearing NACKF alone leaves STOPF and deasserts the NACK IRQ. */
    qtest_writel(qts, REG(I2C_ICR), ICR_NACKCF);
    g_assert_cmphex(i2c_isr(qts) & ISR_NACKF, ==, 0);
    g_assert_cmphex(i2c_isr(qts) & ISR_STOPF, ==, ISR_STOPF);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

    /* Enabling STOPIE raises the IRQ until STOPF is cleared. */
    qtest_writel(qts, REG(I2C_CR1), CR1_PE | CR1_STOPIE);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);
    qtest_writel(qts, REG(I2C_ICR), ICR_STOPCF);
    g_assert_cmphex(i2c_isr(qts) & ISR_STOPF, ==, 0);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

    /* 10-bit addressing is rejected with NACKF and STOPF. */
    i2c_clear_flags(qts);
    qtest_writel(qts, REG(I2C_CR1), CR1_PE);
    qtest_writel(qts, REG(I2C_CR2),
                 CR2_SADD7(STPMIC1_ADDR) | CR2_ADD10 | CR2_NBYTES(1) |
                 CR2_START);
    g_assert_cmphex(i2c_isr(qts) & (ISR_NACKF | ISR_STOPF),
                    ==, ISR_NACKF | ISR_STOPF);
    g_assert_cmphex(i2c_isr(qts) & (ISR_BUSY | ISR_TXIS | ISR_RXNE | ISR_TC),
                    ==, 0);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_CR2)) & CR2_ADD10,
                    ==, CR2_ADD10);
    i2c_clear_flags(qts);
    qtest_writel(qts, REG(I2C_CR2), 0);

    /* TXIS/TC IRQs and ADDRCF. */
    i2c_clear_flags(qts);
    qtest_writel(qts, REG(I2C_CR1), CR1_PE | CR1_TXIE);
    qtest_writel(qts, REG(I2C_CR2),
                 CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(2));
    qtest_writel(qts, REG(I2C_CR2),
                 CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(2) | CR2_START);
    g_assert_cmphex(i2c_isr(qts) & (ISR_ADDR | ISR_TXIS),
                    ==, ISR_ADDR | ISR_TXIS);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);
    qtest_writel(qts, REG(I2C_ICR), ICR_ADDRCF);
    g_assert_cmphex(i2c_isr(qts) & ISR_ADDR, ==, 0);
    g_assert_cmphex(i2c_isr(qts) & ISR_TXIS, ==, ISR_TXIS);

    /* First byte: still one to send, TXIS remains set. */
    qtest_writeb(qts, REG(I2C_TXDR), STPMIC1_MAIN_CR);
    g_assert_cmphex(i2c_isr(qts) & ISR_TXIS, ==, ISR_TXIS);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);

    /* Mask TXIE: the pending TXIS no longer raises the IRQ. */
    qtest_writel(qts, REG(I2C_CR1), CR1_PE);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

    /* Second byte completes the transfer: TC and no TXIS. */
    qtest_writeb(qts, REG(I2C_TXDR), 0x5a);
    g_assert_cmphex(i2c_isr(qts) & (ISR_TC | ISR_TXIS | ISR_ADDR),
                    ==, ISR_TC);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);
    qtest_writel(qts, REG(I2C_CR1), CR1_PE | CR1_TCIE);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);

    /* STOP clears TC and sets STOPF. */
    qtest_writel(qts, REG(I2C_CR2),
                 qtest_readl(qts, REG(I2C_CR2)) | CR2_STOP);
    g_assert_cmphex(i2c_isr(qts) & (ISR_TC | ISR_TXIS | ISR_BUSY), ==, 0);
    g_assert_cmphex(i2c_isr(qts) & ISR_STOPF, ==, ISR_STOPF);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);
    qtest_writel(qts, REG(I2C_ICR), ICR_STOPCF);

    /* TXDR is byte-only: wider and misplaced accesses are rejected. */
    i2c_clear_flags(qts);
    qtest_writel(qts, REG(I2C_CR1), CR1_PE);
    cr2 = CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(1);
    qtest_writel(qts, REG(I2C_CR2), cr2);
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_START);
    i2c_wait_isr(qts, ISR_TXIS);
    qtest_writew(qts, REG(I2C_TXDR), 0x1234);
    qtest_writel(qts, REG(I2C_TXDR), 0x12345678);
    qtest_writeb(qts, REG(I2C_TXDR + 1), 0x5a);
    g_assert_cmphex(i2c_isr(qts) & (ISR_TXIS | ISR_TC), ==, ISR_TXIS);
    qtest_writeb(qts, REG(I2C_TXDR), STPMIC1_MAIN_CR);
    g_assert_cmphex(i2c_isr(qts) & (ISR_TXIS | ISR_TC), ==, ISR_TC);
    qtest_writel(qts, REG(I2C_CR2),
                 qtest_readl(qts, REG(I2C_CR2)) | CR2_STOP);
    i2c_wait_isr(qts, ISR_STOPF);
    qtest_writel(qts, REG(I2C_ICR), ICR_STOPCF);

    /* RXDR is byte-only: bad sizes/offset leave the byte pending. */
    pmic_write_reg(qts, STPMIC1_MAIN_CR, 0x77);
    reg = STPMIC1_MAIN_CR;
    i2c_master_write(qts, STPMIC1_ADDR, &reg, 1);
    i2c_clear_flags(qts);
    cr2 = CR2_SADD7(STPMIC1_ADDR) | CR2_RD_WRN | CR2_NBYTES(1);
    qtest_writel(qts, REG(I2C_CR2), cr2);
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_START);
    i2c_wait_isr(qts, ISR_RXNE);
    g_assert_cmphex(qtest_readw(qts, REG(I2C_RXDR)), ==, 0xff);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_RXDR)), ==, 0xff);
    g_assert_cmphex(qtest_readb(qts, REG(I2C_RXDR + 1)), ==, 0xff);
    g_assert_cmphex(i2c_isr(qts) & (ISR_RXNE | ISR_TC), ==, ISR_RXNE);
    g_assert_cmphex(qtest_readb(qts, REG(I2C_RXDR)), ==, 0x77);
    g_assert_cmphex(i2c_isr(qts) & (ISR_RXNE | ISR_TC), ==, ISR_TC);
    qtest_writel(qts, REG(I2C_CR2),
                 qtest_readl(qts, REG(I2C_CR2)) | CR2_STOP);
    i2c_wait_isr(qts, ISR_STOPF);
    qtest_writel(qts, REG(I2C_ICR), ICR_STOPCF);

    /* Reset during an active transfer releases the bus and the IRQ. */
    qtest_writel(qts, REG(I2C_CR1), CR1_PE | CR1_TXIE);
    qtest_writel(qts, REG(I2C_CR2),
                 CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(1) | CR2_START);
    g_assert_cmphex(i2c_isr(qts) & ISR_BUSY, ==, ISR_BUSY);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);
    qtest_system_reset(qts);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_CR1)), ==, 0);
    g_assert_cmphex(i2c_isr(qts), ==, ISR_TXE);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

    qtest_quit(qts);
}

static void test_pmic_transfers(void)
{
    QTestState *qts = qtest_init("-M stm32mp1-i2c-test -m 16M");
    const uint8_t regs[] = {
        STPMIC1_MAIN_CR,
        STPMIC1_BUCK2_ACTIVE_CR,
        STPMIC1_LDO3_ACTIVE_CR,
        STPMIC1_BUCK4_STDBY_CR,
    };
    uint8_t val;
    uint8_t buf[4];
    uint8_t rbuf[3];
    unsigned i;

    i2c_enable(qts);

    /* VERSION_SR reads 0x21, with and without repeated start. */
    val = pmic_read_reg_repeated(qts, STPMIC1_VERSION_SR);
    g_assert_cmphex(val, ==, STPMIC1_VERSION);
    val = pmic_read_reg(qts, STPMIC1_VERSION_SR);
    g_assert_cmphex(val, ==, STPMIC1_VERSION);

    /* VERSION_SR is read-only. */
    pmic_write_reg(qts, STPMIC1_VERSION_SR, 0x55);
    val = pmic_read_reg_repeated(qts, STPMIC1_VERSION_SR);
    g_assert_cmphex(val, ==, STPMIC1_VERSION);

    /* The minimal register set is writable and readable. */
    for (i = 0; i < ARRAY_SIZE(regs); i++) {
        uint8_t value = 0x30 + i;

        pmic_write_reg(qts, regs[i], value);
        g_assert_cmphex(pmic_read_reg_repeated(qts, regs[i]),
                        ==, value);
        g_assert_cmphex(pmic_read_reg(qts, regs[i]), ==, value);
    }

    /* Multi-byte accesses auto-increment and keep the last address. */
    buf[0] = 0x30;
    buf[1] = 0x11;
    buf[2] = 0x22;
    buf[3] = 0x33;
    i2c_master_write(qts, STPMIC1_ADDR, buf, sizeof(buf));
    i2c_master_write(qts, STPMIC1_ADDR, &buf[0], 1);
    i2c_master_read(qts, STPMIC1_ADDR, rbuf, sizeof(rbuf));
    g_assert_cmphex(rbuf[0], ==, 0x11);
    g_assert_cmphex(rbuf[1], ==, 0x22);
    g_assert_cmphex(rbuf[2], ==, 0x33);

    /* A separate read transaction returns the last addressed register. */
    val = pmic_read_reg(qts, STPMIC1_BUCK2_ACTIVE_CR);
    g_assert_cmphex(val, ==, 0x31);

    qtest_quit(qts);
}

static void test_reload_transfers(void)
{
    QTestState *qts = qtest_init("-M stm32mp1-i2c-test -m 16M");
    uint8_t wbuf[261];
    uint8_t rbuf[260];
    uint8_t reg = 0;
    unsigned i;

    i2c_enable(qts);

    /*
     * 260 register bytes after the pointer byte cross the 255-byte
     * NBYTES reload boundary on both write and read; reading back
     * wraps around the register file and skips the read-only VERSION.
     */
    wbuf[0] = 0x00;
    for (i = 0; i < 260; i++) {
        wbuf[i + 1] = i & 0xff;
    }
    i2c_master_write(qts, STPMIC1_ADDR, wbuf, sizeof(wbuf));

    i2c_master_write(qts, STPMIC1_ADDR, &reg, 1);
    i2c_master_read(qts, STPMIC1_ADDR, rbuf, sizeof(rbuf));

    for (i = 0; i < sizeof(rbuf); i++) {
        uint8_t expected = (i % 256 == STPMIC1_VERSION_SR)
                           ? STPMIC1_VERSION : (uint8_t)(i % 256);

        g_assert_cmphex(rbuf[i], ==, expected);
    }

    qtest_quit(qts);
}

static void test_autoend_and_zero_len(void)
{
    QTestState *qts = qtest_init("-M stm32mp1-i2c-test -m 16M");
    uint32_t cr2;
    uint8_t reg = STPMIC1_MAIN_CR;
    uint8_t val;

    i2c_enable(qts);

    /* Zero-length write: address phase only, TC with no data flags. */
    i2c_clear_flags(qts);
    cr2 = CR2_SADD7(STPMIC1_ADDR);
    qtest_writel(qts, REG(I2C_CR2), cr2);
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_START);
    g_assert_cmphex(i2c_isr(qts) & (ISR_ADDR | ISR_TC | ISR_TXIS | ISR_RXNE),
                    ==, ISR_ADDR | ISR_TC);
    g_assert_cmphex(i2c_isr(qts) & ISR_BUSY, ==, ISR_BUSY);
    qtest_writel(qts, REG(I2C_CR2),
                 qtest_readl(qts, REG(I2C_CR2)) | CR2_STOP);
    i2c_wait_isr(qts, ISR_STOPF);
    g_assert_cmphex(i2c_isr(qts) & ISR_BUSY, ==, 0);
    qtest_writel(qts, REG(I2C_ICR), ICR_STOPCF);

    /* Zero-length AUTOEND write stops right after the address phase. */
    i2c_clear_flags(qts);
    cr2 = CR2_SADD7(STPMIC1_ADDR) | CR2_AUTOEND;
    qtest_writel(qts, REG(I2C_CR2), cr2);
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_START);
    g_assert_cmphex(i2c_isr(qts) & (ISR_STOPF | ISR_TC | ISR_TXIS | ISR_BUSY),
                    ==, ISR_STOPF);
    qtest_writel(qts, REG(I2C_ICR), ICR_ALL_FLAGS);

    /* AUTOEND write of two bytes ends with STOPF instead of TC. */
    i2c_clear_flags(qts);
    cr2 = CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(2) | CR2_AUTOEND;
    qtest_writel(qts, REG(I2C_CR2), cr2);
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_START);
    i2c_wait_isr(qts, ISR_TXIS);
    qtest_writeb(qts, REG(I2C_TXDR), STPMIC1_MAIN_CR);
    g_assert_cmphex(i2c_isr(qts) & (ISR_TXIS | ISR_STOPF | ISR_TC),
                    ==, ISR_TXIS);
    qtest_writeb(qts, REG(I2C_TXDR), 0x6b);
    g_assert_cmphex(i2c_isr(qts) & (ISR_STOPF | ISR_TC | ISR_TXIS),
                    ==, ISR_STOPF);
    g_assert_cmphex(i2c_isr(qts) & ISR_BUSY, ==, 0);
    qtest_writel(qts, REG(I2C_ICR), ICR_STOPCF);
    g_assert_cmphex(pmic_read_reg(qts, STPMIC1_MAIN_CR), ==, 0x6b);

    /* AUTOEND read of one byte ends with STOPF instead of TC. */
    i2c_master_write(qts, STPMIC1_ADDR, &reg, 1);
    i2c_clear_flags(qts);
    cr2 = CR2_SADD7(STPMIC1_ADDR) | CR2_RD_WRN | CR2_NBYTES(1) |
          CR2_AUTOEND;
    qtest_writel(qts, REG(I2C_CR2), cr2);
    qtest_writel(qts, REG(I2C_CR2), cr2 | CR2_START);
    i2c_wait_isr(qts, ISR_RXNE);
    val = qtest_readb(qts, REG(I2C_RXDR));
    g_assert_cmphex(val, ==, 0x6b);
    g_assert_cmphex(i2c_isr(qts) & (ISR_STOPF | ISR_TC | ISR_RXNE | ISR_BUSY),
                    ==, ISR_STOPF);
    qtest_writel(qts, REG(I2C_ICR), ICR_STOPCF);

    qtest_quit(qts);
}

static void test_migration(void)
{
    I2CMigration m;
    QTestState *src = qtest_init("-M stm32mp1-i2c-test -m 16M");
    uint8_t wbuf[3] = { STPMIC1_MAIN_CR, 0x5a, 0x3c };
    uint8_t reg = STPMIC1_MAIN_CR;
    uint8_t rbuf[2];

    qtest_writel(src, REG(I2C_TIMINGR), 0x12345678);
    i2c_enable(src);
    i2c_master_write(src, STPMIC1_ADDR, wbuf, sizeof(wbuf));
    i2c_master_write(src, STPMIC1_ADDR, &reg, 1);
    qtest_writel(src, REG(I2C_CR1), CR1_PE | CR1_STOPIE);
    qtest_writel(src, REG(I2C_CR2),
                 CR2_SADD7(STPMIC1_ADDR + 1) | CR2_NBYTES(1) | CR2_START);
    g_assert_cmphex(qtest_readl(src, IRQ_LATCH_BASE), ==, 1);

    migration_start(&m, src);

    g_assert_cmphex(qtest_readl(m.dst, REG(I2C_TIMINGR)), ==, 0x12345678);
    g_assert_cmphex(qtest_readl(m.dst, REG(I2C_CR1)), ==,
                    CR1_PE | CR1_STOPIE);
    g_assert_cmphex(i2c_isr(m.dst) & (ISR_NACKF | ISR_STOPF),
                    ==, ISR_NACKF | ISR_STOPF);
    g_assert_cmphex(qtest_readl(m.dst, IRQ_LATCH_BASE), ==, 1);

    qtest_writel(m.dst, REG(I2C_ICR), ICR_ALL_FLAGS);
    qtest_writel(m.dst, REG(I2C_CR1), CR1_PE);
    /* Read without rewriting the pointer: last address and regs migrated. */
    i2c_master_read(m.dst, STPMIC1_ADDR, rbuf, sizeof(rbuf));
    g_assert_cmphex(rbuf[0], ==, 0x5a);
    g_assert_cmphex(rbuf[1], ==, 0x3c);

    migration_finish(&m);
}

static void test_migration_pending_write(void)
{
    I2CMigration m;
    QTestState *src = qtest_init("-M stm32mp1-i2c-test -m 16M");
    uint32_t cr2;
    uint8_t reg = STPMIC1_MAIN_CR;
    uint8_t rbuf[2];

    i2c_enable(src);
    i2c_clear_flags(src);
    cr2 = CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(3);
    qtest_writel(src, REG(I2C_CR2), cr2);
    qtest_writel(src, REG(I2C_CR2), cr2 | CR2_START);
    i2c_wait_isr(src, ISR_TXIS);
    qtest_writeb(src, REG(I2C_TXDR), STPMIC1_MAIN_CR);
    g_assert_cmphex(i2c_isr(src) & (ISR_TXIS | ISR_TC), ==, ISR_TXIS);

    migration_start(&m, src);

    g_assert_cmphex(i2c_isr(m.dst) & (ISR_TXIS | ISR_BUSY),
                    ==, ISR_TXIS | ISR_BUSY);
    qtest_writeb(m.dst, REG(I2C_TXDR), 0x5a);
    g_assert_cmphex(i2c_isr(m.dst) & (ISR_TXIS | ISR_TC), ==, ISR_TXIS);
    qtest_writeb(m.dst, REG(I2C_TXDR), 0xa5);
    g_assert_cmphex(i2c_isr(m.dst) & (ISR_TXIS | ISR_TC), ==, ISR_TC);
    qtest_writel(m.dst, REG(I2C_CR2),
                 qtest_readl(m.dst, REG(I2C_CR2)) | CR2_STOP);
    i2c_wait_isr(m.dst, ISR_STOPF);
    qtest_writel(m.dst, REG(I2C_ICR), ICR_STOPCF);

    i2c_master_write(m.dst, STPMIC1_ADDR, &reg, 1);
    i2c_master_read(m.dst, STPMIC1_ADDR, rbuf, sizeof(rbuf));
    g_assert_cmphex(rbuf[0], ==, 0x5a);
    g_assert_cmphex(rbuf[1], ==, 0xa5);

    migration_finish(&m);
}

static void test_migration_pending_read(void)
{
    I2CMigration m;
    QTestState *src = qtest_init("-M stm32mp1-i2c-test -m 16M");
    uint8_t wbuf[5] = { 0x20, 0xaa, 0xbb, 0xcc, 0xdd };
    uint8_t reg = 0x20;
    uint8_t rbuf[3];
    uint8_t last;
    uint32_t cr2;

    i2c_enable(src);
    i2c_master_write(src, STPMIC1_ADDR, wbuf, sizeof(wbuf));
    i2c_master_write(src, STPMIC1_ADDR, &reg, 1);
    i2c_clear_flags(src);
    cr2 = CR2_SADD7(STPMIC1_ADDR) | CR2_RD_WRN | CR2_NBYTES(3);
    qtest_writel(src, REG(I2C_CR2), cr2);
    qtest_writel(src, REG(I2C_CR2), cr2 | CR2_START);
    g_assert_cmphex(i2c_isr(src) & (ISR_RXNE | ISR_BUSY),
                    ==, ISR_RXNE | ISR_BUSY);

    migration_start(&m, src);

    g_assert_cmphex(i2c_isr(m.dst) & (ISR_RXNE | ISR_BUSY),
                    ==, ISR_RXNE | ISR_BUSY);
    rbuf[0] = qtest_readb(m.dst, REG(I2C_RXDR));
    rbuf[1] = qtest_readb(m.dst, REG(I2C_RXDR));
    rbuf[2] = qtest_readb(m.dst, REG(I2C_RXDR));
    g_assert_cmphex(rbuf[0], ==, 0xaa);
    g_assert_cmphex(rbuf[1], ==, 0xbb);
    g_assert_cmphex(rbuf[2], ==, 0xcc);
    i2c_wait_isr(m.dst, ISR_TC);
    qtest_writel(m.dst, REG(I2C_CR2),
                 qtest_readl(m.dst, REG(I2C_CR2)) | CR2_STOP);
    i2c_wait_isr(m.dst, ISR_STOPF);
    qtest_writel(m.dst, REG(I2C_ICR), ICR_STOPCF);

    /* The PMIC pointer advanced across both migration and the read. */
    i2c_master_read(m.dst, STPMIC1_ADDR, &last, 1);
    g_assert_cmphex(last, ==, 0xdd);

    migration_finish(&m);
}

/*
 * The stm32-i2c-v2 VMState record (vmstate_stm32_i2c_v2 in
 * hw/i2c/stm32-i2c-v2.c) is a fixed-layout big-endian image: cr1, cr2,
 * oar1, oar2, timingr, timeoutr, isr (uint32 each), active, dir_read,
 * slave_addr (bool/uint8), remaining (uint32), reload, autoend, rx_byte
 * (bool/uint8).  The malformed-stream test locates it by unique
 * register values so it can corrupt one field.  Keep these offsets and
 * the marker image in sync with the VMState field list: the baseline
 * load fails first on a layout or type change, and the exact 38-byte
 * search asserts a single match.
 */
#define I2C_VMSTATE_CR1       0
#define I2C_VMSTATE_CR2       4
#define I2C_VMSTATE_OAR1      8
#define I2C_VMSTATE_OAR2      12
#define I2C_VMSTATE_TIMINGR   16
#define I2C_VMSTATE_TIMEOUTR  20
#define I2C_VMSTATE_ISR       24
#define I2C_VMSTATE_ACTIVE    28
#define I2C_VMSTATE_DIR_READ  29
#define I2C_VMSTATE_SLAVE     30
#define I2C_VMSTATE_REMAINING 31
#define I2C_VMSTATE_RELOAD    35
#define I2C_VMSTATE_AUTOEND   36
#define I2C_VMSTATE_RX_BYTE   37
#define I2C_VMSTATE_SIZE      38

G_STATIC_ASSERT(I2C_VMSTATE_SIZE == I2C_VMSTATE_RX_BYTE + 1);

static void i2c_put_be32(uint8_t *p, uint32_t value)
{
    p[0] = value >> 24;
    p[1] = value >> 16;
    p[2] = value >> 8;
    p[3] = value;
}

static void i2c_marker_image(uint8_t *img)
{
    memset(img, 0, I2C_VMSTATE_SIZE);
    i2c_put_be32(img + I2C_VMSTATE_CR1, CR1_PE);
    i2c_put_be32(img + I2C_VMSTATE_CR2,
                 CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(2));
    i2c_put_be32(img + I2C_VMSTATE_OAR1, 0x755);
    i2c_put_be32(img + I2C_VMSTATE_OAR2, 0x712);
    i2c_put_be32(img + I2C_VMSTATE_TIMINGR, 0x5a1c3e7f);
    i2c_put_be32(img + I2C_VMSTATE_TIMEOUTR, 0x1234);
    i2c_put_be32(img + I2C_VMSTATE_ISR, ISR_ADDR | ISR_TXIS);
    img[I2C_VMSTATE_ACTIVE] = 1;
    img[I2C_VMSTATE_SLAVE] = STPMIC1_ADDR;
    i2c_put_be32(img + I2C_VMSTATE_REMAINING, 2);
}

static void i2c_check_good_stream(const char *uri)
{
    QTestState *dst = qtest_init("-M stm32mp1-i2c-test -m 16M "
                                 "-incoming defer");

    qtest_qmp_assert_success(dst, "{ 'execute': 'migrate-incoming',"
                             " 'arguments': { 'uri': %s } }", uri);
    i2c_wait_migration(dst, "completed");
    g_assert_cmphex(i2c_isr(dst) & (ISR_TXIS | ISR_BUSY),
                    ==, ISR_TXIS | ISR_BUSY);
    qtest_quit(dst);
}

static void i2c_check_bad_stream(const char *uri)
{
    QTestState *dst = qtest_init("-M stm32mp1-i2c-test -m 16M "
                                 "-incoming defer");
    QDict *rsp;
    const char *desc;

    qtest_qmp_assert_success(dst, "{ 'execute': 'migrate-incoming',"
                             " 'arguments': { 'uri': %s,"
                             " 'exit-on-error': false } }", uri);
    i2c_wait_migration(dst, "failed");
    rsp = qtest_qmp_assert_success_ref(dst,
                                       "{ 'execute': 'query-migrate' }");
    desc = qdict_get_try_str(rsp, "error-desc");
    g_assert_nonnull(desc);
    g_assert_nonnull(strstr(desc, "error while loading state"));
    qobject_unref(rsp);
    qtest_quit(dst);
}

static void test_migration_malformed_stream(void)
{
    QTestState *src;
    g_autofree char *path = NULL;
    g_autofree char *stream = NULL;
    g_autofree char *uri = NULL;
    const uint8_t *data;
    uint8_t img[I2C_VMSTATE_SIZE];
    uint32_t cr2;
    gsize len, off = 0, matches = 0, i;
    int fd;

    fd = g_file_open_tmp("stm32-i2c-stream.XXXXXX", &path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    uri = g_strdup_printf("file:%s", path);

    src = qtest_init("-M stm32mp1-i2c-test -m 16M");
    i2c_enable(src);
    qtest_writel(src, REG(I2C_TIMINGR), 0x5a1c3e7f);
    qtest_writel(src, REG(I2C_OAR1), 0x755);
    qtest_writel(src, REG(I2C_OAR2), 0x712);
    qtest_writel(src, REG(I2C_TIMEOUTR), 0x1234);
    i2c_clear_flags(src);
    cr2 = CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(2);
    qtest_writel(src, REG(I2C_CR2), cr2);
    qtest_writel(src, REG(I2C_CR2), cr2 | CR2_START);
    i2c_wait_isr(src, ISR_TXIS);
    qtest_qmp_assert_success(src, "{ 'execute': 'migrate',"
                             " 'arguments': { 'uri': %s } }", uri);
    qtest_qmp_eventwait(src, "STOP");
    i2c_wait_migration(src, "completed");
    qtest_quit(src);

    g_assert(g_file_get_contents(path, &stream, &len, NULL));
    data = (const uint8_t *)stream;
    i2c_marker_image(img);
    for (i = 0; i + I2C_VMSTATE_SIZE <= len; i++) {
        if (memcmp(data + i, img, I2C_VMSTATE_SIZE) == 0) {
            off = i;
            matches++;
        }
    }
    g_assert_cmpuint(matches, ==, 1);

    /* Baseline: the unmodified marker stream loads and resumes. */
    i2c_check_good_stream(uri);

    /* A record with remaining > 0xff is rejected by post_load. */
    {
        g_autofree uint8_t *bad = g_memdup2(data, len);

        i2c_put_be32(bad + off + I2C_VMSTATE_REMAINING, 0x100);
        g_assert(g_file_set_contents(path, (char *)bad, len, NULL));
    }
    i2c_check_bad_stream(uri);

    /* An active transfer to an absent slave is rejected by post_load. */
    {
        g_autofree uint8_t *bad = g_memdup2(data, len);

        bad[off + I2C_VMSTATE_SLAVE] = STPMIC1_ADDR + 1;
        g_assert(g_file_set_contents(path, (char *)bad, len, NULL));
    }
    i2c_check_bad_stream(uri);

    unlink(path);
}

static void test_migration_general_call(void)
{
    I2CMigration m;
    QTestState *src = qtest_init("-M stm32mp1-i2c-test -m 16M");
    uint32_t cr2;

    i2c_enable(src);
    i2c_clear_flags(src);
    cr2 = CR2_SADD7(0) | CR2_NBYTES(2);
    qtest_writel(src, REG(I2C_CR2), cr2);
    qtest_writel(src, REG(I2C_CR2), cr2 | CR2_START);
    g_assert_cmphex(i2c_isr(src) & (ISR_ADDR | ISR_TXIS | ISR_BUSY),
                    ==, ISR_ADDR | ISR_TXIS | ISR_BUSY);

    migration_start(&m, src);

    g_assert_cmphex(i2c_isr(m.dst) & (ISR_ADDR | ISR_TXIS | ISR_BUSY),
                    ==, ISR_ADDR | ISR_TXIS | ISR_BUSY);
    /* The general call reaches the STPMIC1 slave on the bus. */
    qtest_writeb(m.dst, REG(I2C_TXDR), STPMIC1_MAIN_CR);
    g_assert_cmphex(i2c_isr(m.dst) & (ISR_TXIS | ISR_TC), ==, ISR_TXIS);
    qtest_writeb(m.dst, REG(I2C_TXDR), 0x5a);
    g_assert_cmphex(i2c_isr(m.dst) & (ISR_TXIS | ISR_TC), ==, ISR_TC);
    qtest_writel(m.dst, REG(I2C_CR2),
                 qtest_readl(m.dst, REG(I2C_CR2)) | CR2_STOP);
    i2c_wait_isr(m.dst, ISR_STOPF);
    qtest_writel(m.dst, REG(I2C_ICR), ICR_STOPCF);
    g_assert_cmphex(pmic_read_reg(m.dst, STPMIC1_MAIN_CR), ==, 0x5a);

    migration_finish(&m);
}

static char *i2c_find_qom_child(QTestState *qts, const char *parent,
                                const char *type)
{
    QDict *rsp = qtest_qmp(qts, "{ 'execute': 'qom-list',"
                           " 'arguments': { 'path': %s } }", parent);
    QList *list;
    QListEntry *entry;
    char *path = NULL;

    g_assert_nonnull(rsp);
    g_assert(qdict_haskey(rsp, "return"));
    list = qobject_to(QList, qdict_get(rsp, "return"));
    g_assert_nonnull(list);
    QLIST_FOREACH_ENTRY(list, entry) {
        QDict *prop = qobject_to(QDict, qlist_entry_obj(entry));
        const char *name;
        const char *ptype;

        if (!prop) {
            continue;
        }
        name = qdict_get_try_str(prop, "name");
        ptype = qdict_get_try_str(prop, "type");
        if (name && ptype && g_str_equal(ptype, type)) {
            g_assert_null(path);
            path = g_strdup_printf("%s/%s", parent, name);
        }
    }
    qobject_unref(rsp);
    g_assert_nonnull(path);
    return path;
}

static bool i2c_qom_get_bool(QTestState *qts, const char *path,
                             const char *property)
{
    QDict *rsp = qtest_qmp(qts, "{ 'execute': 'qom-get',"
                           " 'arguments': { 'path': %s, 'property': %s } }",
                           path, property);
    bool value;

    g_assert_nonnull(rsp);
    g_assert(qdict_haskey(rsp, "return"));
    value = qdict_get_bool(rsp, "return");
    qobject_unref(rsp);
    return value;
}

static void test_unrealize_active(void)
{
    QTestState *qts = qtest_init("-M stm32mp1-i2c-test -m 16M");
    g_autofree char *controller = NULL;
    g_autofree char *bus = NULL;
    g_autofree char *slave = NULL;

    qtest_writel(qts, REG(I2C_CR1), CR1_PE | CR1_TXIE);
    i2c_clear_flags(qts);
    qtest_writel(qts, REG(I2C_CR2),
                 CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(1) | CR2_START);
    g_assert_cmphex(i2c_isr(qts) & (ISR_TXIS | ISR_BUSY),
                    ==, ISR_TXIS | ISR_BUSY);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 1);

    controller = i2c_find_qom_child(qts, "/machine/unattached",
                                    "child<stm32-i2c-v2>");
    bus = i2c_find_qom_child(qts, controller, "child<i2c-bus>");
    slave = i2c_find_qom_child(qts, "/machine/unattached", "child<stpmic1>");
    g_assert_true(i2c_qom_get_bool(qts, controller, "realized"));
    g_assert_true(i2c_qom_get_bool(qts, bus, "realized"));
    g_assert_true(i2c_qom_get_bool(qts, slave, "realized"));

    /*
     * qom-set realized=false drives device_set_realized()'s unrealize
     * path: the child I2C bus and its slave are unrealized before
     * stm32_i2c_v2_unrealize() ends the pending transfer.
     */
    qtest_qmp_assert_success(qts,
        "{ 'execute': 'qom-set', 'arguments': { 'path': %s,"
        " 'property': 'realized', 'value': false } }", controller);
    g_assert_false(i2c_qom_get_bool(qts, controller, "realized"));
    g_assert_false(i2c_qom_get_bool(qts, bus, "realized"));
    g_assert_false(i2c_qom_get_bool(qts, slave, "realized"));

    /* Unrealize clears the pending transfer and deasserts the IRQ. */
    g_assert_cmphex(i2c_isr(qts) & ISR_BUSY, ==, 0);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

    /*
     * qom-set does not unmap the sysbus region, so trigger registers
     * are still writable after unrealize; the controller has no bus
     * and must ignore them instead of dereferencing a cleared bus.
     */
    qtest_writel(qts, REG(I2C_CR1), CR1_PE);
    qtest_writel(qts, REG(I2C_CR2),
                 CR2_SADD7(STPMIC1_ADDR) | CR2_NBYTES(1) | CR2_START);
    qtest_writel(qts, REG(I2C_CR2),
                 CR2_SADD7(STPMIC1_ADDR) | CR2_ADD10 | CR2_NBYTES(1) |
                 CR2_START);
    g_assert_cmphex(qtest_readl(qts, REG(I2C_CR1)), ==, 0);
    g_assert_cmphex(i2c_isr(qts), ==, 0);
    g_assert_cmphex(qtest_readl(qts, IRQ_LATCH_BASE), ==, 0);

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
    g_assert_null(strstr(out, "stm32mp1-i2c-test"));
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    qtest_add_func("/stm32-i2c/machine-hidden-from-help",
                   test_machine_hidden_from_help);
    qtest_add_func("/stm32-i2c/registers-irq", test_registers_and_irq);
    qtest_add_func("/stm32-i2c/pmic-transfers", test_pmic_transfers);
    qtest_add_func("/stm32-i2c/reload-transfers", test_reload_transfers);
    qtest_add_func("/stm32-i2c/autoend-zero-len", test_autoend_and_zero_len);
    qtest_add_func("/stm32-i2c/migration", test_migration);
    qtest_add_func("/stm32-i2c/migration-pending-write",
                   test_migration_pending_write);
    qtest_add_func("/stm32-i2c/migration-pending-read",
                   test_migration_pending_read);
    qtest_add_func("/stm32-i2c/migration-malformed-stream",
                   test_migration_malformed_stream);
    qtest_add_func("/stm32-i2c/migration-general-call",
                   test_migration_general_call);
    qtest_add_func("/stm32-i2c/unrealize-active", test_unrealize_active);
    return g_test_run();
}
