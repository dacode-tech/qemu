/*
 * The pyqemu-attrs-iommu device type: a transaction-attribute filter in
 * front of a RAM, as an IOMMU port (D65, D72; qemu:U395)
 *
 * The rule, the inputs and the lifecycle are documented in
 * pyqemu-attrs-iommu.h.  The translate path follows the STM32MP1 ETZPC
 * TZMA ports (hw/misc/stm32mp1_etzpc.c) and tz-mpc: a 4 KiB granule,
 * one index per world, a permitted page translated to the downstream
 * itself, anything else to a region of the device that answers per
 * access.  All state is per instance.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/host-utils.h"
#include "qapi/error.h"
#include "qom/object.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "hw/core/sysbus.h"
#include "migration/vmstate.h"
#include "system/address-spaces.h"
#include "system/memory.h"
#include "pyqemu-attrs-iommu.h"

OBJECT_DECLARE_SIMPLE_TYPE(PyqemuAttrsIommu, PYQEMU_ATTRS_IOMMU)

enum {
    PAI_NUM_INDEXES = 2,
};

/* The levels of the named (per-direction) inputs, in deny_dir[] */
enum {
    PAI_SECURE_READ,
    PAI_SECURE_WRITE,
    PAI_NONSECURE_READ,
    PAI_NONSECURE_WRITE,
    PAI_NUM_DIR_INPUTS
};

struct PyqemuAttrsIommu {
    SysBusDevice parent_obj;

    /* properties */
    MemoryRegion *downstream;
    uint64_t size;

    /* the levels of the deny inputs (migrated, cleared by reset) */
    bool deny[PYQEMU_ATTRS_IOMMU_NUM_INPUTS];
    bool deny_dir[PAI_NUM_DIR_INPUTS];

    /* realize */
    IOMMUMemoryRegion upstream;
    MemoryRegion filter;
    bool upstream_init;
    /* heap-allocated: an RCU reader may outlive the unrealize */
    AddressSpace *downstream_as;
    AddressSpace *filter_as;

    /* read-only QOM counters, tests/inspection only: not reset/migrated */
    uint64_t blocked;
    uint64_t forwarded;
};

/* The IOMMU index, i.e. the world, of @attrs: unspecified is non-secure */
static int pai_world(MemTxAttrs attrs)
{
    return attrs.secure ? PYQEMU_ATTRS_IOMMU_IDX_SECURE
                        : PYQEMU_ATTRS_IOMMU_IDX_NONSECURE;
}

/* Whether world @idx may access in direction @is_write */
static bool pai_allowed(const PyqemuAttrsIommu *s, int idx, bool is_write)
{
    if (idx == PYQEMU_ATTRS_IOMMU_IDX_SECURE) {
        return !qatomic_read(&s->deny[PYQEMU_ATTRS_IOMMU_DENY_SECURE]) &&
               !qatomic_read(&s->deny_dir[is_write ? PAI_SECURE_WRITE
                                                   : PAI_SECURE_READ]);
    }
    return !qatomic_read(&s->deny[PYQEMU_ATTRS_IOMMU_DENY_NONSECURE]) &&
           !qatomic_read(&s->deny_dir[is_write ? PAI_NONSECURE_WRITE
                                               : PAI_NONSECURE_READ]);
}

/* Unmap every translation of the port, for both worlds */
static void pai_invalidate(PyqemuAttrsIommu *s)
{
    IOMMUTLBEvent event = {
        .type = IOMMU_NOTIFIER_UNMAP,
        .entry = {
            .target_as = &address_space_memory,
            .iova = 0,
            .translated_addr = 0,
            .addr_mask = pow2ceil(s->size) - 1,
            .perm = IOMMU_NONE,
        },
    };
    int idx;

    if (!s->upstream_init) {
        return;
    }
    for (idx = 0; idx < PAI_NUM_INDEXES; idx++) {
        memory_region_notify_iommu(&s->upstream, idx, event);
    }
}

