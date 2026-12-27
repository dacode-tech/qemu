/*
 * The pyqemu-peripheral device type: the MemoryRegion bridge (U27), the
 * qdev lifecycle (U28), the IRQ outputs (U217, D44), the GPIO inputs
 * (U300) and the virtual-clock timer (U386) of a Python peripheral
 *
 * One generic sysbus device type, registered once with the shared core;
 * the Python class identity lives in the binding of each instance, not
 * in a QOM type per class (python-peripheral-api.md section 2).  Each
 * MMIO region keeps its own MemoryRegionOps copy and opaque context in
 * the device's region array, which outlives the MemoryRegion: the
 * regions are QOM children of the device, finalized by
 * object_property_del_all() before instance_finalize frees the array.
 * All state is per instance; the class only saves the parent's reset
 * phases, once, in class_init.
 *
 * Only read_with_attrs/write_with_attrs are installed (read/write stay
 * NULL), so every callback sees the MemTxAttrs and can fail with a
 * MemTxResult.  valid.accepts is not installed: it is reachable without
 * the BQL (address_space_access_valid()) and is deferred (U225).  The
 * re-entrancy guard of the memory core stays enabled and lockless I/O
 * is never enabled, so every callback runs with the BQL held.
 *
 * Lifecycle (python-peripheral-api.md section 4):
 * - bind, before realize: the callback table and the binding handle.
 * - realize: refused when unbound, released, or the regions are
 *   initialized already (a direct Device("pyqemu-peripheral"), or a
 *   realize after an unrealize, U232c); initializes and registers the
 *   regions, then calls ops->realize.  If that fails, QEMU calls no
 *   unrealize: realize_ok stays false, the regions stay initialized (so
 *   the device is never realized again) and the binding is released by
 *   pyqemu_peripheral_unbind() or at finalize.
 * - reset: resettable hold chained after the parent's; calls ops->reset
 *   only while realize_ok.  The hold phase may drive the IRQ outputs
 *   (docs/devel/reset.rst): the wrapper commits the levels the Python
 *   reset set when the callback returns.  The exit phase drives every
 *   output again at its committed level (U388): a receiver that forgot
 *   its input levels in its own reset sees them again.
 * - unrealize (also after a failure later in device_set_realized()):
 *   stop dispatching, unmap the regions, ops->unrealize if realize had
 *   succeeded, release the binding once.
 * - close: qemu_cleanup() neither unrealizes nor finalizes devices, so
 *   Machine.close() retires every peripheral first
 *   (pyqemu_peripheral_close_all(), U229).
 * - finalize: frees the region array and releases a binding still held;
 *   it may run on the RCU thread (U228), so ops->release copes with that
 *   and never waits for the GIL there (U240).
 * IRQ outputs (U217, D44, amending U230 option B): bind gives their
 * count; realize registers them with sysbus_init_irq() after the MMIO
 * regions, so they are Device.irq_out[0..n-1].  Python never calls QEMU:
 * a callback sets pure-Python levels, and the Cython trampoline commits
 * the changed ones with pyqemu_peripheral_set_irq() under the BQL once
 * the callback returned.  The committed level of each line is kept
 * here, so a callback's commit reaches qemu_set_irq() only for a change;
 * the reset exit phase (pp_reset_exit(), U388) drives every line again
 * at its committed level, changed or not.
 * GPIO inputs (U300, D44): bind gives their count; realize registers
 * them with qdev_init_gpio_in() after the outputs, so they are
 * Device.gpio_in(0..n-1).  The handler keeps the last level of each
 * input and calls ops->gpio_in only on a change, with the BQL held and
 * only while realize_ok: a retired peripheral is not called.  It runs
 * inside the driver's qemu_set_irq(), which may be the IRQ commit of
 * another (or the same) Python peripheral; that commit runs with the
 * GIL released, so the callback takes it itself.  The inputs stay
 * allocated until device_finalize(): Device.destroy refuses a device
 * whose input a connected output still references.
 * Synchronous proxy regions (D71, pyqemu-peripheral.h): a region bound
 * with sync_proxy gets pp_sync_read/pp_sync_write instead, which post
 * the access to the device's sync slot and wait, with the BQL released,
 * on its condition until a server thread completes it (mpqemu-style:
 * hw/remote/mpqemu-link.c).  The slot's mutex and condition live from
 * instance_init to finalize; the retirement closes the slot first.
 * The timer (U386, pyqemu-peripheral.h): one QEMUTimer on
 * QEMU_CLOCK_VIRTUAL embedded in the device, initialized by realize and
 * armed only by the wrapper's commit (pyqemu_peripheral_timer_mod()),
 * never by Python itself; pp_timer_cb() calls ops->timer with the BQL
 * held, only while realize_ok, never nested.  Every reset cancels it
 * before ops->reset except the machine-ready one (U392: a timer armed
 * or requested before it survives it), and the retirement and finalize
 * cancel it, so no expiry reaches a retired or finalized device.
 * Clocks (U393, pyqemu-peripheral.h): pyqemu_peripheral_bind_clocks()
 * creates qdev clock inputs and outputs before realize; an input's
 * ClockUpdate reaches ops->clock_in through pp_clock_in_cb() (BQL held,
 * only while realize_ok), an output is driven only by the wrapper's
 * commit (pyqemu_peripheral_set_clock()), never by Python itself.  The
 * clocks are QOM children of the device, released by qdev with it; the
 * inputs' callback opaques are embedded in the device, so they outlive
 * the clocks.
 * The vmsd is unmigratable, so savevm and migration fail instead of
 * silently skipping the Python state (U227); the type is not
 * hotpluggable (U232b).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/main-loop.h"
#include "qemu/coroutine.h"
#include "qemu/thread.h"
#include "qemu/timer.h"
#include "qom/object.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/resettable.h"
#include "hw/core/sysbus.h"
#include "exec/memop.h"
#include "migration/vmstate.h"
#include "migration/savevm.h"
#include "system/iothread.h"
#include "system/memory.h"
#include "pyqemu-peripheral.h"

OBJECT_DECLARE_TYPE(PyqemuPeripheral, PyqemuPeripheralClass, PYQEMU_PERIPHERAL)

#define PP_MEMTX_BITS (MEMTX_ERROR | MEMTX_DECODE_ERROR | MEMTX_ACCESS_ERROR)

typedef struct PyqemuRegion {
    MemoryRegion mr;
    /* per-region copy: memory_region_init_io() keeps the pointer */
    MemoryRegionOps ops;
    PyqemuPeripheral *owner;
    char *name;
    uint64_t size;
    unsigned index;
    /* D71: a synchronous proxy region (pp_sync_read/pp_sync_write) */
    bool sync_proxy;
} PyqemuRegion;

