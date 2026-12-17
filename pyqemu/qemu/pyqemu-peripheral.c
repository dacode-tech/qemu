/*
 * The pyqemu-peripheral device type: the MemoryRegion bridge of a
 * Python peripheral (U27)
 *
 * One generic sysbus device type, registered once with the shared core;
 * the Python class identity lives in the binding of each instance, not
 * in a QOM type per class (python-peripheral-api.md section 2).  Each
 * MMIO region keeps its own MemoryRegionOps copy and opaque context in
 * the device's region array, which outlives the MemoryRegion: the
 * regions are QOM children of the device, finalized by
 * object_property_del_all() before instance_finalize frees the array.
 *
 * Only read_with_attrs/write_with_attrs are installed (read/write stay
 * NULL), so every callback sees the MemTxAttrs and can fail with a
 * MemTxResult.  valid.accepts is not installed: it is reachable without
 * the BQL (address_space_access_valid()) and is deferred (U225).  The
 * re-entrancy guard of the memory core stays enabled and lockless I/O
 * is never enabled, so every callback runs with the BQL held.
 *
 * Lifecycle scope of U27: bind (before realize), realize (initialize and
 * register the regions; refused when unbound or already initialized)
 * and unrealize (unmap, stop dispatching, release the binding once);
 * pyqemu_peripheral_unbind() releases the binding of a device that was
 * never realized (a failed Machine.add_peripheral).
 * The Python realize/reset/unrealize callbacks, the unmigratable vmsd,
 * hotpluggable=false and the finalize-time release belong to U28: a
 * binding still held at finalize is leaked here, never released,
 * because finalize can run on the RCU thread without the GIL (U228),
 * and qemu_cleanup() neither unrealizes nor finalizes devices, so every
 * peripheral still realized at Machine.close() keeps its binding until
 * the process exits (U229; U28 decides the close-time unbind).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/main-loop.h"
#include "qom/object.h"
#include "hw/core/qdev.h"
#include "hw/core/sysbus.h"
#include "exec/memop.h"
#include "system/memory.h"
#include "pyqemu-peripheral.h"

OBJECT_DECLARE_SIMPLE_TYPE(PyqemuPeripheral, PYQEMU_PERIPHERAL)

#define PP_MEMTX_BITS (MEMTX_ERROR | MEMTX_DECODE_ERROR | MEMTX_ACCESS_ERROR)

typedef struct PyqemuRegion {
    MemoryRegion mr;
    /* per-region copy: memory_region_init_io() keeps the pointer */
    MemoryRegionOps ops;
    PyqemuPeripheral *owner;
    char *name;
    uint64_t size;
    unsigned index;
} PyqemuRegion;

struct PyqemuPeripheral {
    SysBusDevice parent_obj;

    /* set by pyqemu_peripheral_bind() */
    const PyqemuPeripheralOps *ops;
    void *cb_opaque;
    PyqemuRegion *regions;
    unsigned nregions;
    bool bound;
    /* the sysbus MMIO index of regions[0] */
    int mmio_base;
    /* the regions are initialized and registered (realize ran) */
    bool regions_init;
    /* realized and not unrealized: accesses reach the callbacks */
    bool realize_ok;
    /* ops->release() ran */
    bool released;
};

static bool pp_size_ok(unsigned min, unsigned max)
{
    return (min == 1 || min == 2 || min == 4 || min == 8) &&
           (max == 1 || max == 2 || max == 4 || max == 8) && min <= max;
}

static void pp_attrs(MemTxAttrs attrs, PyqemuMemAttrs *a)
{
    a->secure = attrs.secure;
    a->space = attrs.space;
    a->user = attrs.user;
    a->memory = attrs.memory;
    a->debug = attrs.debug;
    a->requester_id = attrs.requester_id;
    a->pid = attrs.pid;
    a->address_type = attrs.address_type;
    a->unspecified = attrs.unspecified;
}

