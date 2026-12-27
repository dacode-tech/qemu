/*
 * STM32 I2C v2 controller emulation (STM32MP1 I2C1..I2C6)
 *
 * Register behaviour follows RM0436 (I2C chapter) and the subset used
 * by the Linux stm32f7-i2c driver and the U-Boot stm32f7_i2c driver.
 * The model is a 7-bit master only; OAR1/OAR2 are storage, slave mode,
 * 10-bit addressing, SMBus, PEC, DMA requests and timing generation are
 * not implemented.  A transfer is advanced synchronously against the
 * QEMU I2C bus as registers are written, so TXIS/RXNE/TC/TCR/NACKF/STOPF
 * are valid immediately for polling and interrupt-driven firmware.
 * Bus error (BERR) and arbitration loss (ARLO) are never raised because
 * that single-master synchronous model cannot detect either condition;
 * their ICR clear bits are honoured and clear only the corresponding
 * latched bits.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/bitops.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/sysbus.h"
#include "hw/i2c/i2c.h"
#include "hw/i2c/stm32-i2c-v2.h"
#include "migration/vmstate.h"
#include "qom/object.h"

OBJECT_DECLARE_SIMPLE_TYPE(STM32I2Cv2State, STM32_I2C_V2)

#define STM32_I2C_V2_MEM_SIZE 0x400

/* Register offsets */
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
#define CR1_ADDRIE   (1u << 3)
#define CR1_NACKIE   (1u << 4)
#define CR1_STOPIE   (1u << 5)
#define CR1_TCIE     (1u << 6)
#define CR1_ERRIE    (1u << 7)
#define CR1_MASK     0x00ffdfffu

/* CR2 */
#define CR2_SADD_MASK     0x000003ffu
#define CR2_RD_WRN        (1u << 10)
#define CR2_ADD10         (1u << 11)
#define CR2_HEAD10R       (1u << 12)
#define CR2_START         (1u << 13)
#define CR2_STOP          (1u << 14)
#define CR2_NACK          (1u << 15)
#define CR2_NBYTES_SHIFT  16
#define CR2_NBYTES_MASK   0x00ff0000u
#define CR2_RELOAD        (1u << 24)
#define CR2_AUTOEND       (1u << 25)
#define CR2_PECBYTE       (1u << 26)
#define CR2_STORED_MASK   (CR2_SADD_MASK | CR2_RD_WRN | CR2_ADD10 | \
                           CR2_HEAD10R | CR2_NACK | CR2_NBYTES_MASK | \
                           CR2_RELOAD | CR2_AUTOEND | CR2_PECBYTE)

/* OAR1 / OAR2 / TIMEOUTR */
#define OAR1_MASK    0x000087ffu
#define OAR2_MASK    0x000087feu
#define TIMEOUTR_MASK 0x8fff9fffu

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
#define ISR_OVR      (1u << 10)
#define ISR_PECERR   (1u << 11)
#define ISR_TIMEOUT  (1u << 12)
#define ISR_ALERT    (1u << 13)
#define ISR_BUSY     (1u << 15)
#define ISR_LATCHED_MASK (ISR_TXIS | ISR_RXNE | ISR_ADDR | ISR_NACKF | \
                          ISR_STOPF | ISR_TC | ISR_TCR | ISR_BERR | \
                          ISR_ARLO | ISR_OVR | ISR_PECERR | ISR_TIMEOUT | \
                          ISR_ALERT)

/* ICR */
#define ICR_ADDRCF   (1u << 3)
#define ICR_NACKCF   (1u << 4)
#define ICR_STOPCF   (1u << 5)
#define ICR_BERRCF   (1u << 8)
#define ICR_ARLOCF   (1u << 9)

/* Read-only identification registers (SVD reset values) */
#define I2C_HWCFGR_VALUE 0x00000111u
#define I2C_VERR_VALUE   0x00000012u
#define I2C_IPIDR_VALUE  0x00130012u
#define I2C_SIDR_VALUE   0xa3c5dd01u

struct STM32I2Cv2State {
    SysBusDevice parent_obj;