/* U393: the opaque of input clock @n's callback */
typedef struct PyqemuClockIn {
    PyqemuPeripheral *owner;
    Clock *clk;
    unsigned index;
} PyqemuClockIn;

struct PyqemuPeripheralClass {
    SysBusDeviceClass parent_class;

    /* set once in class_init */
    ResettablePhases parent_phases;
};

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
    /* ops->realize succeeded, not retired since: callbacks are reached */
    bool realize_ok;
    /* ops->release() ran */
    bool released;
    /* the IRQ outputs (sysbus "sysbus-irq[n]") and their committed levels */
    qemu_irq *irqs;
    bool *irq_level;
    unsigned nirqs;
    /* sysbus_init_irq() ran for every output (realize) */
    bool irqs_init;
    /* the GPIO inputs (qdev "unnamed-gpio-in[n]") and their last levels */
    bool *gpio_level;
    unsigned ngpio_in;
    /* qdev_init_gpio_in() ran (realize) */
    bool gpio_init;
    /*
     * D71: the sync slot (pyqemu-peripheral.h).  sync_lock guards every
     * sync_* field below; it is a leaf lock.  nsync is the number of
     * sync_proxy regions (set by bind).
     */
    unsigned nsync;
    QemuMutex sync_lock;
    QemuCond sync_cond;
    /* a server is attached (sync_open() until sync_close()/retire) */
    bool sync_serving;
    /* retired: sync_open() is refused for good */
    bool sync_retired;
    /* an accessor owns the slot (posted, taken or done) */
    bool sync_busy;
    /* the request waits for sync_take() */
    bool sync_posted;
    /* the server completed the request */
    bool sync_done;
    uint64_t sync_seq;
    /* bumped by every sync_open() */
    uint64_t sync_epoch;
    PyqemuSyncRequest sync_req;
    MemTxResult sync_result;
    uint64_t sync_value;
    PyqemuSyncStats sync_stats;
    /*
     * U386: the timer, initialized by realize (timer_init); timer_busy
     * while ops->timer runs; the expiries that reached it and the ones
     * dropped.  BQL.
     */
    QEMUTimer timer;
    bool timer_init;
    bool timer_busy;
    uint64_t timer_fired;
    uint64_t timer_dropped;
    /*
     * U392: the first reset once the machine is ready (the machine-ready
     * reset) ran; until then a reset keeps the timer.  BQL.
     */
    bool timer_ready_reset;
    /* U393: the clocks (pyqemu_peripheral_bind_clocks()); BQL */
    /*
     * Embedded, not allocated: an input's callback opaque must live as
     * long as the clock, which device_finalize() releases after
     * instance_finalize; the device memory outlives both.
     */
    PyqemuClockIn clk_in[PYQEMU_PERIPHERAL_MAX_CLOCKS];
    unsigned nclk_in;
    Clock *clk_out[PYQEMU_PERIPHERAL_MAX_CLOCKS];
    unsigned nclk_out;
    bool clocks_bound;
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

/*
 * D71: one access of a sync_proxy region, on the accessing thread with
 * the BQL held on entry and on return; see pyqemu-peripheral.h.  The
 * attributes are not forwarded (the link carries none, D72).
 */
