/*
 * The pyqemu-board machine type and its construction hook (D20, M1)
 *
 * A generic, empty machine whose init calls one construction hook,
 * registered on the machine instance (not in a global) between
 * qemu_init() with -preconfig and qemu_exit_preconfig().  The Python
 * extension's hook builds the machine; C callbacks stay in C and the
 * hook is the one place where C calls Python.
 *
 * A failing hook does not exit: its error is kept on the machine,
 * machine creation finishes on the partial machine and the caller
 * takes the error with pyqemu_board_take_error() (Q4=F2).
 *
 * The defaults are null-machine's (hw/core/null-machine.c), without
 * its CPU, RAM mapping and -kernel handling: the hook creates and maps
 * what the machine has.  One machine per process, as for every QEMU
 * machine (current_machine).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qapi/qapi-commands-block-core.h"
#include "qapi/qapi-commands-char.h"
#include "qapi/qapi-commands-net.h"
#include "qapi/qapi-visit-block-core.h"
#include "qapi/qapi-visit-char.h"
#include "qapi/qapi-visit-net.h"
#include "block/block.h"
#include "system/block-backend.h"
#include "qapi/qobject-input-visitor.h"
#include "qobject/qjson.h"
#include "qobject/qobject.h"
#include "chardev/char.h"
#include "qemu/cutils.h"
#include "qemu/id.h"
#include "qemu/main-loop.h"
#include "qom/object.h"
#include "hw/core/boards.h"
#include "hw/core/cpu.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "migration/blocker.h"
#include "migration/vmstate.h"
#include "qemu/rcu.h"
#include "system/address-spaces.h"
#include "system/memory.h"
#include "system/ramblock.h"
#include "system/reset.h"
#include "exec/gdbstub.h"
#include "qemu/target-info.h"
#include "system/tcg.h"
#include "hw/core/loader.h"
#include "elf.h"
#ifdef CONFIG_TCG
#include "exec/translation-block.h"
#endif
#include "pyqemu-board.h"

OBJECT_DECLARE_SIMPLE_TYPE(PyqemuBoardState, PYQEMU_BOARD)

/*
 * An alias whose target belongs to another object than the machine (a
 * device, or the memory backend of the main RAM).  The alias holds a
 * reference on @holder, the separately allocated object that the
 * target's @owner lives in (pyqemu_board_heap_owner()): @owner itself,
 * or the parent that embeds it.  pyqemu_board_alias_release() or the
 * machine's finalize drops it once.  @owner is borrowed; @holder keeps
 * it allocated.
 */
typedef struct PyqemuBoardAliasRef {
    MemoryRegion *alias;
    Object *owner;
    Object *holder;
    QTAILQ_ENTRY(PyqemuBoardAliasRef) next;
} PyqemuBoardAliasRef;

/*
 * The priority of a view's base: below the regions mapped into the view
 * without a priority (0), as virt maps the system memory in its secure
 * container (D65).
 */
#define PYQEMU_BOARD_VIEW_BASE_PRIORITY ((-1))

/*
 * An address-space view (D65): @root, an unmapped container of the
 * whole 64-bit space owned by the machine (its QOM child), @base, an
 * alias of the system memory inside @root at a low priority or NULL, and
 * @as, the AddressSpace rendered from @root.  All three live as long as
 * the machine: address_space_init() takes a reference on @root's owner,
 * the machine, which QEMU never finalizes (as for virt's
 * "secure-memory" container and the CPU address spaces over it).
 */
typedef struct PyqemuBoardView {
    MemoryRegion *root;
    MemoryRegion *base;
    AddressSpace *as;
} PyqemuBoardView;

struct PyqemuBoardState {
    MachineState parent_obj;

    /* set by pyqemu_board_set_hook(), cleared by the init */
    PyqemuBoardHook hook;
    void *opaque;
    /* the hook's error, until pyqemu_board_take_error() */
    Error *hook_err;
    /* the init ran (with or without a hook) */
    bool hook_ran;
    /* the aliases that hold a reference on their target's owner */
    QTAILQ_HEAD(, PyqemuBoardAliasRef) alias_refs;
    /*
     * The regions pyqemu_board_add_region() allocated (g_new0()), until
     * pyqemu_board_remove_region() frees one: a set of MemoryRegion *.
     */
    GHashTable *regions;
    /* the views of pyqemu_board_add_view(), PyqemuBoardView * */
    GPtrArray *views;
    /*
     * D70: the migration blocker of the machine's shared RAM, added
     * with the first RAM_FD region and removed by the finalize
     */
    Error *shared_blocker;
    /*
     * D69: the direct-boot CPU reset states of
     * pyqemu_board_set_cpu_boot(), PyqemuBoardCpuBoot *, each a
     * registered reset handler until the finalize
     */
    GPtrArray *cpu_boot;
    /*
     * D69 (2B): the direct-boot images of pyqemu_board_add_boot_image(),
     * PyqemuBoardBootImage *, written again at every system reset by one
     * reset handler registered with the first image
     */
    GPtrArray *boot_images;
    /*
     * D68: the ranges pyqemu_board_load() loaded, PyqemuBoardLoaded *,
     * for its overlap check; the data is in QEMU's ROM list
     */
    GPtrArray *loads;
};

/*
 * D67: the hook has built the machine; its realized CPUs must be the
 * count the machine was configured for (-smp cpus=N).  A low-level
 * construction that never configured -smp (smp.cpus at default_cpus)
 * and realized no CPU is the empty test machine and stays allowed.
 */
static void pyqemu_board_check_cpus(MachineState *ms, Error **errp)
{
    MachineClass *mc = MACHINE_GET_CLASS(ms);
    CPUState *cpu;
    unsigned count = 0;

    CPU_FOREACH(cpu) {
        count++;
    }
    if (count == ms->smp.cpus ||
        (count == 0 && ms->smp.cpus == mc->default_cpus)) {
        return;
    }
    error_setg(errp, "the construction hook realized %u CPUs; the machine "
               "was configured for %u (-smp cpus=%u)", count,
               ms->smp.cpus, ms->smp.cpus);
}

static void pyqemu_board_init(MachineState *ms)
{
    PyqemuBoardState *s = PYQEMU_BOARD(ms);
    PyqemuBoardHook hook = s->hook;
    void *opaque = s->opaque;
    Error *err = NULL;

    assert(bql_locked());
    assert(!s->hook_ran);
    s->hook = NULL;
    s->opaque = NULL;
    s->hook_ran = true;
    if (hook && !hook(ms, opaque, &err)) {
        if (!err) {
            error_setg(&err, "the pyqemu-board construction hook failed "
                       "without an error");
        }
        s->hook_err = err;
    } else if (err) {
        /* success with an error set is a hook bug: keep the error */
        s->hook_err = err;
    } else {
        pyqemu_board_check_cpus(ms, &err);
        s->hook_err = err;
    }
}

MachineState *pyqemu_board_current(Error **errp)
{
    if (!current_machine ||
        !object_dynamic_cast(OBJECT(current_machine), TYPE_PYQEMU_BOARD)) {
        error_setg(errp, "the machine of this process is not a "
                   "pyqemu-board");
        return NULL;
    }
    if (phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "the pyqemu-board is already initialized");
        return NULL;
    }
    return current_machine;
}

bool pyqemu_board_set_hook(MachineState *ms, PyqemuBoardHook hook,
                           void *opaque, Error **errp)
{
    PyqemuBoardState *s;

    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD)) {
        error_setg(errp, "%s is not a pyqemu-board",
                   object_get_typename(OBJECT(ms)));
        return false;
    }
    s = PYQEMU_BOARD(ms);
    if (!hook) {
        error_setg(errp, "no construction hook");
        return false;
    }
    if (s->hook_ran || phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "the pyqemu-board is already initialized");
        return false;
    }
    if (s->hook) {
        error_setg(errp, "the pyqemu-board already has a construction hook");
        return false;
    }
    s->hook = hook;
    s->opaque = opaque;
    return true;
}

bool pyqemu_board_take_error(MachineState *ms, Error **errp)
{
    PyqemuBoardState *s;

    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD)) {
        error_setg(errp, "%s is not a pyqemu-board",
                   object_get_typename(OBJECT(ms)));
        return false;
    }
    s = PYQEMU_BOARD(ms);
    if (!s->hook_ran) {
        error_setg(errp, "the pyqemu-board is not initialized");
        return false;
    }
    if (s->hook_err) {
        error_propagate(errp, s->hook_err);
        s->hook_err = NULL;
        return false;
    }
    return true;
}

void pyqemu_board_error(Error **errp, const char *msg)
{
    error_setg(errp, "%s", msg);
}

unsigned pyqemu_board_smp_max_cpus(MachineState *ms)
{
    assert(bql_locked());
    return ms->smp.max_cpus;
}

/*
 * Whether @mr is the base alias of a view of the machine of this
 * process: the background that the regions of the view overlay.
 */
static bool pyqemu_board_is_view_base(MemoryRegion *mr)
{
    PyqemuBoardState *s;
    guint i;

    if (!current_machine ||
        !object_dynamic_cast(OBJECT(current_machine), TYPE_PYQEMU_BOARD)) {
        return false;
    }
    s = PYQEMU_BOARD(current_machine);
    for (i = 0; i < s->views->len; i++) {
        PyqemuBoardView *v = g_ptr_array_index(s->views, i);

        if (v->base == mr) {
            return true;
        }
    }
    return false;
}

bool pyqemu_board_overlap_in(MemoryRegion *container, uint64_t base,
                             uint64_t size, const char **name)
{
    MemoryRegion *other;
    Int128 start = int128_make64(base);
    Int128 end = int128_add(start, int128_make64(size));

    assert(bql_locked());
    QTAILQ_FOREACH(other, &container->subregions, subregions_link) {
        Int128 ostart = int128_make64(other->addr);
        Int128 oend = int128_add(ostart, other->size);

        /* a view's base is a background at a lower priority (D65) */
        if (pyqemu_board_is_view_base(other)) {
            continue;
        }
        if (other->enabled && int128_lt(start, oend) &&
            int128_lt(ostart, end)) {
            *name = memory_region_name(other);
            return true;
        }
    }
    *name = NULL;
    return false;
}

