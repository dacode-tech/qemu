/*
 * The pyqemu-regblock device type: the generic SVD-backed register
 * block (U257) of the svd_stub implementation
 *
 * Fork-only, private to the Python extensions: the type lives in the
 * shared core libpyqemu-core.so next to pyqemu-peripheral.c.  A block is
 * described once, at construction time, by a descriptor that Python
 * computes from the frozen IR (pyqemu.regblock, OC4-B); no SVD is parsed
 * at runtime.  Python runs on a guest access only for a register with
 * per-register/field hooks (qemu:U266, OC6-B).  See
 * .agents/knowledge/patterns/machine-definition-schema.md section 7.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef PYQEMU_REGBLOCK_H
#define PYQEMU_REGBLOCK_H

#include "qapi/error.h"

#define TYPE_PYQEMU_REGBLOCK "pyqemu-regblock"

/*
 * PyqemuRegSpec.flags: the per-register/field Python hooks of qemu:U266
 * (OC6-B, the D18 exception).  A register without PYQEMU_REG_HOOKED
 * takes the Register API path without a callback; a block with no
 * hooked register keeps the plain read/write ops (the no-hook fast
 * path).  PYQEMU_REG_HOOKED needs at least one phase bit and every
 * phase bit needs PYQEMU_REG_HOOKED:
 * - PYQEMU_REG_HOOK_BEFORE: "before" hooks (a read: before the Register
 *   API read; a write: in pre_write);
 * - PYQEMU_REG_HOOK_REPLACE: "replace" hooks (a read: in post_read; a
 *   write: in pre_write);
 * - PYQEMU_REG_HOOK_AFTER: "after" or "observe" hooks (post_read,
 *   post_write).
 */
#define PYQEMU_REG_HOOKED          (1u << 0)
#define PYQEMU_REG_HOOK_BEFORE     (1u << 1)
#define PYQEMU_REG_HOOK_REPLACE    (1u << 2)
#define PYQEMU_REG_HOOK_AFTER      (1u << 3)
#define PYQEMU_REG_HOOK_PHASES \
    (PYQEMU_REG_HOOK_BEFORE | PYQEMU_REG_HOOK_REPLACE | PYQEMU_REG_HOOK_AFTER)

/*
 * One register.  @width is 8, 16, 32 or 64 bits; @offset its byte
 * offset in the block; @reset the reset value, already masked to the
 * width (a wider value is refused).  @ro, @wo, @w1c and @cor are the
 * read-only, write-only (reads 0), write-one-to-clear and clear-on-read
 * bit masks inside the width, computed by pyqemu.overrides from the
 * fields and the register (the rules of RegisterDispatcher).  @flags
 * are the PYQEMU_REG_* hook flags (0: no hook).  @name is copied.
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
 *
 * @hook_state (qemu:U280, D41 C) is NULL or "" for a block whose hooks
 * declare no migratable state; otherwise the canonical text of the
 * hooks' state declaration (pyqemu.regblock.RegisterHooks.state_schema),
 * which needs a hooked register.  It is not interpreted here: it goes
 * into the descriptor fingerprint, and the block then migrates the hook
 * state that PyqemuRegHookOps.save_state captures in the
 * "pyqemu-regblock/hook-state" subsection.
 */