static MemTxResult pp_sync_access(PyqemuRegion *r, hwaddr addr,
                                  uint64_t *data, unsigned size,
                                  bool is_write)
{
    PyqemuPeripheral *p = r->owner;
    uint64_t mask = MAKE_64BIT_MASK(0, size * 8);
    uint64_t epoch;
    MemTxResult res;

    if (!bql_locked()) {
        return MEMTX_ACCESS_ERROR;
    }
    if (!pp_access_ok(r, addr, size)) {
        return MEMTX_DECODE_ERROR;
    }
    /*
     * The BQL may be released here only on a thread that took it
     * outside a coroutine and an iothread (the mpqemu rule), and only
     * if the thread holds nothing the server needs (the GIL: may_block
     * asks the wrapper, without calling Python).  Else refuse at once.
     */
    if (qemu_in_coroutine() || qemu_in_iothread() ||
        (p->ops->may_block && !p->ops->may_block(p->cb_opaque))) {
        qemu_mutex_lock(&p->sync_lock);
        p->sync_stats.refused++;
        qemu_mutex_unlock(&p->sync_lock);
        return MEMTX_ACCESS_ERROR;
    }

    bql_unlock();
    qemu_mutex_lock(&p->sync_lock);
    p->sync_stats.waiters++;
    /* one request at a time: wait for the slot */
    while (p->sync_serving && p->sync_busy) {
        qemu_cond_wait(&p->sync_cond, &p->sync_lock);
    }
    if (!p->sync_serving) {
        p->sync_stats.failed++;
        res = MEMTX_ERROR;
    } else {
        p->sync_busy = true;
        p->sync_posted = true;
        p->sync_done = false;
        epoch = p->sync_epoch;
        p->sync_req = (PyqemuSyncRequest) {
            .epoch = epoch,
            .seq = ++p->sync_seq,
            .region = r->index,
            .addr = addr,
            .size = size,
            .is_write = is_write,
            .data = is_write ? (*data & mask) : 0,
        };
        p->sync_stats.posted++;
        qemu_cond_broadcast(&p->sync_cond);
        /*
         * The server's sync_complete() or a close wakes this; a close
         * followed by a new open before this thread runs again is a new
         * epoch, whose server never sees this request: fail it too.
         */
        while (p->sync_serving && p->sync_epoch == epoch &&
               !p->sync_done) {
            qemu_cond_wait(&p->sync_cond, &p->sync_lock);
        }
        if (p->sync_done) {
            res = p->sync_result;
            if (!is_write && res == MEMTX_OK) {
                *data = p->sync_value & mask;
            }
            p->sync_stats.completed++;
        } else {
            /* closed before the answer: a late one is stale */
            res = MEMTX_ERROR;
            p->sync_stats.failed++;
        }
        p->sync_busy = false;
        p->sync_posted = false;
        p->sync_done = false;
        qemu_cond_broadcast(&p->sync_cond);
    }
    p->sync_stats.waiters--;
    qemu_mutex_unlock(&p->sync_lock);
    bql_lock();
    return res;
}

static MemTxResult pp_sync_read(void *opaque, hwaddr addr, uint64_t *data,
                                unsigned size, MemTxAttrs attrs)
{
    *data = 0;
    return pp_sync_access(opaque, addr, data, size, false);
}

static MemTxResult pp_sync_write(void *opaque, hwaddr addr, uint64_t data,
                                 unsigned size, MemTxAttrs attrs)
{
    return pp_sync_access(opaque, addr, &data, size, true);
}

/* D71: detach the server and wake every waiter; @retire for good */
static void pp_sync_shut(PyqemuPeripheral *p, bool retire)
{
    qemu_mutex_lock(&p->sync_lock);
    p->sync_serving = false;
    if (retire) {
        p->sync_retired = true;
    }
    qemu_cond_broadcast(&p->sync_cond);
    qemu_mutex_unlock(&p->sync_lock);
}

static PyqemuPeripheral *pp_cast(DeviceState *dev)
{
    if (!object_dynamic_cast(OBJECT(dev), TYPE_PYQEMU_PERIPHERAL)) {
        return NULL;
    }
    return PYQEMU_PERIPHERAL(dev);
}

bool pyqemu_peripheral_sync_open(DeviceState *dev, uint64_t *epoch,
                                 Error **errp)
{
    PyqemuPeripheral *p = pp_cast(dev);
    const char *why = NULL;

    assert(bql_locked());
    if (!p) {
        error_setg(errp, "%s is not a " TYPE_PYQEMU_PERIPHERAL,
                   object_get_typename(OBJECT(dev)));
        return false;
    }
    if (!p->nsync) {
        error_setg(errp, "the peripheral has no synchronous proxy region");
        return false;
    }
    qemu_mutex_lock(&p->sync_lock);
    if (!p->realize_ok || p->sync_retired) {
        why = "the peripheral is not realized or was retired";
    } else if (p->sync_serving) {
        why = "a server is attached already";
    } else if (p->sync_busy) {
        why = "an access of the previous server still owns the slot";
    } else {
        p->sync_serving = true;
        *epoch = ++p->sync_epoch;
        qemu_cond_broadcast(&p->sync_cond);
    }
    qemu_mutex_unlock(&p->sync_lock);
    if (why) {
        error_setg(errp, "%s", why);
        return false;
    }
    return true;
}

void pyqemu_peripheral_sync_close(DeviceState *dev)
{
    PyqemuPeripheral *p = pp_cast(dev);

    if (p) {
        pp_sync_shut(p, false);
    }
}

bool pyqemu_peripheral_sync_take(DeviceState *dev, uint64_t epoch,
                                 PyqemuSyncRequest *req)
{
    PyqemuPeripheral *p = pp_cast(dev);
    bool ok;

    if (!p) {
        return false;
    }
    qemu_mutex_lock(&p->sync_lock);
    while (p->sync_serving && p->sync_epoch == epoch && !p->sync_posted) {
        qemu_cond_wait(&p->sync_cond, &p->sync_lock);
    }
    ok = p->sync_serving && p->sync_epoch == epoch;
    if (ok) {
        *req = p->sync_req;
        p->sync_posted = false;
    }
    qemu_mutex_unlock(&p->sync_lock);
    return ok;
}

