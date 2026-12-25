/*
 * The pyqemu-peripheral device type: the MemoryRegion bridge (U27), the
 * qdev lifecycle (U28), the IRQ outputs (U217, D44), the GPIO inputs
 * (U300) and the virtual-clock timer (U386) of a Python peripheral
 *
 * Fork-only, private to the Python extensions: the type lives in the
 * shared core libpyqemu-core.so next to pyqemu-board.c.  This file has
 * no CPython call: the callback table is implemented by the hand-written
 * Cython wrapper (_qemu.pyx, D11), which owns the Python object's
 * lifetime and converts every Python exception into a C value.  See
 * .agents/knowledge/patterns/python-peripheral-api.md sections 2-4.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef PYQEMU_PERIPHERAL_H
#define PYQEMU_PERIPHERAL_H

#include "qapi/error.h"
#include "exec/hwaddr.h"
#include "exec/memattrs.h"

#define TYPE_PYQEMU_PERIPHERAL "pyqemu-peripheral"

/* The MemTxAttrs of an access, without bitfields, for the callbacks. */
typedef struct PyqemuMemAttrs {
    bool secure;
    unsigned space;
    bool user;
    bool memory;
    bool debug;
    unsigned requester_id;
    unsigned pid;
    unsigned address_type;
    bool unspecified;
} PyqemuMemAttrs;

/*
 * @a as MemTxAttrs, MEMTXATTRS_UNSPECIFIED if NULL.  The caller checked
 * the fields against the bitfields (_qemu.pyx's _board_attrs()).
 */
static inline MemTxAttrs pyqemu_mem_attrs(const PyqemuMemAttrs *a)
{
    MemTxAttrs attrs = MEMTXATTRS_UNSPECIFIED;

    if (a) {
        attrs = (MemTxAttrs) {
            .secure = a->secure,
            .space = a->space,
            .user = a->user,
            .memory = a->memory,
            .debug = a->debug,
            .requester_id = a->requester_id,
            .pid = a->pid,
            .address_type = a->address_type,
            .unspecified = a->unspecified,
        };
    }
    return attrs;
}

/* The reset kinds passed to PyqemuPeripheralOps.reset (enum ResetType). */
#define PYQEMU_RESET_COLD              0
#define PYQEMU_RESET_SNAPSHOT_LOAD     1
#define PYQEMU_RESET_WAKEUP            2
#define PYQEMU_RESET_S390_CPU_INITIAL  3
#define PYQEMU_RESET_S390_CPU_NORMAL   4

