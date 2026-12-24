/*
 * The pyqemu-peripheral device type: the MemoryRegion bridge (U27), the
 * qdev lifecycle (U28), the IRQ outputs (U217, D44) and the GPIO inputs
 * (U300) of a Python peripheral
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
 *   no error channel.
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
 * Lock order: the BQL, then the GIL.  read/write/realize/reset/
 * unrealize/gpio_in take the GIL under the BQL; a thread that holds the
 * GIL never waits for the BQL while a peripheral callback can run.
 */
typedef struct PyqemuPeripheralOps {
    MemTxResult (*read)(void *opaque, unsigned region, hwaddr addr,
                        unsigned size, const PyqemuMemAttrs *attrs,
                        uint64_t *data);
    MemTxResult (*write)(void *opaque, unsigned region, hwaddr addr,
                         uint64_t data, unsigned size,
                         const PyqemuMemAttrs *attrs);
    bool (*realize)(void *opaque, Error **errp);
    void (*reset)(void *opaque, unsigned kind);
    void (*unrealize)(void *opaque);
    void (*release)(void *opaque);
    void (*gpio_in)(void *opaque, unsigned n, bool level);
} PyqemuPeripheralOps;

/*
 * One MMIO region of a peripheral.  @endianness is DEVICE_BIG_ENDIAN or
 * DEVICE_LITTLE_ENDIAN (the legacy native value is refused); the access
 * sizes are 1, 2, 4 or 8 with min <= max.  @name is copied.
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
} PyqemuRegionSpec;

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
