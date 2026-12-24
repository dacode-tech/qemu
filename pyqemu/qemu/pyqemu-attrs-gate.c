/*
 * The pyqemu-attrs-gate device type: a generic transaction-attribute
 * filter in front of a memory region (D72, D65)
 *
 * The initiator-side gate of D72: placed in front of the region of a
 * Python peripheral that forwards accesses over the link (the link
 * window), it filters them by their security world in C, before the
 * peripheral sees them, so a blocked access is never forwarded.  The
 * same device filters any region (D65: the per-access gate of a
 * firewall such as a TrustZone peripheral protection controller, whose
 * configuration device drives the deny inputs).  Nothing in it is
 * target- or board-specific; see pyqemu-attrs-gate.h for the rule.
 *
 * Lifecycle: realize checks the properties, then initializes the
 * upstream region and an AddressSpace over the downstream region (which
 * takes a reference on the downstream's owner).  Unrealize unmaps the
 * upstream defensively (the wrapper unmaps first) and destroys the
 * AddressSpace with address_space_destroy_free(): it is heap-allocated
 * because the RCU callback of the destruction may run after the device
 * is freed.  The downstream link is strong (DEFINE_PROP_LINK), released
 * by the property's release at finalize.  Every access runs with the
 * BQL held (lockless I/O is not enabled), and the deny inputs are
 * driven by devices under the BQL as well; the memory core's
 * re-entrancy guard turns a gate that reaches itself through its
 * downstream into MEMTX_ACCESS_ERROR instead of a recursion.  All state
 * is per instance.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qom/object.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/resettable.h"
#include "hw/core/sysbus.h"
#include "migration/vmstate.h"
#include "system/memory.h"
#include "pyqemu-attrs-gate.h"

OBJECT_DECLARE_SIMPLE_TYPE(PyqemuAttrsGate, PYQEMU_ATTRS_GATE)

/* The levels of the named (per-direction) inputs, in deny_dir[]. */
enum {
    PAG_SECURE_READ,
    PAG_SECURE_WRITE,
    PAG_NONSECURE_READ,
    PAG_NONSECURE_WRITE,
    PAG_NUM_DIR_INPUTS
};

struct PyqemuAttrsGate {
    SysBusDevice parent_obj;

    /* properties */
    MemoryRegion *downstream;
    uint64_t size;
    bool allow_secure;
    bool allow_nonsecure;
    bool raz_wi;

    /* the levels of the deny inputs (migrated, cleared by reset) */
    bool deny[PYQEMU_ATTRS_GATE_NUM_INPUTS];
    bool deny_dir[PAG_NUM_DIR_INPUTS];

    /* realize */
    MemoryRegion upstream;
    bool upstream_init;
    AddressSpace *as;

    /* read-only QOM counters, tests/inspection only: not reset/migrated */
    uint64_t blocked;
    uint64_t forwarded;
};

/* Whether the access with @attrs (a write if @is_write) may pass. */
static bool pag_allowed(const PyqemuAttrsGate *s, MemTxAttrs attrs,
                        bool is_write)
{
    if (attrs.secure) {
        return s->allow_secure && !s->deny[PYQEMU_ATTRS_GATE_DENY_SECURE] &&
               !s->deny_dir[is_write ? PAG_SECURE_WRITE : PAG_SECURE_READ];
    }
    return s->allow_nonsecure && !s->deny[PYQEMU_ATTRS_GATE_DENY_NONSECURE] &&
           !s->deny_dir[is_write ? PAG_NONSECURE_WRITE : PAG_NONSECURE_READ];
}

static MemTxResult pag_read(void *opaque, hwaddr addr, uint64_t *data,
                            unsigned size, MemTxAttrs attrs)
{
    PyqemuAttrsGate *s = opaque;
    MemTxResult res = MEMTX_OK;

    *data = 0;
    if (!s->as) {
        /* a stale flat view after the unrealize */
        return MEMTX_DECODE_ERROR;
    }
    if (!pag_allowed(s, attrs, false)) {
        s->blocked++;
        return s->raz_wi ? MEMTX_OK : MEMTX_ERROR;
    }
    s->forwarded++;
    switch (size) {
    case 1:
        *data = address_space_ldub(s->as, addr, attrs, &res);
        break;
    case 2:
        *data = address_space_lduw_le(s->as, addr, attrs, &res);
        break;
    case 4:
        *data = address_space_ldl_le(s->as, addr, attrs, &res);
        break;
    case 8:
        *data = address_space_ldq_le(s->as, addr, attrs, &res);
        break;
    default:
        g_assert_not_reached();
    }
    return res;
}