    MemoryRegion iomem;
    qemu_irq irq;
    I2CBus *bus;

    uint32_t cr1;
    uint32_t cr2;
    uint32_t oar1;
    uint32_t oar2;
    uint32_t timingr;
    uint32_t timeoutr;
    uint32_t isr;

    bool active;
    bool dir_read;
    uint8_t slave_addr;
    uint32_t remaining;
    bool reload;
    bool autoend;
    uint8_t rx_byte;
};

static void stm32_i2c_v2_update_irq(STM32I2Cv2State *s)
{
    bool pending = false;

    if (s->cr1 & CR1_PE) {
        if ((s->cr1 & CR1_TXIE) && (s->isr & ISR_TXIS)) {
            pending = true;
        }
        if ((s->cr1 & CR1_RXIE) && (s->isr & ISR_RXNE)) {
            pending = true;
        }
        if ((s->cr1 & CR1_ADDRIE) && (s->isr & ISR_ADDR)) {
            pending = true;
        }
        if ((s->cr1 & CR1_NACKIE) && (s->isr & ISR_NACKF)) {
            pending = true;
        }
        if ((s->cr1 & CR1_STOPIE) && (s->isr & ISR_STOPF)) {
            pending = true;
        }
        if ((s->cr1 & CR1_TCIE) && (s->isr & (ISR_TC | ISR_TCR))) {
            pending = true;
        }
        if ((s->cr1 & CR1_ERRIE) &&
            (s->isr & (ISR_BERR | ISR_ARLO | ISR_OVR | ISR_PECERR |
                       ISR_TIMEOUT | ISR_ALERT))) {
            pending = true;
        }
    }

    qemu_set_irq(s->irq, pending);
}

static uint32_t stm32_i2c_v2_isr(const STM32I2Cv2State *s)
{
    uint32_t isr = s->isr & ISR_LATCHED_MASK;

    /*
     * TXDR is consumed immediately by the synchronous bus transfer, so
     * the transmit register is always empty.  DIR reports a slave-mode
     * direction and stays clear in this master-only model.
     */
    isr |= ISR_TXE;
    if (s->active) {
        isr |= ISR_BUSY;
    }
    return isr;
}

static void stm32_i2c_v2_stop(STM32I2Cv2State *s)
{
    if (s->active) {
        i2c_end_transfer(s->bus);
        s->active = false;
    }
    s->isr &= ~(ISR_TXIS | ISR_RXNE | ISR_ADDR | ISR_TC | ISR_TCR);
    s->isr |= ISR_STOPF;
    s->remaining = 0;
    s->reload = false;
    s->autoend = false;
}

static void stm32_i2c_v2_nack(STM32I2Cv2State *s)
{
    /*
     * In master mode a NACK ends the transfer and raises both NACKF and
     * STOPF.  The Linux i2c-stm32f7 driver clears NACKCF and completes
     * only from its STOPF handler, without writing CR2.STOP on a NACK.
     */
    i2c_end_transfer(s->bus);
    s->active = false;
    s->isr &= ~(ISR_TXIS | ISR_RXNE | ISR_ADDR | ISR_TC | ISR_TCR);
    s->isr |= ISR_NACKF | ISR_STOPF;
    s->remaining = 0;
    s->reload = false;
    s->autoend = false;
}

static void stm32_i2c_v2_fetch_rx(STM32I2Cv2State *s)
{
    s->rx_byte = i2c_recv(s->bus);
    s->isr |= ISR_RXNE;
}

static void stm32_i2c_v2_chunk_done(STM32I2Cv2State *s)
{
    s->isr &= ~(ISR_TXIS | ISR_RXNE);
    if (s->reload) {
        s->isr |= ISR_TCR;
    } else if (s->autoend) {
        stm32_i2c_v2_stop(s);
    } else {
        s->isr |= ISR_TC;
    }
}