bool pyqemu_board_overlap(uint64_t base, uint64_t size, const char **name)
{
    return pyqemu_board_overlap_in(get_system_memory(), base, size, name);
}

static const char *const pyqemu_board_region_kinds[] = {
    [PYQEMU_BOARD_RAM] = "RAM",
    [PYQEMU_BOARD_ROM] = "ROM",
    [PYQEMU_BOARD_CONTAINER] = "container",
    [PYQEMU_BOARD_ALIAS] = "alias",
    [PYQEMU_BOARD_RAM_FD] = "shared RAM",
};

/*
 * The separately allocated object whose allocation @owner lives in:
 * @owner if object_new() allocated it (obj->free is set), else the
 * nearest QOM ancestor that was; an embedded child (object_initialize())
 * is freed with the parent that embeds it, so a reference on the child
 * alone does not keep its memory.  NULL, with *@machine true, if the walk
 * reaches @ms first (the object lives as long as the machine); NULL,
 * with *@machine false, if it reaches the root without one.  The QOM
 * parent chain is a tree, so the walk ends.
 */
static Object *pyqemu_board_heap_owner(MachineState *ms, Object *owner,
                                       bool *machine)
{
    Object *o;

    for (o = owner; o; o = o->parent) {
        if (o == OBJECT(ms)) {
            *machine = true;
            return NULL;
        }
        if (o->free) {
            *machine = false;
            return o;
        }
    }
    *machine = false;
    return NULL;
}

static bool pyqemu_board_lifetime_ok(MachineState *ms, MemoryRegion *mr)
{
    return mr == get_system_memory() || (ms && mr == ms->ram) ||
           (ms && mr->owner == OBJECT(ms));
}

bool pyqemu_board_machine_lifetime(MemoryRegion *mr)
{
    return pyqemu_board_lifetime_ok(current_machine, mr);
}

/*
 * Whether rendering @from reaches @to through its subregions and alias
 * targets: an alias of @from mapped in @to would make the memory core's
 * rendering recurse forever.  The existing graph is acyclic.
 */
static bool pyqemu_board_region_reaches(MemoryRegion *from, MemoryRegion *to)
{
    MemoryRegion *sub;

    if (from == to) {
        return true;
    }
    if (from->alias) {
        return pyqemu_board_region_reaches(from->alias, to);
    }
    QTAILQ_FOREACH(sub, &from->subregions, subregions_link) {
        if (pyqemu_board_region_reaches(sub, to)) {
            return true;
        }
    }
    return false;
}

/*
 * The checks of a RAM_FD region's file before anything is allocated:
 * page-aligned @size and @offset (mmap()), and a file that already
 * holds [@offset, @offset + @size).  qemu_ram_alloc_from_fd() would
 * grow an empty file, which would change the shared object under the
 * other processes; it is refused here instead.
 */
static bool pyqemu_board_check_fd(const char *name, int fd, uint64_t offset,
                                  uint64_t size, Error **errp)
{
    uint64_t page = qemu_real_host_page_size();
    struct stat st;

    if (size % page || offset % page) {
        error_setg(errp, "shared RAM %s: size 0x%" PRIx64 " and offset 0x%"
                   PRIx64 " must be multiples of the host page size 0x%"
                   PRIx64, name, size, offset, page);
        return false;
    }
    if (fstat(fd, &st) < 0) {
        error_setg_errno(errp, errno, "shared RAM %s: file descriptor %d",
                         name, fd);
        return false;
    }
    if (!S_ISREG(st.st_mode)) {
        error_setg(errp, "shared RAM %s: file descriptor %d is not a "
                   "regular file or memfd", name, fd);
        return false;
    }
    if (offset + size < offset || offset + size > (uint64_t)st.st_size) {
        error_setg(errp, "shared RAM %s: window 0x%" PRIx64 "+0x%" PRIx64
                   " is outside the file of 0x%" PRIx64 " bytes", name,
                   offset, size, (uint64_t)st.st_size);
        return false;
    }
    return true;
}

MemoryRegion *pyqemu_board_add_region(MachineState *ms,
                                      PyqemuBoardRegionKind kind,
                                      const char *name, uint64_t size,
                                      MemoryRegion *alias_of,
                                      uint64_t alias_offset,
                                      int fd, uint64_t fd_offset,
                                      bool map, MemoryRegion *container,
                                      uint64_t base, bool overlap,
                                      int priority, Error **errp)
{
    PyqemuBoardState *s;
    const char *what;
    MemoryRegion *mr;
    const char *other;
    bool exists;
    Object *holder = NULL;
    bool machine_owned;
    int dup_fd = -1;
    bool new_blocker = false;

    assert(bql_locked());
    assert((unsigned)kind < ARRAY_SIZE(pyqemu_board_region_kinds));
    what = pyqemu_board_region_kinds[kind];
    /* the init sets hook_ran before it calls the hook */
    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD) ||
        !PYQEMU_BOARD(ms)->hook_ran ||
        phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "%s is added inside the pyqemu-board "
                   "construction hook only", what);
        return NULL;
    }
    s = PYQEMU_BOARD(ms);
    if (!name) {
        error_setg(errp, "a %s needs a name", what);
        return NULL;
    }
    if (!size || base + size - 1 < base) {
        error_setg(errp, "%s %s: empty or wrapping range", what, name);
        return NULL;
    }
    if (!map && (container || base || overlap)) {
        error_setg(errp, "%s %s: an unmapped region has no container, "
                   "base or priority", what, name);
        return NULL;
    }
    if (kind == PYQEMU_BOARD_RAM_FD ? fd < 0 :
        (fd != -1 || fd_offset)) {
        error_setg(errp, "%s %s: a shared RAM region, and only one, has a "
                   "file descriptor and an offset in it", what, name);
        return NULL;
    }
    if (kind == PYQEMU_BOARD_RAM_FD &&
        !pyqemu_board_check_fd(name, fd, fd_offset, size, errp)) {
        return NULL;
    }
    if (!container) {
        container = get_system_memory();
    }
    if (container->alias) {
        error_setg(errp, "%s %s: the container %s is an alias, whose "
                   "subregions are not rendered", what, name,
                   memory_region_name(container));
        return NULL;
    }
    if (!pyqemu_board_lifetime_ok(ms, container)) {
        /*
         * memory_region_finalize() of a device's region would drop the
         * machine's region from it silently when the device goes.
         */
        error_setg(errp, "%s %s: the container %s is not the system "
                   "memory, the main RAM or a region owned by the machine "
                   "(a device's region is refused)", what, name,
                   memory_region_name(container));
        return NULL;
    }
    if (int128_gt(int128_add(int128_make64(base), int128_make64(size)),
                  container->size)) {
        error_setg(errp, "%s %s does not fit in the container %s", what,
                   name, memory_region_name(container));
        return NULL;
    }
    if ((kind == PYQEMU_BOARD_ALIAS) != (alias_of != NULL)) {
        error_setg(errp, "%s %s: an alias, and only an alias, has a target",
                   what, name);
        return NULL;
    }
    if (alias_of) {
        /*
         * The target is the machine's, its main RAM or a device's; an
         * ownerless region (the system memory) is refused.  A target
         * owned by another object than the machine is referenced below.
         */
        if (alias_of->owner != OBJECT(ms) && alias_of != ms->ram &&
            !(alias_of->owner &&
              object_dynamic_cast(alias_of->owner, TYPE_DEVICE))) {
            error_setg(errp, "alias %s: the target %s is not owned by the "
                       "machine or a device", name,
                       memory_region_name(alias_of));
            return NULL;
        }
        if (alias_of->owner && alias_of->owner != OBJECT(ms)) {
            holder = pyqemu_board_heap_owner(ms, alias_of->owner,
                                             &machine_owned);
            if (!holder && !machine_owned) {
                error_setg(errp, "alias %s: the owner of the target %s is "
                           "not allocated by QOM, nor embedded in an object "
                           "that is", name, memory_region_name(alias_of));
                return NULL;
            }
        }
        if (int128_gt(int128_add(int128_make64(alias_offset),
                                 int128_make64(size)),
                      alias_of->size)) {
            error_setg(errp, "alias %s: offset 0x%" PRIx64 " size 0x%"
                       PRIx64 " is outside the target %s", name,
                       alias_offset, size, memory_region_name(alias_of));
            return NULL;
        }
        if (map && pyqemu_board_region_reaches(alias_of, container)) {
            error_setg(errp, "alias %s: the target %s contains the "
                       "container %s", name, memory_region_name(alias_of),
                       memory_region_name(container));
            return NULL;
        }
    }
    if (map && !overlap &&
        pyqemu_board_overlap_in(container, base, size, &other)) {
        error_setg(errp, "%s %s overlaps the region %s", what, name,
                   other ? other : "(unnamed)");
        return NULL;
    }
    if (kind == PYQEMU_BOARD_RAM || kind == PYQEMU_BOARD_ROM ||
        kind == PYQEMU_BOARD_RAM_FD) {
        /* qemu_ram_set_idstr() aborts on a duplicate RAM block name */
        WITH_RCU_READ_LOCK_GUARD() {
            exists = qemu_ram_block_by_name(name) != NULL;
        }
        if (exists) {
            error_setg(errp, "a RAM block %s exists", name);
            return NULL;
        }
    }
    if (kind == PYQEMU_BOARD_RAM_FD) {
        /*
         * The region maps a duplicate, which its RAM block owns from a
         * successful init on (reclaim_ramblock() closes it); @fd stays
         * the caller's.
         */
        dup_fd = qemu_dup_flags(fd, O_CLOEXEC);
        if (dup_fd < 0) {
            error_setg_errno(errp, errno, "shared RAM %s: cannot duplicate "
                             "the file descriptor %d", name, fd);
            return NULL;
        }
        /* migrate and savevm refuse a machine with shared RAM (D70) */
        if (!s->shared_blocker) {
            error_setg(&s->shared_blocker, "the pyqemu-board machine has "
                       "shared RAM (%s), which another process maps; it is "
                       "neither migrated nor snapshotted (D70)", name);
            if (migrate_add_blocker(&s->shared_blocker, errp) < 0) {
                /* migrate_add_blocker() freed the reason */
                close(dup_fd);
                return NULL;
            }
            new_blocker = true;
        }
    }

    /*
     * Owned by the machine's QOM tree from here on; freed only by
     * pyqemu_board_remove_region() (an alias or a container).
     */
    mr = g_new0(MemoryRegion, 1);
    switch (kind) {
    case PYQEMU_BOARD_RAM:
    case PYQEMU_BOARD_ROM:
        if (!memory_region_init_ram_flags_nomigrate(mr, OBJECT(ms), name,
                                                    size, 0, errp)) {
            /* the failed init unparented and finalized the region */
            g_free(mr);
            return NULL;
        }
        /* as memory_region_init_rom(), before the region is mapped */
        mr->readonly = kind == PYQEMU_BOARD_ROM;
        /*
         * memory_region_init_ram() and _rom() take a device owner only,
         * so the region is registered for migration under its global
         * name, as machine_consume_memdev() does for the main RAM.
         */
        vmstate_register_ram_global(mr);
        break;
    case PYQEMU_BOARD_CONTAINER:
        memory_region_init(mr, OBJECT(ms), name, size);
        break;
    case PYQEMU_BOARD_ALIAS:
        memory_region_init_alias(mr, OBJECT(ms), name, alias_of,
                                 alias_offset, size);
        /*
         * memory_region_init_alias() takes no reference on the target:
         * hold the allocation its owner lives in, so that it cannot be
         * finalized before the alias.  Never the machine (a cycle): a
         * target of the machine's lifetime has no holder.
         */
        if (holder) {
            PyqemuBoardAliasRef *ref = g_new0(PyqemuBoardAliasRef, 1);

            object_ref(holder);
            ref->alias = mr;
            ref->owner = alias_of->owner;
            ref->holder = holder;
            QTAILQ_INSERT_TAIL(&PYQEMU_BOARD(ms)->alias_refs, ref, next);
        }
        break;
    case PYQEMU_BOARD_RAM_FD:
        if (!memory_region_init_ram_from_fd(mr, OBJECT(ms), name, size,
                                            RAM_SHARED, dup_fd, fd_offset,
                                            errp)) {
            /* the RAM block did not take the duplicate */
            close(dup_fd);
            if (new_blocker) {
                migrate_del_blocker(&s->shared_blocker);
            }
            g_free(mr);
            return NULL;
        }
        /*
         * The RAM block's name, for "info ramblock" and the duplicate
         * check above, without vmstate_register_ram(): the region is
         * not migratable (qemu_ram_is_migratable() stays false).
         */
        qemu_ram_set_idstr(mr->ram_block, name, NULL);
        break;
    default:
        g_assert_not_reached();
    }
    g_hash_table_add(s->regions, mr);
    if (!map) {
        return mr;
    }
    if (overlap) {
        memory_region_add_subregion_overlap(container, base, mr, priority);
    } else {
        memory_region_add_subregion(container, base, mr);
    }
    return mr;
}

