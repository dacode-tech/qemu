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
#include "qemu/main-loop.h"
#include "qom/object.h"
#include "hw/core/boards.h"
#include "hw/core/cpu.h"
#include "hw/core/qdev.h"
#include "migration/vmstate.h"
#include "qemu/rcu.h"
#include "system/address-spaces.h"
#include "system/memory.h"
#include "system/ramblock.h"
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

MemoryRegion *pyqemu_board_add_region(MachineState *ms,
                                      PyqemuBoardRegionKind kind,
                                      const char *name, uint64_t size,
                                      MemoryRegion *alias_of,
                                      uint64_t alias_offset,
                                      MemoryRegion *container, uint64_t base,
                                      bool overlap, int priority,
                                      Error **errp)
{
    const char *what;
    MemoryRegion *mr;
    const char *other;
    bool exists;
    Object *holder = NULL;
    bool machine_owned;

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
    if (!name) {
        error_setg(errp, "a %s needs a name", what);
        return NULL;
    }
    if (!size || base + size - 1 < base) {
        error_setg(errp, "%s %s: empty or wrapping range", what, name);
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
        if (pyqemu_board_region_reaches(alias_of, container)) {
            error_setg(errp, "alias %s: the target %s contains the "
                       "container %s", name, memory_region_name(alias_of),
                       memory_region_name(container));
            return NULL;
        }
    }
    if (!overlap && pyqemu_board_overlap_in(container, base, size, &other)) {
        error_setg(errp, "%s %s overlaps the region %s", what, name,
                   other ? other : "(unnamed)");
        return NULL;
    }
    if (kind == PYQEMU_BOARD_RAM || kind == PYQEMU_BOARD_ROM) {
        /* qemu_ram_set_idstr() aborts on a duplicate RAM block name */
        WITH_RCU_READ_LOCK_GUARD() {
            exists = qemu_ram_block_by_name(name) != NULL;
        }
        if (exists) {
            error_setg(errp, "a RAM block %s exists", name);
            return NULL;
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
    default:
        g_assert_not_reached();
    }
    g_hash_table_add(PYQEMU_BOARD(ms)->regions, mr);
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
                                   NULL, base, false, 0, errp);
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

static void pyqemu_board_instance_init(Object *obj)
{
    PyqemuBoardState *s = PYQEMU_BOARD(obj);

    QTAILQ_INIT(&s->alias_refs);
    s->regions = g_hash_table_new(NULL, NULL);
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