/* Only the MEMTX_* bits; anything else is a device error. */
static MemTxResult pp_result(MemTxResult r)
{
    return (r & ~PP_MEMTX_BITS) ? MEMTX_ERROR : r;
}

/*
 * Whether an access may reach the callbacks: the peripheral is bound,
 * realized and not released, and [addr, addr + size) is inside the
 * region, checked without overflow.  The core has decoded the address
 * already, but impl.min_access_size rounding can extend an access past
 * the end of the region.
 */
static bool pp_access_ok(PyqemuRegion *r, hwaddr addr, unsigned size)
{
    PyqemuPeripheral *p = r->owner;

    return p->bound && p->realize_ok && !p->released &&
           addr <= r->size && size <= r->size - addr;
}

static MemTxResult pp_read(void *opaque, hwaddr addr, uint64_t *data,
                           unsigned size, MemTxAttrs attrs)
{
    PyqemuRegion *r = opaque;
    PyqemuPeripheral *p = r->owner;
    PyqemuMemAttrs a;
    uint64_t value = 0;
    MemTxResult res;

    *data = 0;
    /* D4: Python is entered with the BQL held only, never without */
    if (!bql_locked()) {
        return MEMTX_ACCESS_ERROR;
    }
    if (!pp_access_ok(r, addr, size)) {
        return MEMTX_DECODE_ERROR;
    }
    pp_attrs(attrs, &a);
    res = pp_result(p->ops->read(p->cb_opaque, r->index, addr, size, &a,
                                 &value));
    if (res == MEMTX_OK) {
        *data = value & MAKE_64BIT_MASK(0, size * 8);
    }
    return res;
}

static MemTxResult pp_write(void *opaque, hwaddr addr, uint64_t data,
                            unsigned size, MemTxAttrs attrs)
{
    PyqemuRegion *r = opaque;
    PyqemuPeripheral *p = r->owner;
    PyqemuMemAttrs a;

    if (!bql_locked()) {
        return MEMTX_ACCESS_ERROR;
    }
    if (!pp_access_ok(r, addr, size)) {
        return MEMTX_DECODE_ERROR;
    }
    pp_attrs(attrs, &a);
    return pp_result(p->ops->write(p->cb_opaque, r->index, addr,
                                   data & MAKE_64BIT_MASK(0, size * 8),
                                   size, &a));
}

static bool pp_spec_ok(const PyqemuRegionSpec *s, unsigned i, Error **errp)
{
    if (!s->name || !*s->name) {
        error_setg(errp, "region %u has no name", i);
        return false;
    }
    /* UINT64_MAX means 2^64 to memory_region_init() */
    if (!s->size || s->size == UINT64_MAX) {
        error_setg(errp, "region %s: size 0 or 2^64", s->name);
        return false;
    }
    if (s->endianness != DEVICE_BIG_ENDIAN &&
        s->endianness != DEVICE_LITTLE_ENDIAN) {
        error_setg(errp, "region %s: the endianness must be big or little",
                   s->name);
        return false;
    }
    if (!pp_size_ok(s->valid_min, s->valid_max) ||
        !pp_size_ok(s->impl_min, s->impl_max)) {
        error_setg(errp, "region %s: access sizes must be 1, 2, 4 or 8 "
                   "with min <= max", s->name);
        return false;
    }
    /* memory_region_init_io() asserts this */
    if (s->impl_unaligned && !s->valid_unaligned) {
        error_setg(errp, "region %s: impl.unaligned needs valid.unaligned",
                   s->name);
        return false;
    }
    /*
     * access_with_adjusted_size() computes a negative shift for a
     * big-endian region whose implemented minimum exceeds the access
     * size (system/memory.c); refuse what would reach it.
     */
    if (s->endianness == DEVICE_BIG_ENDIAN && s->impl_min > s->valid_min) {
        error_setg(errp, "region %s: a big-endian region needs "
                   "impl.min <= valid.min", s->name);
        return false;
    }
    return true;
}

