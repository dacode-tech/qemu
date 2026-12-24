/*
 * STM32MP15x Extended TrustZone Protection Controller (ETZPC)
 *
 * Register behaviour per RM0436 (ETZPC chapter); see
 * include/hw/misc/stm32mp1_etzpc.h for the QEMU interface.  The device
 * has no realize-time resources beyond its register region and GPIO
 * lists, which live as long as the object, so it needs no unrealize.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/log.h"
#include "hw/core/sysbus.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/registerfields.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "hw/misc/stm32mp1_etzpc.h"

REG32(TZMA0_SIZE, 0x000)
    FIELD(TZMA0_SIZE, R0SIZE, 0, 10)
    FIELD(TZMA0_SIZE, LOCK, 31, 1)
REG32(TZMA1_SIZE, 0x004)
REG32(DECPROT0, 0x010)
REG32(DECPROT_LOCK0, 0x030)
REG32(HWCFGR, 0x3f0)
REG32(VERR, 0x3f4)
REG32(IDR, 0x3f8)
REG32(SIDR, 0x3fc)

#define ETZPC_DECPROT_LAST \
    (A_DECPROT0 + 4 * (STM32MP1_ETZPC_NUM_DECPROT - 1))
#define ETZPC_LOCK_LAST \
    (A_DECPROT_LOCK0 + 4 * (STM32MP1_ETZPC_NUM_LOCK - 1))
#define ETZPC_TZMA_RESET   0x000003ff
#define ETZPC_HWCFGR_VALUE 0x00006002   /* 96 peripherals, 2 TZMA */
#define ETZPC_VERR_VALUE   0x00000020   /* MAJREV 2, MINREV 0 */
#define ETZPC_IDR_VALUE    0x00100061
#define ETZPC_SIDR_VALUE   0xa3c5dd01

static unsigned etzpc_field(const STM32MP1EtzpcState *s, unsigned n)
{
    return extract32(s->decprot[n / 16], (n % 16) * 2, 2);
}

static bool etzpc_locked(const STM32MP1EtzpcState *s, unsigned n)
{
    return extract32(s->decprot_lock[n / 32], n % 32, 1);
}

/* Drive the three output lines of peripheral @n from its DECPROT field */
static void etzpc_drive(STM32MP1EtzpcState *s, unsigned n)
{
    unsigned v = etzpc_field(s, n);

    qemu_set_irq(s->deny_secure[n],
                 v == STM32MP1_ETZPC_DECPROT_MCU_ISOLATION);
    qemu_set_irq(s->deny_nonsecure_read[n],
                 v == STM32MP1_ETZPC_DECPROT_S_RW ||
                 v == STM32MP1_ETZPC_DECPROT_MCU_ISOLATION);
    qemu_set_irq(s->deny_nonsecure_write[n],
                 v != STM32MP1_ETZPC_DECPROT_NS_RW);
}

static MemTxResult etzpc_read(void *opaque, hwaddr addr, uint64_t *data,
                              unsigned size, MemTxAttrs attrs)
{
    STM32MP1EtzpcState *s = STM32MP1_ETZPC(opaque);
    hwaddr offset = addr & ~3ULL;
    uint32_t r = 0;

    switch (offset) {
    case A_TZMA0_SIZE:
    case A_TZMA1_SIZE:
        r = s->tzma[(offset - A_TZMA0_SIZE) / 4];
        break;
    case A_DECPROT0 ... ETZPC_DECPROT_LAST:
        r = s->decprot[(offset - A_DECPROT0) / 4];
        break;
    case A_DECPROT_LOCK0 ... ETZPC_LOCK_LAST:
        r = s->decprot_lock[(offset - A_DECPROT_LOCK0) / 4];
        break;
    case A_HWCFGR:
        r = ETZPC_HWCFGR_VALUE;
        break;
    case A_VERR:
        r = ETZPC_VERR_VALUE;
        break;
    case A_IDR:
        r = ETZPC_IDR_VALUE;
        break;
    case A_SIDR:
        r = ETZPC_SIDR_VALUE;
        break;
    default:
        qemu_log_mask(LOG_GUEST_ERROR, "stm32mp1-etzpc: read of bad offset "
                      "0x%" HWADDR_PRIx "\n", offset);
        break;
    }
    /* no register has read side effects: a narrow read extracts */
    *data = extract32(r, (addr & 3) * 8, size * 8);
    return MEMTX_OK;
}

static void etzpc_write_decprot(STM32MP1EtzpcState *s, unsigned x,
                                uint32_t value)
{
    unsigned y;

    for (y = 0; y < 16; y++) {
        unsigned n = x * 16 + y;

        if (etzpc_locked(s, n)) {
            continue;
        }
        s->decprot[x] = deposit32(s->decprot[x], y * 2, 2,
                                  extract32(value, y * 2, 2));
        etzpc_drive(s, n);
    }
}

