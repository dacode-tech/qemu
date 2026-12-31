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
#include "pyqemu-peripheral.h"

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
    PYQEMU_BOARD_RAM_FD,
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
 * Shared RAM (D60, D70): RAM_FD maps [@fd_offset, @fd_offset + @size)
 * of the file behind @fd (a memfd the coordinator created) with
 * RAM_SHARED (memory_region_init_ram_from_fd()), so that every process
 * that maps the same file sees the same bytes.  @fd stays the caller's:
 * the region maps a duplicate, which its RAM block owns and closes.
 * @size and @fd_offset are multiples of the host page size, and the
 * file is at least @fd_offset + @size bytes long (it is never grown).
 * The region is not migrated (no vmstate_register_ram()): the first
 * RAM_FD region adds a migration blocker to the machine, so migrate and
 * savevm/snapshot-save fail with an explicit error instead of copying
 * memory another process owns.  @fd is -1 and @fd_offset 0 for any
 * other kind.
 *
 * Without @map the region is created unmapped (@container NULL, @base
 * 0, no @overlap): a backing that the machine shows through aliases
 * only, as for the per-instance windows of shared RAM.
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
                                      int fd, uint64_t fd_offset,
                                      bool map, MemoryRegion *container,
                                      uint64_t base, bool overlap,
                                      int priority, Error **errp);

/*
 * The explicit code flush of shared RAM (D70): invalidate the
 * translated code of [@offset, @offset + @size) of @mr, a RAM_FD region
 * of @ms or an alias window of one (resolved through the alias), with
 * tb_invalidate_phys_range().  A write by another process to shared RAM
 * does not reach this process's dirty/code tracking, so translations
 * of that range stay stale until this runs at a release point (a link
 * barrier, a release-from-hold): nothing invalidates them
 * automatically.  A vCPU inside an invalidated block finishes it.
 * Nothing to do without TCG.  False with @errp set for another region,
 * an empty range or one outside @mr.  Needs the BQL.
 */
bool pyqemu_board_flush_code(MachineState *ms, MemoryRegion *mr,
                             uint64_t offset, uint64_t size, Error **errp);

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

/*
 * Add an address-space view named @name to @ms (D65): a root container
 * of the whole 64-bit space, owned by @ms and mapped nowhere, and the
 * AddressSpace rendered from it.  With @base_system, the root shows the
 * system memory through an alias owned by @ms, always at priority -1,
 * so any region mapped into the view without a priority (0) overlays it
 * (the virt "secure-memory" pattern, hw/arm/virt.c); without, an access
 * that hits no region of the view is unassigned.  The root is a
 * container of machine lifetime (pyqemu_board_add_region() and the MMIO
 * mapping helpers accept it), an alias target, and the target of a link
 * property (a CPU's "memory" or "secure-memory"); a base alias is
 * skipped by the overlap checks.
 * Only inside the machine's init, with the BQL held.  The root, the
 * alias and the AddressSpace live as long as the machine: neither
 * pyqemu_board_unmap_region() nor _remove_region() takes them, and the
 * AddressSpace's reference on the machine keeps the machine from being
 * finalized, which QEMU never does.  NULL with @errp set, before
 * anything is allocated, outside the hook, for an empty name or a view
 * @name that exists.  The returned root is borrowed.
 */
MemoryRegion *pyqemu_board_add_view(MachineState *ms, const char *name,
                                    bool base_system, Error **errp);

/*
 * A link property that points at @obj or into it (an embedded child, a
 * region it owns), which destroying @obj would leave dangling: of @src
 * if @src is not NULL, else of any object in the QOM tree outside @obj
 * itself (D65).  Its name, borrowed from the property, with *@holder
 * the object that has it; NULL, with *@holder NULL, if none does.
 * Needs the BQL.
 */
const char *pyqemu_board_link_holding(Object *src, Object *obj,
                                      Object **holder);

/*
 * A new IRQ (TYPE_IRQ, no parent) whose level drives the IRQ @target
 * inverted, for an active-low board line; @target is raised now (as
 * qemu_irq_invert()), and after a reset of @target's device only a new
 * set of the new IRQ re-drives it (the source re-drives after reset).
 * The caller owns the one reference to the new IRQ, which holds a strong,
 * read-only "target" link on @target until it is finalized.  Needs the
 * BQL.
 */