/*
 * The callback table of a bound peripheral; @opaque is the binding
 * handle given to pyqemu_peripheral_bind().  Every entry except release
 * runs with the BQL held (the shim refuses without it, and calls none
 * of them without it); none of them may call QEMU.
 *
 * - read/write return a MemTxResult; the shim keeps only the MEMTX_*
 *   bits and masks a read value to @size bytes.  Only called between a
 *   successful realize and the unrealize.
 * - realize is called once, at the end of the device's realize, after
 *   the regions are initialized; false with @errp set fails the
 *   device's realize, and QEMU then calls no unrealize: the callee
 *   leaves its own state rolled back.
 * - reset is called from the resettable hold phase of a realized device
 *   with a PYQEMU_RESET_* kind (an unknown ResetType is COLD); it has
 *   no error channel.  @keep_timer (U392) is true at the machine-ready
 *   reset only, where the shim kept the timer (see
 *   pyqemu_peripheral_timer_mod) and the callee keeps its pending timer
 *   request too; false: the shim cancelled the timer before the call.
 * - unrealize is called once, from the device's unrealize or the
 *   close-time pyqemu_peripheral_close_all(), only if realize
 *   succeeded; no error channel.
 * - release drops the binding, exactly once: from the unrealize (after
 *   the unrealize callback), pyqemu_peripheral_unbind(),
 *   pyqemu_peripheral_close_all(), or the device's instance_finalize.
 *   Finalize can run on the RCU thread with the BQL held and without
 *   the caller's interpreter state (U228): release must take what it
 *   needs itself and be a no-op when it no longer can, and it must not
 *   wait for a lock that a thread waiting for the BQL may hold (the
 *   GIL, U240): a thread that does not hold the GIL defers the drop.
 *
 * - gpio_in (U300, D44) is called when GPIO input @n changes to @level
 *   (an edge: the shim keeps the last level and drops a repeat), from
 *   the qemu_irq handler of the input, so from inside the qemu_set_irq()
 *   of whatever drives it: a C device, or the IRQ commit of another
 *   Python peripheral.  Only between a successful realize and the
 *   retirement; needed only when the peripheral has GPIO inputs.
 *
 * - may_block (D71, optional) is asked, with the BQL held and before
 *   anything is released, whether the accessing thread may wait for a
 *   synchronous proxy access (see PyqemuSyncRequest): false when it
 *   holds a lock the link thread needs (the GIL).  It must not take any
 *   lock itself.  NULL means it may.
 *
 * - timer (U386, optional) is called when the peripheral's one-shot
 *   timer on QEMU_CLOCK_VIRTUAL expires (see pyqemu_peripheral_timer_mod),
 *   from the timer list that runs it (the main loop, or a vCPU thread
 *   under icount), with the BQL held, only between a successful realize
 *   and the retirement, and never nested: a fire while it runs is
 *   dropped and counted.  It may re-arm the timer through the wrapper's
 *   commit after it.  NULL: the timer cannot be armed.
 *
 * - clock_in (U393, optional) is called when clock input @n (see
 *   pyqemu_peripheral_bind_clocks) changed, after the change
 *   (ClockUpdate), with its new frequency in Hz (0: stopped or gated),
 *   from the clock_propagate() of whatever drives it: a C device, a
 *   machine clock, or the clock commit of another Python peripheral.
 *   BQL held; only between a successful realize and the retirement;
 *   needed only when the peripheral has clock inputs.
 *
 * Lock order: the BQL, then the GIL.  read/write/realize/reset/
 * unrealize/gpio_in/timer/clock_in take the GIL under the BQL; a thread
 * that holds the GIL never waits for the BQL while a peripheral
 * callback can run.
 */
typedef struct PyqemuPeripheralOps {
    MemTxResult (*read)(void *opaque, unsigned region, hwaddr addr,
                        unsigned size, const PyqemuMemAttrs *attrs,
                        uint64_t *data);
    MemTxResult (*write)(void *opaque, unsigned region, hwaddr addr,
                         uint64_t data, unsigned size,
                         const PyqemuMemAttrs *attrs);
    bool (*realize)(void *opaque, Error **errp);
    void (*reset)(void *opaque, unsigned kind, bool keep_timer);
    void (*unrealize)(void *opaque);
    void (*release)(void *opaque);
    void (*gpio_in)(void *opaque, unsigned n, bool level);
    bool (*may_block)(void *opaque);
    void (*timer)(void *opaque);
    void (*clock_in)(void *opaque, unsigned n, uint64_t hz);
} PyqemuPeripheralOps;

/*
 * One MMIO region of a peripheral.  @endianness is DEVICE_BIG_ENDIAN or
 * DEVICE_LITTLE_ENDIAN (the legacy native value is refused); the access
 * sizes are 1, 2, 4 or 8 with min <= max.  @name is copied.  With
 * @sync_proxy the region is a synchronous blocking proxy (D71): its
 * accesses never reach ops->read/write but the device's sync slot (see
 * PyqemuSyncRequest).
 */
typedef struct PyqemuRegionSpec {
    const char *name;
    uint64_t size;
    int endianness;
    unsigned valid_min;
    unsigned valid_max;
    bool valid_unaligned;
    unsigned impl_min;
    unsigned impl_max;
    bool impl_unaligned;
    bool sync_proxy;
} PyqemuRegionSpec;