bool pyqemu_peripheral_sync_complete(DeviceState *dev, uint64_t seq,
                                     MemTxResult result, uint64_t data)
{
    PyqemuPeripheral *p = pp_cast(dev);
    bool ok;

    if (!p) {
        return false;
    }
    qemu_mutex_lock(&p->sync_lock);
    /*
     * Refused once closed even if the woken accessor has not freed the
     * slot yet (it fails the access then), and for a previous epoch.
     */
    ok = p->sync_serving && p->sync_busy && !p->sync_posted &&
         !p->sync_done && p->sync_req.seq == seq &&
         p->sync_req.epoch == p->sync_epoch;
    if (ok) {
        p->sync_result = pp_result(result);
        p->sync_value = data & MAKE_64BIT_MASK(0, p->sync_req.size * 8);
        p->sync_done = true;
        qemu_cond_broadcast(&p->sync_cond);
    } else {
        p->sync_stats.stale++;
    }
    qemu_mutex_unlock(&p->sync_lock);
    return ok;
}

bool pyqemu_peripheral_sync_stats(DeviceState *dev, PyqemuSyncStats *out)
{
    PyqemuPeripheral *p = pp_cast(dev);

    if (!p) {
        return false;
    }
    qemu_mutex_lock(&p->sync_lock);
    *out = p->sync_stats;
    out->serving = p->sync_serving;
    out->epoch = p->sync_epoch;
    qemu_mutex_unlock(&p->sync_lock);
    return true;
}

/* U386: cancel the timer of @p, if realize initialized it */
static void pp_timer_stop(PyqemuPeripheral *p)
{
    if (p->timer_init) {
        timer_del(&p->timer);
    }
}

/*
 * U386: the expiry of the timer.  Timer lists run their callbacks with
 * the BQL held (the main loop; a vCPU thread under icount); without it,
 * or nested inside a running ops->timer, the expiry is dropped and
 * counted rather than run.  ops->timer may re-arm the timer (the
 * wrapper's commit calls pyqemu_peripheral_timer_mod()), which is
 * allowed from inside its own callback.
 */
static void pp_timer_cb(void *opaque)
{
    PyqemuPeripheral *p = opaque;

    if (!p->bound || !p->realize_ok || p->released || !p->ops->timer) {
        return;
    }
    if (!bql_locked() || p->timer_busy) {
        p->timer_dropped++;
        return;
    }
    p->timer_busy = true;
    p->timer_fired++;
    p->ops->timer(p->cb_opaque);
    p->timer_busy = false;
}

bool pyqemu_peripheral_timer_mod(DeviceState *dev, int64_t expire_ns)
{
    PyqemuPeripheral *p = pp_cast(dev);

    assert(bql_locked());
    if (!p || expire_ns < 0 || !p->timer_init || !p->bound ||
        !p->realize_ok || p->released || !p->ops->timer) {
        return false;
    }
    timer_mod_ns(&p->timer, expire_ns);
    return true;
}

bool pyqemu_peripheral_timer_del(DeviceState *dev)
{
    PyqemuPeripheral *p = pp_cast(dev);

    assert(bql_locked());
    if (!p) {
        return false;
    }
    pp_timer_stop(p);
    return true;
}

bool pyqemu_peripheral_timer_info(DeviceState *dev, int64_t *deadline_ns,
                                  uint64_t *fired, uint64_t *dropped)
{
    PyqemuPeripheral *p = pp_cast(dev);

    assert(bql_locked());
    if (!p) {
        return false;
    }
    *deadline_ns = p->timer_init && timer_pending(&p->timer) ?
                   (int64_t)timer_expire_time_ns(&p->timer) : -1;
    *fired = p->timer_fired;
    *dropped = p->timer_dropped;
    return true;
}

/*
 * U393: the ClockUpdate of input clock @opaque.  Reached from the
 * clock_propagate() of its source, with the BQL held (clocks are
 * updated under it, docs/devel/clocks.rst); dropped without it and
 * while the peripheral is not ready (the wrapper reads the current
 * frequency before realize and every reset instead).
 */
static void pp_clock_in_cb(void *opaque, ClockEvent event)
{
    PyqemuClockIn *c = opaque;
    PyqemuPeripheral *p = c->owner;

    if (!(event & ClockUpdate) || !bql_locked()) {
        return;
    }
    if (!p->bound || !p->realize_ok || p->released || !p->ops->clock_in) {
        return;
    }
    p->ops->clock_in(p->cb_opaque, c->index, clock_get_hz(c->clk));
}

static bool pp_clock_name_ok(PyqemuPeripheral *p, const char *name,
                             const char *const *in_names, unsigned nin,
                             const char *const *out_names, unsigned nout,
                             unsigned self, Error **errp)
{
    unsigned i;

    if (!name || !*name || strchr(name, '/') || strchr(name, '[')) {
        error_setg(errp, "clock %u: a clock needs a plain name", self);
        return false;
    }
    if (object_property_find(OBJECT(p), name)) {
        error_setg(errp, "clock %s: the device has a property of that name",
                   name);
        return false;
    }
    for (i = 0; i < p->nregions; i++) {
        if (!strcmp(p->regions[i].name, name)) {
            error_setg(errp, "clock %s: a region has that name", name);
            return false;
        }
    }
    for (i = 0; i < nin + nout; i++) {
        const char *other = i < nin ? in_names[i] : out_names[i - nin];

        if (i != self && other && !strcmp(other, name)) {
            error_setg(errp, "clock %s: the name is used twice", name);
            return false;
        }
    }
    return true;
}