static void stm32_i2c_v2_reload(STM32I2Cv2State *s)
{
    s->remaining = extract32(s->cr2, CR2_NBYTES_SHIFT, 8);
    s->reload = s->cr2 & CR2_RELOAD;
    s->autoend = s->cr2 & CR2_AUTOEND;
    s->isr &= ~ISR_TCR;

    if (s->remaining == 0) {
        stm32_i2c_v2_chunk_done(s);
    } else if (s->dir_read) {
        stm32_i2c_v2_fetch_rx(s);
    } else {
        s->isr |= ISR_TXIS;
    }
}

static void stm32_i2c_v2_start(STM32I2Cv2State *s)
{
    uint8_t addr = extract32(s->cr2, 1, 7);
    bool dir_read = !!(s->cr2 & CR2_RD_WRN);
    uint32_t nbytes = extract32(s->cr2, CR2_NBYTES_SHIFT, 8);
    bool reload = !!(s->cr2 & CR2_RELOAD);
    bool autoend = !!(s->cr2 & CR2_AUTOEND);
    int ret;

    if (s->active && s->slave_addr != addr) {
        i2c_end_transfer(s->bus);
        s->active = false;
    }

    s->isr &= ~(ISR_TXIS | ISR_RXNE | ISR_ADDR | ISR_TC | ISR_TCR);

    if (s->cr2 & CR2_ADD10) {
        qemu_log_mask(LOG_UNIMP,
                      "%s: 10-bit addressing is not implemented\n",
                      TYPE_STM32_I2C_V2);
        stm32_i2c_v2_nack(s);
        return;
    }

    ret = dir_read ? i2c_start_recv(s->bus, addr)
                   : i2c_start_send(s->bus, addr);
    if (ret) {
        stm32_i2c_v2_nack(s);
        return;
    }

    s->active = true;
    s->dir_read = dir_read;
    s->slave_addr = addr;
    s->remaining = nbytes;
    s->reload = reload;
    s->autoend = autoend;
    s->isr |= ISR_ADDR;

    if (nbytes == 0) {
        stm32_i2c_v2_chunk_done(s);
    } else if (dir_read) {
        stm32_i2c_v2_fetch_rx(s);
    } else {
        s->isr |= ISR_TXIS;
    }
}

static void stm32_i2c_v2_write_cr1(STM32I2Cv2State *s, uint32_t value)
{
    bool was_enabled = s->cr1 & CR1_PE;
    bool now_enabled = value & CR1_PE;

    s->cr1 = value;
    if (was_enabled && !now_enabled) {
        if (s->active) {
            i2c_end_transfer(s->bus);
        }
        s->active = false;
        s->remaining = 0;
        s->reload = false;
        s->autoend = false;
        s->isr = 0;
        s->rx_byte = 0;
    }
    stm32_i2c_v2_update_irq(s);
}

static void stm32_i2c_v2_write_cr2(STM32I2Cv2State *s, bool start, bool stop)
{
    if (!(s->cr1 & CR1_PE)) {
        if (start || stop) {
            qemu_log_mask(LOG_GUEST_ERROR,
                          "%s: CR2 START/STOP written while PE=0\n",
                          TYPE_STM32_I2C_V2);
        }
        return;
    }
    if (start && stop) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: CR2 START and STOP set together\n",
                      TYPE_STM32_I2C_V2);
        return;
    }

    if (start) {
        stm32_i2c_v2_start(s);
    } else if (stop) {
        stm32_i2c_v2_stop(s);
    } else if (s->active && (s->isr & ISR_TCR)) {
        stm32_i2c_v2_reload(s);
    }
    stm32_i2c_v2_update_irq(s);
}

static void stm32_i2c_v2_write_txdr(STM32I2Cv2State *s, uint8_t data)
{
    if (!(s->cr1 & CR1_PE) || !s->active || s->dir_read ||
        !(s->isr & ISR_TXIS) || s->remaining == 0) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: TXDR write without pending transmit data\n",
                      TYPE_STM32_I2C_V2);
        return;
    }

    if (i2c_send(s->bus, data)) {
        stm32_i2c_v2_nack(s);
        stm32_i2c_v2_update_irq(s);
        return;
    }

    s->remaining--;
    s->isr &= ~ISR_TXIS;
    if (s->remaining > 0) {
        s->isr |= ISR_TXIS;
    } else {
        stm32_i2c_v2_chunk_done(s);
    }
    stm32_i2c_v2_update_irq(s);
}