MemoryRegion *pyqemu_board_add_ram(MachineState *ms, const char *name,
                                   uint64_t base, uint64_t size,
                                   Error **errp)
{
    return pyqemu_board_add_region(ms, PYQEMU_BOARD_RAM, name, size, NULL, 0,
                                   -1, 0, true, NULL, base, false, 0, errp);
}

MemoryRegion *pyqemu_board_ram(MachineState *ms)
{
    return ms->ram;
}

bool pyqemu_board_alias_release(MachineState *ms, MemoryRegion *alias)
{
    PyqemuBoardState *s;
    PyqemuBoardAliasRef *ref;

    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD)) {
        return false;
    }
    s = PYQEMU_BOARD(ms);
    QTAILQ_FOREACH(ref, &s->alias_refs, next) {
        if (ref->alias == alias) {
            QTAILQ_REMOVE(&s->alias_refs, ref, next);
            object_unref(ref->holder);
            g_free(ref);
            return true;
        }
    }
    return false;
}

const char *pyqemu_board_alias_holding(MachineState *ms, Object *obj)
{
    PyqemuBoardAliasRef *ref;
    Object *o;

    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD)) {
        return NULL;
    }
    QTAILQ_FOREACH(ref, &PYQEMU_BOARD(ms)->alias_refs, next) {
        /* the target's owner, or an ancestor below the machine */
        for (o = ref->owner; o && o != OBJECT(ms); o = o->parent) {
            if (o == obj) {
                return memory_region_name(ref->alias);
            }
        }
    }
    return NULL;
}

/* Whether @o is @obj or below it in the QOM tree. */
static bool pyqemu_board_is_below(Object *o, Object *obj)
{
    for (; o; o = o->parent) {
        if (o == obj) {
            return true;
        }
    }
    return false;
}

/*
 * The name of a link property of @src whose target is @obj or an object
 * below it (an embedded child, or a region it owns), borrowed from the
 * property; NULL if none is.
 */
static const char *pyqemu_board_link_into(Object *src, Object *obj)
{
    ObjectPropertyIterator iter;
    ObjectProperty *prop;

    object_property_iter_init(&iter, src);
    while ((prop = object_property_iter_next(&iter))) {
        Object *target;

        if (!prop->type || !g_str_has_prefix(prop->type, "link<")) {
            continue;
        }
        /* an unset link is NULL; a getter error is no target either */
        target = object_property_get_link(src, prop->name, NULL);
        if (!target) {
            continue;
        }
        /*
         * A bus's "child[n]" link to a device plugged into it: the
         * device's unrealize and unparent take it out of the bus.
         */
        if (object_dynamic_cast(src, TYPE_BUS) &&
            object_dynamic_cast(target, TYPE_DEVICE) &&
            DEVICE(target)->parent_bus == BUS(src)) {
            continue;
        }
        if (pyqemu_board_is_below(target, obj)) {
            return prop->name;
        }
    }
    return NULL;
}

typedef struct PyqemuBoardLinkScan {
    Object *obj;
    Object *holder;
    const char *prop;
} PyqemuBoardLinkScan;

/* object_child_foreach_recursive(): a link of @child into scan->obj */
static int pyqemu_board_link_scan(Object *child, void *opaque)
{
    PyqemuBoardLinkScan *scan = opaque;

    /* the links of the object itself and its children go with it */
    if (pyqemu_board_is_below(child, scan->obj)) {
        return 0;
    }
    scan->prop = pyqemu_board_link_into(child, scan->obj);
    if (scan->prop) {
        scan->holder = child;
        return 1;
    }
    return 0;
}

const char *pyqemu_board_link_holding(Object *src, Object *obj,
                                      Object **holder)
{
    PyqemuBoardLinkScan scan = { .obj = obj };

    assert(bql_locked());
    if (src) {
        scan.prop = pyqemu_board_is_below(src, obj) ? NULL :
                    pyqemu_board_link_into(src, obj);
        scan.holder = scan.prop ? src : NULL;
    } else {
        object_child_foreach_recursive(object_get_root(),
                                       pyqemu_board_link_scan, &scan);
    }
    *holder = scan.holder;
    return scan.prop;
}

/* The handler of pyqemu_board_irq_invert(): @opaque is the target IRQ */
static void pyqemu_board_irq_not(void *opaque, int n, int level)
{
    qemu_set_irq(opaque, !level);
}

Object *pyqemu_board_irq_invert(Object *target)
{
    qemu_irq irq;

    assert(bql_locked());
    irq = qemu_allocate_irq(pyqemu_board_irq_not, object_ref(target), 0);
    /*
     * The handler's opaque is the storage of a read-only strong link:
     * the new IRQ holds its reference on @target until it is finalized,
     * and pyqemu_board_link_holding() sees the link into @target's
     * device.  Connecting the new IRQ parents it under
     * /machine/unattached, where it stays for the machine's life: the
     * machine's teardown finalizes it, dropping @target after the
     * source's link to it is gone.  While it exists, Device.destroy()
     * of @target's device is refused (the line is held), which is
     * intended: the inverter would otherwise call into a freed device.
     */
    object_property_add_link(OBJECT(irq), "target", TYPE_IRQ,
                             (Object **)&irq->opaque, NULL,
                             OBJ_PROP_LINK_STRONG);
    /* as qemu_irq_invert(): the target is high until the source drives it */
    qemu_irq_raise(IRQ(target));
    return OBJECT(irq);
}

/*
 * The checks that pyqemu_board_unmap_region() and _remove_region() share:
 * @ms is a pyqemu-board whose init ran, @mr is a region that
 * pyqemu_board_add_region() created on it and still exists, and no
 * mapped alias shows @mr (taking it out of the memory map, or freeing
 * it, would change what that alias renders, or leave it dangling).
 */
static PyqemuBoardState *pyqemu_board_region_check(MachineState *ms,
                                                   MemoryRegion *mr,
                                                   const char *what,
                                                   Error **errp)
{
    PyqemuBoardState *s;

    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD) ||
        !PYQEMU_BOARD(ms)->hook_ran) {
        error_setg(errp, "a region is %s from an initialized pyqemu-board "
                   "only", what);
        return NULL;
    }
    s = PYQEMU_BOARD(ms);
    if (!g_hash_table_contains(s->regions, mr)) {
        error_setg(errp, "the region %s is not one the machine created "
                   "(a device's region, the main RAM or the system memory "
                   "is not %s)", memory_region_name(mr), what);
        return NULL;
    }
    if (mr->mapped_via_alias) {
        error_setg(errp, "the region %s is the target of a mapped alias; "
                   "it is not %s", memory_region_name(mr), what);
        return NULL;
    }
    return s;
}