static MemTxResult pai_filter_read(void *opaque, hwaddr addr, uint64_t *data,
                                   unsigned size, MemTxAttrs attrs)
{
    PyqemuAttrsIommu *s = opaque;
    AddressSpace *as = qatomic_read(&s->downstream_as);
    MemTxResult res = MEMTX_OK;

    *data = 0;
    if (!as) {
        /* a stale flat view after the unrealize */
        return MEMTX_DECODE_ERROR;
    }
    if (!pai_allowed(s, pai_world(attrs), false)) {
        s->blocked++;
        return MEMTX_ERROR;
    }
    s->forwarded++;
    switch (size) {
    case 1:
        *data = address_space_ldub(as, addr, attrs, &res);
        break;
    case 2:
        *data = address_space_lduw_le(as, addr, attrs, &res);
        break;
    case 4:
        *data = address_space_ldl_le(as, addr, attrs, &res);
        break;
    case 8:
        *data = address_space_ldq_le(as, addr, attrs, &res);
        break;
    default:
        g_assert_not_reached();
    }
    return res;
}

static MemTxResult pai_filter_write(void *opaque, hwaddr addr, uint64_t data,
                                    unsigned size, MemTxAttrs attrs)
{
    PyqemuAttrsIommu *s = opaque;
    AddressSpace *as = qatomic_read(&s->downstream_as);
    MemTxResult res = MEMTX_OK;

    if (!as) {
        return MEMTX_DECODE_ERROR;
    }
    if (!pai_allowed(s, pai_world(attrs), true)) {
        s->blocked++;
        return MEMTX_ERROR;
    }
    s->forwarded++;
    switch (size) {
    case 1:
        address_space_stb(as, addr, data, attrs, &res);
        break;
    case 2:
        address_space_stw_le(as, addr, data, attrs, &res);
        break;
    case 4:
        address_space_stl_le(as, addr, data, attrs, &res);
        break;
    case 8:
        address_space_stq_le(as, addr, data, attrs, &res);
        break;
    default:
        g_assert_not_reached();
    }
    return res;
}

static const MemoryRegionOps pai_filter_ops = {
    .read_with_attrs = pai_filter_read,
    .write_with_attrs = pai_filter_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 8,
    .impl.min_access_size = 1,
    .impl.max_access_size = 8,
};

static IOMMUTLBEntry pai_translate(IOMMUMemoryRegion *iommu, hwaddr addr,
                                   IOMMUAccessFlags flags, int iommu_idx)
{
    PyqemuAttrsIommu *s = container_of(iommu, PyqemuAttrsIommu, upstream);
    AddressSpace *das = qatomic_read(&s->downstream_as);
    AddressSpace *fas = qatomic_read(&s->filter_as);
    hwaddr page = addr & ~(hwaddr)(PYQEMU_ATTRS_IOMMU_GRANULE - 1);
    IOMMUTLBEntry ret = {
        .iova = page,
        .translated_addr = page,
        .addr_mask = PYQEMU_ATTRS_IOMMU_GRANULE - 1,
        .perm = IOMMU_RW,
    };

    if (!das || !fas) {
        /* a stale flat view after the unrealize */
        ret.target_as = &address_space_memory;
        ret.perm = IOMMU_NONE;
        return ret;
    }
    /*
     * The TCG IOTLB asks without a direction (IOMMU_NONE), so only a
     * world allowed both directions gets the downstream itself; the
     * filter region decides the others access by access.
     */
    if (pai_allowed(s, iommu_idx, false) && pai_allowed(s, iommu_idx, true)) {
        ret.target_as = das;
    } else {
        ret.target_as = fas;
    }
    return ret;
}

static int pai_attrs_to_index(IOMMUMemoryRegion *iommu, MemTxAttrs attrs)
{
    return pai_world(attrs);
}

static int pai_num_indexes(IOMMUMemoryRegion *iommu)
{
    return PAI_NUM_INDEXES;
}

static void pai_set(PyqemuAttrsIommu *s, bool *level, int value)
{
    bool v = value != 0;

    if (*level != v) {
        qatomic_set(level, v);
        pai_invalidate(s);
    }
}

