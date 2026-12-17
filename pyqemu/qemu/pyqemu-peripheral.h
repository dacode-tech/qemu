/*
 * The pyqemu-peripheral device type: the MemoryRegion bridge of a
 * Python peripheral (U27)
 *
 * Fork-only, private to the Python extensions: the type lives in the
 * shared core libpyqemu-core.so next to pyqemu-board.c.  This file has
 * no CPython call: the callback table is implemented by the hand-written
 * Cython wrapper (_qemu.pyx, D11), which owns the Python object's
 * lifetime and converts every Python exception into a C value.  See
 * .agents/knowledge/patterns/python-peripheral-api.md sections 2-3.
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
 * The callback table of a bound peripheral; @opaque is the binding
 * handle given to pyqemu_peripheral_bind().  read and write run with
 * the BQL held (the shim refuses without it) and return a MemTxResult;
 * the shim keeps only the MEMTX_* bits and masks a read value to
 * @size bytes.  release drops the binding, exactly once, from the
 * device's unrealize; it is never called from finalize (U27: a binding
 * still held at finalize is leaked, see pyqemu-peripheral.c).  None of
 * them may call QEMU.
 */
typedef struct PyqemuPeripheralOps {
    MemTxResult (*read)(void *opaque, unsigned region, hwaddr addr,
                        unsigned size, const PyqemuMemAttrs *attrs,
                        uint64_t *data);
    MemTxResult (*write)(void *opaque, unsigned region, hwaddr addr,
                         uint64_t data, unsigned size,
                         const PyqemuMemAttrs *attrs);
    void (*release)(void *opaque);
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

/* pyqemu_peripheral_flags() bits */
#define PYQEMU_PERIPHERAL_BOUND     (1 << 0)
#define PYQEMU_PERIPHERAL_REGIONS   (1 << 1)
#define PYQEMU_PERIPHERAL_READY     (1 << 2)
#define PYQEMU_PERIPHERAL_RELEASED  (1 << 3)

/*
 * Bind @ops/@opaque and the @n region specs to the unrealized
 * pyqemu-peripheral @dev, once, with the BQL held.  On success the
 * device owns the binding until ops->release(opaque); on failure
 * nothing is kept and @errp is set.  At most QDEV_MAX_MMIO regions.
 */
bool pyqemu_peripheral_bind(DeviceState *dev, const PyqemuPeripheralOps *ops,
                            void *opaque, const PyqemuRegionSpec *specs,
                            unsigned n, Error **errp);

/*
 * Release the binding of the bound pyqemu-peripheral @dev that was never
 * realized (Machine.add_peripheral failed before or at its realize), with
 * the BQL held: ops->release(opaque) runs now, once, instead of leaking at
 * finalize; the device can no longer be realized.  True if there was
 * nothing to release; false with @errp set for a realized device (its
 * unrealize releases) or one that is not a pyqemu-peripheral.
 */
bool pyqemu_peripheral_unbind(DeviceState *dev, Error **errp);

/* The PYQEMU_PERIPHERAL_* state of @dev, or -1 if it is not one. */
int pyqemu_peripheral_flags(DeviceState *dev);

/*
 * For tests: dispatch one access of @size bytes (1, 2, 4 or 8) at
 * @addr to region @n of the realized pyqemu-peripheral @dev through
 * memory_region_dispatch_read/write() with unspecified attributes,
 * bypassing the flat view, so that an offset outside the region
 * reaches the shim's own bounds check.  *@result is the MemTxResult;
 * false with @errp set for a bad device, region or size.  BQL held.
 */
bool pyqemu_peripheral_dispatch(DeviceState *dev, unsigned n, hwaddr addr,
                                unsigned size, bool is_write,
                                uint64_t *data, MemTxResult *result,
                                Error **errp);

#endif /* PYQEMU_PERIPHERAL_H */
