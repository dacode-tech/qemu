/*
 * STM32MP15x Extended TrustZone Protection Controller (ETZPC)
 *
 * Register behaviour per RM0436 (ETZPC chapter); see
 * include/hw/misc/stm32mp1_etzpc.h for the QEMU interface.  The
 * register region and the GPIO lists live as long as the object; the
 * TZMA ports are created by realize and their address spaces freed by
 * unrealize.  The translate path reads the TZMA configuration without
 * a lock, as tz-mpc does: a register write runs under the BQL and
 * unmaps the translations after it.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/log.h"
#include "qemu/host-utils.h"
#include "qapi/error.h"
#include "hw/core/sysbus.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/registerfields.h"
#include "hw/core/resettable.h"
#include "migration/vmstate.h"
#include "system/address-spaces.h"
#include "hw/misc/stm32mp1_etzpc.h"

/* IOMMU index 0: secure (and unspecified) accesses; 1: non-secure */
enum {
    ETZPC_IDX_S,
    ETZPC_IDX_NS,
    ETZPC_NUM_INDEXES,
};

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

/*
 * The secure size in bytes of TZMA port @i: R0SIZE 4 KiB pages (the
 * OP-TEE reading; TF-A sp_min writes pages - 1), clamped
 */
static uint64_t etzpc_tzma_secure_size(const STM32MP1EtzpcState *s,
                                       unsigned i)
{
    uint64_t r0 = FIELD_EX32(s->tzma[i], TZMA0_SIZE, R0SIZE);

    return MIN(r0 * STM32MP1_ETZPC_TZMA_GRANULE, s->port[i].size);
}

/* Unmap every translation of TZMA port @i, for both worlds */
static void etzpc_tzma_invalidate(STM32MP1EtzpcState *s, unsigned i)
{
    STM32MP1EtzpcTzma *port = &s->port[i];
    IOMMUTLBEvent event = {
        .type = IOMMU_NOTIFIER_UNMAP,
        .entry = {
            .target_as = &address_space_memory,
            .iova = 0,
            .translated_addr = 0,
            .addr_mask = pow2ceil(port->size) - 1,
            .perm = IOMMU_NONE,
        },
    };
    int idx;

    if (!s->ports_init) {
        return;
    }
    for (idx = 0; idx < ETZPC_NUM_INDEXES; idx++) {
        memory_region_notify_iommu(&port->upstream, idx, event);
    }
}

/* A non-secure access to the secure region 0 of a TZMA: a bus error */
static MemTxResult etzpc_tzma_blocked_read(void *opaque, hwaddr addr,
                                           uint64_t *data, unsigned size,
                                           MemTxAttrs attrs)
{
    STM32MP1EtzpcTzma *port = opaque;

    qemu_log_mask(LOG_GUEST_ERROR, "stm32mp1-etzpc: TZMA%u: non-secure "
                  "read of secure offset 0x%" HWADDR_PRIx "\n",
                  port->index, addr);
    *data = 0;
    return MEMTX_ERROR;
}

static MemTxResult etzpc_tzma_blocked_write(void *opaque, hwaddr addr,
                                            uint64_t data, unsigned size,
                                            MemTxAttrs attrs)
{
    STM32MP1EtzpcTzma *port = opaque;

    qemu_log_mask(LOG_GUEST_ERROR, "stm32mp1-etzpc: TZMA%u: non-secure "
                  "write to secure offset 0x%" HWADDR_PRIx "\n",
                  port->index, addr);
    return MEMTX_ERROR;
}

static const MemoryRegionOps etzpc_tzma_blocked_ops = {
    .read_with_attrs = etzpc_tzma_blocked_read,
    .write_with_attrs = etzpc_tzma_blocked_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 8,
    .impl.min_access_size = 1,
    .impl.max_access_size = 8,
};