bool pyqemu_peripheral_bind(DeviceState *dev, const PyqemuPeripheralOps *ops,
                            void *opaque, const PyqemuRegionSpec *specs,
                            unsigned n, Error **errp)
{
    PyqemuPeripheral *p;
    unsigned i;

    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(dev), TYPE_PYQEMU_PERIPHERAL)) {
        error_setg(errp, "%s is not a " TYPE_PYQEMU_PERIPHERAL,
                   object_get_typename(OBJECT(dev)));
        return false;
    }
    p = PYQEMU_PERIPHERAL(dev);
    if (dev->realized || p->bound) {
        error_setg(errp, "the peripheral is realized or bound already");
        return false;
    }
    if (!ops || !ops->read || !ops->write || !ops->release || !opaque) {
        error_setg(errp, "incomplete peripheral callback table");
        return false;
    }
    if (n > QDEV_MAX_MMIO || (n && !specs)) {
        error_setg(errp, "at most %d MMIO regions", QDEV_MAX_MMIO);
        return false;
    }
    for (i = 0; i < n; i++) {
        if (!pp_spec_ok(&specs[i], i, errp)) {
            return false;
        }
    }

    p->regions = g_new0(PyqemuRegion, n);
    for (i = 0; i < n; i++) {
        const PyqemuRegionSpec *s = &specs[i];
        PyqemuRegion *r = &p->regions[i];

        r->owner = p;
        r->index = i;
        r->name = g_strdup(s->name);
        r->size = s->size;
        r->ops.read_with_attrs = pp_read;
        r->ops.write_with_attrs = pp_write;
        r->ops.endianness = s->endianness;
        r->ops.valid.min_access_size = s->valid_min;
        r->ops.valid.max_access_size = s->valid_max;
        r->ops.valid.unaligned = s->valid_unaligned;
        r->ops.impl.min_access_size = s->impl_min;
        r->ops.impl.max_access_size = s->impl_max;
        r->ops.impl.unaligned = s->impl_unaligned;
    }
    p->nregions = n;
    p->ops = ops;
    p->cb_opaque = opaque;
    p->bound = true;
    return true;
}

bool pyqemu_peripheral_unbind(DeviceState *dev, Error **errp)
{
    PyqemuPeripheral *p;

    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(dev), TYPE_PYQEMU_PERIPHERAL)) {
        error_setg(errp, "%s is not a " TYPE_PYQEMU_PERIPHERAL,
                   object_get_typename(OBJECT(dev)));
        return false;
    }
    p = PYQEMU_PERIPHERAL(dev);
    if (dev->realized || p->regions_init) {
        error_setg(errp, "the peripheral was realized; its unrealize "
                   "releases the binding");
        return false;
    }
    if (p->bound && !p->released) {
        p->released = true;
        p->ops->release(p->cb_opaque);
        p->cb_opaque = NULL;
    }
    return true;
}

int pyqemu_peripheral_flags(DeviceState *dev)
{
    PyqemuPeripheral *p;

    if (!object_dynamic_cast(OBJECT(dev), TYPE_PYQEMU_PERIPHERAL)) {
        return -1;
    }
    p = PYQEMU_PERIPHERAL(dev);
    return (p->bound ? PYQEMU_PERIPHERAL_BOUND : 0) |
           (p->regions_init ? PYQEMU_PERIPHERAL_REGIONS : 0) |
           (p->realize_ok ? PYQEMU_PERIPHERAL_READY : 0) |
           (p->released ? PYQEMU_PERIPHERAL_RELEASED : 0);
}