bool pyqemu_peripheral_bind_clocks(DeviceState *dev,
                                   const char *const *in_names, unsigned nin,
                                   const char *const *out_names,
                                   unsigned nout, Error **errp)
{
    PyqemuPeripheral *p = pp_cast(dev);
    unsigned i;

    assert(bql_locked());
    if (!p) {
        error_setg(errp, "%s is not a " TYPE_PYQEMU_PERIPHERAL,
                   object_get_typename(OBJECT(dev)));
        return false;
    }
    if (!p->bound || p->released || dev->realized || p->regions_init ||
        p->clocks_bound) {
        error_setg(errp, "the clocks are bound once, after the peripheral "
                   "and before its realize");
        return false;
    }
    if (nin > PYQEMU_PERIPHERAL_MAX_CLOCKS ||
        nout > PYQEMU_PERIPHERAL_MAX_CLOCKS ||
        (nin && !in_names) || (nout && !out_names)) {
        error_setg(errp, "at most %d clock inputs and %d clock outputs",
                   PYQEMU_PERIPHERAL_MAX_CLOCKS,
                   PYQEMU_PERIPHERAL_MAX_CLOCKS);
        return false;
    }
    if (nin && !p->ops->clock_in) {
        error_setg(errp, "clock inputs need a clock_in callback");
        return false;
    }
    for (i = 0; i < nin + nout; i++) {
        const char *name = i < nin ? in_names[i] : out_names[i - nin];

        if (!pp_clock_name_ok(p, name, in_names, nin, out_names, nout, i,
                              errp)) {
            return false;
        }
    }
    p->nclk_in = nin;
    for (i = 0; i < nin; i++) {
        p->clk_in[i].owner = p;
        p->clk_in[i].index = i;
        p->clk_in[i].clk = qdev_init_clock_in(dev, in_names[i],
                                              pp_clock_in_cb, &p->clk_in[i],
                                              ClockUpdate);
    }
    p->nclk_out = nout;
    for (i = 0; i < nout; i++) {
        p->clk_out[i] = qdev_init_clock_out(dev, out_names[i]);
    }
    p->clocks_bound = true;
    return true;
}

bool pyqemu_peripheral_set_clock(DeviceState *dev, unsigned n, uint32_t hz)
{
    PyqemuPeripheral *p = pp_cast(dev);

    assert(bql_locked());
    /*
     * Not before realize: device_set_realized() gives the clocks their
     * canonical path, which clock_set()'s trace prints.
     */
    if (!p || !p->bound || p->released || !p->regions_init ||
        n >= p->nclk_out) {
        return false;
    }
    /* only a change propagates (clock_update() compares the period) */
    clock_update_hz(p->clk_out[n], hz);
    return true;
}

bool pyqemu_peripheral_clock_in_hz(DeviceState *dev, unsigned n,
                                   uint64_t *hz)
{
    PyqemuPeripheral *p = pp_cast(dev);

    assert(bql_locked());
    if (!p || n >= p->nclk_in) {
        return false;
    }
    *hz = clock_get_hz(p->clk_in[n].clk);
    return true;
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
                            unsigned n, unsigned nirqs, unsigned ngpio_in,
                            Error **errp)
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
    if (!ops || !ops->read || !ops->write || !ops->realize || !ops->reset ||
        !ops->unrealize || !ops->release || !opaque) {
        error_setg(errp, "incomplete peripheral callback table");
        return false;
    }
    if (n > QDEV_MAX_MMIO || (n && !specs)) {
        error_setg(errp, "at most %d MMIO regions", QDEV_MAX_MMIO);
        return false;
    }
    if (nirqs > PYQEMU_PERIPHERAL_MAX_IRQS) {
        error_setg(errp, "at most %d IRQ outputs", PYQEMU_PERIPHERAL_MAX_IRQS);
        return false;
    }
    if (ngpio_in > PYQEMU_PERIPHERAL_MAX_GPIO_INPUTS) {
        error_setg(errp, "at most %d GPIO inputs",
                   PYQEMU_PERIPHERAL_MAX_GPIO_INPUTS);
        return false;
    }
    if (ngpio_in && !ops->gpio_in) {
        error_setg(errp, "GPIO inputs need a gpio_in callback");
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
        r->sync_proxy = s->sync_proxy;
        r->ops.read_with_attrs = s->sync_proxy ? pp_sync_read : pp_read;
        r->ops.write_with_attrs = s->sync_proxy ? pp_sync_write : pp_write;
        r->ops.endianness = s->endianness;
        r->ops.valid.min_access_size = s->valid_min;
        r->ops.valid.max_access_size = s->valid_max;
        r->ops.valid.unaligned = s->valid_unaligned;
        r->ops.impl.min_access_size = s->impl_min;
        r->ops.impl.max_access_size = s->impl_max;
        r->ops.impl.unaligned = s->impl_unaligned;
    }
    p->nregions = n;
    p->nsync = 0;
    for (i = 0; i < n; i++) {
        p->nsync += specs[i].sync_proxy;
    }
    p->irqs = g_new0(qemu_irq, nirqs);
    p->irq_level = g_new0(bool, nirqs);
    p->nirqs = nirqs;
    p->gpio_level = g_new0(bool, ngpio_in);
    p->ngpio_in = ngpio_in;
    p->ops = ops;
    p->cb_opaque = opaque;
    p->bound = true;
    return true;
}