typedef struct PyqemuRegBlockSpec {
    const char *name;
    const char *prefix;
    uint64_t size;
    int endianness;
    unsigned nregs;
    const PyqemuRegSpec *regs;
    const char *hook_state;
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
 * The hook phases of PyqemuRegHookOps.access, one per attachment point:
 * - READ_BEFORE: prb_read's branch, before register_read(); "before".
 * - POST_READ: the post_read callback; "replace", "after", "observe".
 *   @value is the default read value of the whole register (stored,
 *   clear-on-read already applied to the storage, write-only bits 0);
 *   the result is the read value of the whole register.
 * - PRE_WRITE: the pre_write callback; "before", then "replace".
 *   @value is the Register API's new value; the result is stored.
 * - POST_WRITE: the post_write callback; "after", "observe".  @value is
 *   the stored value; the result is stored (an "after" hook may change
 *   it).
 */
typedef enum PyqemuRegHookPhase {
    PYQEMU_REG_PHASE_READ_BEFORE,
    PYQEMU_REG_PHASE_POST_READ,
    PYQEMU_REG_PHASE_PRE_WRITE,
    PYQEMU_REG_PHASE_POST_WRITE,
} PyqemuRegHookPhase;

/*
 * One hook phase of one guest access to a hooked register.  @reg is the
 * register's descriptor index, @offset and @size the access inside the
 * block, @data the register value the write makes before any mask
 * (stored bits outside the written lanes, written bits inside; 0 for a
 * read), @stored the stored value before the access.  @value is the
 * phase's input and, on return, its result (see PyqemuRegHookPhase);
 * the callback may change it on failure too (POST_WRITE: the value
 * stored so far).
 */
typedef struct PyqemuRegHookAccess {
    unsigned reg;
    uint64_t offset;
    unsigned size;
    bool is_write;
    uint64_t data;
    uint64_t stored;
    uint64_t value;
} PyqemuRegHookAccess;

/*
 * The hook callbacks of one block (the Python side, _qemu.pyx).  Every
 * callback is reached with the BQL held, never from a reset's own
 * register_reset() (no hook runs on reset), and raises nothing:
 * @access returns a MemTxResult (only MEMTX_* bits; anything else is
 * MEMTX_ERROR), @reset clears the hooks' state at every device reset,
 * and @release drops the binding, once, from unrealize, finalize
 * (possibly on the RCU thread, without the GIL) or
 * pyqemu_regblock_close_all().
 *
 * The hook-state migration of qemu:U280 (D41 C), needed only by a block
 * configured with a hook-state declaration (PyqemuRegBlockSpec.hook_state)
 * and called only for such a block, with the BQL held, from the
 * migration code (any thread that holds the BQL):
 * - @save_state captures the declared hook state: on success *@buf is a
 *   g_malloc()ed buffer of *@len bytes that the caller owns and frees;
 *   on failure false with @errp set and *@buf untouched.
 * - @load_state restores it from the @len bytes at @buf (borrowed for
 *   the call); all or nothing: on failure false with @errp set and the
 *   hooks' state unchanged.
 */
typedef struct PyqemuRegHookOps {
    uint32_t (*access)(void *opaque, unsigned phase, PyqemuRegHookAccess *a);
    void (*reset)(void *opaque);
    void (*release)(void *opaque);
    bool (*save_state)(void *opaque, uint8_t **buf, size_t *len,
                       Error **errp);
    bool (*load_state)(void *opaque, const uint8_t *buf, size_t len,
                       Error **errp);
} PyqemuRegHookOps;

/*
 * Bind the hook callbacks @ops/@opaque to the configured, unrealized
 * pyqemu-regblock @dev whose descriptor has a hooked register; once,
 * with the BQL held.  The device keeps @opaque until @ops->release.
 * Realize refuses a hooked block without a binding.  A block with a
 * hook-state declaration also needs @ops->save_state and
 * @ops->load_state.
 */
bool pyqemu_regblock_bind_hooks(DeviceState *dev,
                                const PyqemuRegHookOps *ops, void *opaque,
                                Error **errp);

/*
 * At Machine.close(), right before qemu_cleanup(), which neither
 * unrealizes nor finalizes devices (U274): release the hook binding of
 * every pyqemu-regblock in the QOM tree, with the BQL held, as its
 * unrealize would (a block released already is skipped).  No hook runs
 * after: a hooked access is MEMTX_ACCESS_ERROR, a reset calls no hook;
 * the devices stay realized in QEMU.  Returns the number of bindings
 * released.
 */
unsigned pyqemu_regblock_close_all(void);

/*
 * For tests (BQL held): the hook dispatch state of @dev.  @hooked_regs
 * counts the registers whose RegisterAccessInfo has a callback set,
 * @hook_ops is whether the block's MemoryRegionOps are the hooked ones
 * (false: the plain read/write of the no-hook fast path), and
 * @hook_calls counts the hook phases called (failed ones included).
 */
bool pyqemu_regblock_hook_info(DeviceState *dev, unsigned *hooked_regs,
                               bool *hook_ops, uint64_t *hook_calls,
                               Error **errp);

/*
 * For tests: the stored value of register @index (descriptor order) of
 * the configured pyqemu-regblock @dev, without any read side effect.
 * BQL held.
 */
bool pyqemu_regblock_peek(DeviceState *dev, unsigned index,
                          uint64_t *value, Error **errp);

#endif /* PYQEMU_REGBLOCK_H */