bool pyqemu_board_unmap_region(MachineState *ms, MemoryRegion *mr,
                               Error **errp)
{
    if (!pyqemu_board_region_check(ms, mr, "unmapped", errp)) {
        return false;
    }
    if (!mr->container) {
        error_setg(errp, "the region %s is not mapped",
                   memory_region_name(mr));
        return false;
    }
    memory_region_del_subregion(mr->container, mr);
    return true;
}

/* object_child_foreach_recursive(): whether @obj is an alias of @opaque */
static int pyqemu_board_is_alias_of(Object *obj, void *opaque)
{
    MemoryRegion *mr = (MemoryRegion *)object_dynamic_cast(obj,
                                                           TYPE_MEMORY_REGION);

    return mr && mr->alias == opaque;
}

bool pyqemu_board_remove_region(MachineState *ms, MemoryRegion *mr,
                                Error **errp)
{
    PyqemuBoardState *s = pyqemu_board_region_check(ms, mr, "removed", errp);

    if (!s) {
        return false;
    }
    if (mr->ram || mr->terminates) {
        /* docs/devel/memory.rst, "Region lifecycle" */
        error_setg(errp, "the region %s is RAM or ROM, which is never "
                   "destroyed while the machine lives; only an alias or a "
                   "container is removed", memory_region_name(mr));
        return false;
    }
    if (!QTAILQ_EMPTY(&mr->subregions)) {
        error_setg(errp, "the container %s has subregions; removing it "
                   "would drop them", memory_region_name(mr));
        return false;
    }
    /* an unmapped alias still points at its target */
    if (object_child_foreach_recursive(object_get_root(),
                                       pyqemu_board_is_alias_of, mr)) {
        error_setg(errp, "the region %s is the target of an alias; remove "
                   "the alias first", memory_region_name(mr));
        return false;
    }
    /*
     * The machine's child property holds the one reference: anything
     * else (a link property, a handle) would outlive the g_free() below.
     */
    if (OBJECT(mr)->ref != 1) {
        error_setg(errp, "the region %s is referenced by something else "
                   "than the machine", memory_region_name(mr));
        return false;
    }
    assert(!OBJECT(mr)->free);

    /*
     * Unmap first, then drop the reference the alias held on its
     * target's owner: the target is not finalized while it is mapped
     * through the alias.  No flat view refers to an alias or container
     * (memory.rst), so the region can go right after the transaction.
     */
    if (mr->container) {
        memory_region_del_subregion(mr->container, mr);
    }
    pyqemu_board_alias_release(ms, mr);
    g_hash_table_remove(s->regions, mr);
    /* the last reference: memory_region_finalize() runs here */
    object_unparent(OBJECT(mr));
    g_free(mr);
    return true;
}

bool pyqemu_board_flush_code(MachineState *ms, MemoryRegion *mr,
                             uint64_t offset, uint64_t size, Error **errp)
{
    MemoryRegion *target = mr;
    uint64_t start = offset;

    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD) ||
        !PYQEMU_BOARD(ms)->hook_ran) {
        error_setg(errp, "the code of shared RAM is flushed on an "
                   "initialized pyqemu-board only");
        return false;
    }
    if (!size || offset + size < offset ||
        int128_gt(int128_make64(offset + size), mr->size)) {
        error_setg(errp, "flush_code: range 0x%" PRIx64 "+0x%" PRIx64
                   " is empty or outside the region %s", offset, size,
                   memory_region_name(mr));
        return false;
    }
    /* an alias window shows [alias_offset, +size) of its target */
    while (target->alias) {
        start += target->alias_offset;
        target = target->alias;
    }
    if (!g_hash_table_contains(PYQEMU_BOARD(ms)->regions, target) ||
        !target->ram_block || memory_region_get_fd(target) < 0 ||
        !qemu_ram_is_shared(target->ram_block)) {
        error_setg(errp, "flush_code: the region %s is not shared RAM of "
                   "the machine, nor an alias window of it",
                   memory_region_name(mr));
        return false;
    }
#ifdef CONFIG_TCG
    if (tcg_enabled()) {
        ram_addr_t ram = memory_region_get_ram_addr(target) + start;

        tb_invalidate_phys_range(NULL, ram, ram + size - 1);
    }
#endif
    return true;
}

MemoryRegion *pyqemu_board_add_view(MachineState *ms, const char *name,
                                    bool base_system, Error **errp)
{
    PyqemuBoardState *s;
    PyqemuBoardView *v;
    g_autofree char *base_name = NULL;
    guint i;

    assert(bql_locked());
    /* the init sets hook_ran before it calls the hook */
    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD) ||
        !PYQEMU_BOARD(ms)->hook_ran ||
        phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "a view is added inside the pyqemu-board "
                   "construction hook only");
        return NULL;
    }
    s = PYQEMU_BOARD(ms);
    if (!name || !*name) {
        error_setg(errp, "a view needs a name");
        return NULL;
    }
    for (i = 0; i < s->views->len; i++) {
        PyqemuBoardView *o = g_ptr_array_index(s->views, i);

        if (!strcmp(memory_region_name(o->root), name)) {
            error_setg(errp, "a view %s exists", name);
            return NULL;
        }
    }

    /*
     * The machine's QOM children from here on, never removed; the views
     * are not in s->regions, so pyqemu_board_unmap_region() and
     * _remove_region() refuse them.
     */
    v = g_new0(PyqemuBoardView, 1);
    v->root = g_new0(MemoryRegion, 1);
    memory_region_init(v->root, OBJECT(ms), name, UINT64_MAX);
    if (base_system) {
        /*
         * An alias rather than the system memory itself, as virt does
         * (hw/arm/virt.c): a region has one container, and several views
         * may show the system memory.  The system memory has no owner and
         * is never freed, so the alias holds no reference.
         */
        base_name = g_strdup_printf("%s-system", name);
        v->base = g_new0(MemoryRegion, 1);
        memory_region_init_alias(v->base, OBJECT(ms), base_name,
                                 get_system_memory(), 0, UINT64_MAX);
        memory_region_add_subregion_overlap(v->root, 0, v->base,
                                            PYQEMU_BOARD_VIEW_BASE_PRIORITY);
    }
    v->as = g_new0(AddressSpace, 1);
    address_space_init(v->as, v->root, name);
    g_ptr_array_add(s->views, v);
    return v->root;
}

AddressSpace *pyqemu_board_view_as(MachineState *ms, MemoryRegion *mr)
{
    PyqemuBoardState *s;
    guint i;

    assert(bql_locked());
    if (mr == get_system_memory()) {
        return &address_space_memory;
    }
    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD)) {
        return NULL;
    }
    s = PYQEMU_BOARD(ms);
    for (i = 0; i < s->views->len; i++) {
        PyqemuBoardView *v = g_ptr_array_index(s->views, i);

        if (v->root == mr) {
            return v->as;
        }
    }
    return NULL;
}

MemTxResult pyqemu_board_as_rw(AddressSpace *as, uint64_t addr,
                               const PyqemuMemAttrs *a, void *buf,
                               uint64_t len, bool is_write)
{
    MemTxAttrs attrs = pyqemu_mem_attrs(a);

    assert(bql_locked());
    if (is_write) {
        return address_space_write(as, addr, attrs, buf, len);
    }
    return address_space_read(as, addr, attrs, buf, len);
}

MemoryRegion *pyqemu_board_cpu_as_root(CPUState *cpu,
                                       const PyqemuMemAttrs *a)
{
    AddressSpace *as;

    assert(bql_locked());
    /* cpu_address_space_init() sizes cpu_ases for indexes 0..max_as */
    if (!cpu->cpu_ases) {
        return NULL;
    }
    as = cpu_get_address_space(cpu,
                               cpu_asidx_from_attrs(cpu,
                                                    pyqemu_mem_attrs(a)));
    return as ? as->root : NULL;
}

/* the gdb stub register buffer holds the target's byte order */
static uint64_t pyqemu_board_reg_decode(const uint8_t *buf, unsigned width)
{
    uint64_t v = 0;
    unsigned i;

    for (i = 0; i < width; i++) {
        unsigned k = target_big_endian() ? i : width - 1 - i;

        v = (v << 8) | buf[k];
    }
    return v;
}

static void pyqemu_board_reg_encode(uint8_t *buf, unsigned width,
                                    uint64_t v)
{
    unsigned i;

    for (i = 0; i < width; i++) {
        unsigned k = target_big_endian() ? width - 1 - i : i;

        buf[k] = v & 0xff;
        v >>= 8;
    }
}

bool pyqemu_board_cpu_get_register(CPUState *cpu, int reg, uint64_t *value,
                                   unsigned *width, Error **errp)
{
    g_autoptr(GByteArray) buf = NULL;
    int len;

    assert(bql_locked());
    /*
     * gdb_read_register() does not range-check @reg: a negative one
     * reaches the core register hook (on Arm an out-of-bounds regs[]
     * read), so the range is checked here.
     */
    if (!cpu->gdb_regs || reg < 0 || reg >= cpu->gdb_num_regs) {
        error_setg(errp, "the CPU type %s has no register %d",
                   object_get_typename(OBJECT(cpu)), reg);
        return false;
    }
    buf = g_byte_array_new();
    len = gdb_read_register(cpu, buf, reg);
    if (len <= 0 || len > 8 || buf->len != (guint)len) {
        error_setg(errp, "the CPU type %s has no readable register %d of "
                   "at most 8 bytes", object_get_typename(OBJECT(cpu)),
                   reg);
        return false;
    }
    *value = pyqemu_board_reg_decode(buf->data, len);
    if (width) {
        *width = len;
    }
    return true;
}

int pyqemu_board_cpu_cluster_index(CPUState *cpu)
{
    assert(bql_locked());
    return cpu->cluster_index;
}

/*
 * One CPU's direct-boot reset state (D69), owned by the machine's
 * cpu_boot array; registered as a reset handler of its own.
 */