/*
 * Release the binding of @p, once: ops->unrealize first when
 * @unrealize (realize had succeeded), then ops->release.  The caller
 * cleared realize_ok, so no callback is reached any more.  Idempotent,
 * and re-entrant: released is set and the opaque taken before any
 * callback runs, so a release reached from inside ops->unrealize is a
 * no-op and ops->release runs exactly once, here.
 */
static void pp_release(PyqemuPeripheral *p, bool unrealize)
{
    const PyqemuPeripheralOps *ops = p->ops;
    void *opaque = p->cb_opaque;

    assert(!p->realize_ok);
    if (!p->bound || p->released) {
        return;
    }
    p->released = true;
    p->cb_opaque = NULL;
    if (unrealize) {
        ops->unrealize(opaque);
    }
    ops->release(opaque);
}

/* Stop the callbacks of @p, unrealize it if it was ready, release it. */
static void pp_retire(PyqemuPeripheral *p)
{
    bool was_ready = p->realize_ok;

    p->realize_ok = false;
    pp_sync_shut(p, true);
    pp_timer_stop(p);
    pp_release(p, was_ready);
}

bool pyqemu_peripheral_unbind(DeviceState *dev, Error **errp)
{
    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(dev), TYPE_PYQEMU_PERIPHERAL)) {
        error_setg(errp, "%s is not a " TYPE_PYQEMU_PERIPHERAL,
                   object_get_typename(OBJECT(dev)));
        return false;
    }
    if (dev->realized) {
        error_setg(errp, "the peripheral is realized; its unrealize "
                   "releases the binding");
        return false;
    }
    /*
     * Not realized: never realized, its realize failed (realize_ok is
     * false then), or unrealized already, which released the binding
     * (released is set, nothing is left to do).
     */
    pp_retire(PYQEMU_PERIPHERAL(dev));
    return true;
}

/* Collect a referenced pointer to every peripheral; no callback runs. */
static int pp_collect_one(Object *obj, void *opaque)
{
    GPtrArray *found = opaque;

    if (object_dynamic_cast(obj, TYPE_PYQEMU_PERIPHERAL)) {
        g_ptr_array_add(found, object_ref(obj));
    }
    return 0;
}

unsigned pyqemu_peripheral_close_all(void)
{
    g_autoptr(GPtrArray) found = g_ptr_array_new();
    unsigned count = 0;
    guint i;

    assert(bql_locked());
    /*
     * Two passes: the walk calls no Python, so the tree cannot change
     * under it; the callbacks then run on the snapshot, where a Python
     * finalizer that changes the tree cannot break the iteration, and
     * the references keep each peripheral alive until it is retired.
     */
    object_child_foreach_recursive(object_get_root(), pp_collect_one, found);
    for (i = 0; i < found->len; i++) {
        PyqemuPeripheral *p = PYQEMU_PERIPHERAL(g_ptr_array_index(found, i));

        if (p->bound && !p->released) {
            count++;
        }
        pp_retire(p);
        object_unref(OBJECT(p));
    }
    return count;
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
                                const PyqemuMemAttrs *attrs,
                                uint64_t *data, MemTxResult *result,
                                bool without_bql, Error **errp)
{
    MemTxAttrs ma = pyqemu_mem_attrs(attrs);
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
    /*
     * Test only (U239): the access runs on this thread without the BQL,
     * as an access from a thread that does not hold it would; pp_read()
     * and pp_write() refuse it without calling Python.  The caller has
     * released the GIL (the lock order is BQL, then GIL), and holds a
     * reference on @dev, so the device outlives the unlocked window.
     */
    if (without_bql) {
        bql_unlock();
    }
    if (is_write) {
        *result = memory_region_dispatch_write(mr, addr, *data,
                                               size_memop(size), ma);
    } else {
        *result = memory_region_dispatch_read(mr, addr, data,
                                              size_memop(size), ma);
    }
    if (without_bql) {
        bql_lock();
    }
    return true;
}

/*
 * The qemu_irq handler of GPIO input @n (U300): the opaque is the
 * device.  An edge reaches ops->gpio_in with the BQL held (D4: never
 * without; an edge driven without it is dropped and not recorded) and
 * only while the peripheral is ready; a level driven while it is not
 * is recorded, so no stale edge reaches it later.
 */
static void pp_gpio_in(void *opaque, int n, int level)
{
    PyqemuPeripheral *p = opaque;
    bool l = level != 0;

    if (!bql_locked() || n < 0 || (unsigned)n >= p->ngpio_in) {
        return;
    }
    if (p->gpio_level[n] == l) {
        return;
    }
    p->gpio_level[n] = l;
    if (!p->bound || !p->realize_ok || p->released) {
        return;
    }
    p->ops->gpio_in(p->cb_opaque, n, l);
}