static IOMMUTLBEntry etzpc_tzma_translate(IOMMUMemoryRegion *iommu,
                                          hwaddr addr, IOMMUAccessFlags flags,
                                          int iommu_idx)
{
    STM32MP1EtzpcTzma *port = container_of(iommu, STM32MP1EtzpcTzma,
                                           upstream);
    AddressSpace *das = qatomic_read(&port->downstream_as);
    AddressSpace *bas = qatomic_read(&port->blocked_as);
    IOMMUTLBEntry ret = {
        .iova = addr & ~(hwaddr)(STM32MP1_ETZPC_TZMA_GRANULE - 1),
        .translated_addr = addr & ~(hwaddr)(STM32MP1_ETZPC_TZMA_GRANULE - 1),
        .addr_mask = STM32MP1_ETZPC_TZMA_GRANULE - 1,
        .perm = IOMMU_RW,
    };

    if (!das || !bas) {
        /* no downstream, or a stale flat view after the unrealize */
        ret.target_as = &address_space_memory;
        ret.perm = IOMMU_NONE;
        return ret;
    }
    if (iommu_idx == ETZPC_IDX_NS &&
        addr < etzpc_tzma_secure_size(port->etzpc, port->index)) {
        ret.target_as = bas;
    } else {
        ret.target_as = das;
    }
    return ret;
}

static int etzpc_tzma_attrs_to_index(IOMMUMemoryRegion *iommu,
                                     MemTxAttrs attrs)
{
    /*
     * unspecified attributes are secure here (unlike the registers and
     * the DECPROT firewalls): the reset-time image loaders, DMA masters
     */
    return (attrs.unspecified || attrs.secure) ? ETZPC_IDX_S : ETZPC_IDX_NS;
}