Object *pyqemu_board_irq_invert(Object *target);

/*
 * The AddressSpace of @mr: address_space_memory for the system memory,
 * the AddressSpace of the view of @ms whose root is @mr, else NULL.
 * Borrowed; it lives as long as the machine.  Needs the BQL.
 */
AddressSpace *pyqemu_board_view_as(MachineState *ms, MemoryRegion *mr);

/*
 * address_space_read() or _write() of @len bytes at @addr in @as, with
 * the attributes @a (MEMTXATTRS_UNSPECIFIED if NULL).  The MemTxResult.
 * Needs the BQL.
 */
MemTxResult pyqemu_board_as_rw(AddressSpace *as, uint64_t addr,
                               const PyqemuMemAttrs *a, void *buf,
                               uint64_t len, bool is_write);

/*
 * The root region of the address space that an access of the realized
 * @cpu with the attributes @a (MEMTXATTRS_UNSPECIFIED if NULL) goes to
 * (cpu_asidx_from_attrs(), cpu_get_address_space()), borrowed, or NULL
 * if the CPU has no such address space.  Needs the BQL.
 */
MemoryRegion *pyqemu_board_cpu_as_root(CPUState *cpu,
                                       const PyqemuMemAttrs *a);

/*
 * Read register @reg of the realized @cpu, numbered as the CPU's gdb
 * stub numbers it (gdb_read_register(): core and coprocessor features),
 * into *@value; its width in bytes into *@width if @width is not NULL.
 * false with @errp set for a register the CPU does not have or one
 * wider than 8 bytes.  Target independent: the bytes are decoded in the
 * target's byte order.  Needs the BQL and a stopped VM.
 */
bool pyqemu_board_cpu_get_register(CPUState *cpu, int reg, uint64_t *value,
                                   unsigned *width, Error **errp);

/*
 * The cluster index of @cpu (CPUState.cluster_index): the cluster-id of
 * the cpu-cluster it was a child of when that cluster realized, or -1
 * (UNASSIGNED_CLUSTER_INDEX) for a CPU in no cluster.  TCG copies it
 * into the CPU's cflags when its vCPU thread starts, so a CPU must be
 * realized after its cluster.  Needs the BQL.
 */
int pyqemu_board_cpu_cluster_index(CPUState *cpu);

/*
 * A target's emulation of the boot firmware's reset work on a CPU (D69
 * amendment 1A: on Arm, arm_emulate_firmware_reset() dropping a CPU with
 * EL3 to a non-secure EL), called with a freshly reset @cpu and the
 * @level its caller chose.  The target glue provides it
 * (pyqemu_target_firmware_reset(), pyqemu-target.h); the core only
 * calls it, so it stays target independent.
 */
typedef void (*PyqemuBoardFirmwareReset)(CPUState *cpu, int level);

/*
 * Direct boot (D69): the state the realized @cpu takes at every system
 * reset of @ms, after its own reset: first @fw(@cpu, @fw_level) if @fw
 * is not NULL, then the registers.  @n registers @regs
 * (gdb stub numbers, as above) take @values, written with
 * gdb_write_register(); then, if @set_pc, the PC takes @pc (CPUClass
 * set_pc).  Each value must fit the register's width, and each register
 * must take a write: it is probed by writing its current value back.
 * A second call for the same CPU replaces the first.  Only inside the
 * construction hook, after the CPU was registered with the system reset
 * (as Machine.add_cpu does): the reset handler is registered here,
 * after the CPU, so it runs after the CPU's reset hold phase
 * (qemu_register_reset(): registration order).  The state is the
 * machine's (no global); the CPU is borrowed, as a CPU lives as long
 * as the machine.  false with @errp set otherwise.  Needs the BQL.
 */
bool pyqemu_board_set_cpu_boot(MachineState *ms, CPUState *cpu, unsigned n,
                               const int *regs, const uint64_t *values,
                               bool set_pc, uint64_t pc,
                               PyqemuBoardFirmwareReset fw, int fw_level,
                               Error **errp);

