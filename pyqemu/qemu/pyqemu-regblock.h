/*
 * The pyqemu-regblock device type: the generic SVD-backed register
 * block (U257) of the svd_stub implementation
 *
 * Fork-only, private to the Python extensions: the type lives in the
 * shared core libpyqemu-core.so next to pyqemu-peripheral.c.  A block is
 * described once, at construction time, by a descriptor that Python
 * computes from the frozen IR (pyqemu.regblock, OC4-B); no SVD is parsed
 * at runtime and no Python runs on a guest access.  See
 * .agents/knowledge/patterns/machine-definition-schema.md section 7.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef PYQEMU_REGBLOCK_H
#define PYQEMU_REGBLOCK_H

#include "qapi/error.h"

#define TYPE_PYQEMU_REGBLOCK "pyqemu-regblock"

/*
 * PyqemuRegSpec.flags: reserved for the per-register/field Python hooks
 * of qemu:U266 (OC6-B).  Refused in this version: every register takes
 * the Register API path without a callback.
 */
#define PYQEMU_REG_HOOKED  (1u << 0)

/*
 * One register.  @width is 8, 16, 32 or 64 bits; @offset its byte
 * offset in the block; @reset the reset value, already masked to the
 * width (a wider value is refused).  @ro, @wo, @w1c and @cor are the
 * read-only, write-only (reads 0), write-one-to-clear and clear-on-read
 * bit masks inside the width, computed by pyqemu.overrides from the
 * fields and the register (the rules of RegisterDispatcher).  @name is
 * copied.
 */
typedef struct PyqemuRegSpec {
    const char *name;
    uint64_t offset;
    unsigned width;
    uint64_t reset;
    uint64_t ro;
    uint64_t wo;
    uint64_t w1c;
    uint64_t cor;
    uint32_t flags;
} PyqemuRegSpec;

/*
 * The block: one MMIO region of @size bytes, @endianness
 * DEVICE_BIG_ENDIAN or DEVICE_LITTLE_ENDIAN, and @nregs registers that
 * lie inside it and do not overlap (any order).  @name is the region
 * name (the IR block id), @prefix the prefix of the device's log
 * messages (the IR device id, as RegisterDispatcher's diagnostics).
 * Both are copied, and so are the registers.
 */
typedef struct PyqemuRegBlockSpec {
    const char *name;
    const char *prefix;
    uint64_t size;
    int endianness;
    unsigned nregs;
    const PyqemuRegSpec *regs;
} PyqemuRegBlockSpec;

/*
 * Configure the unrealized pyqemu-regblock @dev from @spec, once, with
 * the BQL held.  The device copies the descriptor into its own state
 * and allocates the backing storage of every register (OC1-A); nothing
 * is kept on failure and @errp is set.  Its realize then initializes
 * and registers the region (sysbus MMIO 0) and resets the registers.
 */
bool pyqemu_regblock_configure(DeviceState *dev,
                               const PyqemuRegBlockSpec *spec,
                               Error **errp);

/*
 * The per-device statistics of @dev (BQL held): the number of guest
 * reads and writes that hit no register (warned, not faulted: D3).
 * False with @errp set if @dev is not a pyqemu-regblock.  These are the
 * total counts that the rate-limited sink of qemu:U259 reports; its
 * suppression only limits the log and never changes them.
 */
bool pyqemu_regblock_stats(DeviceState *dev, uint64_t *uncovered_reads,
                           uint64_t *uncovered_writes, Error **errp);

/*
 * For tests: the stored value of register @index (descriptor order) of
 * the configured pyqemu-regblock @dev, without any read side effect.
 * BQL held.
 */
bool pyqemu_regblock_peek(DeviceState *dev, unsigned index,
                          uint64_t *value, Error **errp);

#endif /* PYQEMU_REGBLOCK_H */