static uint32_t stm32_i2c_v2_read_rxdr(STM32I2Cv2State *s)
{
    uint32_t value;

    if (!(s->cr1 & CR1_PE) || !s->active || !s->dir_read ||
        !(s->isr & ISR_RXNE) || s->remaining == 0) {
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: RXDR read without received data\n",
                      TYPE_STM32_I2C_V2);
        return 0xff;
    }

    value = s->rx_byte;
    s->isr &= ~ISR_RXNE;
    s->remaining--;
    if (s->remaining > 0) {
        stm32_i2c_v2_fetch_rx(s);
    } else {
        stm32_i2c_v2_chunk_done(s);
    }
    stm32_i2c_v2_update_irq(s);
    return value;
}

static void stm32_i2c_v2_write_icr(STM32I2Cv2State *s, uint32_t value)
{
    if (value & ICR_ADDRCF) {
        s->isr &= ~ISR_ADDR;
    }
    if (value & ICR_NACKCF) {
        s->isr &= ~ISR_NACKF;
    }
    if (value & ICR_STOPCF) {
        s->isr &= ~ISR_STOPF;
    }
    /*
     * BERR and ARLO are never raised by this model (see the file
     * header), so these clear bits are accepted and clear only the
     * corresponding latched bits.
     */
    if (value & ICR_BERRCF) {
        s->isr &= ~ISR_BERR;
    }
    if (value & ICR_ARLOCF) {
        s->isr &= ~ISR_ARLO;
    }
    stm32_i2c_v2_update_irq(s);
}

static uint64_t stm32_i2c_v2_read(void *opaque, hwaddr addr, unsigned size)
{
    STM32I2Cv2State *s = opaque;
    hwaddr offset = addr & ~3ULL;
    uint32_t value;

    /*
     * After unrealize() clears s->bus the sysbus region is still
     * mapped; keep it inert rather than touching a cleared bus.
     */
    if (!s->bus) {
        return 0;
    }

    if (offset == I2C_RXDR) {
        if (addr != I2C_RXDR || size != 1) {
            qemu_log_mask(LOG_GUEST_ERROR,
                          "%s: bad RXDR read at offset 0x%" HWADDR_PRIx
                          " size %u\n", TYPE_STM32_I2C_V2, addr, size);
            return 0xff;
        }
        return stm32_i2c_v2_read_rxdr(s);
    }

    switch (offset) {
    case I2C_CR1:
        value = s->cr1;
        break;
    case I2C_CR2:
        value = s->cr2;
        break;
    case I2C_OAR1:
        value = s->oar1;
        break;
    case I2C_OAR2:
        value = s->oar2;
        break;
    case I2C_TIMINGR:
        value = s->timingr;
        break;
    case I2C_TIMEOUTR:
        value = s->timeoutr;
        break;
    case I2C_ISR:
        value = stm32_i2c_v2_isr(s);
        break;
    case I2C_ICR:
    case I2C_PECR:
    case I2C_TXDR:
        value = 0;
        break;
    case I2C_HWCFGR:
        value = I2C_HWCFGR_VALUE;
        break;
    case I2C_VERR:
        value = I2C_VERR_VALUE;
        break;
    case I2C_IPIDR:
        value = I2C_IPIDR_VALUE;
        break;
    case I2C_SIDR:
        value = I2C_SIDR_VALUE;
        break;
    default:
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: bad read offset 0x%" HWADDR_PRIx "\n",
                      TYPE_STM32_I2C_V2, offset);
        return 0;
    }

    return extract32(value, (addr & 3) * 8, size * 8);
}