/*
 * The synchronous blocking proxy of a pyqemu-peripheral (D71; the
 * mpqemu precedent, hw/remote/mpqemu-link.c, drops the BQL and waits).
 *
 * A guest (or any BQL holder's) access to a @sync_proxy region is
 * executed elsewhere — on the link — by a server thread, while the
 * accessing thread waits with the BQL released:
 *
 *   accessing thread (BQL held on entry)       server thread (no lock)
 *   ops->may_block()? else MEMTX_ACCESS_ERROR
 *   bql_unlock()
 *   lock; wait for the slot; post the request  sync_take() wakes, copies
 *   wait on the cond (QemuCond, no spin)       ... runs it on the link ...
 *                                              sync_complete(seq, ...)
 *   wakes; result; free the slot; unlock
 *   bql_lock()
 *
 * One slot per device: concurrent accesses (several vCPUs, the monitor)
 * queue on the condition, so the remote sees them one at a time, in
 * the order the slot was taken.  The region's re-entrancy guard is
 * disabled (the BQL is released while "engaged"; the slot serializes
 * instead), so the device's other regions stay usable meanwhile.
 *
 * The slot accepts requests only while a server is attached
 * (sync_open() until sync_close()); otherwise an access fails at once
 * with MEMTX_ERROR.  sync_close(), and the device's retirement
 * (unrealize, unbind, close_all, finalize), detach the server and wake
 * every waiter: a request not completed before the close fails with
 * MEMTX_ERROR.  sync_complete() checks that a server is attached and
 * that the request belongs to the current server epoch, so a
 * completion that races with (or follows) the close is refused and
 * counted stale, whether or not the woken accessor has freed the slot
 * yet.  Each sync_open() starts a new epoch; sync_take() is given the
 * epoch its server was opened with and returns false once it is not
 * the current one, so a server of a previous open never takes a new
 * request.  sync_open() is refused while an accessor of the previous
 * epoch still owns the slot.
 *
 * Timeouts are the server's only: the link request carries a deadline
 * (the port's, or the link's default) and completes with an error when
 * it expires; close and retirement cancel.  There is no C-side timeout:
 * a server that neither completes nor is closed keeps its accessor
 * waiting.
 *
 * Lock order: the BQL, then the GIL; the slot's mutex is a leaf, never
 * held while waiting for the BQL or the GIL and never held across a
 * QEMU call.  The accessing thread holds no BQL while it waits: any
 * caller that relies on the BQL staying held across a memory access
 * (a main-loop timer or bottom half, a DMA path) sees other threads run
 * in between when the access reaches a proxy region; the main loop
 * itself blocks for the wait (the mpqemu precedent, intentional).  A
 * guest access stays inside its RCU read-side section (as in mpqemu),
 * which delays grace periods (call_rcu) for at most the server's
 * deadline.
 * Lifetime: the server holds a reference on the device for the whole
 * of sync_take()/sync_complete().  An accessor that came through the
 * flat view (address_space_*, TCG's cpu_exec) is inside an RCU read-side
 * section, and the flat view's reference on the region's owner is
 * dropped only after a grace period, so the device outlives it; a
 * caller of memory_region_dispatch_read/write() on the region itself,
 * with only the BQL, must hold its own reference on the device
 * (pyqemu_peripheral_dispatch()'s callers do).
 */
typedef struct PyqemuSyncRequest {
    uint64_t epoch;
    uint64_t seq;
    unsigned region;
    hwaddr addr;
    unsigned size;
    bool is_write;
    uint64_t data;
} PyqemuSyncRequest;

typedef struct PyqemuSyncStats {
    /*
     * requests posted, completed by the server, failed (no server, or
     * closed before the completion)
     */
    uint64_t posted;
    uint64_t completed;
    uint64_t failed;
    /* accesses refused because the thread may not block (may_block) */
    uint64_t refused;
    /* late completions discarded */
    uint64_t stale;
    /* accessors inside the slot right now */
    unsigned waiters;
    /* filled by sync_stats() from the slot: a server is attached */
    bool serving;
    /* filled by sync_stats(): the current server epoch */
    uint64_t epoch;
} PyqemuSyncStats;

/* The most IRQ outputs of one peripheral (a pyqemu limit, not QEMU's). */
#define PYQEMU_PERIPHERAL_MAX_IRQS 64