typedef struct PyqemuBoardCpuBoot {
    CPUState *cpu;
    PyqemuBoardFirmwareReset fw;
    int fw_level;
    unsigned n;
    int *regs;
    uint64_t *values;
    unsigned *widths;
    bool set_pc;
    uint64_t pc;
} PyqemuBoardCpuBoot;

static void pyqemu_board_cpu_boot_free(PyqemuBoardCpuBoot *b)
{
    g_free(b->regs);
    g_free(b->values);
    g_free(b->widths);
    g_free(b);
}

/* the hold phase, after the CPU's (registered before this handler) */
static void pyqemu_board_cpu_boot_reset(void *opaque)
{
    PyqemuBoardCpuBoot *b = opaque;
    uint8_t buf[8];
    unsigned i;

    /* the target's firmware emulation needs the freshly reset CPU */
    if (b->fw) {
        b->fw(b->cpu, b->fw_level);
    }
    for (i = 0; i < b->n; i++) {
        pyqemu_board_reg_encode(buf, b->widths[i], b->values[i]);
        /*
         * The result is not checked here: pyqemu_board_set_cpu_boot()
         * probed that the register takes a write of its width, and a
         * reset handler has no way to report a failure.
         */
        (void)gdb_write_register(b->cpu, buf, b->regs[i]);
    }
    if (b->set_pc) {
        CPU_GET_CLASS(b->cpu)->set_pc(b->cpu, b->pc);
    }
}

bool pyqemu_board_set_cpu_boot(MachineState *ms, CPUState *cpu, unsigned n,
                               const int *regs, const uint64_t *values,
                               bool set_pc, uint64_t pc,
                               PyqemuBoardFirmwareReset fw, int fw_level,
                               Error **errp)
{
    PyqemuBoardState *s;
    PyqemuBoardCpuBoot *b;
    CPUClass *cc = CPU_GET_CLASS(cpu);
    unsigned i;
    guint k;

    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD) ||
        !PYQEMU_BOARD(ms)->hook_ran ||
        phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "the CPU boot state is set inside the pyqemu-board "
                   "construction hook only");
        return false;
    }
    s = PYQEMU_BOARD(ms);
    if (!DEVICE(cpu)->realized) {
        error_setg(errp, "the CPU is not realized");
        return false;
    }
    if (set_pc && !cc->set_pc) {
        error_setg(errp, "the CPU type %s has no set_pc",
                   object_get_typename(OBJECT(cpu)));
        return false;
    }
    b = g_new0(PyqemuBoardCpuBoot, 1);
    b->cpu = cpu;
    b->fw = fw;
    b->fw_level = fw_level;
    b->n = n;
    b->regs = g_new0(int, n);
    b->values = g_new0(uint64_t, n);
    b->widths = g_new0(unsigned, n);
    b->set_pc = set_pc;
    b->pc = pc;
    for (i = 0; i < n; i++) {
        uint64_t cur;
        unsigned width;
        uint8_t probe[8];

        if (!pyqemu_board_cpu_get_register(cpu, regs[i], &cur, &width,
                                           errp)) {
            pyqemu_board_cpu_boot_free(b);
            return false;
        }
        if (width < 8 && values[i] >> (width * 8)) {
            error_setg(errp, "register %d is %u bytes wide: 0x%" PRIx64
                       " does not fit", regs[i], width, values[i]);
            pyqemu_board_cpu_boot_free(b);
            return false;
        }
        /*
         * A register can be readable but not writable through the gdb
         * stub (a feature whose set_reg writes nothing): probe it by
         * writing its current value back, and refuse it unless the
         * whole width is taken.  This assumes that writing a register's
         * own value is idempotent, as for the core and FP registers; a
         * register with write side effects (write-one-to-clear, a
         * status register whose write acknowledges an event) is not a
         * boot register and must not be passed here.
         */
        pyqemu_board_reg_encode(probe, width, cur);
        if (gdb_write_register(cpu, probe, regs[i]) != (int)width) {
            error_setg(errp, "register %d of the CPU type %s is not "
                       "writable", regs[i],
                       object_get_typename(OBJECT(cpu)));
            pyqemu_board_cpu_boot_free(b);
            return false;
        }
        b->regs[i] = regs[i];
        b->values[i] = values[i];
        b->widths[i] = width;
    }
    for (k = 0; k < s->cpu_boot->len; k++) {
        PyqemuBoardCpuBoot *o = g_ptr_array_index(s->cpu_boot, k);

        if (o->cpu == cpu) {
            qemu_unregister_reset(pyqemu_board_cpu_boot_reset, o);
            g_ptr_array_remove_index(s->cpu_boot, k);
            pyqemu_board_cpu_boot_free(o);
            break;
        }
    }
    g_ptr_array_add(s->cpu_boot, b);
    qemu_register_reset(pyqemu_board_cpu_boot_reset, b);
    return true;
}

/* One direct-boot image (D69, 2B), owned by the machine's boot_images. */
typedef struct PyqemuBoardBootImage {
    uint64_t addr;
    GBytes *data;
} PyqemuBoardBootImage;

static void pyqemu_board_boot_image_free(gpointer p)
{
    PyqemuBoardBootImage *im = p;

    g_bytes_unref(im->data);
    g_free(im);
}

static MemTxResult pyqemu_board_boot_image_write(PyqemuBoardBootImage *im)
{
    gsize len;
    const void *data = g_bytes_get_data(im->data, &len);

    /* as rom_reset() does: RAM and ROM alike, MMIO skipped */
    return address_space_write_rom(&address_space_memory, im->addr,
                                   MEMTXATTRS_UNSPECIFIED, data, len);
}

static void pyqemu_board_boot_images_reset(void *opaque)
{
    PyqemuBoardState *s = opaque;
    guint i;

    for (i = 0; i < s->boot_images->len; i++) {
        /* checked when the image was added; a reset cannot report */
        (void)pyqemu_board_boot_image_write(
            g_ptr_array_index(s->boot_images, i));
    }
}

bool pyqemu_board_add_boot_image(MachineState *ms, uint64_t addr,
                                 const void *data, uint64_t len,
                                 Error **errp)
{
    PyqemuBoardState *s;
    PyqemuBoardBootImage *im;

    assert(bql_locked());
    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD) ||
        !PYQEMU_BOARD(ms)->hook_ran ||
        phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "a boot image is added inside the pyqemu-board "
                   "construction hook only");
        return false;
    }
    s = PYQEMU_BOARD(ms);
    if (!len || addr + len - 1 < addr) {
        error_setg(errp, "a boot image needs a size and must not wrap");
        return false;
    }
    im = g_new0(PyqemuBoardBootImage, 1);
    im->addr = addr;
    im->data = g_bytes_new(data, len);
    if (pyqemu_board_boot_image_write(im) != MEMTX_OK) {
        error_setg(errp, "the boot image of %" PRIu64 " bytes at 0x%"
                   PRIx64 " could not be written", len, addr);
        pyqemu_board_boot_image_free(im);
        return false;
    }
    if (!s->boot_images->len) {
        qemu_register_reset(pyqemu_board_boot_images_reset, s);
    }
    g_ptr_array_add(s->boot_images, im);
    return true;
}

/*
 * One range pyqemu_board_load() loaded (D68), owned by the machine's
 * loads: [@first, @last] of @as, the bytes from the file (an ELF
 * segment's zero fill is not recorded).
 */
typedef struct PyqemuBoardLoaded {
    AddressSpace *as;
    uint64_t first;
    uint64_t last;
    char *path;
} PyqemuBoardLoaded;

static void pyqemu_board_loaded_free(gpointer p)
{
    PyqemuBoardLoaded *l = p;

    g_free(l->path);
    g_free(l);
}

/*
 * A range that pyqemu_board_load() is about to load: @len bytes at
 * @addr (not 0, not wrapping), of which the first @data come from the
 * file and the rest is zero fill.
 */
typedef struct PyqemuBoardLoadRange {
    uint64_t addr;
    uint64_t len;
    uint64_t data;
} PyqemuBoardLoadRange;

/* @a moved by @off into *@out; false if the result leaves [0, 2^64). */
static bool pyqemu_board_offset_addr(uint64_t a, int64_t off, uint64_t *out)
{
    uint64_t d;

    if (off >= 0) {
        d = off;
        if (a > UINT64_MAX - d) {
            return false;
        }
        *out = a + d;
    } else {
        d = -(uint64_t)off;
        if (a < d) {
            return false;
        }
        *out = a - d;
    }
    return true;
}

/* The translate_fn of load_elf_as(): the load address offset. */
static uint64_t pyqemu_board_elf_translate(void *opaque, uint64_t addr)
{
    /* the scan has checked that no segment wraps */
    return addr + (uint64_t)*(const int64_t *)opaque;
}

/* An unsigned ELF field of @size bytes at @p, in the ELF's byte order. */
static uint64_t pyqemu_board_elf_get(const uint8_t *p, size_t size, bool be)
{
    switch (size) {
    case 2:
        return be ? lduw_be_p(p) : lduw_le_p(p);
    case 4:
        return (uint32_t)(be ? ldl_be_p(p) : ldl_le_p(p));
    case 8:
        return be ? ldq_be_p(p) : ldq_le_p(p);
    }
    g_assert_not_reached();
}

#define PYQEMU_ELF_GET(p, type, field, be)                         \
    pyqemu_board_elf_get((p) + offsetof(type, field),              \
                         sizeof(((type *)NULL)->field), (be))

/* A program header of an ELF image, widened to 64 bits. */
typedef struct PyqemuBoardElfPhdr {
    uint64_t type;
    uint64_t flags;
    uint64_t offset;
    uint64_t vaddr;
    uint64_t paddr;
    uint64_t filesz;
    uint64_t memsz;
} PyqemuBoardElfPhdr;