/*
 * Direct boot (D69 amendment 2B): copy @len bytes of @data and write
 * them at @addr of the system memory now and again at every system
 * reset, as QEMU's ROM blobs are (rom_reset(): address_space_write_rom(),
 * RAM and ROM alike, MMIO skipped), so a reset undoes a guest's writes
 * over the kernel, initrd or DTB.  The copy is the machine's, freed by
 * its finalize.  Only inside the construction hook; false with @errp set
 * there, for an empty or wrapping range, or a failed write.  Needs the
 * BQL.
 */
bool pyqemu_board_add_boot_image(MachineState *ms, uint64_t addr,
                                 const void *data, uint64_t len,
                                 Error **errp);

/* The image formats of pyqemu_board_load() (D68). */
typedef enum PyqemuBoardLoadFormat {
    PYQEMU_BOARD_LOAD_RAW,
    PYQEMU_BOARD_LOAD_ELF,
} PyqemuBoardLoadFormat;

/*
 * What pyqemu_board_load() loaded: [@low, @last] is the address range
 * of the view that the image spans (@last inclusive), @size the number
 * of bytes it loads (an ELF's segments, zero fill included), and
 * @entry, for an ELF, the address of its entry point: e_entry, moved
 * from virtual to physical by the executable segment that holds it as
 * load_elf() moves it, plus the load address offset (modulo 2^64); 0
 * for a raw image.
 */
typedef struct PyqemuBoardLoadInfo {
    uint64_t low;
    uint64_t last;
    uint64_t size;
    uint64_t entry;
} PyqemuBoardLoadInfo;

/*
 * Firmware loading into a view (D68, D79): load the file @path into the
 * AddressSpace of @view, the system memory or the root of a view of @ms
 * (pyqemu_board_add_view()), as QEMU's ROM blobs: the bytes are written
 * at the machine's first system reset (machine ready) and again at
 * every system reset (rom_reset(): address_space_write_rom(), RAM and
 * ROM alike), so a reset undoes a guest's writes over the image.
 * Except: rom_check_and_register_reset() marks a blob write-once
 * (isrom) when its address is ROM in the *system memory*, not in its
 * own AddressSpace, so a blob in a view's RAM at an address where the
 * system memory has ROM is not written again by a reset.
 *
 * PYQEMU_BOARD_LOAD_RAW loads @size bytes of the file from @file_offset
 * (the rest of the file if @size is 0) at @addr, with
 * rom_add_blob_fixed_as(); @load_address_offset must be 0.
 * PYQEMU_BOARD_LOAD_ELF loads the PT_LOAD segments of an ELF file with
 * load_elf_as(), each at its physical address (p_paddr) plus
 * @load_address_offset (negative to move down), for an image linked at
 * other addresses than the ones it is loaded at (e.g. TF-A); @addr,
 * @file_offset and @size must be 0.  The ELF's machine and byte order
 * are not checked against the target (either byte order is parsed);
 * e_phentsize must be the size of a program header of the ELF class.
 *
 * The whole loaded range must be RAM or ROM of the view when the call
 * is made (an access with unspecified attributes, through any IOMMU
 * region, as rom_reset() writes it), so that no byte is dropped
 * silently, and must not overlap an image an earlier call loaded into
 * the same view (QEMU's own ROM overlap check at machine creation done
 * covers every other ROM blob).  Both overlap checks compare addresses
 * within one AddressSpace: two views that show the same RAM (an alias,
 * a view over the system memory) can each load over the same bytes
 * unchecked.  An ELF segment's zero fill (p_memsz > p_filesz) is
 * checked for wrap only; it is dropped where load_elf_as() drops it.
 *
 * Only inside the construction hook (QEMU refuses ROM blobs after the
 * machine is created), with the BQL held.  The image data is QEMU's
 * ROM list's from then on, which lives as long as the process; the
 * machine keeps a record of the range for the overlap check.  *@info,
 * if not NULL, is filled on success.  false with @errp set, with
 * nothing added (a failing ELF load is rolled back), if @view is not
 * the system memory or a view of @ms, the file cannot be read or is not
 * a valid image of @format, a range is empty, outside the file, wraps,
 * falls outside RAM/ROM or overlaps an earlier load, an argument does
 * not apply to @format, or load_elf_as() fails.
 */