/* The most GPIO inputs of one peripheral (a pyqemu limit, U300). */
#define PYQEMU_PERIPHERAL_MAX_GPIO_INPUTS 64

/* pyqemu_peripheral_flags() bits */
#define PYQEMU_PERIPHERAL_BOUND     (1 << 0)
#define PYQEMU_PERIPHERAL_REGIONS   (1 << 1)
#define PYQEMU_PERIPHERAL_READY     (1 << 2)
#define PYQEMU_PERIPHERAL_RELEASED  (1 << 3)

/*
 * Bind @ops/@opaque, the @n region specs and @nirqs IRQ outputs to the
 * unrealized pyqemu-peripheral @dev, once, with the BQL held.  On
 * success the device owns the binding until ops->release(opaque); on
 * failure nothing is kept and @errp is set.  At most QDEV_MAX_MMIO
 * regions and PYQEMU_PERIPHERAL_MAX_IRQS outputs; realize registers the
 * outputs with sysbus_init_irq() (sysbus IRQ 0..@nirqs - 1), all at
 * level 0.  @ngpio_in (at most PYQEMU_PERIPHERAL_MAX_GPIO_INPUTS, and
 * then ops->gpio_in is needed) unnamed GPIO inputs are registered by
 * realize with qdev_init_gpio_in(), all at level 0 (U300).
 */
bool pyqemu_peripheral_bind(DeviceState *dev, const PyqemuPeripheralOps *ops,
                            void *opaque, const PyqemuRegionSpec *specs,
                            unsigned n, unsigned nirqs, unsigned ngpio_in,
                            Error **errp);

/*
 * Commit @level on IRQ output @n of the pyqemu-peripheral @dev, with
 * the BQL held: qemu_set_irq() if it differs from the committed level
 * (U217, D44).  Called by the wrapper after a Python callback returned,
 * never by Python itself; the caller must not hold the GIL (a connected
 * input may run another Python callback).  False, with nothing done, for
 * another device, a device whose outputs are not registered (not
 * realized) or an output it does not have.
 */
bool pyqemu_peripheral_set_irq(DeviceState *dev, unsigned n, bool level);

/*
 * The committed level (0 or 1) of IRQ output @n of @dev, or -1 (another
 * device, outputs not registered, no such output).  BQL held.
 */
int pyqemu_peripheral_irq_level(DeviceState *dev, unsigned n);

/*
 * The last level (0 or 1) GPIO input @n of @dev was driven to, as the
 * shim saw it, or -1 (another device, inputs not registered, no such
 * input).  BQL held.  For tests (U300).
 */
int pyqemu_peripheral_gpio_in_level(DeviceState *dev, unsigned n);

/*
 * Release the binding of the pyqemu-peripheral @dev that is not realized
 * (Machine.add_peripheral failed before, at or after its realize), with
 * the BQL held: ops->release(opaque) runs now, once, instead of at
 * finalize; the device can no longer be realized.  True if it released
 * the binding or there was none left to release (never bound, or
 * released already by an unrealize, an unbind or the close); false with
 * @errp set for a device that is realized now (its unrealize releases)
 * or one that is not a pyqemu-peripheral.
 */
bool pyqemu_peripheral_unbind(DeviceState *dev, Error **errp);

/*
 * At Machine.close(), right before qemu_cleanup(), which neither
 * unrealizes nor finalizes devices (U229): retire every pyqemu-peripheral
 * in the QOM tree, with the BQL held.  A retired peripheral no longer
 * reaches its callbacks (MMIO is a decode error, reset does nothing),
 * gets its unrealize callback if its realize succeeded, and has its
 * binding released; the devices stay realized in QEMU.  The number of
 * bindings released.
 */
unsigned pyqemu_peripheral_close_all(void);

/* The PYQEMU_PERIPHERAL_* state of @dev, or -1 if it is not one. */
int pyqemu_peripheral_flags(DeviceState *dev);