/*
 * Check the ELF image @buf of @len bytes (the file @path) before
 * load_elf_as() loads it, and predict what it loads: the header and the
 * program headers lie in the file, e_phentsize is the size of a program
 * header of the class (load_elf_as() ignores it), and each PT_LOAD
 * segment lies in the file.  A segment's memory size is reduced to its
 * file size where load_elf_as() reduces it (its zero fill overlaps
 * another PT_LOAD segment, compared in the ELF's word width as
 * load_elf_as() compares them); each segment that is then not empty,
 * moved by @off, must neither leave the 64-bit space nor wrap.  Appends
 * a PyqemuBoardLoadRange per such segment to @ranges and sets *@entry
 * as PyqemuBoardLoadInfo describes it.
 */
static bool pyqemu_board_elf_scan(const char *path, const uint8_t *buf,
                                  size_t len, int64_t off, GArray *ranges,
                                  uint64_t *entry, Error **errp)
{
    bool is64, be;
    size_t ehsize, phsize;
    uint64_t phoff, phentsize, phnum, e_entry, mask, i, j;
    g_autofree PyqemuBoardElfPhdr *ph = NULL;

    if (len < EI_NIDENT || memcmp(buf, ELFMAG, SELFMAG)) {
        error_setg(errp, "%s is not an ELF file", path);
        return false;
    }
    switch (buf[EI_CLASS]) {
    case ELFCLASS32:
        is64 = false;
        break;
    case ELFCLASS64:
        is64 = true;
        break;
    default:
        error_setg(errp, "%s: unknown ELF class %u", path, buf[EI_CLASS]);
        return false;
    }
    switch (buf[EI_DATA]) {
    case ELFDATA2LSB:
        be = false;
        break;
    case ELFDATA2MSB:
        be = true;
        break;
    default:
        error_setg(errp, "%s: unknown ELF byte order %u", path,
                   buf[EI_DATA]);
        return false;
    }
    ehsize = is64 ? sizeof(Elf64_Ehdr) : sizeof(Elf32_Ehdr);
    phsize = is64 ? sizeof(Elf64_Phdr) : sizeof(Elf32_Phdr);
    mask = is64 ? UINT64_MAX : UINT32_MAX;
    if (len < ehsize) {
        error_setg(errp, "%s: the ELF header is truncated", path);
        return false;
    }
    if (is64) {
        phoff = PYQEMU_ELF_GET(buf, Elf64_Ehdr, e_phoff, be);
        phentsize = PYQEMU_ELF_GET(buf, Elf64_Ehdr, e_phentsize, be);
        phnum = PYQEMU_ELF_GET(buf, Elf64_Ehdr, e_phnum, be);
        e_entry = PYQEMU_ELF_GET(buf, Elf64_Ehdr, e_entry, be);
    } else {
        phoff = PYQEMU_ELF_GET(buf, Elf32_Ehdr, e_phoff, be);
        phentsize = PYQEMU_ELF_GET(buf, Elf32_Ehdr, e_phentsize, be);
        phnum = PYQEMU_ELF_GET(buf, Elf32_Ehdr, e_phnum, be);
        e_entry = PYQEMU_ELF_GET(buf, Elf32_Ehdr, e_entry, be);
    }
    if (phentsize != phsize) {
        error_setg(errp, "%s: ELF program header size %" PRIu64 " is not "
                   "%zu", path, phentsize, phsize);
        return false;
    }
    if (!phnum || phnum == PN_XNUM ||
        phoff > len || phnum * phentsize > len - phoff) {
        error_setg(errp, "%s: no valid ELF program header table", path);
        return false;
    }

    ph = g_new0(PyqemuBoardElfPhdr, phnum);
    for (i = 0; i < phnum; i++) {
        const uint8_t *p = buf + phoff + i * phentsize;

        if (is64) {
            ph[i].type = PYQEMU_ELF_GET(p, Elf64_Phdr, p_type, be);
            ph[i].flags = PYQEMU_ELF_GET(p, Elf64_Phdr, p_flags, be);
            ph[i].offset = PYQEMU_ELF_GET(p, Elf64_Phdr, p_offset, be);
            ph[i].vaddr = PYQEMU_ELF_GET(p, Elf64_Phdr, p_vaddr, be);
            ph[i].paddr = PYQEMU_ELF_GET(p, Elf64_Phdr, p_paddr, be);
            ph[i].filesz = PYQEMU_ELF_GET(p, Elf64_Phdr, p_filesz, be);
            ph[i].memsz = PYQEMU_ELF_GET(p, Elf64_Phdr, p_memsz, be);
        } else {
            ph[i].type = PYQEMU_ELF_GET(p, Elf32_Phdr, p_type, be);
            ph[i].flags = PYQEMU_ELF_GET(p, Elf32_Phdr, p_flags, be);
            ph[i].offset = PYQEMU_ELF_GET(p, Elf32_Phdr, p_offset, be);
            ph[i].vaddr = PYQEMU_ELF_GET(p, Elf32_Phdr, p_vaddr, be);
            ph[i].paddr = PYQEMU_ELF_GET(p, Elf32_Phdr, p_paddr, be);
            ph[i].filesz = PYQEMU_ELF_GET(p, Elf32_Phdr, p_filesz, be);
            ph[i].memsz = PYQEMU_ELF_GET(p, Elf32_Phdr, p_memsz, be);
        }
    }

    *entry = e_entry;
    for (i = 0; i < phnum; i++) {
        uint64_t paddr = ph[i].paddr, filesz = ph[i].filesz;
        uint64_t memsz = ph[i].memsz;
        PyqemuBoardLoadRange r;

        if (ph[i].type != PT_LOAD) {
            continue;
        }
        if (filesz > memsz) {
            error_setg(errp, "%s: ELF segment %" PRIu64 " has more file "
                       "than memory bytes", path, i);
            return false;
        }
        if (filesz && (ph[i].offset > len || filesz > len - ph[i].offset)) {
            error_setg(errp, "%s: ELF segment %" PRIu64 " lies outside "
                       "the file", path, i);
            return false;
        }
        /* load_elf_as() drops a zero fill that overlaps another segment */
        if (memsz > filesz) {
            uint64_t zero_start = (paddr + filesz) & mask;
            uint64_t zero_end = (paddr + memsz) & mask;

            for (j = 0; j < phnum; j++) {
                uint64_t other_start = ph[j].paddr;
                uint64_t other_end = (ph[j].paddr + ph[j].memsz) & mask;

                if (i != j && ph[j].type == PT_LOAD &&
                    !(other_start >= zero_end || zero_start >= other_end)) {
                    memsz = filesz;
                    break;
                }
            }
        }
        /* as load_elf() moves the entry point without a translate_fn */
        if ((ph[i].flags & PF_X) && ph[i].vaddr != paddr &&
            e_entry >= ph[i].vaddr && e_entry - ph[i].vaddr < filesz) {
            *entry = e_entry - ph[i].vaddr + paddr;
        }
        if (!memsz) {
            /* load_elf_as() skips it */
            continue;
        }
        if (!pyqemu_board_offset_addr(paddr, off, &r.addr) ||
            memsz - 1 > UINT64_MAX - r.addr) {
            error_setg(errp, "%s: ELF segment %" PRIu64 " at 0x%" PRIx64
                       " (0x%" PRIx64 " bytes) moved by the load address "
                       "offset %" PRId64 " leaves the address space", path,
                       i, paddr, memsz, off);
            return false;
        }
        r.len = memsz;
        r.data = filesz;
        g_array_append_val(ranges, r);
    }
    if (!ranges->len) {
        error_setg(errp, "%s: the ELF file has no loadable segment", path);
        return false;
    }
    *entry += (uint64_t)off;
    return true;
}

/*
 * Whether [@addr, @addr + @len) of @as is RAM or ROM for a write with
 * unspecified attributes, as rom_reset() writes (through IOMMU regions,
 * as they translate now); if not, *@bad is the first address that is
 * not.  @len is not 0 and the range does not wrap.
 */
static bool pyqemu_board_load_backed(AddressSpace *as, uint64_t addr,
                                     uint64_t len, uint64_t *bad)
{
    RCU_READ_LOCK_GUARD();

    while (len) {
        hwaddr xlat, l = len;
        MemoryRegion *mr = address_space_translate(as, addr, &xlat, &l, true,
                                                   MEMTXATTRS_UNSPECIFIED);

        if (!l || !(memory_region_is_ram(mr) || memory_region_is_romd(mr))) {
            *bad = addr;
            return false;
        }
        l = MIN(l, len);
        addr += l;
        len -= l;
    }
    return true;
}

/*
 * The checks common to every load: the machine is a pyqemu-board inside
 * its construction hook, @view is the system memory or a view root of
 * @ms.  Its AddressSpace, or NULL with @errp set.
 */
static AddressSpace *pyqemu_board_load_as(MachineState *ms,
                                          MemoryRegion *view, Error **errp)
{
    AddressSpace *as;

    assert(bql_locked());
    /* rom_insert() aborts once the machine is created */
    if (!object_dynamic_cast(OBJECT(ms), TYPE_PYQEMU_BOARD) ||
        !PYQEMU_BOARD(ms)->hook_ran ||
        phase_check(PHASE_MACHINE_INITIALIZED)) {
        error_setg(errp, "an image is loaded inside the pyqemu-board "
                   "construction hook only");
        return NULL;
    }
    as = view ? pyqemu_board_view_as(ms, view) : NULL;
    if (!as) {
        error_setg(errp, "the region %s is not the system memory or the "
                   "root of a view", view ? memory_region_name(view) : "NULL");
    }
    return as;
}

/*
 * Each non-empty range of @ranges is RAM or ROM of @as and overlaps no
 * earlier load into @as; false with @errp set (naming @name) otherwise.
 */
