/*
 * The pyqemu-board machine type and its construction hook (D20, M1)
 *
 * Fork-only, private to the Python extensions: the type lives in the
 * shared core libpyqemu-core.so, so every target's extension has it.
 * See pyqemu-board.c and .agents/knowledge/patterns/high-level-api.md.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef PYQEMU_BOARD_H
#define PYQEMU_BOARD_H

#include "qapi/error.h"

/* "pyqemu-board-machine"; MACHINE_TYPE_NAME() is in hw/core/boards.h */
#define TYPE_PYQEMU_BOARD MACHINE_TYPE_NAME("pyqemu-board")

/*
 * The construction hook.  It runs once, inside the machine class's
 * init, with the BQL held, and returns false with @errp set on failure.
 */
typedef bool (*PyqemuBoardHook)(MachineState *ms, void *opaque,
                                Error **errp);

/*
 * The machine of this process if it is a pyqemu-board that has not
 * been initialized yet (the -preconfig phase), else NULL with @errp
 * set.  The machine is borrowed: QEMU never frees it.
 */
MachineState *pyqemu_board_current(Error **errp);

/*
 * Register @hook and @opaque on @ms, once, before the machine is
 * initialized.  @ms holds no reference on @opaque; the caller keeps it
 * alive until the hook has run.  The machine's init clears both.
 */
bool pyqemu_board_set_hook(MachineState *ms, PyqemuBoardHook hook,
                           void *opaque, Error **errp);

/*
 * After the machine's init: true if the hook ran and succeeded (or no
 * hook was set); false with @errp set to the hook's error, which is
 * moved out of the machine, or to an error saying that the machine is
 * not initialized.
 */
bool pyqemu_board_take_error(MachineState *ms, Error **errp);

/* error_setg(@errp, "%s", @msg): error_setg() is variadic. */
void pyqemu_board_error(Error **errp, const char *msg);

/*
 * Whether an enabled subregion of the system memory overlaps [@base,
 * @base + @size); if so, *@name is its name, borrowed from the region,
 * or NULL for a region without a name.  @size is not 0 and the range
 * does not wrap (the caller checks).  Needs the BQL.
 */
bool pyqemu_board_overlap(uint64_t base, uint64_t size, const char **name);

/*
 * pyqemu_board_overlap() for the subregions of @container instead of
 * the system memory: [@base, @base + @size) is relative to @container.
 */
bool pyqemu_board_overlap_in(MemoryRegion *container, uint64_t base,
                             uint64_t size, const char **name);

/*
 * Allocate a RAM region of @size bytes named @name, owned by @ms, and
 * map it at @base in the system memory.  Only inside the machine's
 * init (the construction hook), with the BQL held.  The region is
 * QEMU's from then on and lives as long as the machine: RAM is never
 * unmapped or freed.  NULL with @errp set if @size is 0, the range
 * wraps or overlaps a mapped region, a RAM block @name exists, or the
 * allocation fails.  The returned pointer is borrowed.
 */
MemoryRegion *pyqemu_board_add_ram(MachineState *ms, const char *name,
                                   uint64_t base, uint64_t size,
                                   Error **errp);

/* The kinds of region pyqemu_board_add_region() creates (U256). */
typedef enum PyqemuBoardRegionKind {
    PYQEMU_BOARD_RAM,
    PYQEMU_BOARD_ROM,
    PYQEMU_BOARD_CONTAINER,
    PYQEMU_BOARD_ALIAS,
} PyqemuBoardRegionKind;

/*
 * Create a region of @kind named @name, @size bytes, owned by @ms, and
 * map it at @base in @container (the system memory if NULL); with
 * @overlap, at @priority with memory_region_add_subregion_overlap(),
 * else at priority 0 after a check that it overlaps no enabled
 * subregion of @container.  Only inside the machine's init (the
 * construction hook), with the BQL held.
 *
 * RAM and ROM are allocated as pyqemu_board_add_ram() does; ROM is RAM
 * that the guest cannot write (memory_region_init_rom()).  A container
 * is an empty region (memory_region_init()) for subregions.  An alias
 * shows [@alias_offset, @alias_offset + @size) of @alias_of
 * (memory_region_init_alias()); it holds no reference on @alias_of, so
 * @alias_of must be owned by @ms or be its main RAM, and it must not
 * contain @container (the rendering would not terminate).  @alias_of
 * is given for an alias only.
 *
 * Every region lives as long as the machine: it is never unmapped or
 * freed.  NULL with @errp set, before anything is allocated, if @size
 * is 0, the range wraps or does not fit in @container, @container is
 * an alias, the region overlaps without @overlap, a RAM block @name
 * exists (RAM, ROM), or the alias target is refused; or if the
 * allocation fails.  The returned pointer is borrowed.
 */
MemoryRegion *pyqemu_board_add_region(MachineState *ms,
                                      PyqemuBoardRegionKind kind,
                                      const char *name, uint64_t size,
                                      MemoryRegion *alias_of,
                                      uint64_t alias_offset,
                                      MemoryRegion *container, uint64_t base,
                                      bool overlap, int priority,
                                      Error **errp);

/* The main RAM of @ms (from -m), or NULL; borrowed. */
MemoryRegion *pyqemu_board_ram(MachineState *ms);

#endif /* PYQEMU_BOARD_H */
