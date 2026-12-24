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
 * The maximum CPU count @ms was configured with (-smp maxcpus), the
 * limit Machine.add_cpu() checks before realizing a CPU (D67).  Needs
 * the BQL.
 */
unsigned pyqemu_board_smp_max_cpus(MachineState *ms);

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
 * (memory_region_init_alias()).  @alias_of is owned by @ms, is its
 * main RAM, or is owned by a device (U268); an ownerless region (the
 * system memory) is refused.  If @alias_of's owner is not @ms (a
 * device, or the main RAM's memory backend), the alias takes a
 * reference on the separately allocated object the owner lives in (the
 * owner, or the parent that embeds it, e.g. a device embedding a GIC),
 * recorded on @ms and dropped once by pyqemu_board_alias_release() or
 * the machine's finalize; an owner embedded in @ms takes none, and one
 * in no QOM-allocated object is refused.
 * @alias_of must not contain @container (the rendering would not
 * terminate).  @alias_of is given for an alias only.
 *
 * @container must live as long as the machine: the system memory, the
 * main RAM, or a region owned by @ms (pyqemu_board_machine_lifetime());
 * a device's region is refused, as its finalize would drop the new
 * region silently.
 *
 * Every region lives as long as the machine, unless
 * pyqemu_board_remove_region() removes it (an alias or a container);
 * pyqemu_board_unmap_region() takes one out of its container.  NULL
 * with @errp set, before anything is allocated, if @size
 * is 0, the range wraps or does not fit in @container, @container is
 * an alias or not of machine lifetime, the region overlaps without
 * @overlap, a RAM block @name exists (RAM, ROM), or the alias target
 * is refused; or if the allocation fails.  The returned pointer is
 * borrowed.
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

/*
 * Whether @mr lives as long as the machine of this process
 * (current_machine): it is the system memory, the machine's main RAM,
 * or owned by the machine.  Such a region may contain the regions
 * that pyqemu_board_add_region() and the device MMIO mapping helpers
 * add; a device's region may not.  Needs the BQL.
 */
bool pyqemu_board_machine_lifetime(MemoryRegion *mr);

/*
 * Drop the reference that @alias, created by pyqemu_board_add_region()
 * on @ms, holds on its target's owner, once: true if it held one (the
 * record is gone afterwards), false if it holds none (a target owned by
 * @ms, or released already).  For the caller that removes @alias.
 */
bool pyqemu_board_alias_release(MachineState *ms, MemoryRegion *alias);

/*
 * The name of an alias created by pyqemu_board_add_region() on @ms
 * that holds a reference for a region of @obj or of an object below
 * @obj in the QOM tree (an embedded child), borrowed from the alias;
 * NULL if none does.  Destroying @obj would unrealize the target under
 * the alias.  Needs the BQL.
 */
const char *pyqemu_board_alias_holding(MachineState *ms, Object *obj);

/*
 * Take @mr, a region that pyqemu_board_add_region() created on @ms, out
 * of its container (memory_region_del_subregion()), once the machine's
 * init has started (the construction hook, or a ready machine with the
 * VM stopped), with the BQL held.  The region stays the machine's: its
 * QOM path resolves, and an alias keeps the reference it holds on its
 * target's owner.  False with @errp set, changing nothing, if @mr is
 * not such a region (a device's region, the main RAM, the system
 * memory), is not mapped, or is the target of a mapped alias
 * (mr->mapped_via_alias).
 */
bool pyqemu_board_unmap_region(MachineState *ms, MemoryRegion *mr,
                               Error **errp);

/*
 * Destroy @mr, an alias or a container that pyqemu_board_add_region()
 * created on @ms, under the conditions of pyqemu_board_unmap_region():
 * unmap it if it is mapped, then drop the reference an alias holds on
 * its target's owner (pyqemu_board_alias_release()), unparent it, which
 * finalizes it, and free it.  @mr is dangling afterwards.  False with
 * @errp set, changing nothing, if pyqemu_board_unmap_region() would
 * refuse @mr for another reason than not being mapped, if it is RAM or
 * ROM (never destroyed while the machine lives: docs/devel/memory.rst),
 * a container with subregions, the target of any alias in the QOM tree
 * (mapped or not), or referenced besides by the machine's child
 * property.  Not detected: @mr as the root of an AddressSpace, whose
 * list is private to the memory core; the high-level API creates none.
 */
bool pyqemu_board_remove_region(MachineState *ms, MemoryRegion *mr,
                                Error **errp);

#endif /* PYQEMU_BOARD_H */