static bool pyqemu_board_load_ranges_ok(PyqemuBoardState *s, AddressSpace *as,
                                        MemoryRegion *view, const char *name,
                                        GArray *ranges, Error **errp)
{
    guint i, j;

    for (i = 0; i < ranges->len; i++) {
        PyqemuBoardLoadRange *r =
            &g_array_index(ranges, PyqemuBoardLoadRange, i);
        uint64_t last = r->addr + r->data - 1;
        uint64_t bad;

        if (!r->data) {
            continue;
        }
        if (!pyqemu_board_load_backed(as, r->addr, r->data, &bad)) {
            error_setg(errp, "%s: [0x%" PRIx64 ", 0x%" PRIx64 "] of the "
                       "view %s is not RAM or ROM at 0x%" PRIx64, name,
                       r->addr, last, memory_region_name(view), bad);
            return false;
        }
        for (j = 0; j < s->loads->len; j++) {
            PyqemuBoardLoaded *l = g_ptr_array_index(s->loads, j);

            if (l->as == as && r->addr <= l->last && l->first <= last) {
                error_setg(errp, "%s: [0x%" PRIx64 ", 0x%" PRIx64 "] of "
                           "the view %s overlaps %s at [0x%" PRIx64 ", 0x%"
                           PRIx64 "]", name, r->addr, last,
                           memory_region_name(view), l->path, l->first,
                           l->last);
                return false;
            }
        }
    }
    return true;
}

/* Record the non-empty ranges of @ranges as loaded into @as by @name. */
static void pyqemu_board_load_record(PyqemuBoardState *s, AddressSpace *as,
                                     const char *name, GArray *ranges)
{
    guint i;

    for (i = 0; i < ranges->len; i++) {
        PyqemuBoardLoadRange *r =
            &g_array_index(ranges, PyqemuBoardLoadRange, i);
        PyqemuBoardLoaded *l;

        if (!r->data) {
            continue;
        }
        l = g_new0(PyqemuBoardLoaded, 1);
        l->as = as;
        l->first = r->addr;
        l->last = r->addr + r->data - 1;
        l->path = g_strdup(name);
        g_ptr_array_add(s->loads, l);
    }
}

bool pyqemu_board_load_data(MachineState *ms, MemoryRegion *view,
                            const char *name, const void *data,
                            uint64_t len, uint64_t addr,
                            PyqemuBoardLoadInfo *info, Error **errp)
{
    AddressSpace *as = pyqemu_board_load_as(ms, view, errp);
    g_autoptr(GArray) ranges =
        g_array_new(false, false, sizeof(PyqemuBoardLoadRange));
    PyqemuBoardLoadRange r;

    if (!as) {
        return false;
    }
    if (!name || !*name) {
        error_setg(errp, "a data image needs a name");
        return false;
    }
    if (!data || !len) {
        error_setg(errp, "%s: a data image needs bytes", name);
        return false;
    }
    if (addr + len - 1 < addr) {
        error_setg(errp, "%s: 0x%" PRIx64 " bytes at 0x%" PRIx64 " wrap",
                   name, len, addr);
        return false;
    }
    r.addr = addr;
    r.len = len;
    r.data = len;
    g_array_append_val(ranges, r);
    if (!pyqemu_board_load_ranges_ok(PYQEMU_BOARD(ms), as, view, name,
                                     ranges, errp)) {
        return false;
    }
    /* copies the data; a reset writes it again */
    rom_add_blob_fixed_as(name, data, len, addr, as);
    pyqemu_board_load_record(PYQEMU_BOARD(ms), as, name, ranges);
    if (info) {
        info->low = addr;
        info->last = addr + len - 1;
        info->size = len;
        info->entry = 0;
    }
    return true;
}

bool pyqemu_board_load(MachineState *ms, MemoryRegion *view,
                       const char *path, PyqemuBoardLoadFormat format,
                       uint64_t addr, uint64_t file_offset, uint64_t size,
                       int64_t load_address_offset,
                       PyqemuBoardLoadInfo *info, Error **errp)
{
    PyqemuBoardState *s;
    AddressSpace *as;
    g_autoptr(GMappedFile) file = NULL;
    g_autoptr(GError) gerr = NULL;
    g_autoptr(GArray) ranges =
        g_array_new(false, false, sizeof(PyqemuBoardLoadRange));
    PyqemuBoardLoadInfo li = { 0 };
    const uint8_t *buf;
    size_t len;
    guint i;

    as = pyqemu_board_load_as(ms, view, errp);
    if (!as) {
        return false;
    }
    s = PYQEMU_BOARD(ms);
    if (!path || !*path) {
        error_setg(errp, "an image needs a file");
        return false;
    }
    switch (format) {
    case PYQEMU_BOARD_LOAD_RAW:
        if (load_address_offset) {
            error_setg(errp, "a raw image takes no load address offset");
            return false;
        }
        break;
    case PYQEMU_BOARD_LOAD_ELF:
        if (addr || file_offset || size) {
            error_setg(errp, "an ELF image takes no address, file offset "
                       "or size");
            return false;
        }
        break;
    default:
        error_setg(errp, "unknown image format %d", format);
        return false;
    }

    file = g_mapped_file_new(path, false, &gerr);
    if (!file) {
        error_setg(errp, "cannot read %s: %s", path, gerr->message);
        return false;
    }
    buf = (const uint8_t *)g_mapped_file_get_contents(file);
    len = g_mapped_file_get_length(file);

    if (format == PYQEMU_BOARD_LOAD_RAW) {
        PyqemuBoardLoadRange r;

        if (file_offset > len) {
            error_setg(errp, "%s: the file offset 0x%" PRIx64 " is past "
                       "the end of the file (%zu bytes)", path, file_offset,
                       len);
            return false;
        }
        if (!size) {
            size = len - file_offset;
        } else if (size > len - file_offset) {
            error_setg(errp, "%s: 0x%" PRIx64 " bytes at the file offset "
                       "0x%" PRIx64 " run past the end of the file (%zu "
                       "bytes)", path, size, file_offset, len);
            return false;
        }
        if (!size) {
            error_setg(errp, "%s: nothing to load at the file offset 0x%"
                       PRIx64, path, file_offset);
            return false;
        }
        if (addr + size - 1 < addr) {
            error_setg(errp, "%s: 0x%" PRIx64 " bytes at 0x%" PRIx64
                       " wrap", path, size, addr);
            return false;
        }
        r.addr = addr;
        r.len = size;
        r.data = size;
        g_array_append_val(ranges, r);
    } else if (!pyqemu_board_elf_scan(path, buf, len, load_address_offset,
                                      ranges, &li.entry, errp)) {
        return false;
    }

    if (!pyqemu_board_load_ranges_ok(s, as, view, path, ranges, errp)) {
        return false;
    }

    if (format == PYQEMU_BOARD_LOAD_RAW) {
        /* copies the data; a reset writes it again */
        rom_add_blob_fixed_as(path, buf + file_offset, size, addr, as);
        li.low = addr;
        li.last = addr + size - 1;
        li.size = size;
    } else {
        ssize_t ret;

        /* drop the segments added already if a later one fails */
        rom_transaction_begin();
        ret = load_elf_as(path, NULL,
                          load_address_offset ? pyqemu_board_elf_translate
                                              : NULL,
                          &load_address_offset, NULL, NULL, NULL, NULL,
                          ELFDATANONE, EM_NONE, 0, 0, as);
        rom_transaction_end(ret >= 0);
        if (ret < 0) {
            error_setg(errp, "%s: %s", path, load_elf_strerror(ret));
            return false;
        }
        /*
         * The span from the scan, not load_elf_as()'s low/high: those
         * include empty segments and drop one that ends at 2^64.
         */
        li.low = UINT64_MAX;
        li.last = 0;
        for (i = 0; i < ranges->len; i++) {
            PyqemuBoardLoadRange *r =
                &g_array_index(ranges, PyqemuBoardLoadRange, i);

            li.low = MIN(li.low, r->addr);
            li.last = MAX(li.last, r->addr + r->len - 1);
        }
        li.size = ret;
    }

    pyqemu_board_load_record(s, as, path, ranges);
    if (info) {
        *info = li;
    }
    return true;
}

Object *pyqemu_board_chardev_add(const char *id, const char *backend_json,
                                 Error **errp)
{
    QObject *obj;
    ChardevBackend *backend = NULL;
    ChardevReturn *ret;
    Visitor *v;
    bool ok;

    assert(bql_locked());
    if (!id_wellformed(id)) {
        error_setg(errp, "chardev id '%s' is not well formed", id);
        return NULL;
    }
    obj = qobject_from_json(backend_json, errp);
    if (!obj) {
        return NULL;
    }
    v = qobject_input_visitor_new(obj);
    ok = visit_type_ChardevBackend(v, NULL, &backend, errp);
    visit_free(v);
    qobject_unref(obj);
    if (!ok) {
        return NULL;
    }
    /* chardev-add's own path: refuses a taken id, opens, parents */
    ret = qmp_chardev_add(id, backend, errp);
    qapi_free_ChardevBackend(backend);
    if (!ret) {
        return NULL;
    }
    qapi_free_ChardevReturn(ret);
    return OBJECT(qemu_chr_find(id));
}

char *pyqemu_board_chardev_filename(Object *obj)
{
    Chardev *chr = (Chardev *)object_dynamic_cast(obj, TYPE_CHARDEV);

    assert(bql_locked());
    return chr ? qemu_chr_get_filename(chr) : NULL;
}

char *pyqemu_board_chardev_label_filename(const char *label)
{
    Chardev *chr;

    assert(bql_locked());
    chr = qemu_chr_find(label);
    return chr ? qemu_chr_get_filename(chr) : NULL;
}

bool pyqemu_board_gdb_start(const char *device, Error **errp)
{
    const char *name;
    Chardev *chr;

    assert(bql_locked());
    /*
     * gdbserver_start() attaches its frontend to a "chardev:" device with
     * &error_abort (gdbstub/system.c): a chardev that already has a
     * frontend, such as a UART's, is refused here instead.
     */
    if (strstart(device, "chardev:", &name)) {
        chr = qemu_chr_find(name);
        if (!chr) {
            error_setg(errp, "gdb: no chardev '%s'", name);
            return false;
        }
        if (!object_dynamic_cast(OBJECT(chr), TYPE_CHARDEV_SOCKET)) {
            error_setg(errp, "gdb: chardev '%s' is not a socket", name);
            return false;
        }
        if (chr->fe) {
            error_setg(errp, "gdb: chardev '%s' is already in use", name);
            return false;
        }
    }
    return gdbserver_start(device, errp);
}