bool pyqemu_peripheral_dispatch(DeviceState *dev, unsigned n, hwaddr addr,
                                unsigned size, bool is_write,
                                uint64_t *data, MemTxResult *result,
                                Error **errp)
{
    PyqemuPeripheral *p;
    MemoryRegion *mr;

    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(dev), TYPE_PYQEMU_PERIPHERAL)) {
        error_setg(errp, "%s is not a " TYPE_PYQEMU_PERIPHERAL,
                   object_get_typename(OBJECT(dev)));
        return false;
    }
    p = PYQEMU_PERIPHERAL(dev);
    if (!p->regions_init || n >= p->nregions) {
        error_setg(errp, "the peripheral has no initialized region %u", n);
        return false;
    }
    if (size != 1 && size != 2 && size != 4 && size != 8) {
        error_setg(errp, "access size %u is not 1, 2, 4 or 8", size);
        return false;
    }
    mr = &p->regions[n].mr;
    if (is_write) {
        *result = memory_region_dispatch_write(mr, addr, *data,
                                               size_memop(size),
                                               MEMTXATTRS_UNSPECIFIED);
    } else {
        *result = memory_region_dispatch_read(mr, addr, data,
                                              size_memop(size),
                                              MEMTXATTRS_UNSPECIFIED);
    }
    return true;
}

static void pp_realize(DeviceState *dev, Error **errp)
{
    PyqemuPeripheral *p = PYQEMU_PERIPHERAL(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
    unsigned i;

    assert(bql_locked());
    if (!p->bound || p->released) {
        error_setg(errp, "no Python peripheral is bound to this "
                   TYPE_PYQEMU_PERIPHERAL " (use Machine.add_peripheral())");
        return;
    }
    if (p->regions_init) {
        error_setg(errp, "the " TYPE_PYQEMU_PERIPHERAL " regions are "
                   "initialized already; it is not realized again");
        return;
    }
    /* sysbus_init_mmio() asserts num_mmio < QDEV_MAX_MMIO */
    if (p->nregions > QDEV_MAX_MMIO - sbd->num_mmio) {
        error_setg(errp, "too many MMIO regions");
        return;
    }
    p->mmio_base = sbd->num_mmio;
    for (i = 0; i < p->nregions; i++) {
        PyqemuRegion *r = &p->regions[i];

        memory_region_init_io(&r->mr, OBJECT(dev), &r->ops, r, r->name,
                              r->size);
        sysbus_init_mmio(sbd, &r->mr);
    }
    p->regions_init = true;
    p->realize_ok = true;
}

static void pp_unrealize(DeviceState *dev)
{
    PyqemuPeripheral *p = PYQEMU_PERIPHERAL(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
    unsigned i;

    assert(bql_locked());
    /* from here on every access is a decode error, without Python */
    p->realize_ok = false;
    if (p->regions_init) {
        /* the wrapper unmaps first; this is the defensive, idempotent net */
        for (i = 0; i < p->nregions; i++) {
            MemoryRegion *mr = &p->regions[i].mr;

            if (mr->container) {
                memory_region_del_subregion(mr->container, mr);
                sbd->mmio[p->mmio_base + i].addr = -1;
            }
        }
    }
    if (p->bound && !p->released) {
        p->released = true;
        p->ops->release(p->cb_opaque);
        p->cb_opaque = NULL;
    }
}

static void pp_finalize(Object *obj)
{
    PyqemuPeripheral *p = PYQEMU_PERIPHERAL(obj);
    unsigned i;

    /*
     * The regions, QOM children of the device, were finalized before
     * (object_property_del_all()).  A binding still held is leaked:
     * finalize may run on the RCU thread without the GIL (U228); the
     * release from here is U28's.
     */
    for (i = 0; i < p->nregions; i++) {
        g_free(p->regions[i].name);
    }
    g_free(p->regions);
}

static void pp_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->desc = "MMIO bridge of a Python peripheral (pyqemu)";
    dc->realize = pp_realize;
    dc->unrealize = pp_unrealize;
    /* the generic shim is created through Machine.add_peripheral only */
    dc->user_creatable = false;
}

static const TypeInfo pp_info = {
    .name = TYPE_PYQEMU_PERIPHERAL,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(PyqemuPeripheral),
    .instance_finalize = pp_finalize,
    .class_init = pp_class_init,
};

static void pp_register_types(void)
{
    type_register_static(&pp_info);
}

type_init(pp_register_types)