/*
 * For tests, and for the link port service of a Python peripheral (an
 * mmio link port served on the link thread under the BQL, U217):
 * dispatch one access of @size bytes (1, 2, 4 or 8) at
 * @addr to region @n of the realized pyqemu-peripheral @dev through
 * memory_region_dispatch_read/write() with the attributes @attrs
 * (unspecified if NULL; a served mmio link port passes its template,
 * D72), bypassing the flat view, so that an offset outside the region
 * reaches the shim's own bounds check.  *@result is the MemTxResult;
 * false with @errp set for a bad device, region or size.  BQL held.
 * With @without_bql the BQL is released around the access itself and
 * retaken (U239: the shim refuses it, MEMTX_ACCESS_ERROR, without
 * calling Python); the caller must not hold the GIL then.
 */
bool pyqemu_peripheral_dispatch(DeviceState *dev, unsigned n, hwaddr addr,
                                unsigned size, bool is_write,
                                const PyqemuMemAttrs *attrs,
                                uint64_t *data, MemTxResult *result,
                                bool without_bql, Error **errp);

/*
 * D71: attach a server to the sync slot of the realized
 * pyqemu-peripheral @dev, with the BQL held: from now on accesses to
 * its @sync_proxy regions are posted for sync_take().  The new server
 * epoch (non-zero) in *@epoch.  False with @errp set for another
 * device, one without a sync region, one that is not ready (not
 * realized, retired), one with a server attached already, or one whose
 * slot an accessor of the previous epoch still owns (retry later).
 */
bool pyqemu_peripheral_sync_open(DeviceState *dev, uint64_t *epoch,
                                 Error **errp);

/*
 * D71: detach the server of @dev's sync slot (idempotent; nothing for a
 * device that is not a pyqemu-peripheral): new accesses fail at once,
 * every waiter (accessor or server) is woken, a request in flight fails
 * with MEMTX_ERROR.  Any thread; takes only the slot's mutex.
 */
void pyqemu_peripheral_sync_close(DeviceState *dev);

/*
 * D71, the server thread, without the BQL (and without the GIL): wait
 * for the next posted request of @dev's slot and copy it to @req.
 * True with a request; false once the slot is closed or @epoch (the
 * server's, from sync_open()) is no longer the current one, or @dev is
 * not a pyqemu-peripheral.  The caller holds a reference on @dev.
 */
bool pyqemu_peripheral_sync_take(DeviceState *dev, uint64_t epoch,
                                 PyqemuSyncRequest *req);

/*
 * D71, the server thread: complete request @seq of @dev's slot with
 * @result (only the MEMTX_* bits are kept) and, for a read, @data
 * (masked to the access size), and wake its accessor.  False, with
 * nothing done, when no server is attached (closed, retired), the
 * request is of a previous epoch, or it is no longer waited for: a
 * stale completion.  Any thread; takes only the mutex.
 */
bool pyqemu_peripheral_sync_complete(DeviceState *dev, uint64_t seq,
                                     MemTxResult result, uint64_t data);

/* D71: the counters of @dev's slot; false for another device. */
bool pyqemu_peripheral_sync_stats(DeviceState *dev, PyqemuSyncStats *out);

/*
 * The timer of a pyqemu-peripheral (U386): one one-shot QEMUTimer per
 * device on QEMU_CLOCK_VIRTUAL, embedded in the device (no allocation),
 * initialized by realize and armed only through these calls, so a
 * peripheral that never arms it behaves as before.  When it expires,
 * ops->timer runs (see PyqemuPeripheralOps).  It is cancelled before
 * ops->reset at every reset of the device (the reset callback re-arms
 * it if the model needs to) but one, and at the retirement (unrealize,
 * unbind, close_all) and finalize; virtual time does not advance while
 * the VM is stopped, so it does not expire then either.
 *
 * The exception (U392): the device's first reset once the machine is
 * ready (phase PHASE_MACHINE_READY), which is the machine-ready system
 * reset of qdev_machine_creation_done() since a peripheral is realized
 * during machine construction only, keeps the timer and passes
 * keep_timer to ops->reset: a timer armed before it (or a request made
 * in realize or during construction, which the wrapper commits after
 * that reset) survives it and expires at its deadline, unless the reset
 * callback cancels or moves it.  A reset during construction (before
 * that one) and every later reset cancel it as above.
 *
 * pyqemu_peripheral_timer_mod: arm (or move) the timer of @dev to the
 * absolute QEMU_CLOCK_VIRTUAL time @expire_ns (>= 0; a time already
 * past expires at the next timer run), with the BQL held.  False, with
 * nothing done, for another device, a negative time, a device without
 * ops->timer, or one that is not ready (not realized, retired).
 *
 * pyqemu_peripheral_timer_del: cancel it (idempotent), BQL held; false
 * only for another device.
 *
 * pyqemu_peripheral_timer_info: the armed deadline (-1 if none), the
 * expiries that reached ops->timer and the ones dropped (a nested
 * fire, or no BQL); false for another device.  BQL held.  For tests.
 */