static void stm32_i2c_v2_write(void *opaque, hwaddr addr, uint64_t data,
                               unsigned size)
{
    STM32I2Cv2State *s = opaque;
    hwaddr offset = addr & ~3ULL;
    unsigned shift = (addr & 3) * 8;
    uint32_t value = (uint32_t)data;

    /* See stm32_i2c_v2_read(): no bus after unrealize means no effect. */
    if (!s->bus) {
        return;
    }

    if (offset == I2C_TXDR) {
        if (addr != I2C_TXDR || size != 1) {
            qemu_log_mask(LOG_GUEST_ERROR,
                          "%s: bad TXDR write at offset 0x%" HWADDR_PRIx
                          " size %u\n", TYPE_STM32_I2C_V2, addr, size);
            return;
        }
        stm32_i2c_v2_write_txdr(s, value & 0xff);
        return;
    }

    switch (offset) {
    case I2C_CR1:
        stm32_i2c_v2_write_cr1(s, deposit32(s->cr1, shift, size * 8, value) &
                               CR1_MASK);
        break;
    case I2C_CR2: {
        uint32_t raw = deposit32(s->cr2, shift, size * 8, value);
        bool start = raw & CR2_START;
        bool stop = raw & CR2_STOP;

        s->cr2 = raw & CR2_STORED_MASK;
        stm32_i2c_v2_write_cr2(s, start, stop);
        break;
    }
    case I2C_OAR1:
        s->oar1 = deposit32(s->oar1, shift, size * 8, value) & OAR1_MASK;
        break;
    case I2C_OAR2:
        s->oar2 = deposit32(s->oar2, shift, size * 8, value) & OAR2_MASK;
        break;
    case I2C_TIMINGR:
        s->timingr = deposit32(s->timingr, shift, size * 8, value);
        break;
    case I2C_TIMEOUTR:
        s->timeoutr = deposit32(s->timeoutr, shift, size * 8, value) &
                      TIMEOUTR_MASK;
        break;
    case I2C_ICR:
        stm32_i2c_v2_write_icr(s, value << shift);
        break;
    case I2C_ISR:
    case I2C_PECR:
    case I2C_HWCFGR:
    case I2C_VERR:
    case I2C_IPIDR:
    case I2C_SIDR:
        break;
    default:
        qemu_log_mask(LOG_GUEST_ERROR,
                      "%s: bad write offset 0x%" HWADDR_PRIx "\n",
                      TYPE_STM32_I2C_V2, offset);
        break;
    }
}

static const MemoryRegionOps stm32_i2c_v2_ops = {
    .read = stm32_i2c_v2_read,
    .write = stm32_i2c_v2_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 1,
        .max_access_size = 4,
        .unaligned = false,
    },
};

static void stm32_i2c_v2_reset(DeviceState *dev)
{
    STM32I2Cv2State *s = STM32_I2C_V2(dev);

    if (s->active && s->bus) {
        i2c_end_transfer(s->bus);
    }
    s->cr1 = 0;
    s->cr2 = 0;
    s->oar1 = 0;
    s->oar2 = 0;
    s->timingr = 0;
    s->timeoutr = 0;
    s->isr = 0;
    s->active = false;
    s->dir_read = false;
    s->slave_addr = 0;
    s->remaining = 0;
    s->reload = false;
    s->autoend = false;
    s->rx_byte = 0;
    stm32_i2c_v2_update_irq(s);
}

static bool stm32_i2c_v2_bus_has_slave(const STM32I2Cv2State *s)
{
    BusChild *kid;

    if (!s->bus) {
        return false;
    }
    QTAILQ_FOREACH(kid, &s->bus->qbus.children, sibling) {
        DeviceState *dev = kid->child;

        if (object_dynamic_cast(OBJECT(dev), TYPE_I2C_SLAVE) &&
            I2C_SLAVE(dev)->address == s->slave_addr) {
            return true;
        }
    }
    return false;
}

static int stm32_i2c_v2_post_load(void *opaque, int version_id)
{
    STM32I2Cv2State *s = opaque;

    if (s->remaining > 0xff || s->slave_addr > 0x7f) {
        return -EINVAL;
    }
    /*
     * Address 0 is the I2C general call (broadcast): the core bus
     * broadcasts it to every slave rather than matching it against a
     * slave address.
     */
    if (s->active && s->slave_addr != 0 &&
        !stm32_i2c_v2_bus_has_slave(s)) {
        return -EINVAL;
    }
    stm32_i2c_v2_update_irq(s);
    return 0;
}