static MemTxResult pag_write(void *opaque, hwaddr addr, uint64_t data,
                             unsigned size, MemTxAttrs attrs)
{
    PyqemuAttrsGate *s = opaque;
    MemTxResult res = MEMTX_OK;

    if (!s->as) {
        return MEMTX_DECODE_ERROR;
    }
    if (!pag_allowed(s, attrs, true)) {
        s->blocked++;
        return s->raz_wi ? MEMTX_OK : MEMTX_ERROR;
    }
    s->forwarded++;
    switch (size) {
    case 1:
        address_space_stb(s->as, addr, data, attrs, &res);
        break;
    case 2:
        address_space_stw_le(s->as, addr, data, attrs, &res);
        break;
    case 4:
        address_space_stl_le(s->as, addr, data, attrs, &res);
        break;
    case 8:
        address_space_stq_le(s->as, addr, data, attrs, &res);
        break;
    default:
        g_assert_not_reached();
    }
    return res;
}

static const MemoryRegionOps pag_ops = {
    .read_with_attrs = pag_read,
    .write_with_attrs = pag_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1,
    .valid.max_access_size = 8,
    .impl.min_access_size = 1,
    .impl.max_access_size = 8,
};

static void pag_deny_in(void *opaque, int n, int level)
{
    PyqemuAttrsGate *s = opaque;

    if (n >= 0 && n < PYQEMU_ATTRS_GATE_NUM_INPUTS) {
        s->deny[n] = level != 0;
    }
}

/* The named inputs: one list of one line each, one handler per list. */
static void pag_deny_secure_read_in(void *opaque, int n, int level)
{
    PyqemuAttrsGate *s = opaque;

    s->deny_dir[PAG_SECURE_READ] = level != 0;
}

static void pag_deny_secure_write_in(void *opaque, int n, int level)
{
    PyqemuAttrsGate *s = opaque;

    s->deny_dir[PAG_SECURE_WRITE] = level != 0;
}

static void pag_deny_nonsecure_read_in(void *opaque, int n, int level)
{
    PyqemuAttrsGate *s = opaque;

    s->deny_dir[PAG_NONSECURE_READ] = level != 0;
}

static void pag_deny_nonsecure_write_in(void *opaque, int n, int level)
{
    PyqemuAttrsGate *s = opaque;

    s->deny_dir[PAG_NONSECURE_WRITE] = level != 0;
}

/*
 * Reset clears the runtime policy (the tz-ppc precedent); the static
 * properties and the inspection counters are kept.
 */
static void pag_reset_hold(Object *obj, ResetType type)
{
    PyqemuAttrsGate *s = PYQEMU_ATTRS_GATE(obj);

    memset(s->deny, 0, sizeof(s->deny));
    memset(s->deny_dir, 0, sizeof(s->deny_dir));
}

static void pag_init(Object *obj)
{
    PyqemuAttrsGate *s = PYQEMU_ATTRS_GATE(obj);

    qdev_init_gpio_in(DEVICE(obj), pag_deny_in,
                      PYQEMU_ATTRS_GATE_NUM_INPUTS);
    qdev_init_gpio_in_named(DEVICE(obj), pag_deny_secure_read_in,
                            PYQEMU_ATTRS_GATE_DENY_SECURE_READ, 1);
    qdev_init_gpio_in_named(DEVICE(obj), pag_deny_secure_write_in,
                            PYQEMU_ATTRS_GATE_DENY_SECURE_WRITE, 1);
    qdev_init_gpio_in_named(DEVICE(obj), pag_deny_nonsecure_read_in,
                            PYQEMU_ATTRS_GATE_DENY_NONSECURE_READ, 1);
    qdev_init_gpio_in_named(DEVICE(obj), pag_deny_nonsecure_write_in,
                            PYQEMU_ATTRS_GATE_DENY_NONSECURE_WRITE, 1);
    object_property_add_uint64_ptr(obj, "blocked", &s->blocked,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "forwarded", &s->forwarded,
                                   OBJ_PROP_FLAG_READ);
}