static void pai_deny_in(void *opaque, int n, int level)
{
    PyqemuAttrsIommu *s = opaque;

    if (n >= 0 && n < PYQEMU_ATTRS_IOMMU_NUM_INPUTS) {
        pai_set(s, &s->deny[n], level);
    }
}

/* The named inputs: one list of one line each, one handler per list */
static void pai_deny_secure_read_in(void *opaque, int n, int level)
{
    PyqemuAttrsIommu *s = opaque;

    pai_set(s, &s->deny_dir[PAI_SECURE_READ], level);
}

static void pai_deny_secure_write_in(void *opaque, int n, int level)
{
    PyqemuAttrsIommu *s = opaque;

    pai_set(s, &s->deny_dir[PAI_SECURE_WRITE], level);
}

static void pai_deny_nonsecure_read_in(void *opaque, int n, int level)
{
    PyqemuAttrsIommu *s = opaque;

    pai_set(s, &s->deny_dir[PAI_NONSECURE_READ], level);
}

static void pai_deny_nonsecure_write_in(void *opaque, int n, int level)
{
    PyqemuAttrsIommu *s = opaque;

    pai_set(s, &s->deny_dir[PAI_NONSECURE_WRITE], level);
}

/* Reset clears the runtime policy (pyqemu-attrs-gate, tz-ppc) */
static void pai_reset_hold(Object *obj, ResetType type)
{
    PyqemuAttrsIommu *s = PYQEMU_ATTRS_IOMMU(obj);
    int i;

    for (i = 0; i < PYQEMU_ATTRS_IOMMU_NUM_INPUTS; i++) {
        qatomic_set(&s->deny[i], false);
    }
    for (i = 0; i < PAI_NUM_DIR_INPUTS; i++) {
        qatomic_set(&s->deny_dir[i], false);
    }
    pai_invalidate(s);
}

static void pai_init(Object *obj)
{
    PyqemuAttrsIommu *s = PYQEMU_ATTRS_IOMMU(obj);
    DeviceState *dev = DEVICE(obj);

    qdev_init_gpio_in(dev, pai_deny_in, PYQEMU_ATTRS_IOMMU_NUM_INPUTS);
    qdev_init_gpio_in_named(dev, pai_deny_secure_read_in,
                            PYQEMU_ATTRS_IOMMU_DENY_SECURE_READ, 1);
    qdev_init_gpio_in_named(dev, pai_deny_secure_write_in,
                            PYQEMU_ATTRS_IOMMU_DENY_SECURE_WRITE, 1);
    qdev_init_gpio_in_named(dev, pai_deny_nonsecure_read_in,
                            PYQEMU_ATTRS_IOMMU_DENY_NONSECURE_READ, 1);
    qdev_init_gpio_in_named(dev, pai_deny_nonsecure_write_in,
                            PYQEMU_ATTRS_IOMMU_DENY_NONSECURE_WRITE, 1);
    object_property_add_uint64_ptr(obj, "blocked", &s->blocked,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "forwarded", &s->forwarded,
                                   OBJ_PROP_FLAG_READ);
}