bool pyqemu_board_load(MachineState *ms, MemoryRegion *view,
                       const char *path, PyqemuBoardLoadFormat format,
                       uint64_t addr, uint64_t file_offset, uint64_t size,
                       int64_t load_address_offset,
                       PyqemuBoardLoadInfo *info, Error **errp);
/*
 * pyqemu_board_load() of bytes (qemu:U472, D89): load the @len bytes at
 * @data at @addr of the AddressSpace of @view as one QEMU ROM blob named
 * @name (the blob's name in "info roms" and in the overlap errors),
 * with rom_add_blob_fixed_as(), which copies them: written at machine
 * ready and again at every system reset, with the same RAM/ROM and
 * overlap checks, construction-hook-only rule, isrom caveat and *@info
 * (@entry 0) as a raw file image.  false with @errp set, nothing added,
 * for an empty @name or @data, a wrapping range or what
 * pyqemu_board_load() refuses.
 */
bool pyqemu_board_load_data(MachineState *ms, MemoryRegion *view,
                            const char *name, const void *data,
                            uint64_t len, uint64_t addr,
                            PyqemuBoardLoadInfo *info, Error **errp);
/*
 * Console transport (D80): create the character device @id from
 * @backend_json, a QAPI ChardevBackend in JSON (the "backend" argument
 * of the QMP command chardev-add, e.g. {"type": "pty", "data": {}}),
 * and add it under /chardevs, as chardev-add does: QEMU's chardev
 * machinery, no state of its own.  /chardevs owns the chardev until
 * qemu_cleanup() unparents it (qemu_chr_cleanup()); the returned
 * object is borrowed, and a caller that keeps it takes a reference.
 * A device's "chardev" property names it by @id.  NULL with @errp set
 * for an @id that is not well formed (qemu/id.h) or taken, malformed
 * JSON, a backend QAPI refuses or a backend that fails to open.  Needs
 * the BQL.
 */
Object *pyqemu_board_chardev_add(const char *id, const char *backend_json,
                                 Error **errp);

/*
 * The description of the chardev @obj that QMP query-chardev reports
 * as its "filename" (qemu_chr_get_filename(): "pty:/dev/pts/N",
 * "disconnected:unix:<path>,server=on", ...), newly allocated (the
 * caller frees it with g_free()), or NULL if @obj is not a chardev.
 * Needs the BQL.
 */
char *pyqemu_board_chardev_filename(Object *obj);

/*
 * The same description for the chardev of id @label (qemu_chr_find()),
 * newly allocated, or NULL if there is none: the gdb stub's chardev
 * "gdb", which is created by gdbserver_start() and not through
 * pyqemu_board_chardev_add().  Needs the BQL.
 */
char *pyqemu_board_chardev_label_filename(const char *label);

/*
 * Start the gdb stub of this process on @device (D91), the string
 * gdbserver_start() takes: "tcp:HOST:PORT" (the stub appends
 * server=on,wait=off,nodelay=on), "unix:PATH,server=on,wait=off" or
 * "chardev:ID".  A "chardev:" device must name a socket chardev that
 * has no frontend yet (gdbserver_start() attaches with &error_abort).
 * Called once, after the machine is created and before it runs; false
 * with @errp set when the stub or its chardev cannot be created (a TCP
 * port in use, say), where QEMU's own -gdb option would exit the
 * process.  Needs the BQL.
 */
bool pyqemu_board_gdb_start(const char *device, Error **errp);

/*
 * Boot media and the in-house image API (D81, D86): open the block
 * node described by @options_json, a QAPI BlockdevOptions in JSON (the
 * arguments of the QMP command blockdev-add, e.g. {"driver": "qcow2",
 * "node-name": "sd0", "file": {"driver": "file", "filename":
 * "/path/sd.qcow2"}}), as blockdev-add does: QEMU's block layer, no
 * state of its own.  The monitor owns the node until
 * pyqemu_board_blockdev_del() or qemu_cleanup(), which closes every
 * block node (bdrv_close_all()); a device's "drive" property names it
 * by its node name, and the device's own BlockBackend on it goes with
 * the device.  False with @errp set for malformed JSON, options QAPI
 * refuses, a node name that is not well formed or taken, or an image
 * the driver cannot open.
 * Needs the BQL.
 */
bool pyqemu_board_blockdev_add(const char *options_json, Error **errp);