bool pyqemu_peripheral_timer_mod(DeviceState *dev, int64_t expire_ns);
bool pyqemu_peripheral_timer_del(DeviceState *dev);
bool pyqemu_peripheral_timer_info(DeviceState *dev, int64_t *deadline_ns,
                                  uint64_t *fired, uint64_t *dropped);

/* The most clock inputs, and outputs, of one peripheral (U393). */
#define PYQEMU_PERIPHERAL_MAX_CLOCKS 32

/*
 * The clocks of a pyqemu-peripheral (U393): qdev clock inputs and
 * outputs (docs/devel/clocks.rst), so a Python peripheral distributes
 * or consumes a frequency/enable through QEMU's own clock tree, wired
 * like a C device's (qdev_connect_clock_in(), Device.clock_in/out).
 *
 * pyqemu_peripheral_bind_clocks: after pyqemu_peripheral_bind() and
 * before realize (qdev clocks are added and connected before realize),
 * once, with the BQL held: create the @nin input clocks @in_names
 * (qdev_init_clock_in(), ClockUpdate reaches ops->clock_in, which is
 * then needed) and the @nout output clocks @out_names
 * (qdev_init_clock_out(), stopped: period 0).  At most
 * PYQEMU_PERIPHERAL_MAX_CLOCKS each; the names are QOM child names of
 * the device and must be distinct from each other, from the region
 * names and from every existing property.  False with @errp set and
 * nothing created otherwise.
 *
 * pyqemu_peripheral_set_clock: commit @hz (0: stopped) on output clock
 * @n of a realized (regions initialized), not released @dev, with the
 * BQL held:
 * clock_update_hz(), which propagates a change to every connected
 * input, so it may run another peripheral's clock_in callback; the
 * caller must not hold the GIL.  False, with nothing done, for another
 * device, one not realized yet or released, or an output it does not
 * have.
 *
 * pyqemu_peripheral_clock_in_hz: the current frequency of input clock
 * @n of @dev in *@hz (clock_get_hz(): 0 when stopped or unconnected);
 * false for another device or an input it does not have.  BQL held.
 */
bool pyqemu_peripheral_bind_clocks(DeviceState *dev,
                                   const char *const *in_names, unsigned nin,
                                   const char *const *out_names,
                                   unsigned nout, Error **errp);
bool pyqemu_peripheral_set_clock(DeviceState *dev, unsigned n, uint32_t hz);
bool pyqemu_peripheral_clock_in_hz(DeviceState *dev, unsigned n,
                                   uint64_t *hz);

/*
 * For tests: resettable_reset() of the realized pyqemu-peripheral @dev
 * with the reset type @type, which may be any value (an unknown one is
 * passed to the reset callback as COLD).  BQL held.
 */
bool pyqemu_peripheral_reset(DeviceState *dev, int type, Error **errp);

/*
 * For tests: qemu_savevm_state_blocked(), whether a registered vmsd
 * blocks savevm and migration (the pyqemu-peripheral's does, U227);
 * true with @errp set to QEMU's reason.  BQL held.
 */
bool pyqemu_peripheral_savevm_blocked(Error **errp);

#endif /* PYQEMU_PERIPHERAL_H */