static void pag_realize(DeviceState *dev, Error **errp)
{
    PyqemuAttrsGate *s = PYQEMU_ATTRS_GATE(dev);
    g_autofree char *name = NULL;

    if (s->upstream_init) {
        error_setg(errp, TYPE_PYQEMU_ATTRS_GATE " is not realized again");
        return;
    }
    if (!s->downstream) {
        error_setg(errp, TYPE_PYQEMU_ATTRS_GATE ": the downstream link "
                   "is not set");
        return;
    }
    /* UINT64_MAX means 2^64 to memory_region_init() */
    if (!s->size || s->size == UINT64_MAX) {
        error_setg(errp, TYPE_PYQEMU_ATTRS_GATE ": size must be non-zero "
                   "and below 2^64 - 1");
        return;
    }
    name = g_strdup_printf("%s-downstream",
                           object_get_canonical_path_component(OBJECT(dev))
                           ?: TYPE_PYQEMU_ATTRS_GATE);
    memory_region_init_io(&s->upstream, OBJECT(dev), &pag_ops, s,
                          "pyqemu-attrs-gate", s->size);
    sysbus_init_mmio(SYS_BUS_DEVICE(dev), &s->upstream);
    s->upstream_init = true;
    s->as = g_new0(AddressSpace, 1);
    address_space_init(s->as, s->downstream, name);
}

static void pag_unrealize(DeviceState *dev)
{
    PyqemuAttrsGate *s = PYQEMU_ATTRS_GATE(dev);
    AddressSpace *as = s->as;

    if (s->upstream_init && s->upstream.container) {
        memory_region_del_subregion(s->upstream.container, &s->upstream);
        SYS_BUS_DEVICE(dev)->mmio[0].addr = -1;
    }
    s->as = NULL;
    if (as) {
        address_space_destroy_free(as);
    }
}

/*
 * The per-direction levels: a subsection sent only while one is high, so
 * the stream of a gate that uses only the world inputs is unchanged.  A
 * destination has been reset before the load (a fresh one at startup,
 * loadvm by its own reset), and a controller may have driven its lines
 * high in that reset: pag_pre_load() clears the levels, so a stream
 * without the subsection loads them as all low, like the source's.
 */
static bool pag_pre_load(void *opaque, Error **errp)
{
    PyqemuAttrsGate *s = opaque;

    memset(s->deny_dir, 0, sizeof(s->deny_dir));
    return true;
}

static bool pag_dir_needed(void *opaque)
{
    const PyqemuAttrsGate *s = opaque;
    int i;

    for (i = 0; i < PAG_NUM_DIR_INPUTS; i++) {
        if (s->deny_dir[i]) {
            return true;
        }
    }
    return false;
}

static const VMStateDescription pag_vmstate_dir = {
    .name = TYPE_PYQEMU_ATTRS_GATE "/direction",
    .version_id = 1,
    .minimum_version_id = 1,
    .needed = pag_dir_needed,
    .fields = (const VMStateField[]) {
        VMSTATE_BOOL_ARRAY(deny_dir, PyqemuAttrsGate, PAG_NUM_DIR_INPUTS),
        VMSTATE_END_OF_LIST()
    }
};

static const VMStateDescription pag_vmstate = {
    .name = TYPE_PYQEMU_ATTRS_GATE,
    .version_id = 1,
    .minimum_version_id = 1,
    .pre_load_errp = pag_pre_load,
    .fields = (const VMStateField[]) {
        VMSTATE_BOOL_ARRAY(deny, PyqemuAttrsGate,
                           PYQEMU_ATTRS_GATE_NUM_INPUTS),
        VMSTATE_END_OF_LIST()
    },
    .subsections = (const VMStateDescription * const []) {
        &pag_vmstate_dir,
        NULL
    }
};

static const Property pag_properties[] = {
    DEFINE_PROP_LINK("downstream", PyqemuAttrsGate, downstream,
                     TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_UINT64("size", PyqemuAttrsGate, size, 0),
    DEFINE_PROP_BOOL("allow-secure", PyqemuAttrsGate, allow_secure, true),
    DEFINE_PROP_BOOL("allow-nonsecure", PyqemuAttrsGate, allow_nonsecure,
                     true),
    DEFINE_PROP_BOOL("raz-wi", PyqemuAttrsGate, raz_wi, false),
};

static void pag_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);

    dc->desc = "Transaction-attribute (security world) gate (pyqemu)";
    dc->realize = pag_realize;
    dc->unrealize = pag_unrealize;
    dc->vmsd = &pag_vmstate;
    /* construction-time only, through pyqemu's Device() */
    dc->hotpluggable = false;
    dc->user_creatable = false;
    device_class_set_props(dc, pag_properties);
    rc->phases.hold = pag_reset_hold;
}

static const TypeInfo pag_info = {
    .name = TYPE_PYQEMU_ATTRS_GATE,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(PyqemuAttrsGate),
    .instance_init = pag_init,
    .class_init = pag_class_init,
};

static void pag_register_types(void)
{
    type_register_static(&pag_info);
}

type_init(pag_register_types)