static void pai_realize(DeviceState *dev, Error **errp)
{
    PyqemuAttrsIommu *s = PYQEMU_ATTRS_IOMMU(dev);
    Object *obj = OBJECT(dev);
    const char *id = object_get_canonical_path_component(obj)
                     ?: TYPE_PYQEMU_ATTRS_IOMMU;
    g_autofree char *down = NULL;
    g_autofree char *filt = NULL;

    if (s->upstream_init) {
        error_setg(errp, TYPE_PYQEMU_ATTRS_IOMMU " is not realized again");
        return;
    }
    if (!s->downstream) {
        error_setg(errp, TYPE_PYQEMU_ATTRS_IOMMU ": the downstream link "
                   "is not set");
        return;
    }
    if (!s->size || s->size > (1ULL << 63) ||
        (s->size & (PYQEMU_ATTRS_IOMMU_GRANULE - 1))) {
        error_setg(errp, TYPE_PYQEMU_ATTRS_IOMMU ": size must be a non-zero "
                   "multiple of 4 KiB up to 2^63");
        return;
    }
    down = g_strdup_printf("%s-downstream", id);
    filt = g_strdup_printf("%s-filter", id);
    memory_region_init_iommu(&s->upstream, sizeof(s->upstream),
                             TYPE_PYQEMU_ATTRS_IOMMU_MEMORY_REGION, obj,
                             TYPE_PYQEMU_ATTRS_IOMMU, s->size);
    sysbus_init_mmio(SYS_BUS_DEVICE(dev), MEMORY_REGION(&s->upstream));
    memory_region_init_io(&s->filter, obj, &pai_filter_ops, s, filt,
                          s->size);
    s->downstream_as = g_new0(AddressSpace, 1);
    address_space_init(s->downstream_as, s->downstream, down);
    s->filter_as = g_new0(AddressSpace, 1);
    address_space_init(s->filter_as, &s->filter, filt);
    s->upstream_init = true;
}

static void pai_unrealize(DeviceState *dev)
{
    PyqemuAttrsIommu *s = PYQEMU_ATTRS_IOMMU(dev);
    MemoryRegion *up = MEMORY_REGION(&s->upstream);
    AddressSpace *as;

    if (s->upstream_init && up->container) {
        memory_region_del_subregion(up->container, up);
        SYS_BUS_DEVICE(dev)->mmio[0].addr = -1;
    }
    as = s->downstream_as;
    qatomic_set(&s->downstream_as, NULL);
    if (as) {
        address_space_destroy_free(as);
    }
    as = s->filter_as;
    qatomic_set(&s->filter_as, NULL);
    if (as) {
        address_space_destroy_free(as);
    }
}

/* The destination's TLBs hold nothing of the source: unmap anyway */
static int pai_post_load(void *opaque, int version_id)
{
    pai_invalidate(opaque);
    return 0;
}

static const VMStateDescription pai_vmstate = {
    .name = TYPE_PYQEMU_ATTRS_IOMMU,
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = pai_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_BOOL_ARRAY(deny, PyqemuAttrsIommu,
                           PYQEMU_ATTRS_IOMMU_NUM_INPUTS),
        VMSTATE_BOOL_ARRAY(deny_dir, PyqemuAttrsIommu, PAI_NUM_DIR_INPUTS),
        VMSTATE_END_OF_LIST()
    }
};

static const Property pai_properties[] = {
    DEFINE_PROP_LINK("downstream", PyqemuAttrsIommu, downstream,
                     TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_UINT64("size", PyqemuAttrsIommu, size, 0),
};

static void pai_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);

    dc->desc = "Transaction-attribute (security world) IOMMU port (pyqemu)";
    dc->realize = pai_realize;
    dc->unrealize = pai_unrealize;
    dc->vmsd = &pai_vmstate;
    /* construction-time only, through pyqemu's Device() */
    dc->hotpluggable = false;
    dc->user_creatable = false;
    device_class_set_props(dc, pai_properties);
    rc->phases.hold = pai_reset_hold;
}

static void pai_iommu_memory_region_class_init(ObjectClass *oc,
                                               const void *data)
{
    IOMMUMemoryRegionClass *imrc = IOMMU_MEMORY_REGION_CLASS(oc);

    imrc->translate = pai_translate;
    imrc->attrs_to_index = pai_attrs_to_index;
    imrc->num_indexes = pai_num_indexes;
}

static const TypeInfo pai_types[] = {
    {
        .name = TYPE_PYQEMU_ATTRS_IOMMU,
        .parent = TYPE_SYS_BUS_DEVICE,
        .instance_size = sizeof(PyqemuAttrsIommu),
        .instance_init = pai_init,
        .class_init = pai_class_init,
    }, {
        .name = TYPE_PYQEMU_ATTRS_IOMMU_MEMORY_REGION,
        .parent = TYPE_IOMMU_MEMORY_REGION,
        .class_init = pai_iommu_memory_region_class_init,
    },
};

DEFINE_TYPES(pai_types)