static const VMStateDescription vmstate_stm32_i2c_v2 = {
    .name = TYPE_STM32_I2C_V2,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = stm32_i2c_v2_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32(cr1, STM32I2Cv2State),
        VMSTATE_UINT32(cr2, STM32I2Cv2State),
        VMSTATE_UINT32(oar1, STM32I2Cv2State),
        VMSTATE_UINT32(oar2, STM32I2Cv2State),
        VMSTATE_UINT32(timingr, STM32I2Cv2State),
        VMSTATE_UINT32(timeoutr, STM32I2Cv2State),
        VMSTATE_UINT32(isr, STM32I2Cv2State),
        VMSTATE_BOOL(active, STM32I2Cv2State),
        VMSTATE_BOOL(dir_read, STM32I2Cv2State),
        VMSTATE_UINT8(slave_addr, STM32I2Cv2State),
        VMSTATE_UINT32(remaining, STM32I2Cv2State),
        VMSTATE_BOOL(reload, STM32I2Cv2State),
        VMSTATE_BOOL(autoend, STM32I2Cv2State),
        VMSTATE_UINT8(rx_byte, STM32I2Cv2State),
        VMSTATE_END_OF_LIST()
    },
};

static void stm32_i2c_v2_realize(DeviceState *dev, Error **errp)
{
    STM32I2Cv2State *s = STM32_I2C_V2(dev);

    s->bus = i2c_init_bus(dev, "i2c");
    stm32_i2c_v2_reset(dev);
}

static void stm32_i2c_v2_unrealize(DeviceState *dev)
{
    STM32I2Cv2State *s = STM32_I2C_V2(dev);

    /*
     * device_set_realized() unrealizes the child I2C bus and therefore
     * every slave on it before calling this hook (see qdev_unrealize).
     * The bus and slave objects are still allocated until
     * device_unparent() drops them, so this is the last chance to end a
     * pending transfer and release the bus's current_devs list.  Guard
     * the bus pointer and drop it afterwards so nothing can touch the
     * bus once the child bus has been unrealized and unparented; the
     * MMIO accessors make the still-mapped sysbus region inert while
     * s->bus is NULL.  Clear the controller state directly instead of
     * calling stm32_i2c_v2_reset(), which must not run over the
     * unrealized children.
     */
    if (s->bus) {
        if (s->active) {
            i2c_end_transfer(s->bus);
        }
        s->bus = NULL;
    }
    s->active = false;
    s->cr1 = 0;
    s->isr = 0;
    s->rx_byte = 0;
    stm32_i2c_v2_update_irq(s);
}

static void stm32_i2c_v2_init(Object *obj)
{
    STM32I2Cv2State *s = STM32_I2C_V2(obj);
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);

    memory_region_init_io(&s->iomem, obj, &stm32_i2c_v2_ops, s,
                          TYPE_STM32_I2C_V2, STM32_I2C_V2_MEM_SIZE);
    sysbus_init_mmio(sbd, &s->iomem);
    sysbus_init_irq(sbd, &s->irq);
}

static void stm32_i2c_v2_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->desc = "STM32 I2C v2 controller";
    dc->realize = stm32_i2c_v2_realize;
    dc->unrealize = stm32_i2c_v2_unrealize;
    dc->vmsd = &vmstate_stm32_i2c_v2;
    device_class_set_legacy_reset(dc, stm32_i2c_v2_reset);
    /* Reason: output IRQ and I2C bus should be wired up */
    dc->user_creatable = false;
}

static const TypeInfo stm32_i2c_v2_info = {
    .name = TYPE_STM32_I2C_V2,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(STM32I2Cv2State),
    .instance_init = stm32_i2c_v2_init,
    .class_init = stm32_i2c_v2_class_init,
};

static void stm32_i2c_v2_register_types(void)
{
    type_register_static(&stm32_i2c_v2_info);
}

type_init(stm32_i2c_v2_register_types)