bool pyqemu_board_blockdev_add(const char *options_json, Error **errp)
{
    ERRP_GUARD();
    QObject *obj;
    BlockdevOptions *options = NULL;
    Visitor *v;
    bool ok;

    assert(bql_locked());
    obj = qobject_from_json(options_json, errp);
    if (!obj) {
        return false;
    }
    v = qobject_input_visitor_new(obj);
    ok = visit_type_BlockdevOptions(v, NULL, &options, errp);
    visit_free(v);
    qobject_unref(obj);
    if (!ok) {
        return false;
    }
    /* blockdev-add's own path: opens the node, the monitor owns it */
    qmp_blockdev_add(options, errp);
    qapi_free_BlockdevOptions(options);
    return !*errp;
}

bool pyqemu_board_netdev_add(const char *netdev_json, Error **errp)
{
    ERRP_GUARD();
    QObject *obj;
    Netdev *netdev = NULL;
    Visitor *v;
    bool ok;

    assert(bql_locked());
    obj = qobject_from_json(netdev_json, errp);
    if (!obj) {
        return false;
    }
    v = qobject_input_visitor_new(obj);
    ok = visit_type_Netdev(v, NULL, &netdev, errp);
    visit_free(v);
    qobject_unref(obj);
    if (!ok) {
        return false;
    }
    /* netdev_add's own path: checks the id, opens, the net layer owns it */
    qmp_netdev_add(netdev, errp);
    qapi_free_Netdev(netdev);
    return !*errp;
}

/*
 * A BlockBackend of its own on the node @node_name, taking @perm and
 * sharing everything (a device's backend on the node keeps its own
 * permissions); NULL with @errp set if there is no such node or the
 * node refuses @perm (a read-only node refuses BLK_PERM_WRITE).
 */
static BlockBackend *pyqemu_board_block_open(const char *node_name,
                                             uint64_t perm, Error **errp)
{
    BlockDriverState *bs = bdrv_find_node(node_name);
    BlockBackend *blk;

    if (!bs) {
        error_setg(errp, "no block node '%s'", node_name);
        return NULL;
    }
    blk = blk_new(bdrv_get_aio_context(bs), perm, BLK_PERM_ALL);
    if (blk_insert_bs(blk, bs, errp) < 0) {
        blk_unref(blk);
        return NULL;
    }
    return blk;
}

int64_t pyqemu_board_block_length(const char *node_name, Error **errp)
{
    BlockBackend *blk;
    int64_t len;

    assert(bql_locked());
    blk = pyqemu_board_block_open(node_name, 0, errp);
    if (!blk) {
        return -1;
    }
    len = blk_getlength(blk);
    blk_unref(blk);
    if (len < 0) {
        error_setg_errno(errp, -len, "cannot get the length of block "
                         "node '%s'", node_name);
        return -1;
    }
    return len;
}

bool pyqemu_board_block_pread(const char *node_name, uint64_t offset,
                              uint64_t size, void *buf, Error **errp)
{
    BlockBackend *blk;
    int ret;

    assert(bql_locked());
    if (offset > INT64_MAX || size > INT64_MAX - offset) {
        error_setg(errp, "block read out of range");
        return false;
    }
    blk = pyqemu_board_block_open(node_name, BLK_PERM_CONSISTENT_READ, errp);
    if (!blk) {
        return false;
    }
    ret = blk_pread(blk, offset, size, buf, 0);
    blk_unref(blk);
    if (ret < 0) {
        error_setg_errno(errp, -ret, "cannot read %" PRIu64 " bytes at 0x%"
                         PRIx64 " of block node '%s'", size, offset,
                         node_name);
        return false;
    }
    return true;
}

bool pyqemu_board_block_pwrite(const char *node_name, uint64_t offset,
                               uint64_t size, const void *buf, Error **errp)
{
    BlockBackend *blk;
    int ret;

    assert(bql_locked());
    if (offset > INT64_MAX || size > INT64_MAX - offset) {
        error_setg(errp, "block write out of range");
        return false;
    }
    blk = pyqemu_board_block_open(node_name, BLK_PERM_WRITE, errp);
    if (!blk) {
        return false;
    }
    ret = blk_pwrite(blk, offset, size, buf, 0);
    blk_unref(blk);
    if (ret < 0) {
        error_setg_errno(errp, -ret, "cannot write %" PRIu64 " bytes at 0x%"
                         PRIx64 " of block node '%s'", size, offset,
                         node_name);
        return false;
    }
    return true;
}

bool pyqemu_board_block_flush(const char *node_name, Error **errp)
{
    BlockBackend *blk;
    int ret;

    assert(bql_locked());
    blk = pyqemu_board_block_open(node_name, 0, errp);
    if (!blk) {
        return false;
    }
    ret = blk_flush(blk);
    blk_unref(blk);
    if (ret < 0) {
        error_setg_errno(errp, -ret, "cannot flush block node '%s'",
                         node_name);
        return false;
    }
    return true;
}

int pyqemu_board_block_allocated(const char *node_name, uint64_t offset,
                                 uint64_t size, uint64_t *pnum, Error **errp)
{
    BlockDriverState *bs;
    int64_t num = 0;
    int ret;

    assert(bql_locked());
    if (offset > INT64_MAX || size > INT64_MAX - offset) {
        error_setg(errp, "block status out of range");
        return -1;
    }
    bs = bdrv_find_node(node_name);
    if (!bs) {
        error_setg(errp, "no block node '%s'", node_name);
        return -1;
    }
    ret = bdrv_is_allocated(bs, offset, size, &num);
    if (ret < 0) {
        error_setg_errno(errp, -ret, "cannot get the allocation at 0x%"
                         PRIx64 " of block node '%s'", offset, node_name);
        return -1;
    }
    *pnum = num;
    return ret;
}

bool pyqemu_board_blockdev_del(const char *node_name, Error **errp)
{
    ERRP_GUARD();

    assert(bql_locked());
    /* blockdev-del's own path: refuses a node a device or a child uses */
    qmp_blockdev_del(node_name, errp);
    return !*errp;
}

bool pyqemu_board_image_create(const char *filename, const char *fmt,
                               uint64_t size, const char *backing,
                               const char *backing_fmt,
                               uint64_t cluster_size, Error **errp)
{
    ERRP_GUARD();
    g_autofree char *options = NULL;

    assert(bql_locked());
    if (cluster_size) {
        if (strcmp(fmt, "qcow2")) {
            error_setg(errp, "a cluster size is for a qcow2 image");
            return false;
        }
        options = g_strdup_printf("cluster_size=%" PRIu64, cluster_size);
    }
    /* UINT64_MAX: the backing image's size */
    bdrv_img_create(filename, fmt, backing, backing_fmt, options, size, 0,
                    true, errp);
    return !*errp;
}

static void pyqemu_board_instance_init(Object *obj)
{
    PyqemuBoardState *s = PYQEMU_BOARD(obj);

    QTAILQ_INIT(&s->alias_refs);
    s->regions = g_hash_table_new(NULL, NULL);
    s->views = g_ptr_array_new();
    s->cpu_boot = g_ptr_array_new();
    s->boot_images = g_ptr_array_new_with_free_func(
        pyqemu_board_boot_image_free);
    s->loads = g_ptr_array_new_with_free_func(pyqemu_board_loaded_free);
}

static void pyqemu_board_finalize(Object *obj)
{
    PyqemuBoardState *s = PYQEMU_BOARD(obj);
    PyqemuBoardAliasRef *ref;

    /*
     * The machine's children, the aliases among them, are finalized
     * already (object_finalize() deletes the properties first): drop
     * the references they held on their targets' owners.
     */
    while ((ref = QTAILQ_FIRST(&s->alias_refs))) {
        QTAILQ_REMOVE(&s->alias_refs, ref, next);
        object_unref(ref->holder);
        g_free(ref);
    }
    /* the regions are the machine's children, finalized already */
    g_hash_table_destroy(s->regions);
    /*
     * A view's AddressSpace holds a reference on the machine (the owner
     * of its root), so a machine with a view is never finalized.
     */
    assert(!s->views->len);
    g_ptr_array_free(s->views, true);
    while (s->cpu_boot->len) {
        PyqemuBoardCpuBoot *b = g_ptr_array_steal_index(s->cpu_boot, 0);

        qemu_unregister_reset(pyqemu_board_cpu_boot_reset, b);
        pyqemu_board_cpu_boot_free(b);
    }
    g_ptr_array_free(s->cpu_boot, true);
    if (s->boot_images->len) {
        qemu_unregister_reset(pyqemu_board_boot_images_reset, s);
    }
    g_ptr_array_free(s->boot_images, true);
    g_ptr_array_free(s->loads, true);
    /* frees the reason (D70) */
    migrate_del_blocker(&s->shared_blocker);
    error_free(s->hook_err);
}

static void pyqemu_board_class_init(ObjectClass *oc, const void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);

    mc->desc = "generic machine built by a Python construction hook";
    mc->init = pyqemu_board_init;
    /* D67: a generic limit, as virt's initial 512; default_cpus stays 1 */
    mc->max_cpus = 512;
    mc->default_ram_size = 0;
    mc->default_ram_id = "ram";
    mc->no_serial = 1;
    mc->no_parallel = 1;
    mc->no_floppy = 1;
    mc->no_cdrom = 1;
}

static const TypeInfo pyqemu_board_info = {
    .name = TYPE_PYQEMU_BOARD,
    .parent = TYPE_MACHINE,
    .instance_size = sizeof(PyqemuBoardState),
    .instance_init = pyqemu_board_instance_init,
    .instance_finalize = pyqemu_board_finalize,
    .class_init = pyqemu_board_class_init,
};

static void pyqemu_board_register_types(void)
{
    type_register_static(&pyqemu_board_info);
}

type_init(pyqemu_board_register_types)