/*
 * Network backends (D92 Q7, N3): create the netdev described by
 * @netdev_json, a QAPI Netdev in JSON (the arguments of the QMP command
 * netdev_add, e.g. {"id": "eth0", "type": "socket", "fd": "5"}), as
 * netdev_add does: QEMU's net layer, no state of its own.  The net
 * layer owns the backend until qemu_cleanup() (net_cleanup()); a NIC's
 * "netdev" property names it by its id.  A descriptor named in the
 * options ("fd", an "fd" socket address) is the backend's from then on,
 * as with -netdev.  False with @errp set for malformed JSON, options
 * QAPI refuses (an unknown or uncompiled type), an id that is not well
 * formed or taken, or a backend that fails to open.  Needs the BQL.
 */
bool pyqemu_board_netdev_add(const char *netdev_json, Error **errp);

/*
 * The length in bytes of the block node @node_name, or -1 with @errp
 * set if there is no such node or the driver cannot tell.  Needs the
 * BQL.
 */
int64_t pyqemu_board_block_length(const char *node_name, Error **errp);

/*
 * Read @size bytes at @offset of the block node @node_name into @buf
 * (unallocated qcow2 clusters read as zeroes), through a BlockBackend
 * of the call's own that shares every permission with the node's other
 * users (a device attached to it keeps running).  False with @errp set
 * if there is no such node or the read fails (a range past the end
 * fails).  Needs the BQL; runs the request to completion in the node's
 * AioContext.
 */
bool pyqemu_board_block_pread(const char *node_name, uint64_t offset,
                              uint64_t size, void *buf, Error **errp);

/*
 * Write @size bytes of @buf at @offset of the block node @node_name,
 * like pyqemu_board_block_pread(); the call takes the WRITE permission,
 * so a read-only node refuses it (false, @errp set).  Only the clusters
 * the range touches are allocated.  Not flushed: see
 * pyqemu_board_block_flush().  The guest sees the new bytes on its next
 * read; a device that caches media contents does not.  Needs the BQL.
 */
bool pyqemu_board_block_pwrite(const char *node_name, uint64_t offset,
                               uint64_t size, const void *buf, Error **errp);

/*
 * Flush the block node @node_name to its image file.  False with @errp
 * set if there is no such node or the flush fails.  Needs the BQL.
 */
bool pyqemu_board_block_flush(const char *node_name, Error **errp);

/*
 * Whether the @size bytes at @offset of the block node @node_name are
 * allocated in its own image (not a backing file, not an unallocated
 * qcow2 cluster): 1 or 0 for the first *@pnum bytes, which share that
 * state (*@pnum is at most @size and, before the end, positive), as
 * bdrv_is_allocated() reports it.  -1 with @errp set if there is no
 * such node or the status cannot be read.  Needs the BQL.
 */
int pyqemu_board_block_allocated(const char *node_name, uint64_t offset,
                                 uint64_t size, uint64_t *pnum, Error **errp);

/*
 * Close the block node @node_name opened by pyqemu_board_blockdev_add(),
 * as blockdev-del does: the monitor drops it, which flushes and closes
 * the image.  False with @errp set if there is no such node, it is not
 * the monitor's or something (a device, an overlay) still uses it.
 * Needs the BQL.
 */
bool pyqemu_board_blockdev_del(const char *node_name, Error **errp);

/*
 * Create the image @filename (replacing a file there) in the format
 * @fmt ("qcow2" or "raw") of @size bytes, with QEMU's own image creation
 * (bdrv_img_create()): the in-house image API of D86.  @backing, if not
 * NULL, is its backing file in format @backing_fmt (a qcow2 overlay); a
 * @size of UINT64_MAX takes the backing image's size.  @cluster_size,
 * if not 0, is the qcow2 cluster size (the "cluster_size" creation
 * option), else the format's default.  A new qcow2 has no allocated
 * cluster.  False with @errp set for an unknown format, a size or
 * cluster size the format refuses (a cluster size for a raw image), a
 * backing image that cannot be opened or a file that cannot be
 * written.  Needs the BQL.
 */
bool pyqemu_board_image_create(const char *filename, const char *fmt,
                               uint64_t size, const char *backing,
                               const char *backing_fmt,
                               uint64_t cluster_size, Error **errp);

#endif /* PYQEMU_BOARD_H */