static int etzpc_tzma_num_indexes(IOMMUMemoryRegion *iommu)
{
    return ETZPC_NUM_INDEXES;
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
    uint64_t old_size;
    uint32_t *tzma;
    unsigned i;

    if (!attrs.secure) {
        /* write-secure: ignored with a bus error */
        qemu_log_mask(LOG_GUEST_ERROR, "stm32mp1-etzpc: non-secure write "
                      "to offset 0x%" HWADDR_PRIx "\n", addr);
        return MEMTX_ERROR;
    }

    switch (addr) {
    case A_TZMA0_SIZE:
    case A_TZMA1_SIZE:
        i = (addr - A_TZMA0_SIZE) / 4;
        tzma = &s->tzma[i];
        if (!FIELD_EX32(*tzma, TZMA0_SIZE, LOCK)) {
            /* the lock bit is set-only and freezes R0SIZE */
            old_size = etzpc_tzma_secure_size(s, i);
            *tzma = value & (R_TZMA0_SIZE_R0SIZE_MASK |
                             R_TZMA0_SIZE_LOCK_MASK);
            if (etzpc_tzma_secure_size(s, i) != old_size) {
                etzpc_tzma_invalidate(s, i);
            }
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
    /*
     * DECPROT0: securable peripherals, secure (or the "decprot0-reset"
     * profile of the board); the others non-secure
     */
    s->decprot[0] = s->decprot0_reset;
    for (x = 1; x < STM32MP1_ETZPC_NUM_DECPROT; x++) {
        s->decprot[x] = 0xffffffff;
    }
    memset(s->decprot_lock, 0, sizeof(s->decprot_lock));
}

/* The reset restored the TZMA sizes: drop the old translations */
static void etzpc_reset_hold(Object *obj, ResetType type)
{
    STM32MP1EtzpcState *s = STM32MP1_ETZPC(obj);
    unsigned i;

    for (i = 0; i < STM32MP1_ETZPC_NUM_TZMA; i++) {
        etzpc_tzma_invalidate(s, i);
    }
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

static void etzpc_realize(DeviceState *dev, Error **errp)
{
    STM32MP1EtzpcState *s = STM32MP1_ETZPC(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
    Object *obj = OBJECT(dev);
    unsigned i;

    if (s->ports_init) {
        error_setg(errp, TYPE_STM32MP1_ETZPC " is not realized again");
        return;
    }
    for (i = 0; i < STM32MP1_ETZPC_NUM_TZMA; i++) {
        uint64_t size = s->port[i].size;

        if (!size || size > (1ULL << 32) ||
            (size & (STM32MP1_ETZPC_TZMA_GRANULE - 1))) {
            error_setg(errp, TYPE_STM32MP1_ETZPC ": 'tzma%u-size' must be "
                       "a non-zero multiple of 4 KiB up to 4 GiB", i);
            return;
        }
    }
    for (i = 0; i < STM32MP1_ETZPC_NUM_TZMA; i++) {
        STM32MP1EtzpcTzma *port = &s->port[i];
        g_autofree char *up = g_strdup_printf("stm32mp1-etzpc-tzma%u", i);
        g_autofree char *blk = g_strdup_printf("stm32mp1-etzpc-tzma%u-blocked",
                                               i);
        g_autofree char *down = g_strdup_printf("stm32mp1-etzpc-tzma%u-"
                                                "downstream", i);

        port->etzpc = s;
        port->index = i;
        memory_region_init_iommu(&port->upstream, sizeof(port->upstream),
                                 TYPE_STM32MP1_ETZPC_TZMA_IOMMU_MEMORY_REGION,
                                 obj, up, port->size);
        sysbus_init_mmio(sbd, MEMORY_REGION(&port->upstream));
        memory_region_init_io(&port->blocked, obj, &etzpc_tzma_blocked_ops,
                              port, blk, port->size);
        if (port->downstream) {
            port->blocked_as = g_new0(AddressSpace, 1);
            address_space_init(port->blocked_as, &port->blocked, blk);
            port->downstream_as = g_new0(AddressSpace, 1);
            address_space_init(port->downstream_as, port->downstream, down);
        }
    }
    s->ports_init = true;
}

static void etzpc_unrealize(DeviceState *dev)
{
    STM32MP1EtzpcState *s = STM32MP1_ETZPC(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
    AddressSpace *as;
    int i;

    for (i = 0; i < sbd->num_mmio; i++) {
        MemoryRegion *mr = sbd->mmio[i].memory;

        if (mr && mr->container) {
            memory_region_del_subregion(mr->container, mr);
            sbd->mmio[i].addr = -1;
        }
    }
    for (i = 0; i < STM32MP1_ETZPC_NUM_TZMA; i++) {
        STM32MP1EtzpcTzma *port = &s->port[i];

        as = port->downstream_as;
        qatomic_set(&port->downstream_as, NULL);
        if (as) {
            address_space_destroy_free(as);
        }
        as = port->blocked_as;
        qatomic_set(&port->blocked_as, NULL);
        if (as) {
            address_space_destroy_free(as);
        }
    }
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

static const Property etzpc_properties[] = {
    DEFINE_PROP_LINK("tzma0-downstream", STM32MP1EtzpcState,
                     port[0].downstream, TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_LINK("tzma1-downstream", STM32MP1EtzpcState,
                     port[1].downstream, TYPE_MEMORY_REGION, MemoryRegion *),
    /* the STM32MP15x ROM (TZMA0) and SYSRAM (TZMA1) sizes */
    DEFINE_PROP_UINT64("tzma0-size", STM32MP1EtzpcState, port[0].size,
                       0x20000),
    DEFINE_PROP_UINT64("tzma1-size", STM32MP1EtzpcState, port[1].size,
                       0x40000),
    /* the RM0436 reset value; a board profile may open indices 0..15 */
    DEFINE_PROP_UINT32("decprot0-reset", STM32MP1EtzpcState,
                       decprot0_reset, 0),
};

static void etzpc_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);

    dc->desc = "STM32MP15x Extended TrustZone Protection Controller";
    dc->realize = etzpc_realize;
    dc->unrealize = etzpc_unrealize;
    dc->vmsd = &etzpc_vmstate;
    device_class_set_props(dc, etzpc_properties);
    rc->phases.enter = etzpc_reset_enter;
    rc->phases.hold = etzpc_reset_hold;
    rc->phases.exit = etzpc_reset_exit;
}

static void etzpc_tzma_iommu_memory_region_class_init(ObjectClass *oc,
                                                      const void *data)
{
    IOMMUMemoryRegionClass *imrc = IOMMU_MEMORY_REGION_CLASS(oc);

    imrc->translate = etzpc_tzma_translate;
    imrc->attrs_to_index = etzpc_tzma_attrs_to_index;
    imrc->num_indexes = etzpc_tzma_num_indexes;
}

static const TypeInfo etzpc_types[] = {
    {
        .name = TYPE_STM32MP1_ETZPC,
        .parent = TYPE_SYS_BUS_DEVICE,
        .instance_size = sizeof(STM32MP1EtzpcState),
        .instance_init = etzpc_init,
        .class_init = etzpc_class_init,
    }, {
        .name = TYPE_STM32MP1_ETZPC_TZMA_IOMMU_MEMORY_REGION,
        .parent = TYPE_IOMMU_MEMORY_REGION,
        .class_init = etzpc_tzma_iommu_memory_region_class_init,
    },
};

DEFINE_TYPES(etzpc_types)