static MemTxResult etzpc_write(void *opaque, hwaddr addr, uint64_t data,
                               unsigned size, MemTxAttrs attrs)
{
    STM32MP1EtzpcState *s = STM32MP1_ETZPC(opaque);
    uint32_t value = data;
    uint32_t *tzma;

    if (!attrs.secure) {
        /* write-secure: ignored with a bus error */
        qemu_log_mask(LOG_GUEST_ERROR, "stm32mp1-etzpc: non-secure write "
                      "to offset 0x%" HWADDR_PRIx "\n", addr);
        return MEMTX_ERROR;
    }

    switch (addr) {
    case A_TZMA0_SIZE:
    case A_TZMA1_SIZE:
        tzma = &s->tzma[(addr - A_TZMA0_SIZE) / 4];
        if (!FIELD_EX32(*tzma, TZMA0_SIZE, LOCK)) {
            /* the lock bit is set-only and freezes R0SIZE */
            *tzma = value & (R_TZMA0_SIZE_R0SIZE_MASK |
                             R_TZMA0_SIZE_LOCK_MASK);
        }
        break;
    case A_DECPROT0 ... ETZPC_DECPROT_LAST:
        etzpc_write_decprot(s, (addr - A_DECPROT0) / 4, value);
        break;
    case A_DECPROT_LOCK0 ... ETZPC_LOCK_LAST:
        s->decprot_lock[(addr - A_DECPROT_LOCK0) / 4] |= value;
        break;
    case A_HWCFGR:
    case A_VERR:
    case A_IDR:
    case A_SIDR:
        qemu_log_mask(LOG_GUEST_ERROR, "stm32mp1-etzpc: write to read-only "
                      "offset 0x%" HWADDR_PRIx "\n", addr);
        break;
    default:
        qemu_log_mask(LOG_GUEST_ERROR, "stm32mp1-etzpc: write to bad offset "
                      "0x%" HWADDR_PRIx "\n", addr);
        break;
    }
    return MEMTX_OK;
}

/*
 * RM0436 documents word accesses only, but the TF-A and OP-TEE drivers
 * read VERR (and HWCFGR fields) with byte loads, so narrow aligned reads
 * are accepted.  Writes stay word-only: a narrow write would have to
 * be widened, which the hardware does not do.
 */
static bool etzpc_accepts(void *opaque, hwaddr addr, unsigned size,
                          bool is_write, MemTxAttrs attrs)
{
    return !is_write || size == 4;
}

static const MemoryRegionOps etzpc_ops = {
    .read_with_attrs = etzpc_read,
    .write_with_attrs = etzpc_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .valid.accepts = etzpc_accepts,
    .impl.min_access_size = 1,
    .impl.max_access_size = 4,
};

static void etzpc_reset_enter(Object *obj, ResetType type)
{
    STM32MP1EtzpcState *s = STM32MP1_ETZPC(obj);
    unsigned x;

    s->tzma[0] = ETZPC_TZMA_RESET;
    s->tzma[1] = ETZPC_TZMA_RESET;
    /* DECPROT0: securable peripherals, secure; the others non-secure */
    s->decprot[0] = 0;
    for (x = 1; x < STM32MP1_ETZPC_NUM_DECPROT; x++) {
        s->decprot[x] = 0xffffffff;
    }
    memset(s->decprot_lock, 0, sizeof(s->decprot_lock));
}

/*
 * Re-drive every line after the reset: the firewalls driven by
 * this device may have cleared their inputs in their hold phase, and a
 * line whose level did not change would otherwise leave them open.
 */
static void etzpc_reset_exit(Object *obj, ResetType type)
{
    STM32MP1EtzpcState *s = STM32MP1_ETZPC(obj);
    unsigned n;

    for (n = 0; n < STM32MP1_ETZPC_NUM_PER; n++) {
        etzpc_drive(s, n);
    }
}

static void etzpc_init(Object *obj)
{
    STM32MP1EtzpcState *s = STM32MP1_ETZPC(obj);
    DeviceState *dev = DEVICE(obj);

    memory_region_init_io(&s->mmio, obj, &etzpc_ops, s,
                          TYPE_STM32MP1_ETZPC, 0x400);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->mmio);
    qdev_init_gpio_out_named(dev, s->deny_secure,
                             STM32MP1_ETZPC_DENY_SECURE,
                             STM32MP1_ETZPC_NUM_PER);
    qdev_init_gpio_out_named(dev, s->deny_nonsecure_read,
                             STM32MP1_ETZPC_DENY_NONSECURE_READ,
                             STM32MP1_ETZPC_NUM_PER);
    qdev_init_gpio_out_named(dev, s->deny_nonsecure_write,
                             STM32MP1_ETZPC_DENY_NONSECURE_WRITE,
                             STM32MP1_ETZPC_NUM_PER);
}

/*
 * The firewalls migrate their own input levels, so the outputs need no
 * re-drive after an incoming migration.
 */
static const VMStateDescription etzpc_vmstate = {
    .name = TYPE_STM32MP1_ETZPC,
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_UINT32_ARRAY(tzma, STM32MP1EtzpcState,
                             STM32MP1_ETZPC_NUM_TZMA),
        VMSTATE_UINT32_ARRAY(decprot, STM32MP1EtzpcState,
                             STM32MP1_ETZPC_NUM_DECPROT),
        VMSTATE_UINT32_ARRAY(decprot_lock, STM32MP1EtzpcState,
                             STM32MP1_ETZPC_NUM_LOCK),
        VMSTATE_END_OF_LIST()
    }
};

static void etzpc_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);

    dc->desc = "STM32MP15x Extended TrustZone Protection Controller";
    dc->vmsd = &etzpc_vmstate;
    rc->phases.enter = etzpc_reset_enter;
    rc->phases.exit = etzpc_reset_exit;
}

static const TypeInfo etzpc_types[] = {
    {
        .name = TYPE_STM32MP1_ETZPC,
        .parent = TYPE_SYS_BUS_DEVICE,
        .instance_size = sizeof(STM32MP1EtzpcState),
        .instance_init = etzpc_init,
        .class_init = etzpc_class_init,
    },
};

DEFINE_TYPES(etzpc_types)