static void pp_realize(DeviceState *dev, Error **errp)
{
    PyqemuPeripheral *p = PYQEMU_PERIPHERAL(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
    Error *local_err = NULL;
    unsigned i;

    assert(bql_locked());
    if (!p->bound) {
        error_setg(errp, "no Python peripheral is bound to this "
                   TYPE_PYQEMU_PERIPHERAL " (use Machine.add_peripheral())");
        return;
    }
    if (p->released) {
        error_setg(errp, "the Python peripheral of this "
                   TYPE_PYQEMU_PERIPHERAL " was released (unrealized, "
                   "unbound or closed); it is not realized again");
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
        /*
         * D71: a sync access releases the BQL while it waits; the
         * per-device guard would stay engaged meanwhile and refuse
         * every other region of the device.  The sync slot serializes
         * the proxy's own accesses instead.
         */
        if (r->sync_proxy) {
            r->mr.disable_reentrancy_guard = true;
        }
        sysbus_init_mmio(sbd, &r->mr);
    }
    p->regions_init = true;
    /* the outputs come after the regions, once (regions_init guards) */
    for (i = 0; i < p->nirqs; i++) {
        sysbus_init_irq(sbd, &p->irqs[i]);
    }
    p->irqs_init = true;
    if (p->ngpio_in) {
        qdev_init_gpio_in(dev, pp_gpio_in, p->ngpio_in);
    }
    p->gpio_init = true;
    /* U386: initialized only; armed by pyqemu_peripheral_timer_mod() */
    timer_init_ns(&p->timer, QEMU_CLOCK_VIRTUAL, pp_timer_cb, p);
    p->timer_init = true;
    /*
     * No unrealize follows a failure here (hw/core/qdev.c): realize_ok
     * stays false, so nothing reaches the peripheral, and the regions
     * stay initialized, so the device is not realized again.
     */
    if (!p->ops->realize(p->cb_opaque, &local_err)) {
        if (!local_err) {
            error_setg(&local_err, "the Python peripheral's realize failed");
        }
        error_propagate(errp, local_err);
        return;
    }
    p->realize_ok = true;
}

static void pp_unrealize(DeviceState *dev)
{
    PyqemuPeripheral *p = PYQEMU_PERIPHERAL(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
    bool was_ready = p->realize_ok;
    unsigned i;

    assert(bql_locked());
    /* from here on every access is a decode error, without Python */
    p->realize_ok = false;
    /* D71: no access waits for a server any more */
    pp_sync_shut(p, true);
    /* U386: no expiry after this */
    pp_timer_stop(p);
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
    pp_release(p, was_ready);
}

/* enum ResetType to PYQEMU_RESET_*: an unknown type is cold */
static unsigned pp_reset_kind(ResetType type)
{
    switch (type) {
    case RESET_TYPE_SNAPSHOT_LOAD:
        return PYQEMU_RESET_SNAPSHOT_LOAD;
    case RESET_TYPE_WAKEUP:
        return PYQEMU_RESET_WAKEUP;
    case RESET_TYPE_S390_CPU_INITIAL:
        return PYQEMU_RESET_S390_CPU_INITIAL;
    case RESET_TYPE_S390_CPU_NORMAL:
        return PYQEMU_RESET_S390_CPU_NORMAL;
    case RESET_TYPE_COLD:
    default:
        return PYQEMU_RESET_COLD;
    }
}

static void pp_reset_hold(Object *obj, ResetType type)
{
    PyqemuPeripheralClass *ppc = PYQEMU_PERIPHERAL_GET_CLASS(obj);
    PyqemuPeripheral *p = PYQEMU_PERIPHERAL(obj);
    bool keep_timer;

    if (ppc->parent_phases.hold) {
        ppc->parent_phases.hold(obj, type);
    }
    /* reset needs the BQL (docs/devel/reset.rst); D4: no Python without */
    if (!bql_locked() || !p->realize_ok || !p->bound || p->released) {
        return;
    }
    /*
     * U386: a reset cancels the timer; the reset callback may re-arm.
     * U392: except the machine-ready reset, the first one once the
     * machine is ready (qdev_machine_creation_done()'s system reset: a
     * peripheral is realized in the construction hook only, so before
     * it): a timer armed before it, and the request the wrapper has not
     * committed yet (made in realize or the hook), survive it, unless
     * the reset callback cancels or moves them.  A reset before it (a
     * Device.reset in the hook) or after it cancels as before.
     */
    keep_timer = !p->timer_ready_reset && phase_check(PHASE_MACHINE_READY);
    if (keep_timer) {
        p->timer_ready_reset = true;
    } else {
        pp_timer_stop(p);
    }
    p->ops->reset(p->cb_opaque, pp_reset_kind(type), keep_timer);
}

/*
 * U388: drive every IRQ output again at its committed level, changed or
 * not.  The hold commit only reaches qemu_set_irq() for a level the
 * reset callback changed, but the input a line drives may forget its
 * level in its own reset (the GIC clears its irq_state), so a level held
 * across the reset (a pending backup-domain RTC/TAMP flag) or set in the
 * hold phase before the receiver's own hold would be lost.  The exit
 * phase runs after every hold phase of the reset group; the receivers
 * (C devices, or Python peripherals, whose inputs filter repeats) see
 * the current level once more.  qemu_set_irq() may run another
 * peripheral's gpio_input(), which may commit this device's levels, so
 * each level is read when it is driven.
 */
static void pp_reset_exit(Object *obj, ResetType type)
{
    PyqemuPeripheralClass *ppc = PYQEMU_PERIPHERAL_GET_CLASS(obj);
    PyqemuPeripheral *p = PYQEMU_PERIPHERAL(obj);
    unsigned i;

    if (ppc->parent_phases.exit) {
        ppc->parent_phases.exit(obj, type);
    }
    if (!bql_locked() || !p->irqs_init) {
        return;
    }
    for (i = 0; i < p->nirqs && p->realize_ok; i++) {
        qemu_set_irq(p->irqs[i], p->irq_level[i]);
    }
}

bool pyqemu_peripheral_reset(DeviceState *dev, int type, Error **errp)
{
    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(dev), TYPE_PYQEMU_PERIPHERAL)) {
        error_setg(errp, "%s is not a " TYPE_PYQEMU_PERIPHERAL,
                   object_get_typename(OBJECT(dev)));
        return false;
    }
    if (!dev->realized) {
        error_setg(errp, "the peripheral is not realized");
        return false;
    }
    resettable_reset(OBJECT(dev), (ResetType)type);
    return true;
}

bool pyqemu_peripheral_set_irq(DeviceState *dev, unsigned n, bool level)
{
    PyqemuPeripheral *p;

    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(dev), TYPE_PYQEMU_PERIPHERAL)) {
        return false;
    }
    p = PYQEMU_PERIPHERAL(dev);
    if (!p->irqs_init || n >= p->nirqs) {
        return false;
    }
    if (p->irq_level[n] != level) {
        p->irq_level[n] = level;
        /* only calls the handler of the connected input, if any */
        qemu_set_irq(p->irqs[n], level);
    }
    return true;
}

int pyqemu_peripheral_irq_level(DeviceState *dev, unsigned n)
{
    PyqemuPeripheral *p;

    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(dev), TYPE_PYQEMU_PERIPHERAL)) {
        return -1;
    }
    p = PYQEMU_PERIPHERAL(dev);
    if (!p->irqs_init || n >= p->nirqs) {
        return -1;
    }
    return p->irq_level[n];
}

int pyqemu_peripheral_gpio_in_level(DeviceState *dev, unsigned n)
{
    PyqemuPeripheral *p;

    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(dev), TYPE_PYQEMU_PERIPHERAL)) {
        return -1;
    }
    p = PYQEMU_PERIPHERAL(dev);
    if (!p->gpio_init || n >= p->ngpio_in) {
        return -1;
    }
    return p->gpio_level[n];
}

bool pyqemu_peripheral_savevm_blocked(Error **errp)
{
    assert(bql_locked());
    return qemu_savevm_state_blocked(errp);
}

static void pp_instance_init(Object *obj)
{
    PyqemuPeripheral *p = PYQEMU_PERIPHERAL(obj);

    qemu_mutex_init(&p->sync_lock);
    qemu_cond_init(&p->sync_cond);
}

static void pp_finalize(Object *obj)
{
    PyqemuPeripheral *p = PYQEMU_PERIPHERAL(obj);
    unsigned i;

    /*
     * The regions, QOM children of the device, were finalized before
     * (object_property_del_all()).  A binding still held (a device that
     * was bound but never realized and never unbound) is released here;
     * this may be the RCU thread, with the BQL but not the binding's
     * interpreter state, which ops->release takes itself (U228).
     */
    p->realize_ok = false;
    pp_sync_shut(p, true);
    pp_timer_stop(p);
    pp_release(p, false);
    /*
     * No accessor can be in the slot: it would be inside the dispatch of
     * one of the regions, whose flat view holds a reference on this
     * device; no server either: it holds one too.
     */
    assert(!p->sync_stats.waiters);
    qemu_cond_destroy(&p->sync_cond);
    qemu_mutex_destroy(&p->sync_lock);
    for (i = 0; i < p->nregions; i++) {
        g_free(p->regions[i].name);
    }
    g_free(p->regions);
    p->regions = NULL;
    p->nregions = 0;
    /* the "sysbus-irq[n]" link properties were deleted before this */
    g_free(p->irqs);
    g_free(p->irq_level);
    p->irqs = NULL;
    p->irq_level = NULL;
    p->nirqs = 0;
    p->irqs_init = false;
    /*
     * The input lines themselves are freed by device_finalize(), after
     * this; nothing references them any more (Device.destroy refuses a
     * device whose input is still connected).
     */
    g_free(p->gpio_level);
    p->gpio_level = NULL;
    p->ngpio_in = 0;
    p->gpio_init = false;
    /*
     * U393: the clocks are children of the device, released by qdev;
     * clk_in is embedded, so a late input callback still finds its
     * owner, which is not ready any more (realize_ok is false).
     */
}

/*
 * No Python state is serialized (python-peripheral-api.md, Q7): a device
 * without a vmsd would be skipped silently by savevm and migration, an
 * unmigratable one makes them fail (U227).
 */
static const VMStateDescription pp_vmstate = {
    .name = TYPE_PYQEMU_PERIPHERAL,
    .unmigratable = 1,
};

static void pp_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    ResettableClass *rc = RESETTABLE_CLASS(oc);
    PyqemuPeripheralClass *ppc = PYQEMU_PERIPHERAL_CLASS(oc);

    dc->desc = "MMIO bridge of a Python peripheral (pyqemu)";
    dc->realize = pp_realize;
    dc->unrealize = pp_unrealize;
    dc->vmsd = &pp_vmstate;
    /* construction-time only (U232b): TYPE_DEVICE defaults to true */
    dc->hotpluggable = false;
    /* the generic shim is created through Machine.add_peripheral only */
    dc->user_creatable = false;
    resettable_class_set_parent_phases(rc, NULL, pp_reset_hold,
                                       pp_reset_exit, &ppc->parent_phases);
}

static const TypeInfo pp_info = {
    .name = TYPE_PYQEMU_PERIPHERAL,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(PyqemuPeripheral),
    .instance_init = pp_instance_init,
    .instance_finalize = pp_finalize,
    .class_size = sizeof(PyqemuPeripheralClass),
    .class_init = pp_class_init,
};

static void pp_register_types(void)
{
    type_register_static(&pp_info);
}

type_init(pp_register_types)
