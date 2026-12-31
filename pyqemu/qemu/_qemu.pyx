# SPDX-License-Identifier: GPL-2.0-or-later
# cython: language_level=3
"""
Low-level QEMU bindings for one system target: qemu._qemu_<target>.

The extension is built once per target from this file (Meson passes
--module-name).  It links the target's own QEMU objects and the shared
target-independent core libpyqemu-core.so, which every target's
extension uses (D23).  It only cimports the raw declarations generated
by pxdgen (the common tree under <build>/pxd/common, the tree of the
target's base arch under <build>/pxd/target-<arch> when the arch has
one, and the glib tree under <build>/pyqemu/glib-2.0; D30); the lifetime
and error rules are the ones of this file, below.

One target per process (D23 process-model guard): importing the
extension selects its target in the process (target-select.c), and
importing a second target's extension into the same process raises
ImportError.  That ImportError is a diagnostic only, not a recovery:
the second extension's constructors have already registered its QOM
types and init functions into the shared core, so the process is
poisoned.  Neither extension may be used after it; report the error
and exit.  A machine child process that hits it exits.  Start each
target in its own process.

Apart from the target-info types, importing initializes nothing: no QOM
module init, no qemu_init(), no machine; qom_init() runs the QOM module
init on request.  Importing the extension still runs the constructors
of the linked QEMU code (for example the call_rcu thread), so import it
in a process that will not fork afterwards.

QOM objects (U13).  The functions below are thin wrappers of the C
functions of the same name; there is no high-level object model here.

- ObjectHandle is one QOM reference held by Python.  A handle is made
  in exactly two ways: it adopts the reference that a creating call
  returns (object_new, qdev_new), or it takes a new reference with
  object_ref() on a pointer that QEMU only lends (object_ref,
  qdev_get_gpio_in[_named], qdev_get_clock_out, sysbus_get_default,
  and the U18 bus, child-device and clock calls).
  A borrowed pointer is never wrapped without its own reference, so
  no handle ever drops a reference it did not take.
- object_unref(handle) drops the handle's reference and invalidates
  the handle; using it afterwards, including a second object_unref(),
  raises ValueError.  This is the contract: release every handle
  explicitly.  A handle that is garbage-collected unreleased drops its
  reference only if object_unref() would be allowed at that point (see
  the BQL rules below); otherwise the reference is leaked, never
  dropped without the lock.
- Another QOM owner may keep the object alive after the handle is
  released (a QOM parent, a bus, a link property); that is QEMU's
  lifetime, not Python's.
- ClassHandle is an ObjectClass pointer.  QOM classes live as long as
  the process, so it holds no reference and needs no release.
- Every QEMU Error becomes a QEMUError (the Error is freed); a bad
  argument that QEMU would assert on or abort for (error_abort,
  error_fatal, a missing GPIO/clock/MMIO index, an abstract type) is
  checked first and raises TypeError, ValueError, KeyError or
  IndexError.  No wrapper passes error_abort or error_fatal itself; the
  one C callee that does is qdev_unrealize(), whose "realized"=false
  path has no error in QEMU today.  A link target (object_property_
  set_link, sysbus_connect_irq) must be in the QOM tree: C would clear
  the link silently for an object without a canonical path, so that is
  refused with ValueError.
- The QEMUError subclasses (U19): UnknownPropertyError (also a
  KeyError) from object_property_get_type(), the pre-check of the
  high level; RealizeError (.typename, .path) from qdev_realize() and
  create_unimplemented_device(); MemoryAccessError (.addr, .size,
  .result), raised by pyqemu.board for a failed address_space_read()/
  address_space_write(), which return the MemTxResult themselves;
  ConstructionError from the construction driver (below).
- After qemu_cleanup() (_Construction.close()), every call that would
  touch a QOM object or need the BQL, including one through a handle
  still held, raises RuntimeError, and a handle that is collected then
  leaks its reference instead of dropping it: QEMU's state is torn
  down.  A handle released before stays a ValueError.

GIL and BQL.  Every call holds the GIL for its whole duration and none
releases it, except _VClock.post_grant() (below): the calls are short,
and the one Python callback that QEMU calls, the pyqemu-board
construction hook (below), runs on the thread that holds both.  QEMU
runs QOM, qdev and the memory API with the BQL held by the main loop
thread (qemu_init_subsystems() takes it before the QOM module init);
this extension never takes the BQL itself, so a caller holds it only
inside a QEMU that did: after qemu_init() of the
private construction driver, which keeps it (the machine construction
hook of D20, M1).  The rules, checked by every call:

- Without the BQL, and only before a machine exists (the state after
  import and qom_init()), the object_* and object_class_* functions
  may be used on objects that are neither devices nor user-creatable,
  for example a machine object.  A device needs the BQL: device
  finalization uses the memory API, which asserts it.  A user-creatable
  object needs a machine too: some reach qdev_get_machine(), which
  asserts one exists (memory-backend-ram, for one).  Any other type
  whose instance_init or finalize assumes the BQL or a machine is not
  detected and must not be created here.
- The qdev_*, sysbus_* and create_unimplemented_device functions need
  the BQL; qdev_realize, qdev_unrealize, sysbus_mmio_map,
  sysbus_get_default, create_unimplemented_device and connecting an IRQ
  that has no QOM parent also need a created machine.
- A call that breaks a rule raises RuntimeError.

CPUs, memory and the run state (U17), for pyqemu.board: the cpu_*,
memory_region_*, address_space_* and qemu_system_reset* functions need
the BQL and a created machine; the CPU calls also need a realized CPU
and a stopped VM, the reset calls a ready machine.  A memory region is
named by its canonical QOM path and resolved in each call, never held
as a pointer; memory_region_ref() returns a handle on its owner, which
keeps it alive.  _run_main_loop() runs the main loop with the GIL
released (P7).

Buses, device wiring and clocks (U18), for pyqemu.board: the bus_*,
clock_*, qdev_get_child_bus/parent_bus/clock_in and sysbus MMIO/IRQ
helpers need the BQL; the resets and the MMIO map/unmap also need a
created machine.  Every bus, clock or line they return is a new
reference.  A device that leaves a bus (unparented, or a failed
qdev_realize() that unparents it) loses the bus's reference through
call_rcu(), so its reference count drops by one only once the RCU
thread ran, which needs the BQL: while the caller keeps the BQL, the
count stays one higher (_drain_call_rcu() waits for it, for tests).

Python peripherals (U27, U28), for pyqemu.board: _peripheral_bind()
binds a Python object to an unrealized pyqemu-peripheral device (the
fork's generic sysbus type, pyqemu-peripheral.c), whose realize
initializes one MMIO region per spec and calls the object's realize();
a guest access calls its read/write, the device's reset its reset(kind)
and the device's unrealize its unrealize(), through the trampolines
below, which catch every Python exception and return a C value, enter
Python with the BQL held only, and mark the thread for the callback's
duration (_in_peripheral_callback(), which pyqemu.board checks before
every call: U29).  _peripheral_dispatch(), _peripheral_reset() and
_peripheral_dispatch_without_bql() are test-only helpers.  U217 (D44):
a peripheral may have IRQ outputs, whose pure-Python levels the
trampolines commit with qemu_set_irq() under the BQL after each
callback (_peripheral_irq_level() reads the committed level); its link
ports are served by _peripheral_link_dispatch(),
_peripheral_link_call() and _peripheral_link_event() (U301: it reads the
virtual time at which an event is applied under the BQL and passes it
to the callback), the second amendment of the rules above: they
run on a link thread that holds neither lock and take the BQL
themselves, with the GIL released while they wait for it; and
_without_bql() runs a function on the machine's thread with the BQL
released, so that thread can join the link threads.  U300: a
peripheral may have GPIO inputs, whose edges call its gpio_input()
through a trampoline under the BQL, then commit as the others
(_peripheral_gpio_in_level() reads the shim's level).
The generic SVD-backed register block (U257): _regblock_configure()
gives an unrealized pyqemu-regblock device (pyqemu-regblock.c) its
construction-time descriptor (pyqemu.regblock); guest accesses then run
QEMU's Register API in C, without Python, except on a register with
per-register/field hooks (U266, OC6-B): _regblock_bind_hooks() binds
the hook runner (pyqemu.regblock.RegisterHooks) whose phases the
device's Register API callbacks call through the trampolines below,
with the boundary of the Python peripherals.  _regblock_stats() returns
its uncovered-access counts; _regblock_peek() (tests) a stored value,
_regblock_hook_info() (tests) its hook dispatch state,
_regblock_close_all() (tests) runs the hook release of Machine.close()
without the qemu_cleanup() that follows it there.
_mmio_map_in()/_mmio_unmap_in() and memory_region_overlap_in() map a
sysbus device's MMIO region into a container named by its canonical QOM
path.  _board_add_region() (U256) creates the machine's RAM, ROM,
container and alias regions; an alias of a device's region holds a
reference on the device, which _board_alias_holding() reports (U268).
_board_unmap_region() takes such a region out of its container and
_board_remove_region() destroys an alias or a container of them,
releasing the alias's reference (U270).  address_space_write_rom()
writes ROM as QEMU's loaders do.  D65: _board_add_view() adds an
address-space view (an unmapped root container owned by the machine and
its AddressSpace, optionally over the system memory), which the region
helpers take as a container; _board_as_read()/_board_as_write() access
the system memory or a view with explicit MemTxAttrs, and
_object_property_set_link_path() sets a link property to a region or
device named by its canonical QOM path (a CPU's "memory" or
"secure-memory"); _board_link_holding() finds a link into an object
that is about to be destroyed; _cpu_address_space_root() reports where
a CPU's address spaces were bound.  D70 (U356): _board_add_region()
also creates shared RAM ('shared_ram', a duplicate of a memfd mapped
RAM_SHARED, unmigrated, behind a machine migration blocker), and
_board_flush_code() invalidates the translated code of shared RAM or an
alias window of it.  D68 (U442): _board_load() loads a raw or ELF
firmware file into the system memory or a view as QEMU's ROM blobs
(reloaded at every system reset).  All need the BQL and a created
machine.
D77 O12 (U425): _user_creatable_add() parents a user-creatable object
made by object_new() under /objects and completes it, as -object does
(pyqemu.board's can-bus and can-host-socketcan); /objects keeps it until
qemu_cleanup(), which unparents it.  It needs the BQL and a created
machine too.  D80 (U443): _chardev_add() creates a chardev under
/chardevs through QMP chardev-add's own path (qmp_chardev_add()), from
its QAPI backend in JSON, and _chardev_filename() reports it as
query-chardev does; /chardevs keeps it until qemu_cleanup()
(qemu_chr_cleanup()).  D81 (U444): _blockdev_add() opens a block node
through QMP blockdev-add's own path (qmp_blockdev_add()), from its QAPI
BlockdevOptions in JSON; the monitor owns it until qemu_cleanup()
(bdrv_close_all()) or _blockdev_del() (QMP blockdev-del's path).
_block_length(), _block_read(), _block_write(), _block_flush() and
_block_allocated() reach a node by its node name through a BlockBackend
of their own (or the node, for the allocation), and _image_create()
creates a qcow2/raw image, optionally over a backing file, with
bdrv_img_create(): the in-house image API of D86.  No pointer to a
block node crosses into Python: a node is its name.  D92 Q7 (U492):
_netdev_add() creates a network backend through QMP netdev_add's own
path (qmp_netdev_add()), from its QAPI Netdev in JSON; the net layer
owns it until qemu_cleanup() (net_cleanup()), and no NetClientState
pointer crosses into Python: a netdev is its id.

The virtual-clock hook (U216; .agents/knowledge/patterns/
virtual-clock-hook.md), for the lockstep mode of U47: _vclock_attach()
attaches the fork's pyqemu-vclock object (pyqemu-vclock.c) to a ready
machine before run(), with the BQL, under -icount shift=N,sleep=off.
It amends the rules above: the _VClock methods post_grant(),
snapshot(), now(), wake_fd(), wake_clear() and the test-only
_test_hold_park()/_test_inject() are the first calls of this module
that run on any thread and need no BQL (they take no BQL, so the lock
order BQL, then GIL, cannot invert); post_grant() is the one call that
releases the GIL, around a C call that only takes the object's leaf
lock and schedules a bottom half.  No Python runs on a QEMU thread for
the hook: the main loop signals state changes on the wake fd, which a
Python thread polls before it reads snapshot().  _VClock.detach() and
release() need the BQL like every other call; release() refuses while
a post_grant() is in flight.  _icount_time_horizon() (any thread) and
_icount_set_time_horizon() (BQL, VM stopped) are test-only access to
the core guard, and _virtual_clock_now() (any thread) is the clock
read of _VClock.now() for the tests that have no _VClock and for the
link clock of a performance-mode child (U46, pyqemu.board._ChildLink).
"""

from libc.stdint cimport (int32_t, int64_t, intptr_t, uint8_t, uint16_t,
                          uint32_t, uint64_t)
from libc.string cimport memcpy, strcmp
from cpython.mem cimport PyMem_Free, PyMem_Malloc
from cpython.pystate cimport PyThreadState
from cpython.ref cimport Py_DECREF, Py_INCREF

from glib.gmem cimport g_free, g_malloc, g_malloc0
from glib.gslist cimport (GSList, gconstpointer, gint, gpointer,
                          g_slist_free, g_slist_length, g_slist_nth_data,
                          g_slist_prepend, g_slist_sort_with_data)
from qapi.error cimport Error, error_free, error_get_pretty, \
    error_setg_internal
# Only compiled for now: under D15 every pxd re-declares the typedefs it
# uses, so no name is taken from here.  It keeps qemu/typedefs.h in the
# first binding's C compile.
cimport qemu.typedefs
# Under D15 each generated pxd declares its own Object, DeviceState,
# Error, ...: they are the same C types, so the pointers are cast
# between the modules' declarations.
cimport qemu.main_loop as main_loop
cimport qom.object as qom
cimport hw.core.clock as clock
cimport hw.core.cpu as cpu
cimport hw.core.qdev as qdev
cimport hw.core.qdev_clock as qdev_clock
cimport hw.core.sysbus as sysbus
cimport hw.misc.unimp as unimp
cimport system.address_spaces as address_spaces
cimport system.memory as memory
cimport system.reset as reset
cimport system.runstate as runstate
from system.system cimport (qemu_cleanup, qemu_exit_preconfig, qemu_init,
                            qemu_main_loop)

cdef extern from "pyqemu-target.h":
    const char *pyqemu_select_target(Error **errp)

# The pyqemu-board machine type and its construction hook (D20, M1),
# from the shared core (pyqemu-board.c).
cdef extern from "pyqemu-board.h":
    ctypedef bint c_bool "bool"
    ctypedef struct MachineState:
        pass
    ctypedef c_bool (*PyqemuBoardHook)(MachineState *ms, void *opaque,
                                       Error **errp) noexcept
    MachineState *pyqemu_board_current(Error **errp)
    c_bool pyqemu_board_set_hook(MachineState *ms, PyqemuBoardHook hook,
                                 void *opaque, Error **errp)
    c_bool pyqemu_board_take_error(MachineState *ms, Error **errp)
    void pyqemu_board_error(Error **errp, const char *msg)
    unsigned int pyqemu_board_smp_max_cpus(MachineState *ms)
    c_bool pyqemu_board_overlap(uint64_t base, uint64_t size,
                                const char **name)
    memory.MemoryRegion *pyqemu_board_add_ram(MachineState *ms,
                                              const char *name,
                                              uint64_t base, uint64_t size,
                                              Error **errp)
    memory.MemoryRegion *pyqemu_board_ram(MachineState *ms)
    c_bool pyqemu_board_overlap_in(memory.MemoryRegion *container,
                                   uint64_t base, uint64_t size,
                                   const char **name)
    ctypedef enum PyqemuBoardRegionKind:
        PYQEMU_BOARD_RAM
        PYQEMU_BOARD_ROM
        PYQEMU_BOARD_CONTAINER
        PYQEMU_BOARD_ALIAS
        PYQEMU_BOARD_RAM_FD
    memory.MemoryRegion *pyqemu_board_add_region(
        MachineState *ms, PyqemuBoardRegionKind kind, const char *name,
        uint64_t size, memory.MemoryRegion *alias_of, uint64_t alias_offset,
        int fd, uint64_t fd_offset, c_bool map,
        memory.MemoryRegion *container, uint64_t base, c_bool overlap,
        int priority, Error **errp)
    c_bool pyqemu_board_flush_code(MachineState *ms,
                                   memory.MemoryRegion *mr, uint64_t offset,
                                   uint64_t size, Error **errp)
    c_bool pyqemu_board_machine_lifetime(memory.MemoryRegion *mr)
    const char *pyqemu_board_alias_holding(MachineState *ms,
                                           qom.Object *obj)
    c_bool pyqemu_board_alias_release(MachineState *ms,
                                      memory.MemoryRegion *alias)
    c_bool pyqemu_board_unmap_region(MachineState *ms,
                                     memory.MemoryRegion *mr, Error **errp)
    c_bool pyqemu_board_remove_region(MachineState *ms,
                                      memory.MemoryRegion *mr, Error **errp)

# The pyqemu-peripheral device type and its MemoryRegion bridge (U27),
# from the shared core (pyqemu-peripheral.c).  hwaddr and MemTxResult
# are uint64_t and uint32_t.
cdef extern from "pyqemu-peripheral.h":
    ctypedef struct PyqemuMemAttrs:
        c_bool secure
        unsigned space
        c_bool user
        c_bool memory
        c_bool debug
        unsigned requester_id
        unsigned pid
        unsigned address_type
        c_bool unspecified
    ctypedef struct PyqemuPeripheralOps:
        uint32_t (*read)(void *opaque, unsigned region, uint64_t addr,
                         unsigned size, const PyqemuMemAttrs *attrs,
                         uint64_t *data) noexcept
        uint32_t (*write)(void *opaque, unsigned region, uint64_t addr,
                          uint64_t data, unsigned size,
                          const PyqemuMemAttrs *attrs) noexcept
        c_bool (*realize)(void *opaque, Error **errp) noexcept
        # U392: keep_timer at the machine-ready reset only
        void (*reset)(void *opaque, unsigned kind,
                      c_bool keep_timer) noexcept
        void (*unrealize)(void *opaque) noexcept
        void (*release)(void *opaque) noexcept
        # U300: an edge on a GPIO input, BQL held
        void (*gpio_in)(void *opaque, unsigned n, c_bool level) noexcept
        # D71: may this thread wait for a sync proxy access (BQL held,
        # no lock taken)
        c_bool (*may_block)(void *opaque) noexcept nogil
        # U386: the peripheral's virtual-clock timer expired, BQL held
        void (*timer)(void *opaque) noexcept
        # U393: a clock input changed (ClockUpdate), BQL held
        void (*clock_in)(void *opaque, unsigned n, uint64_t hz) noexcept
    ctypedef struct PyqemuRegionSpec:
        const char *name
        uint64_t size
        int endianness
        unsigned valid_min
        unsigned valid_max
        c_bool valid_unaligned
        unsigned impl_min
        unsigned impl_max
        c_bool impl_unaligned
        c_bool sync_proxy
    # D71: the synchronous blocking proxy's slot
    ctypedef struct PyqemuSyncRequest:
        uint64_t epoch
        uint64_t seq
        unsigned region
        uint64_t addr
        unsigned size
        c_bool is_write
        uint64_t data
    ctypedef struct PyqemuSyncStats:
        uint64_t posted
        uint64_t completed
        uint64_t failed
        uint64_t refused
        uint64_t stale
        unsigned waiters
        c_bool serving
        uint64_t epoch
    enum:
        PYQEMU_PERIPHERAL_BOUND
        PYQEMU_PERIPHERAL_REGIONS
        PYQEMU_PERIPHERAL_READY
        PYQEMU_PERIPHERAL_RELEASED
    enum:
        PYQEMU_PERIPHERAL_MAX_IRQS
        PYQEMU_PERIPHERAL_MAX_GPIO_INPUTS
        PYQEMU_PERIPHERAL_MAX_CLOCKS
    c_bool pyqemu_peripheral_bind(qdev.DeviceState *dev,
                                  const PyqemuPeripheralOps *ops,
                                  void *opaque,
                                  const PyqemuRegionSpec *specs, unsigned n,
                                  unsigned nirqs, unsigned ngpio_in,
                                  Error **errp)
    # U217 (D44): the deferred IRQ commit; no GIL while it runs
    c_bool pyqemu_peripheral_set_irq(qdev.DeviceState *dev, unsigned n,
                                     c_bool level) nogil
    int pyqemu_peripheral_irq_level(qdev.DeviceState *dev, unsigned n)
    int pyqemu_peripheral_gpio_in_level(qdev.DeviceState *dev, unsigned n)
    c_bool pyqemu_peripheral_unbind(qdev.DeviceState *dev, Error **errp)
    unsigned pyqemu_peripheral_close_all()
    int pyqemu_peripheral_flags(qdev.DeviceState *dev) nogil
    c_bool pyqemu_peripheral_dispatch(qdev.DeviceState *dev, unsigned n,
                                      uint64_t addr, unsigned size,
                                      c_bool is_write,
                                      const PyqemuMemAttrs *attrs,
                                      uint64_t *data, uint32_t *result,
                                      c_bool without_bql,
                                      Error **errp) nogil
    c_bool pyqemu_peripheral_sync_open(qdev.DeviceState *dev,
                                       uint64_t *epoch, Error **errp)
    void pyqemu_peripheral_sync_close(qdev.DeviceState *dev) nogil
    c_bool pyqemu_peripheral_sync_take(qdev.DeviceState *dev, uint64_t epoch,
                                       PyqemuSyncRequest *req) nogil
    c_bool pyqemu_peripheral_sync_complete(qdev.DeviceState *dev,
                                           uint64_t seq, uint32_t result,
                                           uint64_t data) nogil
    c_bool pyqemu_peripheral_sync_stats(qdev.DeviceState *dev,
                                        PyqemuSyncStats *out) nogil
    c_bool pyqemu_peripheral_reset(qdev.DeviceState *dev, int type,
                                   Error **errp)
    c_bool pyqemu_peripheral_savevm_blocked(Error **errp)
    # U386: the one-shot timer on QEMU_CLOCK_VIRTUAL, BQL held
    c_bool pyqemu_peripheral_timer_mod(qdev.DeviceState *dev,
                                       int64_t expire_ns)
    c_bool pyqemu_peripheral_timer_del(qdev.DeviceState *dev)
    c_bool pyqemu_peripheral_timer_info(qdev.DeviceState *dev,
                                        int64_t *deadline_ns,
                                        uint64_t *fired, uint64_t *dropped)
    # U393: qdev clock inputs/outputs; the commit runs without the GIL
    c_bool pyqemu_peripheral_bind_clocks(qdev.DeviceState *dev,
                                         const char *const *in_names,
                                         unsigned nin,
                                         const char *const *out_names,
                                         unsigned nout, Error **errp)
    c_bool pyqemu_peripheral_set_clock(qdev.DeviceState *dev, unsigned n,
                                       uint32_t hz) nogil
    c_bool pyqemu_peripheral_clock_in_hz(qdev.DeviceState *dev, unsigned n,
                                         uint64_t *hz)

# The address-space views of the pyqemu-board (D65), after
# PyqemuMemAttrs (pyqemu-board.h includes pyqemu-peripheral.h).
cdef extern from "pyqemu-board.h":
    memory.MemoryRegion *pyqemu_board_add_view(MachineState *ms,
                                               const char *name,
                                               c_bool base_system,
                                               Error **errp)
    const char *pyqemu_board_link_holding(qom.Object *src, qom.Object *obj,
                                          qom.Object **holder)
    qom.Object *pyqemu_board_irq_invert(qom.Object *target)
    memory.AddressSpace *pyqemu_board_view_as(MachineState *ms,
                                              memory.MemoryRegion *mr)
    uint32_t pyqemu_board_as_rw(memory.AddressSpace *as_, uint64_t addr,
                                const PyqemuMemAttrs *a, void *buf,
                                uint64_t len, c_bool is_write)
    memory.MemoryRegion *pyqemu_board_cpu_as_root(cpu.CPUState *cpu,
                                                  const PyqemuMemAttrs *a)
    c_bool pyqemu_board_cpu_get_register(cpu.CPUState *cpu, int reg,
                                         uint64_t *value,
                                         unsigned int *width, Error **errp)
    # D91: CPU clusters and the gdb stub
    int pyqemu_board_cpu_cluster_index(cpu.CPUState *cpu)
    ctypedef void (*PyqemuBoardFirmwareReset)(cpu.CPUState *cpu,
                                              int level) noexcept nogil
    c_bool pyqemu_board_set_cpu_boot(MachineState *ms, cpu.CPUState *cpu,
                                     unsigned int n, const int *regs,
                                     const uint64_t *values, c_bool set_pc,
                                     uint64_t pc, PyqemuBoardFirmwareReset fw,
                                     int fw_level, Error **errp)
    c_bool pyqemu_board_add_boot_image(MachineState *ms, uint64_t addr,
                                       const void *data, uint64_t len,
                                       Error **errp)
    ctypedef enum PyqemuBoardLoadFormat:
        PYQEMU_BOARD_LOAD_RAW
        PYQEMU_BOARD_LOAD_ELF
    ctypedef struct PyqemuBoardLoadInfo:
        uint64_t low
        uint64_t last
        uint64_t size
        uint64_t entry
    c_bool pyqemu_board_load(MachineState *ms, memory.MemoryRegion *view,
                             const char *path, PyqemuBoardLoadFormat format,
                             uint64_t addr, uint64_t file_offset,
                             uint64_t size, int64_t load_address_offset,
                             PyqemuBoardLoadInfo *info, Error **errp)
    # U472 (D89): the same for bytes, one raw ROM blob
    c_bool pyqemu_board_load_data(MachineState *ms,
                                  memory.MemoryRegion *view,
                                  const char *name, const void *data,
                                  uint64_t len, uint64_t addr,
                                  PyqemuBoardLoadInfo *info, Error **errp)
    # D80: the console transport, QEMU's chardev-add path
    qom.Object *pyqemu_board_chardev_add(const char *id,
                                         const char *backend_json,
                                         Error **errp)
    char *pyqemu_board_chardev_filename(qom.Object *obj)
    char *pyqemu_board_chardev_label_filename(const char *label)
    c_bool pyqemu_board_gdb_start(const char *device, Error **errp)
    # D81: boot media, QEMU's blockdev-add path and block backends
    c_bool pyqemu_board_blockdev_add(const char *options_json, Error **errp)
    # D92 Q7 (N3): network backends, QEMU's netdev_add path
    c_bool pyqemu_board_netdev_add(const char *netdev_json, Error **errp)
    int64_t pyqemu_board_block_length(const char *node_name, Error **errp)
    c_bool pyqemu_board_block_pread(const char *node_name, uint64_t offset,
                                    uint64_t size, void *buf, Error **errp)
    c_bool pyqemu_board_block_pwrite(const char *node_name, uint64_t offset,
                                     uint64_t size, const void *buf,
                                     Error **errp)
    c_bool pyqemu_board_block_flush(const char *node_name, Error **errp)
    int pyqemu_board_block_allocated(const char *node_name, uint64_t offset,
                                     uint64_t size, uint64_t *pnum,
                                     Error **errp)
    c_bool pyqemu_board_blockdev_del(const char *node_name, Error **errp)
    c_bool pyqemu_board_image_create(const char *filename, const char *fmt,
                                     uint64_t size, const char *backing,
                                     const char *backing_fmt,
                                     uint64_t cluster_size, Error **errp)

# The target's boot-firmware emulation (D69 1A), from the extension's
# own objects (pyqemu-arm-boot.c, or pyqemu-target-nofw.c).
cdef extern from "pyqemu-target.h":
    PyqemuBoardFirmwareReset pyqemu_target_firmware_reset(cpu.CPUState *cpu,
                                                          int level,
                                                          Error **errp)
    # U440: the direct boot's device side (do_arm_linux_init() on Arm)
    unsigned int pyqemu_target_linux_init(MachineState *ms,
                                          c_bool secure_boot)

# The pyqemu-regblock device type (U257), from the shared core
# (pyqemu-regblock.c): the generic SVD-backed register block.
cdef extern from "pyqemu-regblock.h":
    ctypedef struct PyqemuRegSpec:
        const char *name
        uint64_t offset
        unsigned width
        uint64_t reset
        uint64_t ro
        uint64_t wo
        uint64_t w1c
        uint64_t cor
        uint32_t flags
    ctypedef struct PyqemuRegBlockSpec:
        const char *name
        const char *prefix
        uint64_t size
        int endianness
        unsigned nregs
        const PyqemuRegSpec *regs
        const char *hook_state
    c_bool pyqemu_regblock_configure(qdev.DeviceState *dev,
                                     const PyqemuRegBlockSpec *spec,
                                     Error **errp)
    c_bool pyqemu_regblock_stats(qdev.DeviceState *dev,
                                 uint64_t *uncovered_reads,
                                 uint64_t *uncovered_writes, Error **errp)
    c_bool pyqemu_regblock_peek(qdev.DeviceState *dev, unsigned index,
                                uint64_t *value, Error **errp)
    # U266: the per-register/field hook binding
    ctypedef struct PyqemuRegHookAccess:
        unsigned reg
        uint64_t offset
        unsigned size
        c_bool is_write
        uint64_t data
        uint64_t stored
        uint64_t value
    ctypedef struct PyqemuRegHookOps:
        uint32_t (*access)(void *opaque, unsigned phase,
                           PyqemuRegHookAccess *a) noexcept
        void (*reset)(void *opaque) noexcept
        void (*release)(void *opaque) noexcept
        # U280 (D41 C): the declared hook state
        c_bool (*save_state)(void *opaque, uint8_t **buf, size_t *len,
                             Error **errp) noexcept
        c_bool (*load_state)(void *opaque, const uint8_t *buf, size_t len,
                             Error **errp) noexcept
    c_bool pyqemu_regblock_bind_hooks(qdev.DeviceState *dev,
                                      const PyqemuRegHookOps *ops,
                                      void *opaque, Error **errp)
    unsigned pyqemu_regblock_close_all()
    c_bool pyqemu_regblock_hook_info(qdev.DeviceState *dev,
                                     unsigned *hooked_regs,
                                     c_bool *hook_ops, uint64_t *hook_calls,
                                     Error **errp)

# The pyqemu-vclock object (U216), from the shared core
# (pyqemu-vclock.c): lockstep grant boundaries on the virtual clock.
# The calls marked nogil run on any thread without the BQL.
cdef extern from "pyqemu-vclock.h":
    ctypedef struct PyqemuVclock:
        pass
    enum:
        PYQEMU_VCLOCK_DETACHED
        PYQEMU_VCLOCK_RUNNING
        PYQEMU_VCLOCK_PARKING
        PYQEMU_VCLOCK_WAITING
        PYQEMU_VCLOCK_FAILED
        PYQEMU_VCLOCK_QUEUE
        PYQEMU_VCLOCK_TEST_RESUME
        PYQEMU_VCLOCK_TEST_RESET
        PYQEMU_VCLOCK_TEST_PROBE
        PYQEMU_VCLOCK_TEST_KICK
        PYQEMU_VCLOCK_TEST_PAUSE
    ctypedef struct PyqemuVclockStatus:
        int state
        int shift
        int64_t claim_vtime_ns
        int64_t claim_icount
        int64_t horizon_ns
        uint64_t ledger_ns
        uint64_t grants
        int64_t wait_vtime_ns
        int64_t wait_icount
        uint64_t wait_grants
        uint64_t waits
        uint64_t parks
        uint64_t fail_holds
        int64_t guard_ns
        uint64_t probe_fires
        int64_t probe_vtime_ns
        int64_t probe_icount
        char fail_reason[1]
    PyqemuVclock *pyqemu_vclock_attach(MachineState *ms, Error **errp)
    c_bool pyqemu_vclock_post_grant(PyqemuVclock *vc, uint64_t advance_ns,
                                    Error **errp) nogil
    void pyqemu_vclock_snapshot(PyqemuVclock *vc,
                                PyqemuVclockStatus *out) nogil
    int64_t pyqemu_vclock_now(PyqemuVclock *vc) nogil
    int pyqemu_vclock_wake_fd(PyqemuVclock *vc) nogil
    c_bool pyqemu_vclock_wake_clear(PyqemuVclock *vc) nogil
    void pyqemu_vclock_detach(PyqemuVclock *vc)
    void pyqemu_vclock_test_hold_park(PyqemuVclock *vc, c_bool hold) nogil
    c_bool pyqemu_vclock_test_inject(PyqemuVclock *vc, unsigned what,
                                     Error **errp) nogil

# The core guard of the virtual-clock hook (U216), declared by hand:
# exec/icount.h is not in the generated trees.
cdef extern from "exec/icount.h":
    void icount_set_time_horizon(int64_t horizon_ns)
    int64_t icount_get_time_horizon() nogil

# Hand-declared: qemu/timer.h is not in the generated trees.
cdef extern from "qemu/timer.h":
    ctypedef enum QEMUClockType:
        QEMU_CLOCK_VIRTUAL
    int64_t qemu_clock_get_ns(QEMUClockType type) nogil

# Hand-declared: the generated QAPI headers and glib's string functions
# are not in the generated trees.

# Cython's cpython/ceval.pxd lacks these; run() releases the GIL by hand
# around the generated (not "nogil") qemu_main_loop().
cdef extern from "Python.h":
    PyThreadState *PyEval_SaveThread()
    void PyEval_RestoreThread(PyThreadState *tstate)
    int Py_IsInitialized() nogil
    # both may be called from any thread, without the GIL (U240)
    int PyGILState_Check() nogil
    int Py_AddPendingCall(int (*func)(void *) noexcept, void *arg) nogil
    int Py_MakePendingCalls() except -1
# Py_IsFinalizing() is public from Python 3.13 on, _Py_IsFinalizing()
# before; both may be called without the GIL.  So may
# PyThreadState_GetUnchecked() (3.13), _PyThreadState_UncheckedGet()
# before: the thread state attached to this thread, which holds the GIL
# if there is one.
#
# pyqemu_pp_depth is the number of Python peripheral callbacks
# (realize, reset, read, write, unrealize, U217's link_event and link
# done callbacks, U300's gpio_input and U386's timer_expired) running on
# this thread: the
# wrapper-level in_callback flag of python-peripheral-api.md section 5,
# read by pyqemu.board before every call it makes (U29).  Thread-local,
# so a callback on a vCPU thread never marks another thread, and per
# process like the machine (D1); a depth, not a flag, because a callback
# may reach another peripheral's callback through the private low level.
cdef extern from *:
    """
    #if PY_VERSION_HEX >= 0x030D0000
    #define pyqemu_py_finalizing() Py_IsFinalizing()
    #define pyqemu_py_tstate() PyThreadState_GetUnchecked()
    #else
    #define pyqemu_py_finalizing() _Py_IsFinalizing()
    #define pyqemu_py_tstate() _PyThreadState_UncheckedGet()
    #endif
    static __thread unsigned pyqemu_pp_depth;
    static inline void pyqemu_pp_enter(void) { pyqemu_pp_depth++; }
    static inline void pyqemu_pp_leave(void) { pyqemu_pp_depth--; }
    static inline unsigned pyqemu_pp_in_callback(void)
    {
        return pyqemu_pp_depth;
    }
    """
    int pyqemu_py_finalizing() nogil
    void *pyqemu_py_tstate() nogil
    void pyqemu_pp_enter() nogil
    void pyqemu_pp_leave() nogil
    unsigned pyqemu_pp_in_callback() nogil
# The values of the QAPI enums RunState and ShutdownCause, which the
# generated tree declares opaque (qapi-types-run-state.h is generated).
cdef extern from "qapi/qapi-types-run-state.h":
    enum:
        RUN_STATE_INMIGRATE
        RUN_STATE_SHUTDOWN
        SHUTDOWN_CAUSE_HOST_QMP_SYSTEM_RESET
        SHUTDOWN_CAUSE_GUEST_RESET

# Macros of exec/memattrs.h that the generated tree does not declare.
cdef extern from "exec/memattrs.h":
    memory.MemTxAttrs MEMTXATTRS_UNSPECIFIED
    enum:
        MEMTX_OK
        MEMTX_ERROR
        MEMTX_DECODE_ERROR
        MEMTX_ACCESS_ERROR

# Hand-declared: hw/core/sysbus.h's macro is not in the generated tree.
cdef extern from "hw/core/sysbus.h":
    enum:
        QDEV_MAX_MMIO

cdef extern from "glib.h":
    char *g_strdup(const char *s)

# The BQL calls of the link port service (U217, D44), declared again by
# hand with nogil: the generated qemu/main_loop declarations are not
# "nogil" (pxdgen does not emit it), and a thread that waits for the BQL
# must not hold the GIL (lock order BQL, then GIL).  bql_lock() is a
# macro of bql_lock_impl().
cdef extern from "qemu/main-loop.h":
    void pyqemu_bql_lock "bql_lock" () nogil
    void pyqemu_bql_unlock "bql_unlock" () nogil
    c_bool pyqemu_bql_locked "bql_locked" () nogil

# Hand-declared: qemu/rcu.h is not in the generated trees.
cdef extern from "qemu/rcu.h":
    void drain_call_rcu()

# Hand-declared: qemu/module.h is not in the generated trees yet.
cdef extern from "qemu/module.h":
    ctypedef enum module_init_type:
        MODULE_INIT_QOM
    void module_call_init(module_init_type type)

# Hand-declared: qom/object_interfaces.h and qemu/id.h are not in the
# generated trees yet (D77 O12, the user-creatable object path).
cdef extern from "qom/object_interfaces.h":
    ctypedef struct UserCreatable:
        pass
    c_bool user_creatable_complete(UserCreatable *uc, Error **errp)

cdef extern from "qemu/id.h":
    c_bool id_wellformed(const char *id)

# QOM type names whose headers are not generated with their macros.
cdef const char *TYPE_DEVICE = b'device'            # hw/core/qdev.h
cdef const char *TYPE_SYS_BUS_DEVICE = b'sys-bus-device'  # hw/core/sysbus.h
cdef const char *TYPE_IRQ = b'irq'                  # hw/core/irq.h
cdef const char *TYPE_CLOCK = b'clock'              # hw/core/clock.h
cdef const char *TYPE_BUS = b'bus'                  # hw/core/qdev.h
cdef const char *TYPE_USER_CREATABLE = b'user-creatable'
# (qom/object_interfaces.h)


cdef str _select_target():
    """Select this extension's target in the process, or raise."""
    cdef Error *err = NULL
    cdef const char *name = pyqemu_select_target(&err)
    if name == NULL:
        try:
            msg = error_get_pretty(err).decode()
        finally:
            error_free(err)
        raise ImportError(msg)
    return name.decode()


TARGET = _select_target()


cdef gint _compare_int(gconstpointer a, gconstpointer b,
                       gpointer data) noexcept nogil:
    cdef intptr_t x = <intptr_t>a
    cdef intptr_t y = <intptr_t>b
    return (x > y) - (x < y)


def _error_roundtrip():
    """Create a QEMU Error, read its message and free it."""
    cdef Error *err = NULL
    # Known limitation (U8): pxdgen drops the "..." of the variadic
    # error_setg_internal(), so only a constant format without
    # conversions can be passed.
    error_setg_internal(&err, "_qemu.pyx", 0, "_error_roundtrip",
                        "pyqemu smoke")
    if err == NULL:
        return None
    try:
        return error_get_pretty(err).decode()
    finally:
        error_free(err)


def _gslist_sort(values):
    """Sort small integers with glib's g_slist_sort_with_data."""
    cdef GSList *lst = NULL
    cdef intptr_t v
    cdef unsigned int i, n
    try:
        for v in reversed(values):
            lst = g_slist_prepend(lst, <gpointer>v)
        lst = g_slist_sort_with_data(lst, _compare_int, NULL)
        n = g_slist_length(lst)
        return [<intptr_t>g_slist_nth_data(lst, i) for i in range(n)]
    finally:
        g_slist_free(lst)


def _class_names(str typename=None, bint include_abstract=False):
    """
    The sorted names of the QOM classes implementing typename (all
    classes for None).  The list holds QOM-owned ObjectClass pointers;
    only the list is freed, and the names are copied.  Without QOM
    module init only the constructor-registered "object" and
    "interface" types (qom/object.c register_types) and the target-info
    types registered at import exist.
    """
    cdef bytes name
    cdef const char *cname = NULL
    cdef GSList *classes
    cdef unsigned int i, n
    if typename is not None:
        name = typename.encode()
        cname = name
    classes = <GSList *>qom.object_class_get_list(cname, include_abstract)
    try:
        n = g_slist_length(classes)
        names = [qom.object_class_get_name(
                     <qom.ObjectClass *>g_slist_nth_data(classes, i)).decode()
                 for i in range(n)]
        names.sort()
        return names
    finally:
        g_slist_free(classes)


def qom_init():
    """
    Run the QOM module init of this target: register every QOM type
    that the extension and the core link, as qemu-system-<target> does
    before it parses its options.  module_call_init() is one-shot per
    init type in QEMU itself, so a second call does nothing; a type
    registered twice aborts the process (qom/object.c type_new).  Like
    the import, this is per process: run it in a process of its own.
    """
    module_call_init(MODULE_INIT_QOM)


def machine_classes():
    """The sorted names of the non-abstract machine classes."""
    return _class_names('machine')


def smoke():
    """
    Exercise the link without initializing QEMU: a qapi Error round
    trip, a glib list sort, a QOM class listing and the selected target.
    No QOM module init runs, so there are no machine types.
    """
    return {
        'target': TARGET,
        'error': _error_roundtrip(),
        'sorted': _gslist_sort([3, 1, 2]),
        'qom_types': _class_names(None, True),
        'machine_classes': len(_class_names('machine')),
    }


# --- Errors and calling context -------------------------------------------

class QEMUError(RuntimeError):
    """A QEMU Error, converted to an exception; the Error is freed."""


class ConstructionError(QEMUError):
    """
    The machine construction hook failed; __cause__ is the exception
    that the build callable raised.  The machine was created anyway,
    partial, and the process cannot host another one.

    This is the class of the process that builds the machine.  The
    coordinator of a spawned machine raises pyqemu.board's own
    ConstructionError (a pyqemu.MachineError), which is not related to
    this one: the coordinator never imports the extension.
    """


class UnknownPropertyError(QEMUError, KeyError):
    """
    An object has no QOM property of that name (checked before QEMU is
    called).  Both a QEMUError and a KeyError; .typename is the object's
    QOM type, .name the property name.
    """

    def __init__(self, message, typename=None, name=None):
        super().__init__(message)
        self.typename = typename
        self.name = name

    # KeyError.__str__ would quote the message
    __str__ = RuntimeError.__str__


class RealizeError(QEMUError):
    """
    A device failed to realize.  The message is QEMU's; .typename is the
    device's QOM type, .path its canonical QOM path when it had one at
    the failure (None otherwise).
    """

    def __init__(self, message, typename=None, path=None):
        super().__init__(message)
        self.typename = typename
        self.path = path


class MemoryAccessError(QEMUError):
    """
    A memory transaction failed: .addr and .size of the access and
    .result, its MemTxResult (a nonzero bit set of MEMTX_*).
    """

    def __init__(self, message, addr=None, size=None, result=None):
        super().__init__(message)
        self.addr = addr
        self.size = size
        self.result = result


cdef str _take_error(void *errp):
    """The message of the QEMU Error errp, which is freed."""
    cdef Error *err = <Error *>errp
    try:
        return error_get_pretty(err).decode(errors='replace')
    finally:
        error_free(err)


cdef int _raise_error(void *errp) except -1:
    """Raise the QEMU Error errp as QEMUError and free it."""
    raise QEMUError(_take_error(errp))


# Set by _Construction.close() right before qemu_cleanup(): from then
# on QEMU's state (the main loop, chardevs, monitors, user-creatable
# objects) is torn down, and no call may touch a QOM object again.
# This is a process-lifetime guard, not machine state: QEMU itself
# allows one machine per process and one qemu_cleanup() (D1, D23), so
# it never needs a reset and cannot couple two machines.
cdef bint _cleaned_up = False

# Set by _Construction.construct() when it fails after qemu_init(): the
# machine may have reached machine-ready half-built (a failure after the
# hook, D28), so it must not be reset or run.  Process-lifetime, like
# _cleaned_up: one machine per process, never reset.
cdef bint _construction_failed = False


cdef int _check_not_failed(str what) except -1:
    if _construction_failed:
        raise RuntimeError(f'{what}: the machine construction failed; '
                           f'the machine cannot be used')
    return 0


cdef int _check_alive() except -1:
    if _cleaned_up:
        raise RuntimeError('QEMU was cleaned up (qemu_cleanup() ran when '
                           'the machine closed); no QEMU object may be '
                           'used in this process any more')
    return 0


cdef bint _class_ok(qom.ObjectClass *cls) noexcept:
    """Whether objects of cls may be used here (the module's BQL rules)."""
    if main_loop.bql_locked():
        return True
    return (not qdev.phase_check(qdev.PHASE_MACHINE_CREATED) and
            qom.object_class_dynamic_cast(cls, TYPE_DEVICE) == NULL and
            qom.object_class_dynamic_cast(cls, TYPE_USER_CREATABLE) == NULL)


cdef int _check_class(qom.ObjectClass *cls) except -1:
    _check_alive()
    if not _class_ok(cls):
        raise RuntimeError(
            f'{qom.object_class_get_name(cls).decode()}: a device, a '
            f'user-creatable object, or any object once a machine exists, '
            f'needs the BQL, held by the QEMU main loop thread')
    return 0


cdef int _check_bql(str what) except -1:
    _check_alive()
    if not main_loop.bql_locked():
        raise RuntimeError(f'{what} needs the BQL, held by the QEMU main '
                           f'loop thread')
    return 0


cdef int _check_machine(str what) except -1:
    _check_bql(what)
    if not qdev.phase_check(qdev.PHASE_MACHINE_CREATED):
        raise RuntimeError(f'{what} needs a created machine; none exists '
                           f'in this process')
    return 0


# --- Handles --------------------------------------------------------------

cdef class ClassHandle:
    """A QOM ObjectClass.  Classes live as long as the process."""
    cdef qom.ObjectClass *_cls

    def __init__(self):
        raise TypeError('ClassHandle comes from object_class_by_name() or '
                        'object_get_class()')

    def __repr__(self):
        if self._cls == NULL:
            return '<ClassHandle empty>'
        return f'<ClassHandle {qom.object_class_get_name(self._cls).decode()}>'


cdef qom.ObjectClass *_get_cls(ClassHandle h) except NULL:
    # ClassHandle.__new__() bypasses __init__ and leaves no class
    if h._cls == NULL:
        raise ValueError('the ClassHandle holds no class')
    return h._cls


cdef ClassHandle _class_handle(qom.ObjectClass *cls):
    cdef ClassHandle h = ClassHandle.__new__(ClassHandle)
    h._cls = cls
    return h


cdef class ObjectHandle:
    """
    One QOM reference held by Python (see the module docstring).
    object_unref() releases it; a released handle raises ValueError.
    """
    cdef qom.Object *_obj

    def __init__(self):
        raise TypeError('ObjectHandle comes from object_new(), qdev_new() '
                        'or another call of this module')

    def __dealloc__(self):
        # A safety net, not the contract: release with object_unref().
        # After qemu_cleanup() the reference is leaked, never dropped.
        if (self._obj != NULL and not _cleaned_up and
                _class_ok(qom.object_get_class(self._obj))):
            qom.object_unref(self._obj)
        self._obj = NULL

    @property
    def released(self):
        """Whether the handle's reference was dropped."""
        return self._obj == NULL

    def __repr__(self):
        if self._obj == NULL:
            return '<ObjectHandle released>'
        if _cleaned_up:
            return '<ObjectHandle after qemu_cleanup()>'
        return (f'<ObjectHandle '
                f'{qom.object_get_typename(self._obj).decode()}>')


cdef ObjectHandle _adopt(qom.Object *obj):
    """Wrap obj, taking over one reference that the caller holds."""
    cdef ObjectHandle h
    try:
        h = ObjectHandle.__new__(ObjectHandle)
    except BaseException:
        qom.object_unref(obj)
        raise
    h._obj = obj
    return h


cdef ObjectHandle _acquire(void *obj):
    """Wrap a pointer QEMU only lends: the handle takes its own reference."""
    cdef ObjectHandle h = ObjectHandle.__new__(ObjectHandle)
    h._obj = qom.object_ref(obj)
    return h


cdef qom.Object *_get(ObjectHandle h) except NULL:
    if h._obj == NULL:
        raise ValueError('the handle holds no object (released by '
                         'object_unref(), or never set)')
    _check_alive()
    return h._obj


cdef qom.Object *_use(ObjectHandle h) except NULL:
    """_get(h), if the BQL rules allow h's object to be used here."""
    cdef qom.Object *obj = _get(h)
    _check_class(qom.object_get_class(obj))
    return obj


cdef qom.Object *_get_typed(ObjectHandle h, const char *typename,
                            str what) except NULL:
    cdef qom.Object *obj = _get(h)
    if qom.object_dynamic_cast(obj, typename) == NULL:
        raise TypeError(f'{what} must be a {typename.decode()}, not '
                        f'{qom.object_get_typename(obj).decode()}')
    return obj


cdef int _check_canonical_path(qom.Object *obj, str what) except -1:
    """
    object_property_set_link() passes the target's canonical path and
    clears the link, without an error, when there is none (an object
    not in the QOM tree): refuse such a target instead.
    """
    cdef char *path = qom.object_get_canonical_path(obj)
    if path == NULL:
        raise ValueError(f'{what} ({qom.object_get_typename(obj).decode()}) '
                         f'is not in the QOM tree: it has no canonical path')
    g_free(path)
    return 0


cdef qom.ObjectClass *_get_class(str typename) except NULL:
    """The class of typename, or KeyError."""
    cdef qom.ObjectClass *cls = qom.object_class_by_name(typename.encode())
    if cls == NULL:
        raise KeyError(f'no QOM type {typename!r}')
    return cls


cdef qom.ObjectClass *_get_instantiable(str typename,
                                        const char *parent) except NULL:
    """The class of typename if object_new() may create it, or raise."""
    cdef qom.ObjectClass *cls = _get_class(typename)
    if qom.object_class_is_abstract(cls):
        raise TypeError(f'QOM type {typename!r} is abstract')
    if parent != NULL and qom.object_class_dynamic_cast(cls, parent) == NULL:
        raise TypeError(f'QOM type {typename!r} is not a {parent.decode()}')
    return cls


# --- QOM types and objects ------------------------------------------------

def object_class_by_name(str typename):
    """The class of typename, or None if no such type is registered."""
    cdef qom.ObjectClass *cls = qom.object_class_by_name(typename.encode())
    return None if cls == NULL else _class_handle(cls)


def object_class_get_name(ClassHandle cls not None):
    return qom.object_class_get_name(_get_cls(cls)).decode()


def object_class_is_abstract(ClassHandle cls not None):
    return qom.object_class_is_abstract(_get_cls(cls))


def object_class_dynamic_cast(ClassHandle cls not None, str typename):
    """cls if it is or implements typename, else None."""
    cdef qom.ObjectClass *c = qom.object_class_dynamic_cast(
        _get_cls(cls), typename.encode())
    return None if c == NULL else _class_handle(c)


def object_get_class(ObjectHandle obj not None):
    return _class_handle(qom.object_get_class(_get(obj)))


def object_get_typename(ObjectHandle obj not None):
    return qom.object_get_typename(_get(obj)).decode()


def object_get_canonical_path(ObjectHandle obj not None):
    """obj's canonical QOM path, or None if it is not in the QOM tree."""
    cdef char *path = qom.object_get_canonical_path(_use(obj))
    if path == NULL:
        return None
    try:
        return path.decode()
    finally:
        g_free(path)


def object_new(str typename):
    """
    Create an object of the non-abstract type typename.  The returned
    handle owns the creation reference.  The type's instance_init runs.
    """
    cdef qom.ObjectClass *cls = _get_instantiable(typename, NULL)
    _check_class(cls)
    return _adopt(qom.object_new_with_class(cls))


def object_ref(ObjectHandle obj not None):
    """A new handle that owns a new reference to obj's object."""
    return _acquire(_use(obj))


def object_unref(ObjectHandle obj not None):
    """
    Drop obj's reference and invalidate obj.  The object is finalized
    if this was its last reference.
    """
    cdef qom.Object *o = _use(obj)
    obj._obj = NULL
    qom.object_unref(o)


def _refcount(ObjectHandle obj not None):
    """The object's QOM reference count, for tests."""
    return _get(obj).ref


def object_property_get_str(ObjectHandle obj not None, str name):
    cdef qom.Error *err = NULL
    cdef char *value = qom.object_property_get_str(_use(obj), name.encode(),
                                                   &err)
    if err != NULL:
        _raise_error(err)
    if value == NULL:
        return None
    try:
        return value.decode()
    finally:
        g_free(value)


def object_property_get_bool(ObjectHandle obj not None, str name):
    cdef qom.Error *err = NULL
    cdef bint value = qom.object_property_get_bool(_use(obj), name.encode(),
                                                   &err)
    if err != NULL:
        _raise_error(err)
    return value


def object_property_get_int(ObjectHandle obj not None, str name):
    cdef qom.Error *err = NULL
    cdef int64_t value = qom.object_property_get_int(_use(obj),
                                                     name.encode(), &err)
    if err != NULL:
        _raise_error(err)
    return value


def object_property_get_uint(ObjectHandle obj not None, str name):
    cdef qom.Error *err = NULL
    cdef uint64_t value = qom.object_property_get_uint(_use(obj),
                                                       name.encode(), &err)
    if err != NULL:
        _raise_error(err)
    return value


def object_property_set_link(ObjectHandle obj not None, str name,
                             ObjectHandle target):
    """Set the link property name of obj to target (None clears it)."""
    cdef qom.Object *o = _use(obj)
    cdef qom.Object *t = NULL if target is None else _use(target)
    cdef qom.Error *err = NULL
    if t != NULL:
        _check_canonical_path(t, 'target')
    if not qom.object_property_set_link(o, name.encode(), t, &err):
        _raise_error(err)


def _object_property_set_link_path(ObjectHandle obj not None, str name,
                                   str path):
    """
    Set the link property name of obj to the object at the canonical QOM
    path path (D65: a memory region, which a handle cannot name, or a
    device), with object_property_set_link(): the property's own check
    (a CPU's links are set before realize only) and its strength apply;
    a strong link takes a reference on the target object.  KeyError if
    path does not resolve, QEMUError if QEMU refuses (the wrong type).
    """
    cdef qom.Object *o = _use(obj)
    cdef qom.Object *t
    cdef qom.Error *err = NULL
    if not path.startswith('/'):
        raise ValueError(f'{path!r} is not a canonical QOM path')
    t = qom.object_resolve_path(path.encode(), NULL)
    if t == NULL:
        raise KeyError(f'no object at {path!r}')
    if not qom.object_property_set_link(o, name.encode(), t, &err):
        _raise_error(err)


def object_property_get_type(ObjectHandle obj not None, str name):
    """
    The type name of obj's property name; UnknownPropertyError (a
    KeyError and a QEMUError) if it has none.
    """
    cdef qom.ObjectProperty *prop = qom.object_property_find(_use(obj),
                                                             name.encode())
    cdef str typename
    if prop == NULL:
        typename = object_get_typename(obj)
        raise UnknownPropertyError(f'{typename} has no property {name!r}',
                                   typename, name)
    return prop._type.decode()


def object_property_set_str(ObjectHandle obj not None, str name, str value):
    cdef qom.Error *err = NULL
    if not qom.object_property_set_str(_use(obj), name.encode(),
                                       value.encode(), &err):
        _raise_error(err)


def object_property_set_bool(ObjectHandle obj not None, str name,
                             bint value):
    cdef qom.Error *err = NULL
    if not qom.object_property_set_bool(_use(obj), name.encode(), value,
                                        &err):
        _raise_error(err)


def object_property_set_int(ObjectHandle obj not None, str name,
                            int64_t value):
    cdef qom.Error *err = NULL
    if not qom.object_property_set_int(_use(obj), name.encode(), value,
                                       &err):
        _raise_error(err)


def object_property_set_uint(ObjectHandle obj not None, str name,
                             uint64_t value):
    cdef qom.Error *err = NULL
    if not qom.object_property_set_uint(_use(obj), name.encode(), value,
                                        &err):
        _raise_error(err)


def object_unparent(ObjectHandle obj not None):
    """
    Remove obj from its QOM parent (nothing if it has none); the handle
    keeps its own reference.  For a device, unrealize it first: removing
    a realized device's last tree reference is a teardown, which only a
    machine that allows it may do.
    """
    qom.object_unparent(_use(obj))


def _object_leak(ObjectHandle obj not None):
    """
    Invalidate obj without dropping its reference: a deliberate leak
    for an object that QEMU still points at without a reference of its
    own, such as a CPU whose realize failed after it joined the global
    CPU list (D26).  The object lives until the process ends.
    """
    _get(obj)
    obj._obj = NULL


def _user_creatable_add(ObjectHandle obj not None, str id):
    """
    Parent the unparented user-creatable object obj under /objects as
    id and complete it (user_creatable_complete()), as QEMU's -object
    does (D77 O12: can-bus, can-host-socketcan); needs the BQL and a
    created machine.  Its properties are set before, through obj.

    Ownership: /objects takes its own child reference, dropped when
    qemu_cleanup() unparents /objects (user_creatable_cleanup(), which
    also runs the type's unparent, e.g. a CAN host's disconnect).  The
    handle keeps its own reference either way; release it with
    object_unref().  If complete fails, obj is unparented again before
    QEMUError is raised, so nothing of it stays in the QOM tree.
    TypeError for a type that is not user-creatable, ValueError for an
    object with a parent or an id that is not well formed (qemu/id.h),
    QEMUError for a taken id or a failed complete.
    """
    cdef qom.Object *o = _use(obj)
    cdef qom.Error *err = NULL
    cdef bytes bid = id.encode()
    _check_machine('_user_creatable_add()')
    if qom.object_class_dynamic_cast(qom.object_get_class(o),
                                     TYPE_USER_CREATABLE) == NULL:
        raise TypeError(f'{qom.object_get_typename(o).decode()} is not '
                        f'user-creatable')
    if o.parent != NULL:
        raise ValueError(f'{qom.object_get_typename(o).decode()} already '
                         f'has a parent')
    if not id_wellformed(bid):
        raise ValueError(f'object id {id!r} is not well formed (a letter, '
                         f'then letters, digits, "-", "." or "_")')
    if qom.object_property_try_add_child(qom.object_get_objects_root(), bid,
                                         o, &err) == NULL:
        _raise_error(err)
    if not user_creatable_complete(<UserCreatable *>o, <Error **>&err):
        # the child reference goes; the handle's keeps the object
        qom.object_unparent(o)
        _raise_error(err)


def _chardev_add(str id, str backend_json):
    """
    Create the chardev id under /chardevs from backend_json, the QAPI
    ChardevBackend in JSON that QMP chardev-add takes as "backend"
    (pyqemu_board_chardev_add(), D80); needs the BQL and a created
    machine.  The handle owns a reference of its own; /chardevs keeps
    the chardev until qemu_cleanup() unparents it
    (qemu_chr_cleanup()), whatever the handle does.  QEMUError for an
    id that is not well formed or is taken, a malformed or refused
    backend, or a backend that fails to open.
    """
    cdef Error *err = NULL
    cdef qom.Object *chr
    _check_machine('_chardev_add()')
    chr = pyqemu_board_chardev_add(id.encode(), backend_json.encode(), &err)
    if chr == NULL:
        _raise_error(err)
    return _acquire(chr)


def _chardev_filename(ObjectHandle chr not None):
    """
    The chardev's description as QMP query-chardev reports it (its
    "filename": "pty:/dev/pts/N", "disconnected:unix:<path>,server=on",
    ...); TypeError if the handle holds no chardev.  Needs the BQL.
    """
    cdef qom.Object *obj = _get(chr)
    cdef char *name
    _check_bql('_chardev_filename()')
    name = pyqemu_board_chardev_filename(obj)
    if name == NULL:
        raise TypeError(f'{qom.object_get_typename(obj).decode()} is not '
                        f'a chardev')
    try:
        return name.decode(errors='replace')
    finally:
        g_free(name)


def _chardev_label_filename(str label):
    """
    The description (QMP query-chardev's "filename") of the chardev of
    id label, or None if there is none: the gdb stub's chardev (D91),
    which no Chardev wrapper holds.  Needs the BQL.
    """
    cdef char *name
    _check_bql('_chardev_label_filename()')
    name = pyqemu_board_chardev_label_filename(label.encode())
    if name == NULL:
        return None
    try:
        return name.decode(errors='replace')
    finally:
        g_free(name)


def _gdb_start(str device):
    """
    Start this process's gdb stub on device (pyqemu_board_gdb_start(),
    D91): once, on a constructed machine that has not run.  QEMUError
    when the stub or its chardev cannot be created (a TCP port in use, a
    chardev that is not a free socket).  pyqemu.board builds device
    from a validated endpoint only.
    """
    cdef Error *err = NULL
    _check_ready('_gdb_start()')
    if runstate.runstate_is_running():
        raise RuntimeError('_gdb_start(): the VM is running')
    if not pyqemu_board_gdb_start(device.encode(), &err):
        _raise_error(err)


def _blockdev_add(str options_json):
    """
    Open a block node from options_json, the QAPI BlockdevOptions in
    JSON that QMP blockdev-add takes (pyqemu_board_blockdev_add(), D81);
    needs the BQL and a created machine.  The monitor owns the node
    until qemu_cleanup() closes it (bdrv_close_all()); Python names it
    by its node name only.  QEMUError for malformed JSON, options QAPI
    refuses, a node name that is malformed or taken, or an image that
    cannot be opened.
    """
    cdef Error *err = NULL
    cdef bytes opts = options_json.encode()
    _check_machine('_blockdev_add()')
    if not pyqemu_board_blockdev_add(opts, &err):
        _raise_error(err)


def _netdev_add(str netdev_json):
    """
    Create a network backend from netdev_json, the QAPI Netdev in JSON
    that QMP netdev_add takes (pyqemu_board_netdev_add(), D92 Q7);
    needs the BQL and a created machine.  The net layer owns it until
    qemu_cleanup() (net_cleanup()); Python names it by its id only.
    QEMUError for malformed JSON, options QAPI refuses (an unknown or
    uncompiled type), an id that is malformed or taken, or a backend
    that fails to open.
    """
    cdef Error *err = NULL
    cdef bytes js = netdev_json.encode()
    _check_machine('_netdev_add()')
    if not pyqemu_board_netdev_add(js, &err):
        _raise_error(err)


def _block_length(str node_name):
    """The length in bytes of the block node node_name; QEMUError if
    there is none.  Needs the BQL and a created machine."""
    cdef Error *err = NULL
    cdef bytes name = node_name.encode()
    cdef int64_t n
    _check_machine('_block_length()')
    n = pyqemu_board_block_length(name, &err)
    if n < 0:
        _raise_error(err)
    return n


def _block_read(str node_name, uint64_t offset, Py_ssize_t size):
    """
    size bytes at offset of the block node node_name (D81), through a
    BlockBackend of the call's own (pyqemu_board_block_pread()); a
    device attached to the node keeps it.  QEMUError for an unknown
    node, a range past its end or an I/O error.  Needs the BQL and a
    created machine.  The GIL stays held: the request polls the node's
    AioContext to completion, which may dispatch that context's pending
    bottom halves on this thread (as any synchronous block request of
    the main loop does); a Python callback they reach takes the GIL
    this thread already holds.
    """
    cdef Error *err = NULL
    cdef bytes name = node_name.encode()
    cdef char *buf
    _check_machine('_block_read()')
    if size < 0:
        raise ValueError('size must not be negative')
    if size == 0:
        return b''
    buf = <char *>PyMem_Malloc(size)
    if buf == NULL:
        raise MemoryError()
    try:
        if not pyqemu_board_block_pread(name, offset, size, buf, &err):
            _raise_error(err)
        return buf[:size]
    finally:
        PyMem_Free(buf)


def _block_write(str node_name, uint64_t offset, data):
    """
    Write the bytes-like data at offset of the block node node_name
    (pyqemu_board_block_pwrite(), D81/D86); not flushed (_block_flush()).
    QEMUError for an unknown or read-only node, a range past its end or
    an I/O error.  Needs the BQL and a created machine.
    """
    cdef Error *err = NULL
    cdef bytes name = node_name.encode()
    if isinstance(data, (int, str)):
        raise TypeError('data must be bytes-like')
    cdef bytes b = bytes(data)
    cdef const char *p = b
    _check_machine('_block_write()')
    if not len(b):
        return
    if not pyqemu_board_block_pwrite(name, offset, len(b), p, &err):
        _raise_error(err)


def _block_flush(str node_name):
    """Flush the block node node_name (pyqemu_board_block_flush());
    QEMUError if there is none or the flush fails.  Needs the BQL and a
    created machine."""
    cdef Error *err = NULL
    cdef bytes name = node_name.encode()
    _check_machine('_block_flush()')
    if not pyqemu_board_block_flush(name, &err):
        _raise_error(err)


def _block_allocated(str node_name, uint64_t offset, uint64_t size):
    """
    (allocated, count): whether the first count bytes of the size at
    offset of the block node node_name are allocated in its own image
    (pyqemu_board_block_allocated(), bdrv_is_allocated()); count is 0
    at or past the end.  QEMUError for an unknown node or a status
    error.  Needs the BQL and a created machine.
    """
    cdef Error *err = NULL
    cdef bytes name = node_name.encode()
    cdef uint64_t num = 0
    cdef int ret
    _check_machine('_block_allocated()')
    ret = pyqemu_board_block_allocated(name, offset, size, &num, &err)
    if ret < 0:
        _raise_error(err)
    return bool(ret), num


def _blockdev_del(str node_name):
    """
    Close the block node node_name as QMP blockdev-del does
    (pyqemu_board_blockdev_del()): flushed and closed.  QEMUError if
    there is none, it is not the monitor's or it is in use (a device,
    an overlay).  Needs the BQL and a created machine.
    """
    cdef Error *err = NULL
    cdef bytes name = node_name.encode()
    _check_machine('_blockdev_del()')
    if not pyqemu_board_blockdev_del(name, &err):
        _raise_error(err)


def _image_create(str filename, str fmt, size, backing, backing_fmt,
                  uint64_t cluster_size=0):
    """
    Create the image filename in format fmt of size bytes (None: the
    backing image's size), over the backing image backing in format
    backing_fmt if not None, with the qcow2 cluster_size (0: the
    default), with bdrv_img_create() (pyqemu_board_image_create(),
    D86).  QEMUError for an unknown format, a refused size or cluster
    size, a backing image that cannot be opened or a file that cannot
    be written.  Needs the BQL and a created machine.
    """
    cdef Error *err = NULL
    cdef bytes f = filename.encode()
    cdef bytes fm = fmt.encode()
    cdef bytes bk = b''
    cdef bytes bf = b''
    cdef const char *pbk = NULL
    cdef const char *pbf = NULL
    cdef uint64_t n = <uint64_t>-1 if size is None else <uint64_t>size
    _check_machine('_image_create()')
    if backing is not None:
        bk = backing.encode()
        pbk = bk
    if backing_fmt is not None:
        bf = backing_fmt.encode()
        pbf = bf
    if not pyqemu_board_image_create(f, fm, n, pbk, pbf, cluster_size,
                                     &err):
        _raise_error(err)


# --- qdev and sysbus construction (the L3 surface) ------------------------

cdef qdev.DeviceState *_get_device(ObjectHandle dev) except NULL:
    return <qdev.DeviceState *>_get_typed(dev, TYPE_DEVICE, 'dev')


cdef sysbus.SysBusDevice *_get_sysbus(ObjectHandle dev) except NULL:
    return <sysbus.SysBusDevice *>_get_typed(dev, TYPE_SYS_BUS_DEVICE, 'dev')


cdef qdev.NamedClockList *_find_clock(qdev.DeviceState *dev,
                                      const char *name):
    """qdev-clock.c qdev_get_clocklist() without its abort path."""
    cdef qdev.NamedClockList *ncl = dev.clocks.lh_first
    while ncl != NULL:
        if strcmp(name, ncl.name) == 0:
            return ncl
        ncl = ncl.node.le_next
    return NULL


def qdev_new(str typename):
    """
    Create a device of the non-abstract device type typename (not
    realized).  The returned handle owns the creation reference.
    """
    _check_bql('qdev_new()')
    _get_instantiable(typename, TYPE_DEVICE)
    return _adopt(<qom.Object *>qdev.qdev_new(typename.encode()))


# The qdev_prop_set_*() helpers of hw/core/qdev-properties.c pass
# error_abort; these make the same QOM property calls with an Error.

cdef int _prop_set_int(ObjectHandle dev, str name, int64_t value) except -1:
    _check_bql('qdev_prop_set_*()')
    cdef qom.Object *o = <qom.Object *>_get_device(dev)
    cdef qom.Error *err = NULL
    if not qom.object_property_set_int(o, name.encode(), value, &err):
        _raise_error(err)
    return 0


def qdev_prop_set_bit(ObjectHandle dev not None, str name, bint value):
    _check_bql('qdev_prop_set_bit()')
    cdef qom.Object *o = <qom.Object *>_get_device(dev)
    cdef qom.Error *err = NULL
    if not qom.object_property_set_bool(o, name.encode(), value, &err):
        _raise_error(err)


def qdev_prop_set_uint8(ObjectHandle dev not None, str name, uint8_t value):
    _prop_set_int(dev, name, value)


def qdev_prop_set_uint16(ObjectHandle dev not None, str name,
                         uint16_t value):
    _prop_set_int(dev, name, value)


def qdev_prop_set_uint32(ObjectHandle dev not None, str name,
                         uint32_t value):
    _prop_set_int(dev, name, value)


def qdev_prop_set_int32(ObjectHandle dev not None, str name, int32_t value):
    _prop_set_int(dev, name, value)


def qdev_prop_set_uint64(ObjectHandle dev not None, str name,
                         uint64_t value):
    # as qdev_prop_set_uint64(): object_property_set_int() of the value
    _prop_set_int(dev, name, <int64_t>value)


def qdev_prop_set_string(ObjectHandle dev not None, str name, str value):
    _check_bql('qdev_prop_set_string()')
    cdef qom.Object *o = <qom.Object *>_get_device(dev)
    cdef qom.Error *err = NULL
    if not qom.object_property_set_str(o, name.encode(), value.encode(),
                                       &err):
        _raise_error(err)


def sysbus_get_default():
    """A new reference to the main system bus."""
    _check_machine('sysbus_get_default()')
    return _acquire(qdev.sysbus_get_default())


def qdev_realize(ObjectHandle dev not None, ObjectHandle bus=None):
    """
    Realize dev, plugged into bus if dev's class has a bus type (for a
    sysbus device: sysbus_get_default()).  The handle keeps its
    reference; release it with object_unref() as after qdev_realize()
    in C.
    """
    _check_machine('qdev_realize()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef qdev.DeviceClass *dc = qdev.DEVICE_GET_CLASS(d)
    cdef qdev.BusState *b = NULL
    cdef qom.Error *err = NULL
    if d.realized or d.parent_bus != NULL:
        raise ValueError('dev is already realized or plugged')
    if dc.bus_type == NULL:
        if bus is not None:
            raise ValueError(f'{object_get_typename(dev)} has no bus type')
    else:
        if bus is None:
            raise ValueError(f'{object_get_typename(dev)} needs a '
                             f'{dc.bus_type.decode()} bus')
        b = <qdev.BusState *>_get_typed(bus, dc.bus_type, 'bus')
    if not qdev.qdev_realize(d, b, <qdev.Error **>&err):
        _raise_realize_error(err, <qom.Object *>d)


cdef int _raise_realize_error(void *errp, qom.Object *obj,
                              str typename=None) except -1:
    """
    Raise the QEMU Error errp of obj's failed realize as RealizeError and
    free it.  obj is NULL if it may be gone (its reference was dropped);
    then typename names its type and the path is None.
    """
    cdef char *cpath
    msg = _take_error(errp)
    path = None
    if obj != NULL:
        typename = qom.object_get_typename(obj).decode()
        cpath = qom.object_get_canonical_path(obj)
        if cpath != NULL:
            try:
                path = cpath.decode()
            finally:
                g_free(cpath)
    raise RealizeError(msg, typename, path)


def qdev_unrealize(ObjectHandle dev not None):
    """
    Unrealize dev.  The C function passes error_abort to the "realized"
    property; unrealizing has no error path in QEMU today, so the call
    is made as in C (see the module docstring).
    """
    _check_machine('qdev_unrealize()')
    qdev.qdev_unrealize(_get_device(dev))


def qdev_get_gpio_in(ObjectHandle dev not None, int n):
    """A new reference to dev's unnamed input GPIO line n."""
    return _gpio_in(dev, None, n)


def qdev_get_gpio_in_named(ObjectHandle dev not None, str name, int n):
    """A new reference to dev's input GPIO line n of the list name."""
    return _gpio_in(dev, name, n)


cdef ObjectHandle _gpio_in(ObjectHandle dev, str name, int n):
    _check_bql('qdev_get_gpio_in[_named]()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef bytes bname
    cdef const char *cname = NULL
    cdef qdev.NamedGPIOList *ngl = d.gpios.lh_first
    if name is not None:
        bname = name.encode()
        cname = bname
    # The walk of hw/core/gpio.c qdev_get_named_gpio_list(), which adds
    # an empty list for an unknown name, and the assertion of
    # qdev_get_gpio_in_named() on n.
    while ngl != NULL:
        if ((cname == NULL and ngl.name == NULL) or
                (cname != NULL and ngl.name != NULL and
                 strcmp(cname, ngl.name) == 0)):
            break
        ngl = ngl.node.le_next
    if ngl == NULL or n < 0 or n >= ngl.num_in:
        raise IndexError(f'{object_get_typename(dev)} has no input GPIO '
                         f'{name or "(unnamed)"}[{n}]')
    return _acquire(qdev.qdev_get_gpio_in_named(d, cname, n))


def irq_invert(ObjectHandle irq not None):
    """
    A new IRQ that drives irq with its own level inverted (an active-low
    board line); irq is raised now, until the new IRQ is first set.  The
    handle owns the new IRQ, which holds a strong "target" link on irq
    until it is finalized (pyqemu_board_irq_invert()).
    """
    _check_bql('irq_invert()')
    cdef qom.Object *i = _get_typed(irq, TYPE_IRQ, 'irq')
    return _adopt(pyqemu_board_irq_invert(i))


def sysbus_connect_irq(ObjectHandle dev not None, int n, ObjectHandle irq):
    """Connect dev's sysbus IRQ output n to irq (None disconnects)."""
    _check_bql('sysbus_connect_irq()')
    cdef sysbus.SysBusDevice *s = _get_sysbus(dev)
    cdef qom.Object *i = NULL
    if n < 0 or not sysbus.sysbus_has_irq(s, n):
        raise IndexError(f'{object_get_typename(dev)} has no sysbus IRQ {n}')
    if irq is not None:
        i = _get_typed(irq, TYPE_IRQ, 'irq')
        if i.parent == NULL:
            # qdev_connect_gpio_out_named() then parents it under the
            # machine's /unattached container
            _check_machine('sysbus_connect_irq() of an IRQ without parent')
        else:
            _check_canonical_path(i, 'irq')
    sysbus.sysbus_connect_irq(s, n, <sysbus.qemu_irq>i)


def qdev_connect_gpio_out_named(ObjectHandle dev not None, str name, int n,
                                ObjectHandle irq):
    """
    Connect dev's output GPIO line n of the list name (None: the unnamed
    list) to irq (None disconnects; U24).  IndexError if dev has no such
    line: qdev_connect_gpio_out_named() would set a link property that
    does not exist with error_abort.
    """
    _check_bql('qdev_connect_gpio_out_named()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef bytes bname
    cdef const char *cname = NULL
    cdef qdev.NamedGPIOList *ngl = d.gpios.lh_first
    cdef qom.Object *i = NULL
    if name is not None:
        bname = name.encode()
        cname = bname
    # the walk of _gpio_in(), on the output count
    while ngl != NULL:
        if ((cname == NULL and ngl.name == NULL) or
                (cname != NULL and ngl.name != NULL and
                 strcmp(cname, ngl.name) == 0)):
            break
        ngl = ngl.node.le_next
    if ngl == NULL or n < 0 or n >= ngl.num_out:
        raise IndexError(f'{object_get_typename(dev)} has no output GPIO '
                         f'{name or "(unnamed)"}[{n}]')
    if irq is not None:
        i = _get_typed(irq, TYPE_IRQ, 'irq')
        if i.parent == NULL:
            _check_machine('qdev_connect_gpio_out_named() of an IRQ '
                           'without parent')
        else:
            _check_canonical_path(i, 'irq')
    qdev.qdev_connect_gpio_out_named(d, cname, n, <qdev.qemu_irq>i)


cdef sysbus.SysBusDevice *_get_mmio(ObjectHandle dev, int n,
                                    str what) except NULL:
    """
    dev's sysbus device if it has MMIO region n and the region may be
    mapped by sysbus_mmio_map*(), which asserts the index and adds the
    region to the system memory, asserting that it has no container
    unless sysbus mapped it there itself.
    """
    _check_machine(what)
    cdef sysbus.SysBusDevice *s = _get_sysbus(dev)
    cdef memory.MemoryRegion *mr
    if n < 0 or not sysbus.sysbus_has_mmio(s, n):
        raise IndexError(f'{object_get_typename(dev)} has no MMIO region {n}')
    if address_spaces.get_system_memory() == NULL:
        raise RuntimeError(f'{what} needs the system memory')
    mr = <memory.MemoryRegion *>sysbus.sysbus_mmio_get_region(s, n)
    if mr.container != NULL and s.mmio[n].addr == <sysbus.hwaddr>-1:
        raise ValueError(f'MMIO region {n} of {object_get_typename(dev)} '
                         f'is mapped in another container')
    return s


def sysbus_mmio_map(ObjectHandle dev not None, int n, uint64_t addr):
    """Map dev's MMIO region n at addr in the system memory."""
    sysbus.sysbus_mmio_map(_get_mmio(dev, n, 'sysbus_mmio_map()'), n, addr)


def sysbus_mmio_map_overlap(ObjectHandle dev not None, int n, uint64_t addr,
                            int priority):
    """
    Map dev's MMIO region n at addr in the system memory with priority,
    which may overlap other regions.
    """
    sysbus.sysbus_mmio_map_overlap(
        _get_mmio(dev, n, 'sysbus_mmio_map_overlap()'), n, addr, priority)


def qdev_get_clock_out(ObjectHandle dev not None, str name):
    """A new reference to dev's output clock name."""
    _check_bql('qdev_get_clock_out()')
    cdef qdev.NamedClockList *ncl = _find_clock(_get_device(dev),
                                                name.encode())
    if ncl == NULL or not ncl.output:
        raise KeyError(f'{object_get_typename(dev)} has no output clock '
                       f'{name!r}')
    return _acquire(ncl.clock)


def qdev_connect_clock_in(ObjectHandle dev not None, str name,
                          ObjectHandle source not None):
    """Connect dev's input clock name to source, before realize."""
    _check_bql('qdev_connect_clock_in()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef qom.Object *src = _get_typed(source, TYPE_CLOCK, 'source')
    cdef bytes bname = name.encode()
    cdef qdev.NamedClockList *ncl = _find_clock(d, bname)
    if ncl == NULL or ncl.output:
        raise KeyError(f'{object_get_typename(dev)} has no input clock '
                       f'{name!r}')
    if d.realized:
        raise ValueError(f'{object_get_typename(dev)} is realized')
    if clock.clock_has_source(<clock.Clock *>ncl.clock):
        raise ValueError(f'input clock {name!r} is already connected')
    qdev_clock.qdev_connect_clock_in(<qdev_clock.DeviceState *>d, bname,
                                     <qdev_clock.Clock *>src)


def create_unimplemented_device(str name, uint64_t base, uint64_t size):
    """
    Create, realize and map an unimplemented-device at base, priority
    -1000, as create_unimplemented_device() in hw/misc/unimp.h, whose
    errors are fatal; here they raise QEMUError.
    """
    _check_machine('create_unimplemented_device()')
    cdef qom.Error *err = NULL
    cdef qdev.DeviceState *d = qdev.qdev_new(unimp.TYPE_UNIMPLEMENTED_DEVICE)
    cdef qom.Object *o = <qom.Object *>d
    if (not qom.object_property_set_str(o, b'name', name.encode(), &err) or
            not qom.object_property_set_int(o, b'size', <int64_t>size,
                                            &err)):
        qom.object_unref(o)
        _raise_error(err)
    # drops the creation reference on success and on failure, so the
    # device may be gone when it fails
    if not sysbus.sysbus_realize_and_unref(<sysbus.SysBusDevice *>d,
                                           <sysbus.Error **>&err):
        _raise_realize_error(err, NULL,
                             unimp.TYPE_UNIMPLEMENTED_DEVICE.decode())
    sysbus.sysbus_mmio_map_overlap(<sysbus.SysBusDevice *>d, 0, base, -1000)


# --- Buses, device wiring and clocks (U18) --------------------------------
#
# The calls the Device, Bus and Clock wrappers of pyqemu.board use.  A
# bus, a clock and an IRQ line are QOM objects, held by ObjectHandle like
# any other; every call needs the BQL.

cdef qdev.BusState *_get_bus(ObjectHandle bus) except NULL:
    return <qdev.BusState *>_get_typed(bus, TYPE_BUS, 'bus')


cdef clock.Clock *_get_clock(ObjectHandle clk) except NULL:
    return <clock.Clock *>_get_typed(clk, TYPE_CLOCK, 'clock')


def qdev_get_child_bus(ObjectHandle dev not None, str name):
    """A new reference to dev's child bus name; KeyError if it has none."""
    _check_bql('qdev_get_child_bus()')
    cdef qdev.BusState *b = qdev.qdev_get_child_bus(_get_device(dev),
                                                    name.encode())
    if b == NULL:
        raise KeyError(f'{object_get_typename(dev)} has no child bus '
                       f'{name!r}')
    return _acquire(b)


def qdev_get_parent_bus(ObjectHandle dev not None):
    """A new reference to the bus dev is plugged into, or None."""
    _check_bql('qdev_get_parent_bus()')
    cdef qdev.BusState *b = qdev.qdev_get_parent_bus(_get_device(dev))
    return None if b == NULL else _acquire(b)


def bus_get_name(ObjectHandle bus not None):
    """The bus's name (BusState.name)."""
    _check_bql('bus_get_name()')
    cdef qdev.BusState *b = _get_bus(bus)
    return None if b.name == NULL else b.name.decode()


def bus_children(ObjectHandle bus not None):
    """
    New references to the devices plugged into bus, in plug order (the
    BusState.children list, newest first, reversed).  The list is
    changed only with the BQL held, which the caller holds.
    """
    _check_bql('bus_children()')
    cdef qdev.BusState *b = _get_bus(bus)
    cdef qdev.BusChild *kid = b.children.tqh_first
    devices = []
    while kid != NULL:
        devices.append(_acquire(kid.child))
        kid = kid.sibling.tqe_next
    devices.reverse()
    return devices


def bus_cold_reset(ObjectHandle bus not None):
    """
    Cold reset of bus and the devices on it (the system bus, which is
    never realized, is reset this way by the machine reset).
    """
    _check_machine('bus_cold_reset()')
    _check_not_failed('bus_cold_reset()')
    qdev.bus_cold_reset(_get_bus(bus))


def device_cold_reset(ObjectHandle dev not None):
    """Cold reset of a realized device and its child buses."""
    _check_machine('device_cold_reset()')
    _check_not_failed('device_cold_reset()')
    cdef qdev.DeviceState *d = _get_device(dev)
    if not d.realized:
        raise ValueError(f'{object_get_typename(dev)} is not realized')
    qdev.device_cold_reset(d)


def sysbus_mmio_count(ObjectHandle dev not None):
    """The number of MMIO regions of the sysbus device dev."""
    _check_bql('sysbus_mmio_count()')
    return _get_sysbus(dev).num_mmio


def sysbus_irq_count(ObjectHandle dev not None):
    """The number of sysbus IRQ outputs of dev."""
    _check_bql('sysbus_irq_count()')
    cdef sysbus.SysBusDevice *s = _get_sysbus(dev)
    cdef int n = 0
    while sysbus.sysbus_has_irq(s, n):
        n += 1
    return n


def sysbus_mmio_info(ObjectHandle dev not None, int n):
    """
    dev's MMIO region n: its size, whether sysbus mapped it in the
    system memory ("mapped") and at which address ("addr", None if it
    is not), whether it is in any container ("contained") and that
    container's canonical QOM path ("container", None if it is in none
    or the container has no path), and whether a mapped alias shows it
    ("aliased", mr->mapped_via_alias; U268), and the region's own
    canonical QOM path ("path", None if it has none; U24), for
    Region(m, path), e.g. the target of an alias.
    """
    _check_bql('sysbus_mmio_info()')
    cdef sysbus.SysBusDevice *s = _get_sysbus(dev)
    cdef memory.MemoryRegion *mr
    cdef memory.MemoryRegion *sysmem
    if n < 0 or not sysbus.sysbus_has_mmio(s, n):
        raise IndexError(f'{object_get_typename(dev)} has no MMIO region {n}')
    mr = <memory.MemoryRegion *>sysbus.sysbus_mmio_get_region(s, n)
    sysmem = <memory.MemoryRegion *>address_spaces.get_system_memory()
    mapped = (mr.container != NULL and mr.container == sysmem and
              s.mmio[n].addr != <sysbus.hwaddr>-1)
    return {
        'size': memory.memory_region_size(mr),
        'mapped': mapped,
        'addr': mr.addr if mapped else None,
        'contained': mr.container != NULL,
        'container': (None if mr.container == NULL
                      else _region_path_or_none(mr.container)),
        'aliased': mr.mapped_via_alias != 0,
        # the region's canonical QOM path, for Region(m, path) (U24)
        'path': _region_path_or_none(mr),
    }


def _sysbus_mmio_unmap(ObjectHandle dev not None, int n):
    """
    Remove dev's MMIO region n from the system memory, if sysbus mapped
    it there; whether it did.  There is no sysbus_mmio_unmap() in QEMU:
    this is memory_region_del_subregion(), and the sysbus address is
    reset to the unmapped value of sysbus_init_mmio().
    """
    _check_machine('_sysbus_mmio_unmap()')
    cdef sysbus.SysBusDevice *s = _get_sysbus(dev)
    cdef memory.MemoryRegion *mr
    cdef memory.MemoryRegion *sysmem
    if n < 0 or not sysbus.sysbus_has_mmio(s, n):
        raise IndexError(f'{object_get_typename(dev)} has no MMIO region {n}')
    mr = <memory.MemoryRegion *>sysbus.sysbus_mmio_get_region(s, n)
    sysmem = <memory.MemoryRegion *>address_spaces.get_system_memory()
    if (sysmem == NULL or mr.container != sysmem or
            s.mmio[n].addr == <sysbus.hwaddr>-1):
        return False
    memory.memory_region_del_subregion(sysmem, mr)
    s.mmio[n].addr = <sysbus.hwaddr>-1
    return True


def _gpio_in_refs(ObjectHandle dev not None):
    """
    {name: count} of dev's input GPIO lines ("(unnamed)[0]", "reset[0]")
    that something besides dev references, with the number of those
    references: an input line has two references of dev's own (the
    input array that device_finalize() frees and its child property),
    and a connected output's link, or a handle, adds one.  Such a line
    would call into dev after dev is gone.
    """
    _check_bql('_gpio_in_refs()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef qdev.NamedGPIOList *ngl = d.gpios.lh_first
    cdef qom.Object *line
    cdef int i
    refs = {}
    while ngl != NULL:
        for i in range(ngl.num_in):
            line = <qom.Object *>ngl._in[i]
            if line != NULL and line.ref > 2:
                label = '(unnamed)' if ngl.name == NULL else \
                    ngl.name.decode()
                refs[f'{label}[{i}]'] = line.ref - 2
        ngl = ngl.node.le_next
    return refs


def device_child_bus_count(ObjectHandle dev not None):
    """The number of buses dev provides (DeviceState.num_child_bus)."""
    _check_bql('device_child_bus_count()')
    return _get_device(dev).num_child_bus


def _device_quiesce_clocks(ObjectHandle dev not None):
    """
    Clear the callbacks of dev's own input clocks (not aliases), as
    clock_unparent() does when dev is finalized: a destroyed device
    stays in its source clocks' lists until then, and must not be
    called on a frequency change.
    """
    _check_bql('_device_quiesce_clocks()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef qdev.NamedClockList *ncl = d.clocks.lh_first
    cdef clock.Clock *c
    while ncl != NULL:
        c = <clock.Clock *>ncl.clock
        if (not ncl.output and not ncl.alias and
                (<qom.Object *>c).parent != NULL):
            clock.clock_set_callback(c, NULL, NULL, 0)
        ncl = ncl.node.le_next


def qdev_get_clock_in(ObjectHandle dev not None, str name):
    """A new reference to dev's input clock name."""
    _check_bql('qdev_get_clock_in()')
    cdef qdev.NamedClockList *ncl = _find_clock(_get_device(dev),
                                                name.encode())
    if ncl == NULL or ncl.output:
        raise KeyError(f'{object_get_typename(dev)} has no input clock '
                       f'{name!r}')
    return _acquire(ncl.clock)


def clock_new(ObjectHandle parent not None, str name):
    """
    A new clock, added as the child name of parent, which owns it
    (clock_new()); the handle is a new reference.  ValueError if parent
    has a property of that name (QEMU would abort) or the name is not a
    plain path component.
    """
    _check_bql('clock_new()')
    cdef qom.Object *p = _use(parent)
    cdef bytes bname = name.encode()
    if not name or '/' in name or name.endswith('[*]'):
        raise ValueError(f'invalid clock name {name!r}')
    if qom.object_property_find(p, bname) != NULL:
        raise ValueError(f'{object_get_typename(parent)} already has a '
                         f'property {name!r}')
    return _acquire(clock.clock_new(<clock.Object *>p, bname))


def clock_get_hz(ObjectHandle clk not None):
    """The clock's frequency in Hz (0: disabled)."""
    _check_bql('clock_get_hz()')
    return clock.clock_get_hz(_get_clock(clk))


def clock_has_source(ObjectHandle clk not None):
    _check_bql('clock_has_source()')
    return clock.clock_has_source(_get_clock(clk))


def clock_set_hz(ObjectHandle clk not None, unsigned int hz):
    """
    Set the frequency of a clock without source and propagate it to the
    clocks it drives; ValueError for a clock that has a source.
    """
    _check_bql('clock_set_hz()')
    cdef clock.Clock *c = _get_clock(clk)
    if clock.clock_has_source(c):
        raise ValueError('the clock has a source, which drives it')
    if clock.clock_set_hz(c, hz):
        clock.clock_propagate(c)


def clock_set_mul_div(ObjectHandle clk not None, uint32_t multiplier,
                      uint32_t divider):
    """
    Set the period multiplier and divider clk applies to its children
    (clock_set_mul_div(): a child's period is clk's period * multiplier
    / divider) and propagate the change; whether it changed.
    ValueError for a zero divider, which QEMU asserts on (U24).
    """
    _check_bql('clock_set_mul_div()')
    cdef clock.Clock *c = _get_clock(clk)
    if divider == 0:
        raise ValueError('the clock divider must not be 0')
    changed = clock.clock_set_mul_div(c, multiplier, divider)
    if changed:
        # clock_set_mul_div() leaves the propagation to the caller; the
        # children's period is clk's period * multiplier / divider, also
        # for a clk that has a source (clock_propagate() recomputes the
        # subtree from clk's own period, hw/core/clock.c)
        clock.clock_propagate(c)
    return changed


def clock_set_source(ObjectHandle clk not None, ObjectHandle src not None):
    """
    Make src the source of clk (clock_set_source(); clk takes src's child
    period, without callbacks).  ValueError if clk has a source already
    (QEMU asserts) or src is clk or driven by it (a cycle; U24).
    """
    _check_bql('clock_set_source()')
    cdef clock.Clock *c = _get_clock(clk)
    cdef clock.Clock *s = _get_clock(src)
    cdef clock.Clock *p = s
    if clock.clock_has_source(c):
        raise ValueError('the clock has a source already')
    while p != NULL:
        if p == c:
            raise ValueError('the source is the clock or driven by it')
        p = p.source
    clock.clock_set_source(c, s)


def _drain_call_rcu(bint _hold_gil=False):
    """
    Wait until the pending RCU callbacks ran (drain_call_rcu(), as
    qmp_device_add() does after a failure): for example the reference a
    bus drops, through call_rcu(), on a device that left it.  The call
    releases and retakes the BQL, so the GIL is released around it (lock
    order BQL, GIL).  A Python peripheral finalized there has its
    binding dropped through a pending call (U240), run here before the
    call returns.  For tests; _hold_gil=True keeps the GIL while the
    BQL is dropped, the inversion of U240 that the release must survive
    (the RCU callbacks must take neither the GIL nor anything else this
    thread holds).
    """
    cdef PyThreadState *ts = NULL
    _check_bql('_drain_call_rcu()')
    if pyqemu_pp_in_callback():
        raise RuntimeError('_drain_call_rcu() inside a Python peripheral '
                           'callback')
    if not _hold_gil:
        ts = PyEval_SaveThread()
    drain_call_rcu()
    if not _hold_gil:
        PyEval_RestoreThread(ts)
    Py_MakePendingCalls()


# --- CPUs, memory and the run state (U17) ---------------------------------
#
# The calls the public Machine, CPU and Memory of pyqemu.board use.  A
# CPUState is a device, so a CPU handle is an ObjectHandle like any
# other.  A MemoryRegion is named by its canonical QOM path: a region
# lives as long as its owner (docs/devel/memory.rst), so a caller that
# keeps a region keeps a handle on the owner (memory_region_ref()) and
# resolves the path in each call; no region pointer outlives a call.

cdef const char *TYPE_CPU = b'cpu'                  # hw/core/cpu.h
cdef const char *TYPE_MEMORY_REGION = b'memory-region'  # system/memory.h


cdef cpu.CPUState *_get_cpu(ObjectHandle h) except NULL:
    return <cpu.CPUState *>_get_typed(h, TYPE_CPU, 'cpu')


cdef cpu.CPUState *_get_realized_cpu(ObjectHandle h, str what) except NULL:
    """h's CPU if it is realized and the VM is stopped, or raise."""
    _check_machine(what)
    cdef cpu.CPUState *c = _get_cpu(h)
    if not (<qdev.DeviceState *>c).realized:
        raise ValueError(f'{what}: the CPU is not realized')
    if runstate.runstate_is_running():
        raise RuntimeError(f'{what} needs a stopped VM')
    return c


def qemu_get_cpu(int index):
    """A new reference to the CPU of cpu_index index, or None."""
    _check_bql('qemu_get_cpu()')
    cdef cpu.CPUState *c = NULL
    if index >= 0:
        c = cpu.qemu_get_cpu(index)
    return None if c == NULL else _acquire(c)


def cpu_index(ObjectHandle obj not None):
    """The CPU's cpu_index (-1 until it is realized)."""
    _check_bql('cpu_index()')
    cdef cpu.CPUState *c = _get_cpu(obj)
    if not (<qdev.DeviceState *>c).realized:
        return -1
    return c.cpu_index


def _cpu_cluster_index(ObjectHandle obj not None):
    """
    The CPU's cluster index (pyqemu_board_cpu_cluster_index(), D91): the
    cluster-id of its cpu-cluster, or -1 for a CPU in no cluster.
    """
    _check_bql('_cpu_cluster_index()')
    return pyqemu_board_cpu_cluster_index(_get_cpu(obj))


def cpu_get_pc(ObjectHandle obj not None):
    """The CPU's program counter (CPUClass get_pc); the VM is stopped."""
    cdef cpu.CPUState *c = _get_realized_cpu(obj, 'cpu_get_pc()')
    cdef cpu.CPUClass *cc = cpu.CPU_GET_CLASS(c)
    if cc.get_pc == NULL:
        raise TypeError(f'{object_get_typename(obj)} has no get_pc')
    return cc.get_pc(c)


def cpu_set_pc(ObjectHandle obj not None, uint64_t value):
    """Set the CPU's program counter (CPUClass set_pc); VM stopped."""
    cdef cpu.CPUState *c = _get_realized_cpu(obj, 'cpu_set_pc()')
    cdef cpu.CPUClass *cc = cpu.CPU_GET_CLASS(c)
    if cc.set_pc == NULL:
        raise TypeError(f'{object_get_typename(obj)} has no set_pc')
    cc.set_pc(c, value)


def cpu_get_register(ObjectHandle obj not None, int reg):
    """
    The CPU's register reg, numbered as its gdb stub numbers it
    (pyqemu_board_cpu_get_register(), D69); the VM is stopped.
    QEMUError for a register the CPU does not have.
    """
    cdef cpu.CPUState *c = _get_realized_cpu(obj, 'cpu_get_register()')
    cdef Error *err = NULL
    cdef uint64_t value = 0
    if not pyqemu_board_cpu_get_register(c, reg, &value, NULL, &err):
        _raise_error(err)
    return value


def _board_set_cpu_boot(ObjectHandle machine not None,
                        ObjectHandle obj not None, object regs,
                        object pc, int firmware_el=-1):
    """
    The register values (regs, a sequence of (gdb register number,
    value)) and PC (an int, or None to leave the reset PC) that the CPU
    obj takes at every system reset, after its own reset
    (pyqemu_board_set_cpu_boot(), D69), and, with firmware_el >= 0, the
    target's boot-firmware emulation for a kernel entered at that
    exception level first (pyqemu_target_firmware_reset(), D69 1A).
    Inside the construction hook only; QEMUError for a register the CPU
    does not have or cannot write, a value wider than it, or an
    exception level the CPU (or target) cannot enter.  The arrays are
    copied by the callee.
    """
    _check_machine('_board_set_cpu_boot()')
    cdef MachineState *ms = _get_board(machine)
    cdef cpu.CPUState *c = _get_cpu(obj)
    cdef list items = [(int(r), int(v)) for r, v in regs]
    cdef Py_ssize_t n = len(items)
    cdef Error *err = NULL
    cdef int *nums = NULL
    cdef uint64_t *values = NULL
    cdef uint64_t pc_value = 0
    cdef Py_ssize_t i
    cdef c_bool ok = False
    cdef PyqemuBoardFirmwareReset fw = NULL
    if pc is not None:
        pc_value = pc
    if firmware_el >= 0:
        fw = pyqemu_target_firmware_reset(c, firmware_el, &err)
        if fw == NULL:
            _raise_error(err)
    if n > 4096:
        raise ValueError('too many boot registers')
    nums = <int *>g_malloc0(sizeof(int) * (n + 1))
    values = <uint64_t *>g_malloc0(sizeof(uint64_t) * (n + 1))
    try:
        for i in range(n):
            nums[i] = items[i][0]
            values[i] = items[i][1]
        ok = pyqemu_board_set_cpu_boot(ms, c, <unsigned int>n, nums, values,
                                       pc is not None, pc_value, fw,
                                       firmware_el, &err)
    finally:
        g_free(nums)
        g_free(values)
    if not ok:
        _raise_error(err)


def _board_linux_init(ObjectHandle machine not None, c_bool secure_boot):
    """
    Tell every device of the machine that implements the target's
    direct-Linux-boot interface (Arm: arm-linux-boot-if, the GICs) that
    a Linux kernel is entered directly, Secure if secure_boot, as
    hw/arm/boot.c does for -kernel (pyqemu_target_linux_init(), U440);
    returns how many were told.  Inside the construction hook only,
    after the devices are built.
    """
    _check_machine('_board_linux_init()')
    return pyqemu_target_linux_init(_get_board(machine), secure_boot)


def _board_add_boot_image(ObjectHandle machine not None, uint64_t addr,
                          object data):
    """
    Write data (bytes-like) at addr of the system memory now and at every
    system reset (pyqemu_board_add_boot_image(), D69 2B); the machine
    keeps a copy.  Inside the construction hook only; QEMUError for an
    empty or wrapping range or a failed write.
    """
    _check_machine('_board_add_boot_image()')
    cdef bytes b = bytes(data)
    cdef const char *p = b
    cdef Error *err = NULL
    if not pyqemu_board_add_boot_image(_get_board(machine), addr, p,
                                       len(b), &err):
        _raise_error(err)


def _board_load(ObjectHandle machine not None, str view, object path,
                str fmt, uint64_t addr=0, uint64_t file_offset=0,
                uint64_t size=0, int64_t load_address_offset=0):
    """
    D68: load the file path into the address space of the region at the
    canonical QOM path view (the system memory or a view's root) as
    QEMU's ROM blobs, written at the machine's first reset and again at
    every system reset (pyqemu_board_load()).  fmt 'raw' loads size
    bytes (the rest of the file if 0) from file_offset at addr; 'elf'
    loads the PT_LOAD segments at p_paddr + load_address_offset.
    Inside the construction hook only.  (low, last, size, entry): the
    inclusive address range the image spans, the bytes it loads, and an
    ELF's entry point (0 for raw).  ValueError for an unknown fmt,
    KeyError for no region at view, QEMUError for every refusal of the
    helper (not a view, an unreadable or invalid file, a range outside
    the file, wrapping, outside RAM/ROM or overlapping an earlier load).
    """
    _check_machine('_board_load()')
    cdef PyqemuBoardLoadFormat f
    if fmt == 'raw':
        f = PYQEMU_BOARD_LOAD_RAW
    elif fmt == 'elf':
        f = PYQEMU_BOARD_LOAD_ELF
    else:
        raise ValueError(f'unknown image format {fmt!r}')
    cdef bytes p = os.fsencode(path)
    if b'\0' in p:
        raise ValueError('the file path contains a NUL byte')
    cdef MachineState *ms = _get_board(machine)
    cdef memory.MemoryRegion *mr = _region(view)
    cdef PyqemuBoardLoadInfo info
    cdef Error *err = NULL
    if not pyqemu_board_load(ms, mr, p, f, addr, file_offset, size,
                             load_address_offset, &info, &err):
        _raise_error(err)
    return info.low, info.last, info.size, info.entry


def _board_load_data(ObjectHandle machine not None, str view, str name,
                     bytes data, uint64_t addr):
    """
    U472 (D89): _board_load() of the bytes data as one raw ROM blob
    named name at addr of the address space of the region at view
    (pyqemu_board_load_data()): written at the machine's first reset and
    again at every system reset; inside the construction hook only.
    (low, last, size, 0).  KeyError for no region at view, ValueError
    for a NUL in name, QEMUError for every refusal of the helper (empty
    name or data, wrapping, outside RAM/ROM, overlapping an earlier
    load, not a view, outside the hook).
    """
    _check_machine('_board_load_data()')
    cdef bytes n = name.encode()
    if b'\0' in n:
        raise ValueError('the name contains a NUL byte')
    cdef MachineState *ms = _get_board(machine)
    cdef memory.MemoryRegion *mr = _region(view)
    cdef PyqemuBoardLoadInfo info
    cdef Error *err = NULL
    cdef const unsigned char *buf = data
    if not pyqemu_board_load_data(ms, mr, n, buf, len(data), addr, &info,
                                  &err):
        _raise_error(err)
    return info.low, info.last, info.size, info.entry


def cpu_reset(ObjectHandle obj not None):
    """Reset the CPU (cpu_reset()); the VM is stopped."""
    cpu.cpu_reset(_get_realized_cpu(obj, 'cpu_reset()'))


def qemu_register_resettable(ObjectHandle obj not None):
    """
    Register obj with the system reset (system/reset.h): a device that
    is not on the qbus tree, such as a CPU, is not reset otherwise.
    """
    _check_bql('qemu_register_resettable()')
    reset.qemu_register_resettable(<reset.Object *>_get_device(obj))


def runstate_is_running():
    return runstate.runstate_is_running()


cdef int _check_ready(str what) except -1:
    _check_machine(what)
    _check_not_failed(what)
    if not qdev.phase_check(qdev.PHASE_MACHINE_READY):
        raise RuntimeError(f'{what} needs a machine that is ready (its '
                           f'construction finished)')
    return 0


def qemu_system_reset():
    """
    Reset the machine now (qemu_system_reset(), cause
    host-qmp-system-reset), as the main loop does for a reset request.
    The VM must be stopped; see qemu_system_reset_request().
    """
    _check_ready('qemu_system_reset()')
    if runstate.runstate_is_running():
        raise RuntimeError('qemu_system_reset() needs a stopped VM; use '
                           'qemu_system_reset_request()')
    runstate.qemu_system_reset(
        <runstate.ShutdownCause>SHUTDOWN_CAUSE_HOST_QMP_SYSTEM_RESET)


def qemu_system_reset_request():
    """Ask the main loop for a machine reset (host-qmp-system-reset)."""
    _check_ready('qemu_system_reset_request()')
    runstate.qemu_system_reset_request(
        <runstate.ShutdownCause>SHUTDOWN_CAUSE_HOST_QMP_SYSTEM_RESET)


def _run_main_loop(bint start=True):
    """
    P7: start the VM and run the main loop until a shutdown request,
    then stop the VM (run state "shutdown") and return the main loop's
    exit status.  The caller holds the BQL (the main loop releases and
    retakes it around its waits); the GIL is released from vm_start()
    to the end of vm_stop(), the whole time a vCPU may run guest code,
    so threads that hold the BQL may take the GIL (lock order BQL, GIL).
    Once per machine: a VM in the shutdown state is not started again.
    A machine that waits for an incoming migration (run state
    "inmigrate", -incoming defer: only through Machine._local's extra
    arguments, U261) is not started: the main loop runs the incoming
    migration (migrate-incoming over QMP), which resumes the VM or
    leaves it paused when it completes, as QEMU's own main loop does;
    a VM that is not running at the end keeps its run state.  With
    start false (a gdb endpoint with wait=True, D91 GD3) the VM is not
    started either: the main loop serves the gdb stub (and a spawned
    child's QMP), whose continue (or QMP cont) starts it.
    """
    cdef int status
    cdef PyThreadState *ts
    cdef bint incoming
    _check_ready('run()')
    if runstate.runstate_is_running():
        raise RuntimeError('run(): the VM is running')
    if runstate.runstate_check(<runstate.RunState>RUN_STATE_SHUTDOWN):
        raise RuntimeError('run(): the VM was shut down')
    # The GIL is released by hand: the generated declarations are not
    # "nogil" (pxdgen does not emit it), and a second declaration of the
    # same C functions is what this avoids.  Nothing between the two
    # calls touches a Python object.
    #
    # Lock order BQL, then GIL (U224): a vCPU in a Python peripheral's
    # read/write holds the BQL and takes the GIL.  So the GIL is
    # released before vm_start() resumes the vCPUs and retaken only
    # after vm_stop() has paused them: on a shutdown the main loop
    # returns with the vCPUs still running (system/runstate.c), and
    # vm_stop() -> pause_all_vcpus() drops the BQL in qemu_cond_wait()
    # until every vCPU paused (system/cpus.c); holding the GIL there
    # would deadlock against a vCPU that took the BQL in that window and
    # waits for the GIL.  A reset or a peripheral callback that the main
    # loop runs on this thread takes the GIL itself, under the BQL.
    incoming = runstate.runstate_check(
        <runstate.RunState>RUN_STATE_INMIGRATE)
    ts = PyEval_SaveThread()
    if start and not incoming:
        runstate.vm_start()
    status = qemu_main_loop()
    runstate.vm_stop(<runstate.RunState>RUN_STATE_SHUTDOWN)
    PyEval_RestoreThread(ts)
    return status


cdef memory.MemoryRegion *_region(str path) except NULL:
    """The region at the canonical QOM path path (borrowed), or raise."""
    cdef qom.Object *o = qom.object_resolve_path_type(path.encode(),
                                                      TYPE_MEMORY_REGION,
                                                      NULL)
    if o == NULL:
        raise KeyError(f'no memory region at {path!r}')
    return <memory.MemoryRegion *>o


cdef object _region_path_or_none(memory.MemoryRegion *mr):
    """mr's canonical QOM path, or None if it is not in the QOM tree."""
    cdef char *path = qom.object_get_canonical_path(<qom.Object *>mr)
    if path == NULL:
        return None
    try:
        return path.decode()
    finally:
        g_free(path)


cdef str _region_path(memory.MemoryRegion *mr):
    cdef char *path = qom.object_get_canonical_path(<qom.Object *>mr)
    if path == NULL:
        raise ValueError(f'the region {memory.memory_region_name(mr)} is '
                         f'not in the QOM tree')
    try:
        return path.decode()
    finally:
        g_free(path)


def system_memory_path():
    """The canonical QOM path of the system memory container."""
    _check_machine('system_memory_path()')
    return _region_path(<memory.MemoryRegion *>
                        address_spaces.get_system_memory())


def memory_region_ref(str path):
    """
    A new reference to the owner of the region at path, which keeps the
    region alive (memory_region_ref()); None for a region without owner,
    which QEMU never frees (the system memory).
    """
    _check_bql('memory_region_ref()')
    # mr->owner, as memory_region_ref() itself; memory_region_owner()
    # returns the QOM parent, a container for an ownerless region
    cdef qom.Object *owner = <qom.Object *>_region(path).owner
    return None if owner == NULL else _acquire(owner)


def memory_region_info(str path):
    """
    The region at path: name, size, whether it is RAM, whether the guest
    cannot write it (ROM), whether it is an alias with the path of its
    target (None if not in the QOM tree) and its offset in it, its
    priority and address in its container and the container's path
    (None if it is not mapped), and whether it lives as long as the
    machine ("machine_lifetime": the system memory, the machine's main
    RAM or a region the machine owns, which may contain other regions;
    a device's region may not, U268), and whether a mapped alias shows
    it ("aliased", mr->mapped_via_alias; U270).
    """
    _check_bql('memory_region_info()')
    cdef memory.MemoryRegion *mr = _region(path)
    return {
        'name': memory.memory_region_name(mr).decode(),
        'size': memory.memory_region_size(mr),
        'ram': mr.ram,
        'readonly': mr.readonly,
        'alias': mr.alias != NULL,
        'alias_of': (None if mr.alias == NULL
                     else _region_path_or_none(mr.alias)),
        'alias_offset': mr.alias_offset,
        'priority': mr.priority,
        'addr': mr.addr,
        'container': (None if mr.container == NULL
                      else _region_path(mr.container)),
        'machine_lifetime': pyqemu_board_machine_lifetime(mr),
        'aliased': mr.mapped_via_alias != 0,
    }


def memory_region_overlap(uint64_t base, uint64_t size):
    """
    None if no region mapped in the system memory overlaps [base, base
    + size), else the name of the first one that does ("" for a region
    without a name).  QEMU itself accepts an overlap of two regions of
    the same priority, so callers check first.
    """
    _check_machine('memory_region_overlap()')
    if size == 0 or base + size - 1 < base:
        raise ValueError(f'empty or wrapping range {base:#x}+{size:#x}')
    cdef const char *name = NULL
    if not pyqemu_board_overlap(base, size, &name):
        return None
    return '' if name == NULL else name.decode()


def memory_region_overlap_in(str container, uint64_t base, uint64_t size):
    """
    memory_region_overlap() inside the region at the canonical QOM path
    container (base is relative to it): None, or the name of the first
    enabled subregion that overlaps [base, base + size).
    """
    _check_machine('memory_region_overlap_in()')
    if size == 0 or base + size - 1 < base:
        raise ValueError(f'empty or wrapping range {base:#x}+{size:#x}')
    cdef memory.MemoryRegion *c = _region(container)
    cdef const char *name = NULL
    if not pyqemu_board_overlap_in(c, base, size, &name):
        return None
    return '' if name == NULL else name.decode()


def _mmio_map_in(ObjectHandle dev not None, int n, str container,
                 uint64_t addr, priority=None):
    """
    Add dev's MMIO region n to the region at the canonical QOM path
    container at offset addr (memory_region_add_subregion(), or
    _overlap() with priority).  ValueError if the region is in a
    container already (memory_region_add_subregion() asserts that), the
    container is the system memory (sysbus_mmio_map() is the path for
    it), an alias (whose subregions are not rendered), not of machine
    lifetime (a device's region, whose finalize would drop the mapping
    silently; U268) or inside the region itself.
    """
    _check_machine('_mmio_map_in()')
    cdef sysbus.SysBusDevice *s = _get_sysbus(dev)
    cdef memory.MemoryRegion *mr
    cdef memory.MemoryRegion *c
    cdef memory.MemoryRegion *up
    cdef int prio = 0
    if n < 0 or not sysbus.sysbus_has_mmio(s, n):
        raise IndexError(f'{object_get_typename(dev)} has no MMIO region {n}')
    if priority is not None:
        prio = priority
    mr = <memory.MemoryRegion *>sysbus.sysbus_mmio_get_region(s, n)
    if mr.container != NULL:
        raise ValueError(f'MMIO region {n} of {object_get_typename(dev)} '
                         f'is in a container already')
    c = _region(container)
    if c == <memory.MemoryRegion *>address_spaces.get_system_memory():
        raise ValueError('the container is the system memory; use '
                         'sysbus_mmio_map()')
    if c.alias != NULL:
        raise ValueError(f'the container {container} is an alias')
    up = c
    while up != NULL:
        if up == mr:
            raise ValueError(f'the container {container} is inside MMIO '
                             f'region {n} of {object_get_typename(dev)}')
        up = up.container
    if not pyqemu_board_machine_lifetime(c):
        raise ValueError(f'the container {container} does not live as long '
                         f'as the machine (a device\'s region)')
    if priority is None:
        memory.memory_region_add_subregion(c, addr, mr)
    else:
        memory.memory_region_add_subregion_overlap(c, addr, mr, prio)


def _mmio_unmap_in(ObjectHandle dev not None, int n, str container):
    """
    Remove dev's MMIO region n from the region at the canonical QOM path
    container, if it is in it (memory_region_del_subregion()); whether
    it was.  A container that no longer resolves contains nothing.
    """
    _check_machine('_mmio_unmap_in()')
    cdef sysbus.SysBusDevice *s = _get_sysbus(dev)
    cdef memory.MemoryRegion *mr
    cdef qom.Object *o
    if n < 0 or not sysbus.sysbus_has_mmio(s, n):
        raise IndexError(f'{object_get_typename(dev)} has no MMIO region {n}')
    mr = <memory.MemoryRegion *>sysbus.sysbus_mmio_get_region(s, n)
    o = qom.object_resolve_path_type(container.encode(), TYPE_MEMORY_REGION,
                                     NULL)
    if o == NULL or mr.container != <memory.MemoryRegion *>o:
        return False
    memory.memory_region_del_subregion(<memory.MemoryRegion *>o, mr)
    return True


cdef MachineState *_get_board(ObjectHandle machine) except NULL:
    cdef qom.Object *o = _get(machine)
    if qom.object_dynamic_cast(o, b'pyqemu-board-machine') == NULL:
        raise TypeError(f'machine must be a pyqemu-board-machine, not '
                        f'{qom.object_get_typename(o).decode()}')
    return <MachineState *>o


def _board_add_ram(ObjectHandle machine not None, str name, uint64_t base,
                   uint64_t size):
    """
    Allocate RAM owned by the pyqemu-board machine and map it in the
    system memory at base, inside the construction hook; the canonical
    QOM path of the region.  The region lives as long as the machine.
    """
    _check_machine('_board_add_ram()')
    cdef Error *err = NULL
    cdef memory.MemoryRegion *mr = pyqemu_board_add_ram(
        _get_board(machine), name.encode(), base, size, &err)
    if mr == NULL:
        _raise_error(err)
    return _region_path(mr)


_BOARD_REGION_KINDS = {
    'ram': PYQEMU_BOARD_RAM,
    'rom': PYQEMU_BOARD_ROM,
    'container': PYQEMU_BOARD_CONTAINER,
    'alias': PYQEMU_BOARD_ALIAS,
    'shared_ram': PYQEMU_BOARD_RAM_FD,
}


def _board_add_region(ObjectHandle machine not None, str kind, str name,
                      uint64_t size, str container, uint64_t base,
                      priority=None, str alias_of=None,
                      uint64_t alias_offset=0, int fd=-1,
                      uint64_t fd_offset=0, bint map=True):
    """
    Create a region of kind ('ram', 'rom', 'container', 'alias' or
    'shared_ram')
    owned by the pyqemu-board machine, inside the construction hook, and
    map it at base in the region at the canonical QOM path container
    (the system memory if None), at priority if it is not None (it may
    then overlap); an alias shows [alias_offset, alias_offset + size) of
    the region at the path alias_of (the machine's, its main RAM or a
    device's, whose owner the alias then holds; U268).  The container
    lives as long as the machine (memory_region_info()'s
    "machine_lifetime"); a device's region is refused.  The canonical
    QOM path of the new region, which lives as long as the machine
    (U256).

    'shared_ram' (D70) maps [fd_offset, fd_offset + size) of the file
    behind fd with RAM_SHARED; fd stays the caller's (the region maps a
    duplicate), the region is not migrated and the machine refuses
    migration and snapshots from then on.  Without map the region is
    created unmapped (container None, base 0, priority None): a backing
    shown through aliases only.
    """
    _check_machine('_board_add_region()')
    if kind not in _BOARD_REGION_KINDS:
        raise ValueError(f'unknown region kind {kind!r}')
    cdef MachineState *ms = _get_board(machine)
    cdef memory.MemoryRegion *c = NULL
    cdef memory.MemoryRegion *target = NULL
    cdef int prio = 0
    cdef Error *err = NULL
    if container is not None:
        c = _region(container)
    if alias_of is not None:
        target = _region(alias_of)
    if priority is not None:
        prio = priority
    cdef memory.MemoryRegion *mr = pyqemu_board_add_region(
        ms, _BOARD_REGION_KINDS[kind], name.encode(), size, target,
        alias_offset, fd, fd_offset, map, c, base, priority is not None,
        prio, &err)
    if mr == NULL:
        _raise_error(err)
    return _region_path(mr)


cdef int _flush_code_path(str path, uint64_t offset, uint64_t size,
                          Error **errp) except -1:
    """
    pyqemu_board_flush_code() of the region at path on the machine of
    this process, 1 or 0 with *errp set; the caller holds the BQL.
    KeyError for no region.
    """
    cdef qom.Object *o = qom.object_resolve_path_type(
        b'/machine', b'pyqemu-board-machine', NULL)
    if o == NULL:
        raise RuntimeError('the machine of this process is not a '
                           'pyqemu-board')
    if pyqemu_board_flush_code(<MachineState *>o, _region(path), offset,
                               size, errp):
        return 1
    return 0


def _board_flush_code(ObjectHandle machine not None, str path,
                      uint64_t offset, uint64_t size):
    """
    D70: invalidate the translated code of [offset, offset + size) of the
    shared RAM region at the canonical QOM path path, or of the shared
    RAM an alias window at path shows (pyqemu_board_flush_code()).
    QEMUError for another region or a range outside it.
    """
    _check_machine('_board_flush_code()')
    _get_board(machine)
    cdef Error *err = NULL
    if not _flush_code_path(path, offset, size, &err):
        _raise_error(err)


def _board_alias_holding(ObjectHandle machine not None,
                         ObjectHandle owner not None):
    """
    The name of an alias of the pyqemu-board machine (_board_add_region)
    whose target is a region of owner or of an object below owner in
    the QOM tree (an embedded child), and which holds a reference for
    it; None if none does (U268).
    """
    _check_machine('_board_alias_holding()')
    cdef const char *name = pyqemu_board_alias_holding(_get_board(machine),
                                                       _get(owner))
    return None if name == NULL else name.decode()


def _board_alias_release(ObjectHandle machine not None, str alias):
    """
    Tests only: drop the reference that the alias at the canonical QOM
    path alias, made by _board_add_region(), holds for its target
    (pyqemu_board_alias_release()); whether it held one.  The alias
    stays mapped: the caller keeps its target alive otherwise.
    _board_remove_region() releases it as part of the removal (U270).
    """
    _check_machine('_board_alias_release()')
    return pyqemu_board_alias_release(_get_board(machine), _region(alias))


def _board_unmap_region(ObjectHandle machine not None, str path):
    """
    Take the region at the canonical QOM path path, made by
    _board_add_region() on the pyqemu-board machine, out of its
    container (pyqemu_board_unmap_region(), U270); it stays the
    machine's and its path resolves.  QEMUError for another region, one
    that is not mapped or the target of a mapped alias.
    """
    _check_machine('_board_unmap_region()')
    cdef Error *err = NULL
    if not pyqemu_board_unmap_region(_get_board(machine), _region(path),
                                     &err):
        _raise_error(err)


def _board_remove_region(ObjectHandle machine not None, str path):
    """
    Destroy the alias or container at the canonical QOM path path, made
    by _board_add_region() on the pyqemu-board machine: unmap it,
    release the reference an alias holds on its target's owner, unparent
    and free it (pyqemu_board_remove_region(), U270); path no longer
    resolves.  QEMUError, changing nothing, for RAM or ROM, another
    region than the machine's, a container with subregions, the target
    of an alias, or a region something else references.
    """
    _check_machine('_board_remove_region()')
    cdef Error *err = NULL
    if not pyqemu_board_remove_region(_get_board(machine), _region(path),
                                      &err):
        _raise_error(err)


def address_space_write_rom(uint64_t addr, data):
    """
    Write the bytes-like data at addr in the system address space
    (unspecified attributes) with address_space_write_rom(), QEMU's
    loader path: it writes RAM and ROM alike (the guest's read-only
    check of ROM does not apply) and silently skips the bytes that land
    on a region that is not RAM or ROM (MMIO, unassigned).  The
    MemTxResult, which is always MEMTX_OK (0) in QEMU today.
    """
    _check_machine('address_space_write_rom()')
    if isinstance(data, (int, str)):
        raise TypeError('data must be bytes-like')
    cdef bytes b = bytes(data)
    cdef Py_ssize_t size = len(b)
    cdef const char *p = b
    if size == 0:
        return MEMTX_OK
    return memory.address_space_write_rom(
        <memory.AddressSpace *>&address_spaces.address_space_memory,
        addr, MEMTXATTRS_UNSPECIFIED, p, size)


def _board_ram(ObjectHandle machine not None):
    """The canonical QOM path of the machine's -m RAM, or None."""
    _check_machine('_board_ram()')
    cdef memory.MemoryRegion *mr = pyqemu_board_ram(_get_board(machine))
    return None if mr == NULL else _region_path(mr)


def _board_smp_max_cpus(ObjectHandle machine not None):
    """
    The maximum CPU count the pyqemu-board machine was configured with
    (-smp maxcpus), the limit Machine.add_cpu() checks before realizing
    a CPU (D67).
    """
    _check_machine('_board_smp_max_cpus()')
    return pyqemu_board_smp_max_cpus(_get_board(machine))


def _board_add_view(ObjectHandle machine not None, str name,
                    bint base_system):
    """
    Add an address-space view to the pyqemu-board machine inside the
    construction hook (pyqemu_board_add_view(), D65): an unmapped root
    container owned by the machine and its AddressSpace, showing the
    system memory at priority -1 under its own regions if base_system.
    The canonical QOM path of the root, which lives as long as the
    machine.  QEMUError for a view name that exists or a call outside
    the hook.
    """
    _check_machine('_board_add_view()')
    cdef Error *err = NULL
    cdef memory.MemoryRegion *mr = pyqemu_board_add_view(
        _get_board(machine), name.encode(), base_system, &err)
    if mr == NULL:
        _raise_error(err)
    return _region_path(mr)


def _board_link_holding(ObjectHandle obj not None, ObjectHandle src=None):
    """
    A link property that points at obj or into it (an embedded child, a
    region it owns), which destroying obj would leave dangling (D65):
    of src if given (an object that may be outside the QOM tree), else
    of any object in the QOM tree outside obj.  (holder path or None,
    property name), or None if no link does.
    """
    _check_machine('_board_link_holding()')
    cdef qom.Object *holder = NULL
    cdef qom.Object *s = NULL if src is None else _get(src)
    cdef const char *name = pyqemu_board_link_holding(s, _get(obj), &holder)
    cdef char *path
    if name == NULL:
        return None
    path = qom.object_get_canonical_path(holder)
    try:
        return (None if path == NULL else path.decode(), name.decode())
    finally:
        g_free(path)


cdef memory.AddressSpace *_board_as(ObjectHandle machine,
                                    str path) except NULL:
    cdef memory.AddressSpace *as_ = pyqemu_board_view_as(_get_board(machine),
                                                         _region(path))
    if as_ == NULL:
        raise ValueError(f'the region {path} is not the system memory or '
                         f'the root of a view')
    return as_


cdef int _board_attrs(object attrs, PyqemuMemAttrs *a) except -1:
    """
    Fill a from attrs, an object with the fields of pyqemu.peripheral.
    Attrs; ValueError for a field out of the MemTxAttrs bitfield's range.
    The ranges are also pyqemu/peripheral.py's _ATTRS_INTS (LinkPort's
    pre-QEMU check of attrs=, D72); keep the two in sync.
    """
    cdef object v
    for field, high in (('space', 3), ('requester_id', 0xffff),
                        ('pid', 0xff), ('address_type', 1)):
        v = getattr(attrs, field)
        if isinstance(v, bool) or not isinstance(v, int):
            raise TypeError(f'attrs.{field} must be an int')
        if not 0 <= v <= high:
            raise ValueError(f'attrs.{field} {v} is out of range '
                             f'[0, {high}]')
    for field in ('secure', 'user', 'memory', 'debug', 'unspecified'):
        if not isinstance(getattr(attrs, field), bool):
            raise TypeError(f'attrs.{field} must be a bool')
    a.secure = attrs.secure
    a.space = attrs.space
    a.user = attrs.user
    a.memory = attrs.memory
    a.debug = attrs.debug
    a.requester_id = attrs.requester_id
    a.pid = attrs.pid
    a.address_type = attrs.address_type
    a.unspecified = attrs.unspecified
    return 0


def _board_as_read(ObjectHandle machine not None, str path, uint64_t addr,
                   Py_ssize_t size, attrs=None):
    """
    Read size bytes at addr from the address space of the region at path
    (the system memory or a view's root, D65) with the attributes attrs
    (a pyqemu.peripheral.Attrs; unspecified if None): (MemTxResult,
    bytes).  The bytes are valid only if the result is MEMTX_OK (0).
    """
    _check_machine('_board_as_read()')
    if size < 0:
        raise ValueError('size must not be negative')
    cdef memory.AddressSpace *as_ = _board_as(machine, path)
    cdef PyqemuMemAttrs a
    cdef PyqemuMemAttrs *ap = NULL
    cdef uint32_t res = MEMTX_OK
    if attrs is not None:
        _board_attrs(attrs, &a)
        ap = &a
    cdef char *buf = <char *>PyMem_Malloc(size if size else 1)
    if buf == NULL:
        raise MemoryError()
    try:
        if size:
            res = pyqemu_board_as_rw(as_, addr, ap, buf, size, False)
        return res, buf[:size]
    finally:
        PyMem_Free(buf)


def _board_as_write(ObjectHandle machine not None, str path, uint64_t addr,
                    data, attrs=None):
    """
    Write the bytes-like data at addr in the address space of the region
    at path (the system memory or a view's root, D65) with the
    attributes attrs (unspecified if None); the MemTxResult.
    """
    _check_machine('_board_as_write()')
    if isinstance(data, (int, str)):
        raise TypeError('data must be bytes-like')
    cdef memory.AddressSpace *as_ = _board_as(machine, path)
    cdef PyqemuMemAttrs a
    cdef PyqemuMemAttrs *ap = NULL
    if attrs is not None:
        _board_attrs(attrs, &a)
        ap = &a
    cdef bytes b = bytes(data)
    cdef Py_ssize_t size = len(b)
    cdef char *p = b
    if size == 0:
        return MEMTX_OK
    return pyqemu_board_as_rw(as_, addr, ap, p, size, True)


def _cpu_address_space_root(ObjectHandle obj not None, attrs=None):
    """
    The canonical QOM path of the root region of the address space that
    an access of the realized CPU with the attributes attrs (a
    pyqemu.peripheral.Attrs; unspecified if None) goes to
    (cpu_asidx_from_attrs()), or None if the CPU has no such address
    space (D65: which views a CPU's memory links bound).
    """
    cdef cpu.CPUState *cs = _get_realized_cpu(obj,
                                              '_cpu_address_space_root()')
    cdef PyqemuMemAttrs a
    cdef PyqemuMemAttrs *ap = NULL
    if attrs is not None:
        _board_attrs(attrs, &a)
        ap = &a
    cdef memory.MemoryRegion *mr = pyqemu_board_cpu_as_root(cs, ap)
    return None if mr == NULL else _region_path_or_none(mr)


# --- The virtual-clock hook (U216) -----------------------------------------
#
# The low level of lockstep clock_synchronized mode (virtual-clock-hook.md;
# the time adapter, launcher validation and link support are U47's).

VCLOCK_STATES = {
    PYQEMU_VCLOCK_DETACHED: 'detached',
    PYQEMU_VCLOCK_RUNNING: 'running',
    PYQEMU_VCLOCK_PARKING: 'parking',
    PYQEMU_VCLOCK_WAITING: 'waiting',
    PYQEMU_VCLOCK_FAILED: 'failed',
}
VCLOCK_QUEUE = PYQEMU_VCLOCK_QUEUE
_VCLOCK_TEST = {
    'resume': PYQEMU_VCLOCK_TEST_RESUME,
    'reset': PYQEMU_VCLOCK_TEST_RESET,
    'probe': PYQEMU_VCLOCK_TEST_PROBE,
    'kick': PYQEMU_VCLOCK_TEST_KICK,
    'pause': PYQEMU_VCLOCK_TEST_PAUSE,
}


cdef class _VClock:
    """
    The machine's pyqemu-vclock (/machine/pyqemu-vclock), from
    _vclock_attach().  It holds one QOM reference, dropped by release().

    Threads (the amendment of the module's GIL/BQL rules): post_grant(),
    snapshot(), now(), wake_fd(), wake_clear() and the _test_* hooks may
    be called from any Python thread, without the BQL; post_grant()
    releases the GIL around the C call, the others hold it (they never
    wait).  detach() and release() need the BQL (the main loop thread
    while it holds it, as every other call).  release() refuses while a
    post_grant() is in flight on another thread, so the object outlives
    every call; release only after the threads that use the object
    stopped.  The wake fd is the object's: never close it.
    """
    cdef PyqemuVclock *_vc
    cdef ObjectHandle _handle
    cdef int _inflight

    def __init__(self):
        raise TypeError('_VClock comes from _vclock_attach()')

    cdef PyqemuVclock *_get(self) except NULL:
        if self._vc == NULL:
            raise ValueError('the _VClock was released')
        _check_alive()
        return self._vc

    @property
    def released(self):
        return self._vc == NULL

    @property
    def handle(self):
        """The ObjectHandle of the object (its QOM reference)."""
        self._get()
        return self._handle

    def post_grant(self, uint64_t advance_ns):
        """
        Queue a grant of advance_ns; any thread, the GIL released.
        False after detach() or with VCLOCK_QUEUE grants pending (which
        fails the object).  A grant of 0 or one that overflows the
        horizon fails the object when the main loop applies it.
        """
        cdef PyqemuVclock *vc = self._get()
        cdef Error *err = NULL
        cdef c_bool ok
        self._inflight += 1
        try:
            with nogil:
                ok = pyqemu_vclock_post_grant(vc, advance_ns, &err)
        finally:
            self._inflight -= 1
        if err != NULL:
            error_free(err)
        return bool(ok)

    def snapshot(self):
        """A consistent copy of the object's state as a dict; any thread."""
        cdef PyqemuVclockStatus st
        pyqemu_vclock_snapshot(self._get(), &st)
        return {
            'state': VCLOCK_STATES.get(st.state, st.state),
            'shift': st.shift,
            'claim_vtime_ns': st.claim_vtime_ns,
            'claim_icount': st.claim_icount,
            'horizon_ns': st.horizon_ns,
            'ledger_ns': st.ledger_ns,
            'grants': st.grants,
            'wait_vtime_ns': st.wait_vtime_ns,
            'wait_icount': st.wait_icount,
            'wait_grants': st.wait_grants,
            'waits': st.waits,
            'parks': st.parks,
            'fail_holds': st.fail_holds,
            'guard_ns': st.guard_ns,
            'probe_fires': st.probe_fires,
            'probe_vtime_ns': st.probe_vtime_ns,
            'probe_icount': st.probe_icount,
            'fail_reason': (<const char *>st.fail_reason).decode(
                'utf-8', 'replace'),
        }

    def now(self):
        """QEMU_CLOCK_VIRTUAL now; any thread (lags while running)."""
        return pyqemu_vclock_now(self._get())

    def wake_fd(self):
        """The read side of the "state changed" notifier; any thread."""
        return pyqemu_vclock_wake_fd(self._get())

    def wake_clear(self):
        """Clear the notifier; whether it was set.  Any thread."""
        return bool(pyqemu_vclock_wake_clear(self._get()))

    def detach(self):
        """Detach (idempotent): needs the BQL; see pyqemu-vclock.h."""
        cdef PyqemuVclock *vc = self._get()
        _check_bql('_VClock.detach()')
        pyqemu_vclock_detach(vc)

    def release(self):
        """Drop the QOM reference; needs the BQL, no call in flight."""
        if self._vc == NULL:
            raise ValueError('the _VClock was released')
        _check_bql('_VClock.release()')
        if self._inflight:
            raise RuntimeError('_VClock.release(): a post_grant() is in '
                               'flight on another thread')
        self._vc = NULL
        object_unref(self._handle)
        self._handle = None

    def _test_hold_park(self, bint hold):
        """Test-only: hold the park after the boundary (pyqemu-vclock.h)."""
        pyqemu_vclock_test_hold_park(self._get(), hold)

    def _test_inject(self, str what):
        """
        Test-only: 'resume' (a foreign resume_all_vcpus()), 'reset' (a
        reset request), 'pause' (a foreign pause_all_vcpus()), 'probe'
        (a timer due now) or 'kick' (a virtual clock notify: no-op work
        queued on a vCPU), run on the main loop.  False after detach().
        """
        cdef unsigned code = _VCLOCK_TEST[what]
        cdef Error *err = NULL
        cdef c_bool ok = pyqemu_vclock_test_inject(self._get(), code, &err)
        if err != NULL:
            error_free(err)
        return bool(ok)


def _vclock_attach(ObjectHandle machine not None):
    """
    Attach the virtual-clock hook to the machine (pyqemu_vclock_attach):
    needs the BQL, a ready machine in run state prelaunch, and
    -icount shift=N,sleep=off; once per process.  QEMUError if QEMU
    refuses.  The returned _VClock holds its own QOM reference.
    """
    _check_ready('_vclock_attach()')
    cdef qom.Object *o = _get(machine)
    cdef Error *err = NULL
    cdef PyqemuVclock *vc
    cdef _VClock h
    if qom.object_dynamic_cast(o, b'machine') == NULL:
        raise TypeError(f'machine must be a machine, not '
                        f'{qom.object_get_typename(o).decode()}')
    vc = pyqemu_vclock_attach(<MachineState *>o, &err)
    if vc == NULL:
        _raise_error(err)
    h = _VClock.__new__(_VClock)
    h._handle = _acquire(<qom.Object *>vc)
    h._vc = vc
    return h


def _icount_time_horizon():
    """Test-only: the core guard (INT64_MAX if unset); any thread."""
    return icount_get_time_horizon()


def _virtual_clock_now():
    """
    QEMU_CLOCK_VIRTUAL now, from any thread without the BQL (as
    _VClock.now()): the guard tests that have no _VClock, and the link
    clock of a performance-mode child (U46, pyqemu.board._ChildLink).
    """
    _check_alive()
    return qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL)


def _icount_set_time_horizon(int64_t horizon_ns):
    """
    Test-only (T9): set the core guard without a pyqemu-vclock; needs
    the BQL, a ready machine and a VM that is not running, and no
    attached hook.  INT64_MAX clears it.
    """
    _check_ready('_icount_set_time_horizon()')
    if runstate.runstate_is_running():
        raise RuntimeError('_icount_set_time_horizon() needs a stopped VM')
    if horizon_ns < 0:
        raise ValueError('the horizon must be >= 0')
    if qom.object_resolve_path(b'/machine/pyqemu-vclock', NULL) != NULL:
        raise RuntimeError('_icount_set_time_horizon(): a pyqemu-vclock '
                           'owns the guard')
    icount_set_time_horizon(horizon_ns)


def address_space_read(uint64_t addr, Py_ssize_t size):
    """
    Read size bytes at addr from the system address space
    (address_space_memory, unspecified attributes): (MemTxResult,
    bytes).  The bytes are valid only if the result is MEMTX_OK (0).
    """
    _check_machine('address_space_read()')
    if size < 0:
        raise ValueError('size must not be negative')
    cdef char *buf = <char *>PyMem_Malloc(size if size else 1)
    cdef memory.MemTxResult res = MEMTX_OK
    if buf == NULL:
        raise MemoryError()
    try:
        if size:
            res = memory.address_space_read(
                <memory.AddressSpace *>&address_spaces.address_space_memory,
                addr, MEMTXATTRS_UNSPECIFIED, buf, size)
        return res, buf[:size]
    finally:
        PyMem_Free(buf)


def address_space_write(uint64_t addr, data):
    """
    Write the bytes-like data at addr in the system address space
    (unspecified attributes); the MemTxResult, MEMTX_OK (0) on success.
    """
    _check_machine('address_space_write()')
    if isinstance(data, (int, str)):
        raise TypeError('data must be bytes-like')
    cdef bytes b = bytes(data)
    cdef Py_ssize_t size = len(b)
    cdef const char *p = b
    if size == 0:
        return MEMTX_OK
    return memory.address_space_write(
        <memory.AddressSpace *>&address_spaces.address_space_memory,
        addr, MEMTXATTRS_UNSPECIFIED, p, size)


# --- Python peripherals: the MemoryRegion bridge (U27) --------------------
#
# The callback table of the pyqemu-peripheral device type (pyqemu-
# peripheral.c), which has no CPython call itself (D11): this is the
# only place where a Python exception of a peripheral callback is
# caught.  The device holds one reference to a _PeripheralBinding,
# given by _peripheral_bind() and dropped by _pp_release_cb() exactly
# once: from the device's unrealize (after the peripheral's
# unrealize()), from _peripheral_unbind() for a device that is not
# realized (a failed add_peripheral), from _Construction.close() right
# before qemu_cleanup(), which neither unrealizes nor finalizes devices
# (pyqemu_peripheral_close_all(), U229: the peripheral's unrealize() runs
# there), or from the device's finalize.  The binding holds the Python
# peripheral.
#
# The trampolines other than release run with the BQL held, which the
# shim checks before it calls them (and each trampoline again, U29: off
# the BQL it returns MEMTX_ACCESS_ERROR, fails the realize or skips
# the reset/unrealize, without calling Python): on the thread that built
# the machine, which holds the GIL already ("with gil" re-enters), or on
# a vCPU or main-loop thread while run() released it (lock order BQL,
# GIL).  They never call QEMU; while one runs, pyqemu_pp_depth marks the
# thread, and pyqemu.board refuses every wrapper call with RuntimeError
# before it reaches C (_in_peripheral_callback()).  Every exception is
# caught in the method bodies (BaseException) and turned into a C value,
# so the depth is always restored and no traceback unwinds through C.
# The bodies are methods: Cython's code for a try statement in a
# "with gil" function shadows a local (-Wshadow).
#
# Release (U228, U240) may come from a finalize on the RCU thread, which
# holds the BQL but not the GIL.  It never waits for the GIL there: a
# thread that holds the BQL and waits for the GIL deadlocks against any
# thread that holds the GIL and waits for the BQL, and the main thread
# does wait for the BQL with the GIL held in QEMU calls that drop it
# (qemu_init_vcpu() under Machine.add_cpu(), for one).  So release drops
# the reference at once only on a thread that holds the GIL already
# (unrealize, unbind, close: no wait), and otherwise hands it to
# Py_AddPendingCall(), which takes no lock a BQL waiter holds; the main
# thread runs it at its next pending-call check.  The only threads that
# then take the GIL under the BQL are the ones running a callback above:
# the thread of a lifecycle operation, which is the main thread (it
# holds the GIL already, or run() released it), and a vCPU, which runs
# guest accesses only between vm_start() and the end of vm_stop(), the
# window run() spends with the GIL released (U224).  Outside run() the
# main thread is the only thread that holds the GIL while it waits for
# the BQL, and no other thread waits for the GIL while holding the BQL
# then; inside run() the main thread holds no GIL.  Hence no cycle.
# Once the interpreter is finalizing or QEMU was cleaned up, release
# does nothing (the binding is leaked).
#
# Assumption (U240): CPython runs a pending call on the interpreter's
# main thread, at a pending-call check, with the GIL but not
# necessarily the BQL.  The drop only clears the binding and drops
# Python references (no QEMU call), so it needs neither the BQL nor the
# machine's thread.  Above, "the main thread" is the thread that built
# the machine; the proof holds for any building thread, because the
# pending call never waits for the BQL.  Machine.local() on another
# thread is not changed here, but then the drop runs on the
# interpreter's main thread, without the BQL, possibly while the
# building thread holds it (a peripheral's __del__ runs there under the
# same no-QEMU rule), and _drain_call_rcu() on the building thread no
# longer runs it before it returns (Py_MakePendingCalls() is a no-op
# off the main thread).

cdef object _UINT64_MASK = (1 << 64) - 1


cdef inline uint64_t _size_mask(unsigned size) noexcept nogil:
    """The mask of a size-byte value, size 1 to 8 (the shim's sizes)."""
    return (<uint64_t>-1) >> (64 - 8 * size)


cdef class _PeripheralBinding:
    """
    The binding of one Python peripheral to its pyqemu-peripheral device
    (private; pyqemu.board's Machine.add_peripheral makes it).  .errors
    counts the callbacks that failed with an exception other than the
    peripheral's access error class, .last_error describes the latest;
    the first access error and every realize, reset or unrealize error
    are also written to stderr.  .released is set when the device
    dropped its reference (unrealize, unbind, close, finalize); the
    peripheral is then no longer called or held.

    IRQ outputs (U217, D44): .nirqs lines whose levels the peripheral
    sets in the pure-Python list it shares with the binding (its
    pyqemu.peripheral.PeripheralHandle); after every callback but
    realize the trampoline commits the lines that changed (_commit()),
    and stamps the link events the callback recorded with the virtual
    time it reads itself.

    GPIO inputs (U300, D44): .ngpio_in lines that the shim registers
    with qdev_init_gpio_in(); an edge driven by a C device (or another
    peripheral's IRQ commit) records the level in the pure-Python list
    it shares with the handle and calls the peripheral's
    gpio_input(line, level) as a callback, then commits as above, so a
    link event it records is stamped with the virtual time of the edge.

    Timer (U386): the handle's two-item list [pending, deadline]; a
    callback (or anyone) sets deadline (absolute QEMU_CLOCK_VIRTUAL ns,
    or None to cancel) and pending; the commit after the next callback
    clears pending and arms (pyqemu_peripheral_timer_mod()) or cancels
    the device's timer, under the BQL: Python never calls QEMU (D44).
    The shim cancels the timer before every reset callback, and _reset()
    clears the list to match, except at the machine-ready reset (U392,
    keep_timer): the shim kept the armed timer and _reset() keeps the
    list, so a request made in realize() or during construction is
    committed after that reset unless reset() changed it.  The expiry
    clears the deadline and calls the peripheral's timer_expired() as a
    callback, then commits.

    Clocks (U393): the handle's input list (one Hz value per clock
    input, set here: refreshed from QEMU before realize and every reset,
    and at each ClockUpdate before the peripheral's
    clock_changed(name, hz)) and output list (the Hz the peripheral
    requests per clock output); the commit after each callback but
    realize hands every output that changed to
    pyqemu_peripheral_set_clock() with the GIL released (the propagation
    may run another peripheral's clock_changed()).

    System reset requests (U472, D88): the handle's one-item list
    [requested]; request_system_reset() sets it, and the commit after
    the callback clears it.  Only after a read or write callback that
    returned normally (a guest access to a reset register) does the
    commit call qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET),
    once, under the BQL (the request only sets the main loop's pending
    reset and kicks the vCPUs; no callback runs inside it).  After any
    other callback (reset, unrealize, gpio_input, timer_expired,
    clock_changed, a link callback) or one that raised, the request is
    dropped and recorded as an error: a reset() that requested a reset
    would otherwise reset the machine forever.
    """
    cdef object _impl
    cdef object _access_error
    cdef object _attrs
    cdef object _reset_type
    cdef str _name
    cdef readonly int errors
    cdef readonly object last_error
    cdef readonly bint released
    # the device, borrowed: valid while the device holds this binding
    # (cleared by the release); only callbacks of that device use it
    cdef qdev.DeviceState *_dev
    cdef readonly unsigned nirqs
    cdef object _levels
    cdef list _committed
    cdef readonly unsigned ngpio_in
    # the handle's GPIO input levels, items set by _gpio() only
    cdef object _inputs
    # the handle's events recorded inside callbacks, and its stamp(vtime)
    cdef object _unstamped
    cdef object _stamp
    # D70: the handle's code flushes requested inside callbacks, items
    # (region path, offset, size) appended and cleared, never replaced
    cdef object _flushes
    # called once, with the GIL, when the device drops the binding
    cdef object _on_release
    # U373: the handle's one-item list, item 0 set to QEMU_CLOCK_VIRTUAL
    # (ns, clamped to >= 0) before each callback; None: not shared
    cdef object _vclock
    # U386: the handle's [pending, deadline] list; None: no timer shared
    cdef object _timer
    # U393: the handle's clock lists, items set, never replaced; the
    # names by index; the output values handed to the shim
    cdef object _clk_in
    cdef object _clk_out
    cdef tuple _clk_in_names
    cdef list _clk_committed
    # U472: the handle's one-item reset-request list; None: not shared
    cdef object _reset_req
    # U472: set by a read or write callback that returned normally, read
    # and cleared by the commit after it (the only commit that hands a
    # reset request to QEMU)
    cdef bint _access_ok

    def __init__(self):
        raise TypeError('_PeripheralBinding comes from _peripheral_bind()')

    cdef void _set_vclock(self):
        """
        U373: hand QEMU_CLOCK_VIRTUAL to the peripheral, read here under
        the BQL the trampoline holds, before a callback (the callback
        itself calls no QEMU function, D44).  Raises nothing.
        """
        cdef int64_t now
        if self._vclock is None:
            return
        now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL)
        try:
            self._vclock[0] = now if now > 0 else 0
        except BaseException:
            pass

    cdef object _make_attrs(self, const PyqemuMemAttrs *a):
        return self._attrs(secure=a.secure, space=a.space, user=a.user,
                           memory=a.memory, debug=a.debug,
                           requester_id=a.requester_id, pid=a.pid,
                           address_type=a.address_type,
                           unspecified=a.unspecified)

    cdef uint32_t _read(self, unsigned region, uint64_t addr, unsigned size,
                        const PyqemuMemAttrs *a, uint64_t *data) noexcept:
        self._set_vclock()
        self._access_ok = False
        try:
            value = self._impl.read(region, addr, size, self._make_attrs(a))
            # conversion and masking inside the try: a value that is not
            # an int must not turn into MEMTX_OK (U232a)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f'read() returned {type(value).__name__}, '
                                f'not an int')
            data[0] = (<uint64_t>(value & _UINT64_MASK)) & _size_mask(size)
            self._access_ok = True
            return MEMTX_OK
        except BaseException as e:
            return self._failed(e, 'read')

    cdef uint32_t _write(self, unsigned region, uint64_t addr, uint64_t data,
                         unsigned size, const PyqemuMemAttrs *a) noexcept:
        self._set_vclock()
        self._access_ok = False
        try:
            self._impl.write(region, addr, data, size, self._make_attrs(a))
            self._access_ok = True
            return MEMTX_OK
        except BaseException as e:
            return self._failed(e, 'write')

    cdef void _refresh_clocks(self) noexcept:
        """
        U393: copy the current frequency of every clock input into the
        handle's list, BQL held (a connection or a change while the
        peripheral was not ready reached no callback).  Raises nothing.
        """
        cdef uint64_t hz
        cdef unsigned i
        if self._clk_in is None or self._dev == NULL:
            return
        try:
            for i in range(len(self._clk_in)):
                hz = 0
                if pyqemu_peripheral_clock_in_hz(self._dev, i, &hz):
                    self._clk_in[i] = hz
        except BaseException:
            pass

    cdef void _clock(self, unsigned n, uint64_t hz) noexcept:
        """
        U393: clock input n changed to hz: record it, then
        clock_changed(name, hz); an exception is recorded like a
        reset's, and the value stays recorded.
        """
        self._set_vclock()
        try:
            if self._impl is None or self._clk_in is None:
                return
            self._clk_in[n] = hz
            self._impl.clock_changed(self._clk_in_names[n], hz)
        except BaseException as e:
            self._lifecycle_failed(e, 'clock_changed', NULL)

    cdef void _clock_commit(self, qdev.DeviceState *d) noexcept:
        """
        U393, from _commit(), BQL and GIL held: hand each clock output
        whose requested Hz changed to the shim, with the GIL released
        (clock_update_hz() propagates to the connected inputs, which may
        be another peripheral's).  Re-entrant as the IRQ commit: the
        committed value is recorded before the call; a refusal (not
        realized yet) restores it so the next commit retries.
        """
        cdef unsigned i
        cdef uint32_t hz
        cdef c_bool ok
        try:
            for i in range(len(self._clk_committed)):
                if self._dev == NULL:
                    return
                want = self._clk_out[i]
                old = self._clk_committed[i]
                if want == old:
                    continue
                if isinstance(want, bool) or not isinstance(want, int) or \
                        not 0 <= want <= 0xffff_ffff:
                    self._clk_out[i] = old
                    raise ValueError(f'clock output {i}: {want!r} Hz '
                                     f'refused')
                hz = want
                self._clk_committed[i] = want
                with nogil:
                    ok = pyqemu_peripheral_set_clock(d, i, hz)
                if not ok and self._clk_committed[i] == want:
                    self._clk_committed[i] = old
        except BaseException as e:
            self._lifecycle_failed(e, 'clock commit', NULL)

    cdef c_bool _realize(self, Error **errp) noexcept:
        self._refresh_clocks()
        try:
            if self._impl is None:
                raise RuntimeError('the peripheral was released')
            self._impl.realize()
            return True
        except BaseException as e:
            self._lifecycle_failed(e, 'realize', errp)
        return False

    cdef void _reset(self, unsigned kind, c_bool keep_timer) noexcept:
        self._set_vclock()
        self._refresh_clocks()
        try:
            if self._impl is None:
                return
            # U386: the shim cancelled the timer before this callback;
            # U392: not at the machine-ready reset, whose request stays
            if self._timer is not None and not keep_timer:
                self._timer[0] = False
                self._timer[1] = None
            if self._reset_type is None:
                self._impl.reset(kind)
            else:
                self._impl.reset(self._reset_type(kind))
        except BaseException as e:
            self._lifecycle_failed(e, 'reset', NULL)

    cdef void _unrealize(self) noexcept:
        try:
            if self._impl is not None:
                self._impl.unrealize()
        except BaseException as e:
            self._lifecycle_failed(e, 'unrealize', NULL)

    cdef void _gpio(self, unsigned n, c_bool level) noexcept:
        """
        U300: GPIO input n changed to level (the shim filtered repeats):
        record it, then gpio_input(n, level); an exception is recorded
        like a reset's, and the edge stays recorded.
        """
        self._set_vclock()
        try:
            if self._impl is None or self._inputs is None:
                return
            self._inputs[n] = bool(level)
            self._impl.gpio_input(n, bool(level))
        except BaseException as e:
            self._lifecycle_failed(e, 'gpio_input', NULL)

    cdef void _timer_fire(self) noexcept:
        """
        U386: the device's timer expired: the deadline is gone (unless a
        new one is pending already), then timer_expired(); an exception
        is recorded like a reset's.
        """
        self._set_vclock()
        try:
            if self._impl is None:
                return
            if self._timer is not None and not self._timer[0]:
                self._timer[1] = None
            fn = getattr(self._impl, 'timer_expired', None)
            if fn is not None:
                fn()
        except BaseException as e:
            self._lifecycle_failed(e, 'timer_expired', NULL)

    cdef void _timer_commit(self, qdev.DeviceState *d) noexcept:
        """
        U386, from _commit(), BQL and GIL held: arm or cancel the timer
        as the handle's list requests.  The GIL stays held: neither call
        runs a callback.  A refused arm of a ready device (a bad
        deadline) is a recorded error; once retired it is dropped.
        """
        cdef int64_t when
        try:
            if self._timer is None or not self._timer[0]:
                return
            self._timer[0] = False
            deadline = self._timer[1]
            if deadline is None:
                pyqemu_peripheral_timer_del(d)
                return
            when = -1
            if isinstance(deadline, int) and not isinstance(deadline, bool) \
                    and 0 <= deadline <= 0x7fff_ffff_ffff_ffff:
                when = deadline
            if when >= 0 and pyqemu_peripheral_timer_mod(d, when):
                return
            self._timer[1] = None
            if pyqemu_peripheral_flags(d) & PYQEMU_PERIPHERAL_READY:
                raise ValueError(f'timer deadline {deadline!r} refused')
        except BaseException as e:
            self._lifecycle_failed(e, 'timer commit', NULL)

    cdef void _reset_commit(self, c_bool allowed) noexcept:
        """
        U472, from _commit(), BQL and GIL held: hand a pending guest
        reset request to the main loop if ``allowed`` (the callback was
        a read or write that returned normally), else drop it and
        record the error (class doc).  Raises nothing.
        """
        try:
            if self._reset_req is None or not self._reset_req[0]:
                return
            self._reset_req[0] = False
            if not allowed:
                raise RuntimeError('a system reset is requested from a '
                                   'read or write callback that returns '
                                   'normally only; dropped')
        except BaseException as e:
            self._lifecycle_failed(e, 'reset request', NULL)
            return
        runstate.qemu_system_reset_request(
            <runstate.ShutdownCause>SHUTDOWN_CAUSE_GUEST_RESET)

    cdef void _lifecycle_failed(self, object exc, str where,
                                Error **errp) noexcept:
        """
        Record that the peripheral's realize, reset or unrealize raised
        exc: counted, recorded, written to stderr; for realize also the
        message of *errp, which fails the device's realize.  Raises
        nothing (a failure here still sets *errp).
        """
        cdef bytes msg = b'the Python peripheral raised in its callback'
        try:
            self.errors += 1
            self.last_error = f'{where}: {type(exc).__name__}: {exc}'
            text = f'{self._name}.{where}() raised {type(exc).__name__}: {exc}'
            msg = text.encode(errors='replace')
            sys.stderr.write(f'pyqemu: peripheral {text}\n')
        except BaseException:
            pass
        if errp != NULL:
            pyqemu_board_error(errp, msg)

    cdef void _commit(self) noexcept:
        """
        U217 (D44), after a callback returned, with the BQL and the GIL
        held.  First the link events the callback recorded on the handle
        (set_level() inside a callback reads no clock): the virtual time
        is read here, by the wrapper under the BQL, and handed to the
        handle's stamp(), which queues them.  Then the IRQ output levels
        that changed since the last commit are committed.  The GIL is
        released around each pyqemu_peripheral_set_irq() (qemu_set_irq()
        may reach another device's callback, which takes the GIL
        itself); the Python list is read before.  A level that the shim
        refused (outputs not registered yet) is committed again after
        the next callback.  A failure is a recorded error.

        Re-entrant (U300 review): qemu_set_irq() may reach a GPIO input
        of this or another Python peripheral, whose callback may change
        this binding's levels (a self-wired or an A->B->A req/ack loop)
        and whose own _commit() of this binding then runs nested, inside
        the pyqemu_peripheral_set_irq() below.  So _committed[i] is the
        level handed to the shim *before* the call: the nested commit
        compares against it and commits a newer level itself, and the
        outer one never writes a stale value back after the call.  The
        shim records the level before it calls qemu_set_irq(), so its
        own record nests the same way.  Only a refusal (outputs not
        registered; nothing can nest then) restores the previous value.
        A release reached meanwhile (_dev cleared) ends the loop.
        """
        cdef qdev.DeviceState *d = self._dev
        cdef unsigned i
        cdef c_bool level
        cdef c_bool old
        cdef c_bool ok
        cdef c_bool allowed
        cdef int64_t vtime
        if d == NULL:
            return
        try:
            if self._unstamped:
                vtime = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL)
                self._stamp(vtime if vtime > 0 else 0)
        except BaseException as e:
            self._lifecycle_failed(e, 'event stamp', NULL)
        if self._flushes:
            self._flush_code()
        if self._timer is not None:
            self._timer_commit(d)
        if self._clk_committed:
            self._clock_commit(d)
        allowed = self._access_ok
        self._access_ok = False
        if self._reset_req is not None:
            self._reset_commit(allowed)
        if self.nirqs == 0:
            return
        try:
            for i in range(self.nirqs):
                if self._dev == NULL:
                    return
                level = bool(self._levels[i])
                old = self._committed[i]
                if level == old:
                    continue
                self._committed[i] = level
                with nogil:
                    ok = pyqemu_peripheral_set_irq(d, i, level)
                if not ok and self._committed[i] == level:
                    self._committed[i] = old
        except BaseException as e:
            self._lifecycle_failed(e, 'irq commit', NULL)

    cdef void _flush_code(self) noexcept:
        """
        D70, from _commit(), with the BQL and the GIL held: the code
        flushes of shared RAM the callback requested on its handle
        (PeripheralHandle.flush_code), in order; a refused one is a
        recorded error and the others still run.  No Python runs inside
        pyqemu_board_flush_code().
        """
        cdef Error *err = NULL
        cdef str path
        cdef uint64_t offset
        cdef uint64_t size
        try:
            items = list(self._flushes)
            del self._flushes[:len(items)]
        except BaseException as e:
            self._lifecycle_failed(e, 'flush_code', NULL)
            return
        for item in items:
            # _raise_error() frees the Error: a fresh one per flush
            err = NULL
            try:
                path, offset, size = item
                if not _flush_code_path(path, offset, size, &err):
                    _raise_error(err)
            except BaseException as e:
                self._lifecycle_failed(e, 'flush_code', NULL)

    cdef int _call(self, object fn, object args) noexcept:
        """
        A link port callback or the release hook (U217): fn(*args), its
        exceptions recorded like a reset's; 0 if it returned, 2 if it
        raised.
        """
        self._set_vclock()
        try:
            fn(*args)
            return 0
        except BaseException as e:
            self._lifecycle_failed(e, 'link callback', NULL)
        return 2

    cdef uint32_t _failed(self, object exc, str where) noexcept:
        """
        The MemTxResult of a callback that raised exc: the result of an
        access error, if it is one of the MEMTX_* bit sets 1..7, else
        MEMTX_ERROR (U232a); another exception is MEMTX_ERROR, counted
        and recorded, the first one also written to stderr.
        """
        cdef object result
        try:
            if isinstance(exc, self._access_error):
                result = getattr(exc, 'result', None)
                if (isinstance(result, int) and
                        not isinstance(result, bool) and
                        1 <= result <= 7):
                    return result
                return MEMTX_ERROR
            self.errors += 1
            self.last_error = f'{where}: {type(exc).__name__}: {exc}'
            if self.errors == 1:
                sys.stderr.write(f'pyqemu: peripheral '
                                 f'{type(self._impl).__name__} '
                                 f'{self.last_error} (MEMTX_ERROR; '
                                 f'further errors are counted only)\n')
        except BaseException:
            pass
        return MEMTX_ERROR


# The trampolines.  Each checks the BQL before it enters Python (D4; the
# shim checked it already, this is the boundary's own guarantee) and
# brackets the body, which raises nothing, with the callback depth.

cdef uint32_t _pp_read_cb(void *opaque, unsigned region, uint64_t addr,
                          unsigned size, const PyqemuMemAttrs *attrs,
                          uint64_t *data) noexcept with gil:
    cdef uint32_t res
    if not main_loop.bql_locked():
        return MEMTX_ACCESS_ERROR
    pyqemu_pp_enter()
    res = (<_PeripheralBinding>opaque)._read(region, addr, size, attrs,
                                             data)
    pyqemu_pp_leave()
    (<_PeripheralBinding>opaque)._commit()
    return res


cdef uint32_t _pp_write_cb(void *opaque, unsigned region, uint64_t addr,
                           uint64_t data, unsigned size,
                           const PyqemuMemAttrs *attrs) noexcept with gil:
    cdef uint32_t res
    if not main_loop.bql_locked():
        return MEMTX_ACCESS_ERROR
    pyqemu_pp_enter()
    res = (<_PeripheralBinding>opaque)._write(region, addr, data, size,
                                              attrs)
    pyqemu_pp_leave()
    (<_PeripheralBinding>opaque)._commit()
    return res


cdef c_bool _pp_realize_cb(void *opaque, Error **errp) noexcept with gil:
    cdef c_bool ok
    if not main_loop.bql_locked():
        pyqemu_board_error(errp, b'the Python peripheral is realized with '
                                 b'the BQL held only')
        return False
    pyqemu_pp_enter()
    ok = (<_PeripheralBinding>opaque)._realize(errp)
    pyqemu_pp_leave()
    # no commit here (U217 review): build has not connected the outputs
    # yet; what realize() set is committed after the next callback
    return ok


cdef void _pp_reset_cb(void *opaque, unsigned kind,
                       c_bool keep_timer) noexcept with gil:
    if not main_loop.bql_locked():
        return
    pyqemu_pp_enter()
    (<_PeripheralBinding>opaque)._reset(kind, keep_timer)
    pyqemu_pp_leave()
    # the hold phase may drive outputs (docs/devel/reset.rst)
    (<_PeripheralBinding>opaque)._commit()


cdef void _pp_unrealize_cb(void *opaque) noexcept with gil:
    # teardown goes on without Python (the binding is still released)
    if not main_loop.bql_locked():
        return
    pyqemu_pp_enter()
    (<_PeripheralBinding>opaque)._unrealize()
    pyqemu_pp_leave()
    (<_PeripheralBinding>opaque)._commit()


cdef void _pp_gpio_in_cb(void *opaque, unsigned n,
                         c_bool level) noexcept with gil:
    # U300: reached from the qemu_set_irq() of the input's driver: a C
    # device (a vCPU or the main loop, without the GIL; or the main
    # thread inside a QEMU call that kept it: "with gil" re-enters), or
    # the commit of another peripheral, which released the GIL for it.
    # The depth makes this a callback on this thread (the guard), and
    # the commit after it runs outside the depth, as the others do.
    cdef _PeripheralBinding b = <_PeripheralBinding>opaque
    if not main_loop.bql_locked() or b.released:
        return
    pyqemu_pp_enter()
    b._gpio(n, level)
    pyqemu_pp_leave()
    b._commit()


cdef void _pp_timer_cb(void *opaque) noexcept with gil:
    # U386: the device's timer expired, from the timer list that ran it
    # (the main loop while run() released the GIL, or a vCPU thread under
    # icount), with the BQL held; the shim never nests it.  As for the
    # other trampolines: the depth marks the callback, the commit after
    # it (which may re-arm the timer) runs outside it.
    cdef _PeripheralBinding b = <_PeripheralBinding>opaque
    if not main_loop.bql_locked() or b.released:
        return
    pyqemu_pp_enter()
    b._timer_fire()
    pyqemu_pp_leave()
    b._commit()


cdef void _pp_clock_in_cb(void *opaque, unsigned n,
                          uint64_t hz) noexcept with gil:
    # U393: reached from the clock_propagate() of the input's source (a
    # C device, a machine clock, or another peripheral's clock commit,
    # which released the GIL for it), BQL held; as _pp_gpio_in_cb.
    cdef _PeripheralBinding b = <_PeripheralBinding>opaque
    if not main_loop.bql_locked() or b.released:
        return
    pyqemu_pp_enter()
    b._clock(n, hz)
    pyqemu_pp_leave()
    b._commit()


cdef void _pp_release_cb(void *opaque) noexcept nogil:
    """
    Drop the device's reference to the binding, and its peripheral.  On
    a thread that holds the GIL (the unrealize, unbind or close of the
    thread that built the machine), now.  On any other thread (a
    finalize on the RCU thread, which holds the BQL but not the GIL,
    U228), the GIL is never waited for (U240, the proof is above): the
    drop is a pending call that the main thread runs; if CPython's queue
    is full the reference is leaked.  Once the interpreter is finalizing
    (or gone), or QEMU was cleaned up, nothing is done and the reference
    is leaked (U228): a thread that is not the finalizing one must not
    take the GIL then.
    """
    if _cleaned_up or not Py_IsInitialized() or pyqemu_py_finalizing():
        return
    if pyqemu_py_tstate() != NULL and PyGILState_Check():
        # "with gil" re-enters: this thread holds the GIL, no wait
        _pp_release_with_gil(opaque)
    else:
        Py_AddPendingCall(_pp_release_with_gil, opaque)


cdef int _pp_release_with_gil(void *opaque) noexcept with gil:
    """The drop itself, with the GIL; 0 (a pending call that succeeded)."""
    cdef _PeripheralBinding b = <_PeripheralBinding>opaque
    hook = b._on_release
    b.released = True
    b._impl = None
    b._reset_type = None
    b._dev = NULL
    b._levels = None
    b._inputs = None
    b._unstamped = None
    b._stamp = None
    b._vclock = None
    b._timer = None
    b._clk_in = None
    b._clk_out = None
    b._clk_committed = None
    b._reset_req = None
    b._on_release = None
    if hook is not None:
        b._call(hook, ())
    Py_DECREF(b)
    return 0


cdef c_bool _pp_may_block_cb(void *opaque) noexcept nogil:
    """
    D71: whether the accessing thread may wait, with the BQL released,
    for a synchronous proxy access to be served by the link thread: not
    inside a peripheral callback, and not while it holds the GIL (the
    link thread needs it to run the request: the wait would never end).
    Called by the shim with the BQL held; takes no lock, calls no Python
    (PyGILState_Check() needs no GIL).
    """
    if pyqemu_pp_in_callback():
        return False
    if (Py_IsInitialized() and pyqemu_py_tstate() != NULL and
            PyGILState_Check()):
        return False
    return True


# Immutable after the import: one table for every peripheral.
cdef PyqemuPeripheralOps _pp_ops
_pp_ops.read = _pp_read_cb
_pp_ops.write = _pp_write_cb
_pp_ops.realize = _pp_realize_cb
_pp_ops.reset = _pp_reset_cb
_pp_ops.unrealize = _pp_unrealize_cb
_pp_ops.release = _pp_release_cb
_pp_ops.gpio_in = _pp_gpio_in_cb
_pp_ops.may_block = _pp_may_block_cb
_pp_ops.timer = _pp_timer_cb
_pp_ops.clock_in = _pp_clock_in_cb

# enum device_endian (system/memory.h); the legacy native value is refused
_ENDIANNESS = {1: 'big', 2: 'little'}


def _peripheral_bind(ObjectHandle dev not None, impl, specs, access_error,
                     attrs, reset_type=None, unsigned int irqs=0,
                     list irq_levels=None, list unstamped=None, stamp=None,
                     on_release=None, unsigned int gpio_inputs=0,
                     list gpio_levels=None, list flushes=None,
                     list vclock=None, list timer=None,
                     tuple clock_inputs=(), tuple clock_outputs=(),
                     list clock_in_hz=None, list clock_out_hz=None,
                     list reset_request=None):
    """
    Bind the Python peripheral impl to the unrealized pyqemu-peripheral
    dev, before it is realized; the binding (a new _PeripheralBinding).
    specs are its MMIO regions, each (name, size, endianness, valid_min,
    valid_max, valid_unaligned, impl_min, impl_max, impl_unaligned
    [, sync_proxy]), endianness 1 (big) or 2 (little), sizes 1, 2, 4 or
    8; a true sync_proxy (D71) makes the region a synchronous blocking
    proxy served through _peripheral_sync_take/_complete.  A callback
    exception that is an access_error instance returns its .result (a
    MemTxResult, kept if it is 1..7); attrs(secure=..., space=..., ...)
    makes the attributes object passed to impl.read/impl.write.  The
    device's realize calls impl.realize(), its reset impl.reset(kind),
    kind being reset_type(n) for the reset kind n (0 cold, 1 snapshot
    load, 2 wakeup, 3 s390 CPU initial, 4 s390 CPU normal; an unknown
    QEMU reset type is cold) or n itself if reset_type is None, and its
    unrealize impl.unrealize().  irqs is the number of IRQ outputs
    (U217, D44; at most PYQEMU_PERIPHERAL_MAX_IRQS), registered by the
    realize as sysbus IRQs 0..irqs-1; irq_levels, a list of irqs
    levels, is the pure-Python state the peripheral changes (never
    replaced, only its items set), committed after each callback but
    realize.  unstamped is the handle's list of link events recorded
    inside callbacks: when it is not empty after a callback, stamp(vtime)
    is called with the virtual time read under the BQL.  on_release()
    runs once when the device drops the binding (the handle clears the
    instance's handle there).  gpio_inputs is the number of GPIO inputs
    (U300; at most PYQEMU_PERIPHERAL_MAX_GPIO_INPUTS), registered by the
    realize as the unnamed qdev inputs 0..gpio_inputs-1; an edge on one
    sets gpio_levels[n] (a list of gpio_inputs levels, never replaced)
    and calls impl.gpio_input(n, level) as a callback.  flushes (D70) is
    the handle's list of code flushes of shared RAM, (path, offset,
    size), run after each callback by the commit; a binding that shares
    a handle's unstamped list must share its flushes too (ValueError
    otherwise: the handle's flush_code() would never be committed).
    vclock (U373) is the handle's one-item list whose item 0 the binding
    sets to QEMU_CLOCK_VIRTUAL in ns (read under the BQL, clamped to
    >= 0) before every callback: read, write, reset, gpio_input and the
    link callbacks (never replaced; ValueError for another length).
    timer (U386) is the handle's two-item list [pending, deadline]: a
    true pending makes the commit after the next callback arm the
    device's QEMU_CLOCK_VIRTUAL timer at deadline (absolute ns) or
    cancel it (None), and clear pending; at expiry the binding clears
    deadline and calls impl.timer_expired() as a callback; a reset
    clears both (the shim cancelled the timer), except the machine-ready
    reset, which keeps both and the armed timer (U392).  Without it the
    timer is never armed (ValueError for another length).
    clock_inputs and clock_outputs (U393) name the device's qdev clock
    inputs and outputs (at most PYQEMU_PERIPHERAL_MAX_CLOCKS each),
    created before realize; clock_in_hz (one int per input, never
    replaced) receives each input's Hz before realize, every reset and
    each change, which also calls impl.clock_changed(name, hz) as a
    callback; clock_out_hz (one int per output) is the Hz the peripheral
    requests, committed after each callback but realize (ValueError for
    another length).
    reset_request (U472, D88) is the handle's one-item list [requested]:
    a true item makes the commit after the next callback clear it and
    call qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET); without
    it the peripheral cannot request a reset (ValueError for another
    length).
    TypeError, ValueError or OverflowError for a bad argument; QEMUError
    if the shim refuses.
    """
    _check_machine('_peripheral_bind()')
    if unstamped is not None and flushes is None:
        raise ValueError('a handle-backed binding (unstamped=) needs the '
                         "handle's flushes= list (D70)")
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef PyqemuRegionSpec *cspecs
    cdef _PeripheralBinding binding
    cdef Error *err = NULL
    cdef bytes bname
    cdef Py_ssize_t i, n
    if pyqemu_peripheral_flags(d) < 0:
        raise TypeError(f'dev must be a pyqemu-peripheral, not '
                        f'{object_get_typename(dev)}')
    if d.realized:
        raise ValueError('dev is realized already')
    if pyqemu_peripheral_flags(d) & PYQEMU_PERIPHERAL_BOUND:
        raise ValueError('dev is bound already')
    if not (isinstance(access_error, type) and
            issubclass(access_error, BaseException)):
        raise TypeError('access_error must be an exception class')
    if not callable(attrs):
        raise TypeError('attrs must be callable')
    if reset_type is not None and not callable(reset_type):
        raise TypeError('reset_type must be callable or None')
    if irqs > PYQEMU_PERIPHERAL_MAX_IRQS:
        raise ValueError(f'{irqs} IRQ outputs; at most '
                         f'{PYQEMU_PERIPHERAL_MAX_IRQS}')
    if gpio_inputs > PYQEMU_PERIPHERAL_MAX_GPIO_INPUTS:
        raise ValueError(f'{gpio_inputs} GPIO inputs; at most '
                         f'{PYQEMU_PERIPHERAL_MAX_GPIO_INPUTS}')
    if gpio_levels is None:
        gpio_levels = [False] * gpio_inputs
    if len(gpio_levels) != gpio_inputs:
        raise ValueError('gpio_levels must have one level per GPIO input')
    if gpio_inputs and not callable(getattr(impl, 'gpio_input', None)):
        raise TypeError('a peripheral with GPIO inputs needs gpio_input()')
    if irq_levels is None:
        irq_levels = [False] * irqs
    if len(irq_levels) != irqs:
        raise ValueError('irq_levels must have one level per IRQ output')
    if (unstamped is None) != (stamp is None) or \
            (stamp is not None and not callable(stamp)):
        raise TypeError('unstamped and a callable stamp go together')
    if on_release is not None and not callable(on_release):
        raise TypeError('on_release must be callable or None')
    if vclock is not None and len(vclock) != 1:
        raise ValueError('vclock must be a one-item list')
    if timer is not None and len(timer) != 2:
        raise ValueError('timer must be a two-item list')
    if reset_request is not None and len(reset_request) != 1:
        raise ValueError('reset_request must be a one-item list')
    if len(clock_inputs) > PYQEMU_PERIPHERAL_MAX_CLOCKS or \
            len(clock_outputs) > PYQEMU_PERIPHERAL_MAX_CLOCKS:
        raise ValueError(f'at most {PYQEMU_PERIPHERAL_MAX_CLOCKS} clock '
                         f'inputs and outputs')
    for cname in clock_inputs + clock_outputs:
        if not isinstance(cname, str) or not cname:
            raise ValueError('a clock needs a name')
    if clock_in_hz is None:
        clock_in_hz = [0] * len(clock_inputs)
    if clock_out_hz is None:
        clock_out_hz = [0] * len(clock_outputs)
    if len(clock_in_hz) != len(clock_inputs) or \
            len(clock_out_hz) != len(clock_outputs):
        raise ValueError('one clock value per clock input and output')
    if clock_inputs and not callable(getattr(impl, 'clock_changed', None)):
        raise TypeError('a peripheral with clock inputs needs '
                        'clock_changed()')
    # (no comprehension: Cython's coroutine code trips QEMU's -Wundef)
    checked = []
    for spec in specs:
        checked.append(tuple(spec))
    specs = checked
    n = len(specs)
    if n > QDEV_MAX_MMIO:
        raise ValueError(f'{n} MMIO regions; at most {QDEV_MAX_MMIO}')
    names = []
    for spec in specs:
        if len(spec) not in (9, 10):
            raise ValueError('a region spec has 9 or 10 fields')
        if not isinstance(spec[0], str) or not spec[0]:
            raise ValueError('a region needs a name')
        if spec[2] not in _ENDIANNESS:
            raise ValueError(f'region {spec[0]}: endianness {spec[2]!r} is '
                             f'not 1 (big) or 2 (little)')
        names.append(spec[0].encode())
    cspecs = <PyqemuRegionSpec *>PyMem_Malloc(
        (n if n else 1) * sizeof(PyqemuRegionSpec))
    if cspecs == NULL:
        raise MemoryError()
    try:
        for i in range(n):
            spec = specs[i]
            bname = names[i]
            cspecs[i].name = bname
            cspecs[i].size = spec[1]
            cspecs[i].endianness = spec[2]
            cspecs[i].valid_min = spec[3]
            cspecs[i].valid_max = spec[4]
            cspecs[i].valid_unaligned = bool(spec[5])
            cspecs[i].impl_min = spec[6]
            cspecs[i].impl_max = spec[7]
            cspecs[i].impl_unaligned = bool(spec[8])
            cspecs[i].sync_proxy = len(spec) == 10 and bool(spec[9])
        binding = _PeripheralBinding.__new__(_PeripheralBinding)
        binding._impl = impl
        binding._access_error = access_error
        binding._attrs = attrs
        binding._reset_type = reset_type
        binding._name = type(impl).__name__
        binding.last_error = None
        binding._dev = d
        binding.nirqs = irqs
        binding._levels = irq_levels
        binding._committed = [False] * irqs
        binding.ngpio_in = gpio_inputs
        binding._inputs = gpio_levels
        binding._unstamped = unstamped
        binding._stamp = stamp
        binding._flushes = flushes
        binding._vclock = vclock
        binding._timer = timer
        binding._clk_in = clock_in_hz
        binding._clk_out = clock_out_hz
        binding._clk_in_names = clock_inputs
        binding._clk_committed = [0] * len(clock_outputs)
        binding._reset_req = reset_request
        binding._on_release = on_release
        # the device's reference, dropped by _pp_release_cb()
        Py_INCREF(binding)
        if not pyqemu_peripheral_bind(d, &_pp_ops, <void *>binding, cspecs,
                                      n, irqs, gpio_inputs, &err):
            binding._dev = NULL
            Py_DECREF(binding)
            _raise_error(err)
        if clock_inputs or clock_outputs:
            try:
                _bind_clocks(d, clock_inputs, clock_outputs)
            except BaseException:
                # releases the binding (the device's reference) now
                pyqemu_peripheral_unbind(d, NULL)
                raise
        return binding
    finally:
        PyMem_Free(cspecs)


cdef void _bind_clocks(qdev.DeviceState *d, tuple ins, tuple outs) except *:
    """
    U393: create the clocks of the bound, unrealized peripheral d; on a
    refusal the caller (add_peripheral) unbinds the device.  QEMUError.
    """
    cdef const char **cin = NULL
    cdef const char **cout = NULL
    cdef Error *err = NULL
    cdef Py_ssize_t i
    cdef c_bool ok
    # (no comprehension: Cython's coroutine code trips QEMU's -Wundef)
    encoded = []
    for x in ins + outs:
        encoded.append(x.encode())
    cin = <const char **>PyMem_Malloc((len(ins) + 1) * sizeof(char *))
    cout = <const char **>PyMem_Malloc((len(outs) + 1) * sizeof(char *))
    try:
        if cin == NULL or cout == NULL:
            raise MemoryError()
        for i in range(len(ins)):
            cin[i] = <bytes>encoded[i]
        for i in range(len(outs)):
            cout[i] = <bytes>encoded[len(ins) + i]
        ok = pyqemu_peripheral_bind_clocks(d, cin, len(ins), cout,
                                           len(outs), &err)
        if not ok:
            _raise_error(err)
    finally:
        PyMem_Free(cin)
        PyMem_Free(cout)


def _peripheral_unbind(ObjectHandle dev not None):
    """
    Release the binding of the pyqemu-peripheral dev, which is not
    realized (a failed add_peripheral: before, at or after its realize),
    now instead of at finalize; nothing if it holds none any more (never
    bound, or released by its unrealize already).  QEMUError for a
    device that is realized (its unrealize releases), TypeError for
    another device.
    """
    _check_bql('_peripheral_unbind()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef Error *err = NULL
    if pyqemu_peripheral_flags(d) < 0:
        raise TypeError(f'{object_get_typename(dev)} is not a '
                        f'pyqemu-peripheral')
    if not pyqemu_peripheral_unbind(d, &err):
        _raise_error(err)


def _peripheral_flags(ObjectHandle dev not None):
    """
    The bridge state of the pyqemu-peripheral dev: bound, regions
    (initialized), ready (realized, accesses reach Python), released.
    """
    _check_bql('_peripheral_flags()')
    cdef int flags = pyqemu_peripheral_flags(_get_device(dev))
    if flags < 0:
        raise TypeError(f'{object_get_typename(dev)} is not a '
                        f'pyqemu-peripheral')
    return {
        'bound': bool(flags & PYQEMU_PERIPHERAL_BOUND),
        'regions': bool(flags & PYQEMU_PERIPHERAL_REGIONS),
        'ready': bool(flags & PYQEMU_PERIPHERAL_READY),
        'released': bool(flags & PYQEMU_PERIPHERAL_RELEASED),
    }


def _peripheral_reset(ObjectHandle dev not None, int reset_type):
    """
    For tests: resettable_reset() of the realized pyqemu-peripheral dev
    with the QEMU ResetType value reset_type, any int (an unknown one
    reaches the peripheral as cold).
    """
    _check_machine('_peripheral_reset()')
    _check_not_failed('_peripheral_reset()')
    cdef Error *err = NULL
    if not pyqemu_peripheral_reset(_get_device(dev), reset_type, &err):
        _raise_error(err)


def _savevm_blocked():
    """
    For tests: QEMU's reason why savevm and migration are blocked by a
    registered vmsd (qemu_savevm_state_blocked()), or None.
    """
    _check_machine('_savevm_blocked()')
    cdef Error *err = NULL
    if pyqemu_peripheral_savevm_blocked(&err):
        return _take_error(err)
    return None


def _peripheral_dispatch(ObjectHandle dev not None, unsigned int n,
                         uint64_t addr, unsigned int size, bint is_write,
                         uint64_t value=0, attrs=None):
    """
    For tests: one access of size bytes at offset addr of region n of
    the realized pyqemu-peripheral dev, dispatched to the region itself
    (memory_region_dispatch_read/write(), with the attributes attrs, a
    pyqemu.peripheral.Attrs, unspecified if None), so an offset outside
    the region reaches the shim's bounds check.  (MemTxResult, value):
    the value read, or the value written.
    """
    _check_machine('_peripheral_dispatch()')
    cdef uint64_t data = value
    cdef uint32_t result = MEMTX_OK
    cdef Error *err = NULL
    cdef PyqemuMemAttrs a
    cdef PyqemuMemAttrs *ap = NULL
    if attrs is not None:
        _board_attrs(attrs, &a)
        ap = &a
    if not pyqemu_peripheral_dispatch(_get_device(dev), n, addr, size,
                                      is_write, ap, &data, &result, False,
                                      &err):
        _raise_error(err)
    return result, data


def _peripheral_dispatch_without_bql(ObjectHandle dev not None,
                                     unsigned int n, uint64_t addr,
                                     unsigned int size, bint is_write,
                                     uint64_t value=0):
    """
    Test only (U239): _peripheral_dispatch() with the BQL released around
    the access itself, as an access from a thread without the BQL would
    be; the shim refuses it (MEMTX_ACCESS_ERROR) without calling Python.
    The GIL is released around the call because this thread retakes the
    BQL inside it, and a thread that waits for the BQL must not hold the
    GIL (lock order BQL, GIL).  No other thread takes the GIL in the
    window: the RCU thread, which may take the BQL there, defers its
    release without the GIL (U240), and no vCPU runs guest code.
    Not for a VM that runs: called by the thread that built the machine,
    which holds the BQL, between the construction and run().
    """
    _check_machine('_peripheral_dispatch_without_bql()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef uint64_t data = value
    cdef uint32_t result = MEMTX_OK
    cdef Error *err = NULL
    cdef c_bool ok
    cdef PyThreadState *ts
    if runstate.runstate_is_running():
        raise RuntimeError('_peripheral_dispatch_without_bql() needs a '
                           'stopped VM')
    if pyqemu_pp_in_callback():
        raise RuntimeError('_peripheral_dispatch_without_bql() inside a '
                           'Python peripheral callback')
    # dev's handle keeps the device alive while the BQL is released
    ts = PyEval_SaveThread()
    ok = pyqemu_peripheral_dispatch(d, n, addr, size, is_write, NULL,
                                    &data, &result, True, &err)
    PyEval_RestoreThread(ts)
    if not ok:
        _raise_error(err)
    return result, data


def _peripheral_irq_level(ObjectHandle dev not None, unsigned int n):
    """
    The committed level of IRQ output n of the pyqemu-peripheral dev
    (U217): True/False, or None before its realize registered the
    outputs or for an output it does not have.  Needs the BQL.
    """
    _check_bql('_peripheral_irq_level()')
    cdef int level = pyqemu_peripheral_irq_level(_get_device(dev), n)
    return None if level < 0 else bool(level)


def _peripheral_timer_info(ObjectHandle dev not None):
    """
    U386, for tests: (deadline, fired, dropped) of the timer of the
    pyqemu-peripheral dev: the armed QEMU_CLOCK_VIRTUAL deadline in ns
    (None if not armed), the expiries that reached the peripheral and
    the ones dropped.  Needs the BQL.
    """
    _check_bql('_peripheral_timer_info()')
    cdef int64_t deadline = -1
    cdef uint64_t fired = 0
    cdef uint64_t dropped = 0
    if not pyqemu_peripheral_timer_info(_get_device(dev), &deadline, &fired,
                                        &dropped):
        raise TypeError(f'dev must be a pyqemu-peripheral, not '
                        f'{object_get_typename(dev)}')
    return (None if deadline < 0 else deadline, fired, dropped)


def _peripheral_gpio_in_level(ObjectHandle dev not None, unsigned int n):
    """
    The level GPIO input n of the pyqemu-peripheral dev was last driven
    to, as the shim saw it (U300): True/False, or None before its
    realize registered the inputs or for an input it does not have.
    Needs the BQL.
    """
    _check_bql('_peripheral_gpio_in_level()')
    cdef int level = pyqemu_peripheral_gpio_in_level(_get_device(dev), n)
    return None if level < 0 else bool(level)


# --- The link port service of Python peripherals (U217, D44) -------------
#
# A link port of a Python peripheral is served on the link's reader (or
# service) thread, which holds neither lock when it calls in here: the
# call releases the GIL, takes the BQL (a thread that waits for the BQL
# never holds the GIL), re-checks the device under the BQL, then runs
# the region dispatch or the Python callback, whose trampoline takes the
# GIL under the BQL (lock order BQL, then GIL), and gives both back.
# The caller holds dev's handle, which keeps the device allocated while
# it waits; a device that was retired meanwhile (unrealized, unbound,
# or closed by pyqemu_peripheral_close_all()) is not dispatched to:
# status "closed".  The thread is not registered with RCU: these paths
# reach no address_space_* call (an mmio port dispatches to the region
# itself, a mem port is not served).  The machine's thread must not hold
# the BQL while it waits for such a thread (it uses _without_bql()).

_LINK_STATUS = ('ok', 'closed', 'raised')


cdef qdev.DeviceState *_hand_off_device(ObjectHandle dev,
                                        str what) except NULL:
    _check_alive()
    if pyqemu_pp_in_callback():
        raise RuntimeError(f'{what} inside a Python peripheral callback')
    if pyqemu_bql_locked():
        raise RuntimeError(f'{what} takes the BQL itself; it runs on a '
                           f'thread that does not hold it (the link)')
    if not qdev.phase_check(qdev.PHASE_MACHINE_READY):
        raise RuntimeError(f'{what} needs a ready machine')
    cdef qdev.DeviceState *d = _get_device(dev)
    if pyqemu_peripheral_flags(d) < 0:
        raise TypeError(f'{object_get_typename(dev)} is not a '
                        f'pyqemu-peripheral')
    return d


def _peripheral_link_dispatch(ObjectHandle dev not None, unsigned int n,
                              uint64_t addr, unsigned int size,
                              bint is_write, uint64_t value=0, attrs=None):
    """
    The BQL hand-off of an mmio link port (U217): from a thread without
    the BQL (and not in a callback), one access of size bytes (1, 2, 4
    or 8) at offset addr of region n of the pyqemu-peripheral dev,
    dispatched to the region under the BQL as _peripheral_dispatch()
    does, with the attributes attrs (the port's Attrs template, D72;
    unspecified if None), converted and checked before the hand-off.
    (status, MemTxResult, value): status "ok", or "closed" (with 0, 0)
    for a device that is not realized and bound any more, or once QEMU
    was cleaned up.  QEMUError for a region it does not have.
    """
    cdef qdev.DeviceState *d = _hand_off_device(
        dev, '_peripheral_link_dispatch()')
    cdef uint64_t data = value
    cdef uint32_t result = MEMTX_OK
    cdef Error *err = NULL
    cdef int st = 0
    cdef PyqemuMemAttrs a
    cdef PyqemuMemAttrs *ap = NULL
    if size not in (1, 2, 4, 8):
        raise ValueError(f'access size {size} is not 1, 2, 4 or 8')
    if attrs is not None:
        _board_attrs(attrs, &a)
        ap = &a
    with nogil:
        pyqemu_bql_lock()
        if _cleaned_up or not (pyqemu_peripheral_flags(d) &
                               PYQEMU_PERIPHERAL_READY):
            st = 1
        elif not pyqemu_peripheral_dispatch(d, n, addr, size, is_write,
                                            ap, &data, &result, False,
                                            &err):
            st = 3
        pyqemu_bql_unlock()
    if st == 3:
        _raise_error(err)
    if st == 1:
        return 'closed', 0, 0
    return 'ok', result, data


cdef int _pp_link_call_body(void *bp, void *fnp, void *argsp,
                            int64_t *applied) noexcept with gil:
    """
    The callback side of _peripheral_link_call() and
    _peripheral_link_event(), with the BQL held: run fn(*args) as a
    peripheral callback (the thread is marked, the exception barrier
    holds) and commit the IRQ levels it set.  With applied (U301, D46),
    QEMU_CLOCK_VIRTUAL is read here first, by the wrapper under the BQL,
    stored in applied[0] and passed to fn as its last argument: the
    virtual time at which the event is applied.
    """
    cdef _PeripheralBinding b = <_PeripheralBinding>bp
    cdef int r
    cdef int64_t now
    cdef object args = <object>argsp
    if not main_loop.bql_locked() or b.released or b._impl is None:
        return 1
    if applied != NULL:
        now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL)
        applied[0] = now if now > 0 else 0
        try:
            args = args + (applied[0],)
        except BaseException as e:
            b._lifecycle_failed(e, 'link callback', NULL)
            return 2
    pyqemu_pp_enter()
    r = b._call(<object>fnp, args)
    pyqemu_pp_leave()
    b._commit()
    return r


cdef int _link_hand_off(ObjectHandle dev, _PeripheralBinding binding, fn,
                        tuple args, str what,
                        int64_t *applied) except -1:
    """The hand-off of _peripheral_link_call()/_event(): the index into
    _LINK_STATUS."""
    cdef qdev.DeviceState *d = _hand_off_device(dev, what)
    cdef void *bp = <void *>binding
    cdef void *fnp = <void *>fn
    cdef void *argsp = <void *>args
    cdef int r = 1
    if binding._dev != d and not binding.released:
        raise ValueError('binding is not the binding of dev')
    if not callable(fn):
        raise TypeError('fn must be callable')
    with nogil:
        pyqemu_bql_lock()
        if not _cleaned_up and (pyqemu_peripheral_flags(d) &
                                PYQEMU_PERIPHERAL_READY):
            r = _pp_link_call_body(bp, fnp, argsp, applied)
        pyqemu_bql_unlock()
    return r


def _peripheral_link_call(ObjectHandle dev not None,
                          _PeripheralBinding binding not None, fn,
                          tuple args):
    """
    The BQL hand-off of an initiator completion (U217): from a thread
    without the BQL, run fn(*args) under the BQL and the GIL as a
    callback of the Python peripheral bound to dev by binding (the same
    rules as its read/write: no QEMU call, the wrapper guard), then
    commit the IRQ output levels it set.  "ok", "closed" (the device is
    no longer realized and bound, QEMU was cleaned up: fn is not called)
    or "raised" (fn raised; recorded on the binding and written to
    stderr).
    """
    return _LINK_STATUS[_link_hand_off(dev, binding, fn, args,
                                       '_peripheral_link_call()', NULL)]


def _peripheral_link_event(ObjectHandle dev not None,
                           _PeripheralBinding binding not None, fn,
                           tuple args):
    """
    The BQL hand-off of a received link line event (U217; U301, D46): as
    _peripheral_link_call(), but under the BQL, before the callback, the
    wrapper reads QEMU_CLOCK_VIRTUAL, the virtual time at which the
    event is applied, and calls fn(*args, applied_ns).  (status,
    applied_ns): applied_ns is None when status is "closed" (fn was not
    called).
    """
    cdef int64_t applied = 0
    cdef int r = _link_hand_off(dev, binding, fn, args,
                                '_peripheral_link_event()', &applied)
    return _LINK_STATUS[r], (None if r == 1 else applied)


# --- The synchronous blocking proxy (D71) ----------------------------------
#
# The sync slot of a pyqemu-peripheral with sync_proxy regions
# (pyqemu-peripheral.h): the accessing thread posts the access and waits
# on the slot's QemuCond with the BQL released; a server thread (the
# child's link port service, "link-<id>-sync-<n>") takes it here with
# neither the BQL nor the GIL, runs it on the link (a blocking request
# with a deadline) with the GIL, and completes it here, which signals
# the condition.  The caller holds dev's handle (a reference on the
# device) across every call.  Lock order: BQL, GIL, the slot's mutex (a
# leaf): take/complete/close release the GIL first and never touch the
# BQL.

def _peripheral_sync_open(ObjectHandle dev not None):
    """
    Attach a server to the sync slot of the realized pyqemu-peripheral
    dev (BQL held, the machine's thread): its sync_proxy regions' accesses
    are posted from now on.  The new server epoch, which the server
    passes to _peripheral_sync_take().  QEMUError for a device without
    such a region, one that is not ready, one with a server attached,
    or one whose slot an access of the previous epoch still owns.
    """
    _check_bql('_peripheral_sync_open()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef Error *err = NULL
    cdef uint64_t epoch = 0
    if pyqemu_peripheral_flags(d) < 0:
        raise TypeError(f'{object_get_typename(dev)} is not a '
                        f'pyqemu-peripheral')
    if not pyqemu_peripheral_sync_open(d, &epoch, &err):
        _raise_error(err)
    return epoch


def _peripheral_sync_close(ObjectHandle dev not None):
    """
    Detach the server of dev's sync slot (idempotent, any thread, BQL or
    not): accesses fail from now on, waiters (accessors and the server's
    _peripheral_sync_take) are woken, a request in flight fails.
    """
    _check_alive()
    cdef qdev.DeviceState *d = _get_device(dev)
    with nogil:
        pyqemu_peripheral_sync_close(d)


def _peripheral_sync_take(ObjectHandle dev not None, uint64_t epoch):
    """
    The server thread of epoch (from _peripheral_sync_open()): wait,
    with neither the BQL nor the GIL, for the next access posted to
    dev's sync slot.  (seq, region, addr, size, is_write, data), or None
    once the slot is closed or reopened (another epoch).  RuntimeError on a
    thread that holds the BQL or inside a callback (the wait would hold
    up the accessor that posts).
    """
    _check_alive()
    if pyqemu_pp_in_callback():
        raise RuntimeError('_peripheral_sync_take() inside a Python '
                           'peripheral callback')
    if pyqemu_bql_locked():
        raise RuntimeError('_peripheral_sync_take() waits without the BQL')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef PyqemuSyncRequest req
    cdef c_bool ok
    with nogil:
        ok = pyqemu_peripheral_sync_take(d, epoch, &req)
    if not ok:
        return None
    return (req.seq, req.region, req.addr, req.size, bool(req.is_write),
            req.data)


def _peripheral_sync_complete(ObjectHandle dev not None, uint64_t seq,
                              uint32_t result, uint64_t data=0):
    """
    The server thread: complete request seq of dev's sync slot with the
    MemTxResult result and, for a read, data; wake its accessor.  False
    for a stale completion (the request was cancelled meanwhile).
    """
    _check_alive()
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef c_bool ok
    with nogil:
        ok = pyqemu_peripheral_sync_complete(d, seq, result, data)
    return bool(ok)


def _peripheral_sync_stats(ObjectHandle dev not None):
    """The counters of dev's sync slot (any thread)."""
    _check_alive()
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef PyqemuSyncStats st
    cdef c_bool ok
    with nogil:
        ok = pyqemu_peripheral_sync_stats(d, &st)
    if not ok:
        raise TypeError(f'{object_get_typename(dev)} is not a '
                        f'pyqemu-peripheral')
    return {'posted': st.posted, 'completed': st.completed,
            'failed': st.failed, 'refused': st.refused, 'stale': st.stale,
            'waiters': st.waiters, 'serving': bool(st.serving),
            'epoch': st.epoch}


def _without_bql(fn):
    """
    Run fn() on the machine's thread with the BQL released, and take it
    back after (U217): _ChildLink.finish() joins the link threads there,
    which may wait for the BQL in a port hand-off.  Needs the BQL, a VM
    that is not running and no callback on this thread; the BQL is
    retaken with the GIL released (lock order BQL, then GIL).  fn's
    result, or its exception.
    """
    _check_bql('_without_bql()')
    if pyqemu_pp_in_callback():
        raise RuntimeError('_without_bql() inside a Python peripheral '
                           'callback')
    if runstate.runstate_is_running():
        raise RuntimeError('_without_bql() needs a stopped VM')
    pyqemu_bql_unlock()
    try:
        return fn()
    finally:
        with nogil:
            pyqemu_bql_lock()


def _regblock_configure(ObjectHandle dev not None, name, uint64_t size,
                        int endianness, regs, prefix, hook_state=None):
    """
    Give the unrealized pyqemu-regblock dev its descriptor: one MMIO
    region name (a non-empty str) of size bytes, endianness 1 (big) or
    2 (little), the registers regs, each (name, offset, width, reset,
    ro, wo, w1c, cor), width in bits, optionally followed by flags (the
    PYQEMU_REG_* flags of a hooked register, U266; 0 without), and the
    log prefix prefix (a non-empty str: the device id)
    (pyqemu.regblock.RegBlockDescriptor), and hook_state, None or the
    canonical hook-state declaration of the block's hooks (a non-empty
    str, pyqemu.regblock.RegisterHooks.state_schema; U280, D41 C): it
    goes into the descriptor fingerprint and makes the block migrate the
    hooks' declared state through the binding.
    The device copies everything.  TypeError, ValueError or
    OverflowError for a bad argument; QEMUError if the device refuses.
    """
    _check_machine('_regblock_configure()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef PyqemuRegBlockSpec spec
    cdef PyqemuRegSpec *cregs
    cdef Error *err = NULL
    cdef Py_ssize_t i, n
    cdef bytes bname
    cdef bytes bprefix
    cdef bytes breg
    cdef bytes bstate = None
    if not isinstance(name, str) or not isinstance(prefix, str):
        raise TypeError('name and prefix must be str')
    if not name or not prefix:
        raise ValueError('name and prefix must not be empty')
    if hook_state is not None:
        if not isinstance(hook_state, str):
            raise TypeError('hook_state must be None or a str')
        if not hook_state or '\0' in hook_state:
            raise ValueError('hook_state must be a non-empty str without '
                             'NUL')
        bstate = hook_state.encode()
    bname = name.encode()
    bprefix = prefix.encode()
    # (no comprehension: Cython's coroutine code trips QEMU's -Wundef)
    checked = []
    names = []
    for reg in regs:
        reg = tuple(reg)
        if len(reg) not in (8, 9):
            raise ValueError('a register spec has 8 or 9 fields')
        if not isinstance(reg[0], str) or not reg[0]:
            raise ValueError('a register needs a name')
        checked.append(reg)
        names.append(reg[0].encode())
    n = len(checked)
    if n > 0x7fffffff:
        raise ValueError('too many registers')
    cregs = <PyqemuRegSpec *>PyMem_Malloc((n if n else 1) *
                                          sizeof(PyqemuRegSpec))
    if cregs == NULL:
        raise MemoryError()
    try:
        for i in range(n):
            reg = checked[i]
            # names keeps every encoded name alive past the call
            breg = names[i]
            cregs[i].name = breg
            cregs[i].offset = reg[1]
            cregs[i].width = reg[2]
            cregs[i].reset = reg[3]
            cregs[i].ro = reg[4]
            cregs[i].wo = reg[5]
            cregs[i].w1c = reg[6]
            cregs[i].cor = reg[7]
            cregs[i].flags = reg[8] if len(reg) == 9 else 0
        spec.name = bname
        spec.prefix = bprefix
        spec.size = size
        spec.endianness = endianness
        spec.nregs = n
        spec.regs = cregs
        spec.hook_state = NULL
        if bstate is not None:
            spec.hook_state = bstate
        if not pyqemu_regblock_configure(d, &spec, &err):
            _raise_error(err)
    finally:
        PyMem_Free(cregs)


def _regblock_stats(ObjectHandle dev not None):
    """
    The uncovered-access counts of the pyqemu-regblock dev: a dict with
    uncovered_reads and uncovered_writes (D3: warned, not faulted).
    """
    _check_bql('_regblock_stats()')
    cdef uint64_t reads = 0, writes = 0
    cdef Error *err = NULL
    if not pyqemu_regblock_stats(_get_device(dev), &reads, &writes, &err):
        _raise_error(err)
    return {'uncovered_reads': reads, 'uncovered_writes': writes}


def _regblock_peek(ObjectHandle dev not None, unsigned int index):
    """
    For tests: the stored value of register index (descriptor order) of
    the configured pyqemu-regblock dev, without a read side effect.
    """
    _check_bql('_regblock_peek()')
    cdef uint64_t value = 0
    cdef Error *err = NULL
    if not pyqemu_regblock_peek(_get_device(dev), index, &value, &err):
        _raise_error(err)
    return value


# --- Register hooks of the generic register block (U266, OC6-B) ----------
#
# The callback table of a hooked pyqemu-regblock (pyqemu-regblock.c):
# the device holds one reference to a _RegHookBinding, given by
# _regblock_bind_hooks() and dropped by _rh_release_cb() exactly once,
# from the device's unrealize, from _Construction.close() right before
# qemu_cleanup(), which neither unrealizes nor finalizes devices
# (pyqemu_regblock_close_all(), U274), or from the device's finalize.
# The binding holds the hook runner (pyqemu.regblock.RegisterHooks),
# whose access() runs one phase and returns (MemTxResult, value),
# whose reset() clears the hooks' state, and, for a block with a
# hook-state declaration (U280, D41 C), whose capture_state() returns
# the declared state as bytes and restore_state(bytes) restores it, all
# or nothing; the device calls those two from its migration save and
# load, with the BQL held, on the migration thread or the main loop.  A
# failure there becomes the migration's error (Error **), never an
# exception across C.  The boundary is the one of
# the Python peripherals above (D4, OC6-B): a trampoline is entered
# with the BQL held only (it checks again: without it,
# MEMTX_ACCESS_ERROR or no reset, without Python), takes the GIL
# ("with gil"; lock order BQL, GIL, on the same threads as the
# peripheral callbacks, so the same no-deadlock argument holds), marks
# the thread with pyqemu_pp_depth (pyqemu.board refuses every wrapper
# call from a hook), and catches BaseException in the method body, so
# no exception unwinds through C.  The release follows
# _pp_release_cb(): now on a thread that holds the GIL (the unrealize
# or the close of the thread that built the machine), otherwise a
# pending call; nothing once the interpreter is finalizing or QEMU was
# cleaned up (the binding is leaked).

cdef class _RegHookBinding:
    """
    The binding of a hook runner to its pyqemu-regblock device (private;
    pyqemu.board's Machine.add_register_block makes it).  .errors counts
    the phases whose runner call itself failed (raised, or returned a
    bad value: MEMTX_ERROR), .last_error describes the latest, the first
    is also written to stderr; a hook's own failure is recorded by the
    runner (RegisterHooks.failures).  A hook-state save or load whose
    runner call failed (U280) is not an access: it fails the migration
    with its message (Error **), is counted in .state_errors, not
    .errors, and also sets .last_error; it writes nothing to stderr
    (the migration reports it).
    .released is set when the device
    dropped its reference; the runner is then no longer called or held.
    A binding is weakly referenceable, so a test can see that the
    device's reference is dropped once without counting references.
    """
    cdef object _impl
    cdef readonly int errors
    cdef readonly int state_errors
    cdef readonly object last_error
    cdef readonly bint released
    cdef object __weakref__

    def __init__(self):
        raise TypeError('_RegHookBinding comes from _regblock_bind_hooks()')

    cdef uint32_t _access(self, unsigned phase,
                          PyqemuRegHookAccess *a) noexcept:
        try:
            if self._impl is None:
                raise RuntimeError('the register hooks were released')
            res, value = self._impl.access(phase, a.reg, a.offset, a.size,
                                           a.is_write, a.data, a.stored,
                                           a.value)
            # conversion inside the try: a bad value is MEMTX_ERROR
            if (isinstance(res, bool) or not isinstance(res, int) or
                    isinstance(value, bool) or not isinstance(value, int)):
                raise TypeError('the hook runner returned '
                                f'({type(res).__name__}, '
                                f'{type(value).__name__}), not two ints')
            if not 0 <= res <= 7:
                raise TypeError(f'the hook runner returned the result '
                                f'{res!r}, not a MemTxResult (0..7)')
            # only a valid result may change the phase's value
            a.value = <uint64_t>(value & _UINT64_MASK)
            return res
        except BaseException as e:
            return self._failed(e)

    cdef void _reset(self) noexcept:
        try:
            if self._impl is not None:
                self._impl.reset()
        except BaseException as e:
            self._failed(e)

    cdef c_bool _save_state(self, uint8_t **buf, size_t *n,
                            Error **errp) noexcept:
        """
        U280: the runner's capture_state() (bytes) into a g_malloc()ed
        buffer the device owns.  Any failure (an exception, a result that
        is not bytes) sets *errp and leaves *buf; nothing is raised.
        """
        cdef bytes data
        cdef size_t size
        cdef uint8_t *out
        try:
            if self._impl is None:
                raise RuntimeError('the register hooks were released')
            res = self._impl.capture_state()
            if type(res) is not bytes:
                raise TypeError(f'capture_state() returned '
                                f'{type(res).__name__}, not bytes')
            data = res
            size = len(data)
            out = <uint8_t *>g_malloc(size if size else 1)
            if size:
                memcpy(out, <const char *>data, size)
            buf[0] = out
            n[0] = size
            return True
        except BaseException as e:
            self._state_failed(e, errp)
        return False

    cdef c_bool _load_state(self, const uint8_t *buf, size_t n,
                            Error **errp) noexcept:
        """
        U280: the runner's restore_state() of the n bytes at buf (copied
        into a bytes object first; buf is the device's).  The runner
        restores all or nothing; any failure sets *errp, nothing raised.
        """
        try:
            if self._impl is None:
                raise RuntimeError('the register hooks were released')
            data = (<const char *>buf)[:n] if n else b''
            self._impl.restore_state(data)
            return True
        except BaseException as e:
            self._state_failed(e, errp)
        return False

    cdef void _state_failed(self, object exc, Error **errp) noexcept:
        """The message of a failed save/load into *errp (U280)."""
        cdef bytes msg = b'the hook runner failed'
        try:
            self.state_errors += 1
            self.last_error = f'{type(exc).__name__}: {exc}'
            msg = self.last_error.encode(errors='replace').replace(b'\0',
                                                                   b'?')
        except BaseException:
            pass
        pyqemu_board_error(errp, msg)

    cdef uint32_t _failed(self, object exc) noexcept:
        try:
            self.errors += 1
            self.last_error = f'{type(exc).__name__}: {exc}'
            if self.errors == 1:
                sys.stderr.write(f'pyqemu: register hooks: '
                                 f'{self.last_error} (MEMTX_ERROR; further '
                                 f'errors are counted only)\n')
        except BaseException:
            pass
        return MEMTX_ERROR


cdef uint32_t _rh_access_cb(void *opaque, unsigned phase,
                            PyqemuRegHookAccess *a) noexcept with gil:
    cdef uint32_t res
    if not main_loop.bql_locked():
        return MEMTX_ACCESS_ERROR
    pyqemu_pp_enter()
    res = (<_RegHookBinding>opaque)._access(phase, a)
    pyqemu_pp_leave()
    return res


cdef void _rh_reset_cb(void *opaque) noexcept with gil:
    if not main_loop.bql_locked():
        return
    pyqemu_pp_enter()
    (<_RegHookBinding>opaque)._reset()
    pyqemu_pp_leave()


cdef c_bool _rh_save_state_cb(void *opaque, uint8_t **buf, size_t *n,
                              Error **errp) noexcept with gil:
    cdef c_bool ok
    if not main_loop.bql_locked():
        pyqemu_board_error(errp, b'the hook state is saved with the BQL '
                                 b'held only')
        return False
    pyqemu_pp_enter()
    ok = (<_RegHookBinding>opaque)._save_state(buf, n, errp)
    pyqemu_pp_leave()
    return ok


cdef c_bool _rh_load_state_cb(void *opaque, const uint8_t *buf, size_t n,
                              Error **errp) noexcept with gil:
    cdef c_bool ok
    if not main_loop.bql_locked():
        pyqemu_board_error(errp, b'the hook state is loaded with the BQL '
                                 b'held only')
        return False
    pyqemu_pp_enter()
    ok = (<_RegHookBinding>opaque)._load_state(buf, n, errp)
    pyqemu_pp_leave()
    return ok


cdef void _rh_release_cb(void *opaque) noexcept nogil:
    """The device's drop of its binding reference, as _pp_release_cb()."""
    if _cleaned_up or not Py_IsInitialized() or pyqemu_py_finalizing():
        return
    if pyqemu_py_tstate() != NULL and PyGILState_Check():
        # "with gil" re-enters: this thread holds the GIL, no wait
        _rh_release_with_gil(opaque)
    else:
        Py_AddPendingCall(_rh_release_with_gil, opaque)


cdef int _rh_release_with_gil(void *opaque) noexcept with gil:
    """The drop itself, with the GIL; 0 (a pending call that succeeded)."""
    cdef _RegHookBinding b = <_RegHookBinding>opaque
    b.released = True
    b._impl = None
    Py_DECREF(b)
    return 0


# Immutable after the import: one table for every hooked block.
cdef PyqemuRegHookOps _rh_ops
_rh_ops.access = _rh_access_cb
_rh_ops.reset = _rh_reset_cb
_rh_ops.release = _rh_release_cb
_rh_ops.save_state = _rh_save_state_cb
_rh_ops.load_state = _rh_load_state_cb


def _regblock_bind_hooks(ObjectHandle dev not None, impl):
    """
    Bind the hook runner impl (pyqemu.regblock.RegisterHooks: access(
    phase, reg, offset, size, is_write, data, stored, value) -> (result,
    value), reset() and, for a block configured with hook_state,
    capture_state() and restore_state(data)) to the configured,
    unrealized pyqemu-regblock
    dev whose descriptor has a hooked register; the binding (a new
    _RegHookBinding).  TypeError for a bad impl; QEMUError if the device
    refuses.
    """
    _check_machine('_regblock_bind_hooks()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef _RegHookBinding binding
    cdef Error *err = NULL
    if not callable(getattr(impl, 'access', None)) or \
            not callable(getattr(impl, 'reset', None)):
        raise TypeError('impl needs access() and reset()')
    binding = _RegHookBinding.__new__(_RegHookBinding)
    binding._impl = impl
    binding.last_error = None
    # the device's reference, dropped by _rh_release_cb()
    Py_INCREF(binding)
    if not pyqemu_regblock_bind_hooks(d, &_rh_ops, <void *>binding, &err):
        binding._impl = None
        Py_DECREF(binding)
        _raise_error(err)
    return binding


def _regblock_hook_info(ObjectHandle dev not None):
    """
    For tests: the hook dispatch state of the pyqemu-regblock dev, a dict
    with hooked_regs (registers whose RegisterAccessInfo has a callback),
    hook_ops (False: the plain read/write ops of the no-hook fast path)
    and hook_calls (the hook phases called).
    """
    _check_bql('_regblock_hook_info()')
    cdef unsigned hooked = 0
    cdef c_bool ops = False
    cdef uint64_t calls = 0
    cdef Error *err = NULL
    if not pyqemu_regblock_hook_info(_get_device(dev), &hooked, &ops,
                                     &calls, &err):
        _raise_error(err)
    return {'hooked_regs': hooked, 'hook_ops': bool(ops),
            'hook_calls': calls}


def _regblock_close_all():
    """
    For tests: pyqemu_regblock_close_all(), the release that
    _Construction.close() runs right before qemu_cleanup(), here on a
    machine that stays usable, so the state it leaves can be observed
    (a hooked access is MEMTX_ACCESS_ERROR, a reset calls no hook).
    The number of bindings released; a later close() releases none of
    them again.  Not from a Python callback.
    """
    _check_machine('_regblock_close_all()')
    if pyqemu_pp_in_callback():
        raise RuntimeError('_regblock_close_all() from a Python callback')
    return pyqemu_regblock_close_all()


def _in_peripheral_callback():
    """
    Whether a Python peripheral callback (realize, reset, read, write,
    unrealize, a link_event/done callback of U217, or a gpio_input of
    U300) runs on this
    thread: pyqemu.board then refuses every wrapper call with
    RuntimeError before it reaches C (U29), and a PeripheralHandle
    records a link event for the trampoline to stamp instead of reading
    the clock (U217).  A thread-local read of this extension, not a
    QEMU call: needs neither the BQL nor a machine.
    """
    return pyqemu_pp_in_callback() != 0


# --- The pyqemu-board construction driver (U16, private) ------------------
#
# The machine construction of D20 (M1) and high-level-api.md section 5.
# It is private: the public Machine (U17) wraps it.

import os
import sys

_PHASE_NAMES = ('no-machine', 'machine-created', 'accel-created',
                'late-backends-created', 'machine-initialized',
                'machine-ready')


def _machine_phase():
    """The name of the process's machine init phase (hw/core/qdev.h)."""
    cdef int i
    for i in range(qdev.PHASE_MACHINE_READY, qdev.PHASE_NO_MACHINE, -1):
        if qdev.phase_check(<qdev.MachineInitPhase>i):
            return _PHASE_NAMES[i]
    return _PHASE_NAMES[0]


# _Construction states
cdef enum:
    _NEW            # arguments validated, nothing initialized
    _INITIALIZING   # qemu_init() and the hook registration
    _BUILDING       # qemu_exit_preconfig(): machine init and creation
    _HOOK           # inside the hook: the build callable runs
    _BUILT          # the machine is ready
    _FAILED         # the hook or a step after qemu_init() failed
    _CLOSED         # qemu_cleanup() ran, or nothing was initialized

_STATE_NAMES = ('new', 'initializing', 'building', 'hook', 'built',
                'failed', 'closed')


cdef bytes _HOOK_RAISED = b'the pyqemu-board construction hook raised'
cdef bytes _HOOK_FAILED = b'the pyqemu-board construction hook failed:'
cdef bytes _HOOK_POISONED = (b'the pyqemu-board construction failed '
                             b'inside the hook:')


cdef bytes _hook_message(bytes prefix, object e):
    try:
        return (f'{prefix.decode()} {type(e).__name__}: '
                f'{e}').encode(errors='replace')
    except BaseException:
        return prefix


cdef c_bool _board_hook(MachineState *ms, void *opaque,
                        Error **errp) noexcept with gil:
    """
    The trampoline that the pyqemu-board init calls, with the BQL held
    and from the thread that holds the GIL (construct()), so "with gil"
    re-enters.  No Python exception leaves it (_Construction._hook).
    The body is a method: Cython's code for a try statement in a
    "with gil" function shadows a local (-Wshadow).
    """
    return (<_Construction>opaque)._hook(errp)


cdef class _Construction:
    """
    The construction of this process's pyqemu-board machine (private;
    U17 wraps it).  The phases of high-level-api.md section 5:

    - P1, _Construction(build, datadir, args=(), preconfig=None):
      validate the arguments and build the fixed argv: -M pyqemu-board
      -preconfig -S -nodefaults -display none -L <datadir>, then args.
      args are appended as given: qemu_init() exits the process on an
      option error, so the caller (pyqemu.board) builds them from
      validated values only.
    - P2, construct(): qemu_init() is called with the GIL held and
      takes the BQL; it returns at -preconfig with the BQL kept (stock
      main() releases it), so the hook and the calls after construct()
      run with both held.  The GIL is never released while the BQL is
      held here, so no thread waits for one while holding the other.
    - P3: preconfig(self), if given, runs first, in the -preconfig
      phase with the BQL held (machine properties are set there); if it
      raises, construct() re-raises and the construction has failed.
      Then the hook is registered on the machine instance; the instance
      holds this object as a borrowed opaque pointer until its init.
    - P4: qemu_exit_preconfig() (the body of the x-exit-preconfig QMP
      command, which returns its failure instead of exiting, D29)
      initializes the machine; its init calls build(self) once, with
      the BQL and the GIL held, in phase late-backends-created; then
      creation finishes (machine-ready, initial reset; the VM stays
      stopped, -S).  A failure there, such as overlapping ROM regions
      (D28), raises QEMUError.
    - P5: the hook's error is taken; a failure raises ConstructionError
      from the build's exception.  A build that returns while a device
      it parented with _add_child() is still unrealized fails too: the
      device is unparented (QEMU aborts at machine-ready on an
      unrealized device in the tree) and the cause is a RuntimeError.
      The machine is then partial and the process cannot host another
      one (Q4=F2).  After any failure past qemu_init(), run() and the
      machine, bus and device resets raise RuntimeError: the machine may
      be machine-ready but half-built.
    - P8, close(): release the construction's references, retire every
      Python peripheral in the QOM tree (its unrealize(), then the
      release of its binding; U229) and call qemu_cleanup() once.
      QEMU cannot destroy a machine; the process cannot construct
      another one after it.

    One machine per process: construct() raises RuntimeError once a
    machine exists (QEMU's phase, no new global).  qemu_init() exits the
    process on an option error, which the fixed, validated argv avoids.
    QEMU installs signal handlers and an atexit handler; the argv
    strings are never freed, because QEMU keeps pointers into them
    (error_init() keeps argv[0]).

    build is called with this object.  Inside the hook, .machine gives
    a handle on the machine, and _add_child() parents a device under it
    so that a failure unparents it again (the device wrappers of U18
    use this path); _forget_child() drops the construction's reference
    on a device the caller unparented again (a failed attach, a
    destroyed device).  The arguments are set once: a second __init__()
    raises RuntimeError.

    Known limit: qemu_exit_preconfig() still exits the process on some
    failures (machine_run_board_init() and the -device path with
    error_fatal); the fixed argv avoids the option-driven ones.
    Overlapping ROM regions (D28) and a confidential guest that is not
    ready are returned.  The stock x-exit-preconfig QMP command stays
    fatal on a failure after machine creation started, while a call
    after initialization returns a plain QMP error.
    """
    cdef object _build
    cdef list _argv
    cdef int _state
    # borrowed: QEMU never frees the machine
    cdef MachineState *_ms
    cdef ObjectHandle _machine
    # (name, ObjectHandle) of the devices this construction parented,
    # each handle its own reference
    cdef list _parented
    cdef object _exc
    cdef bint _configured
    cdef object _preconfig
    cdef object _poison_exc
    cdef readonly unsigned _peripherals_closed
    cdef readonly unsigned _regblocks_closed

    def __cinit__(self):
        self._build = None
        self._argv = []
        self._state = _NEW
        self._ms = NULL
        self._machine = None
        self._parented = []
        self._exc = None
        self._configured = False
        self._preconfig = None
        self._poison_exc = None

    def __init__(self, build, str datadir, *, str argv0=None, args=(),
                 preconfig=None):
        if self._configured:
            raise RuntimeError('a _Construction is configured once')
        if not callable(build):
            raise TypeError('build must be callable')
        if preconfig is not None and not callable(preconfig):
            raise TypeError('preconfig must be callable')
        if not os.path.isdir(datadir):
            raise ValueError(f'datadir {datadir!r} is not a directory')
        args = list(args)
        for a in args:
            # (no generator expression: Cython's coroutine code trips
            # QEMU's -Wundef)
            if not isinstance(a, str):
                raise TypeError('args must be strings')
        if argv0 is None:
            argv0 = sys.executable or 'python3'
        self._build = build
        self._preconfig = preconfig
        self._argv = [argv0, '-M', 'pyqemu-board', '-preconfig', '-S',
                      '-nodefaults', '-display', 'none',
                      '-L', os.path.abspath(datadir)] + args
        self._configured = True

    @property
    def argv(self):
        """The argv of qemu_init(), a copy."""
        return list(self._argv)

    @property
    def state(self):
        return _STATE_NAMES[self._state]

    @property
    def machine(self):
        """
        A new handle on the machine, with its own reference (release it
        with object_unref()), or None before qemu_init() and after
        close().
        """
        if self._machine is None or self._state == _CLOSED:
            return None
        return object_ref(self._machine)

    @property
    def exception(self):
        """The exception of the build callable, or None."""
        return self._exc

    def construct(self):
        """P2-P5: initialize QEMU and construct the machine, or raise."""
        cdef Error *err = NULL
        cdef char **argv
        cdef int argc, i
        cdef bytes arg
        if not self._configured:
            raise RuntimeError('the _Construction has no arguments')
        if self._state != _NEW:
            raise RuntimeError(f'construct() runs once; the construction '
                               f'is {self.state}')
        _check_alive()
        if (qdev.phase_check(qdev.PHASE_MACHINE_CREATED) or
                main_loop.bql_locked()):
            raise RuntimeError('a machine already exists in this process; '
                               'start each machine in a process of its own')
        args = [os.fsencode(a) for a in self._argv]
        argc = len(args)
        # never freed: QEMU keeps pointers into the argv
        argv = <char **>g_malloc0((argc + 1) * sizeof(char *))
        for i in range(argc):
            arg = args[i]
            argv[i] = g_strdup(arg)

        self._state = _INITIALIZING
        qemu_init(argc, argv)
        self._ms = pyqemu_board_current(&err)
        if self._ms == NULL:
            self._fail()
            _raise_error(err)
        self._machine = _acquire(self._ms)
        if self._preconfig is not None:
            try:
                self._preconfig(self)
            except BaseException:
                self._fail()
                raise
        if not pyqemu_board_set_hook(self._ms, _board_hook, <void *>self,
                                     &err):
            self._fail()
            _raise_error(err)

        self._state = _BUILDING
        if not qemu_exit_preconfig(&err):
            self._fail()
            _raise_error(err)
        if not pyqemu_board_take_error(self._ms, &err):
            self._fail()
            try:
                msg = error_get_pretty(err).decode(errors='replace')
            finally:
                error_free(err)
            raise ConstructionError(msg) from self._exc
        self._state = _BUILT

    cdef void _fail(self):
        """A failure after qemu_init(): the machine is never used again."""
        global _construction_failed
        self._state = _FAILED
        _construction_failed = True

    def close(self):
        """
        P8: release the construction's references, then qemu_cleanup()
        once.  Idempotent; not allowed inside the construction.
        """
        if self._state == _CLOSED:
            return
        if self._state in (_INITIALIZING, _BUILDING, _HOOK):
            raise RuntimeError('close() inside the construction')
        if self._state == _NEW:
            self._state = _CLOSED
            return
        global _cleaned_up
        _check_bql('close()')
        for _, h in reversed(self._parented):
            if not h.released:
                object_unref(h)
        self._parented = []
        if self._machine is not None and not self._machine.released:
            object_unref(self._machine)
        self._state = _CLOSED
        # U229: qemu_cleanup() neither unrealizes nor finalizes devices;
        # retire the Python peripherals (their unrealize(), then the
        # release of the binding) while Python may still be called
        self._peripherals_closed = pyqemu_peripheral_close_all()
        # U274: and release the hook binding of every hooked register
        # block (its runner and the hook callables) the same way
        self._regblocks_closed = pyqemu_regblock_close_all()
        # the post-cleanup guard: every handle still held is leaked
        _cleaned_up = True
        qemu_cleanup(0)

    def _add_child(self, str name, ObjectHandle dev not None,
                   ObjectHandle parent=None):
        """
        Parent the unrealized device dev under the machine as name,
        inside the hook only.  The construction takes its own reference;
        if the hook fails, dev is unparented again unless realized.
        With parent (D91: a CPU under its cpu-cluster), dev is parented
        under parent instead, which must be an unrealized device this
        construction parented itself, so the failure path reaches both.
        """
        cdef qom.Error *err = NULL
        cdef qom.Object *child
        cdef qom.Object *owner = <qom.Object *>self._ms
        cdef ObjectHandle h
        if self._state != _HOOK:
            raise RuntimeError('_add_child() runs inside the construction '
                               'hook only')
        if parent is not None:
            owner = <qom.Object *>_get_device(parent)
            if (<qdev.DeviceState *>owner).realized:
                raise ValueError(f'{object_get_typename(parent)} is '
                                 f'realized')
            for entry in self._parented:
                h = entry[1]
                if h._obj == owner:
                    break
            else:
                raise ValueError(f'{object_get_typename(parent)} was not '
                                 f'parented by this construction')
        child = <qom.Object *>_get_device(dev)
        if child.parent != NULL:
            raise ValueError(f'{object_get_typename(dev)} already has a '
                             f'parent')
        if (<qdev.DeviceState *>child).realized:
            raise ValueError(f'{object_get_typename(dev)} is realized')
        bname = name.encode()
        # tracked before it is parented, so that the failure path of
        # the hook always sees every device parented here
        h = _acquire(child)
        entry = (name, h)
        self._parented.append(entry)
        if qom.object_property_try_add_child(owner, bname,
                                             child, &err) == NULL:
            self._parented.remove(entry)
            object_unref(h)
            _raise_error(err)

    def _forget_child(self, ObjectHandle dev not None):
        """
        Drop the construction's reference on dev, which _add_child()
        parented and the caller has unparented again (a failed attach,
        a destroyed device), inside the hook only; whether dev was
        tracked.  ValueError if dev still has a parent.
        """
        cdef qom.Object *o = _get(dev)
        cdef ObjectHandle h
        if self._state != _HOOK:
            raise RuntimeError('_forget_child() runs inside the construction '
                               'hook only')
        if o.parent != NULL:
            raise ValueError(f'{object_get_typename(dev)} still has a parent')
        for entry in list(self._parented):
            h = entry[1]
            if h._obj == o:
                self._parented.remove(entry)
                object_unref(h)
                return True
        return False

    def _poison(self, exc):
        """
        Inside the hook only: mark the construction failed by exc (a
        component that could not be instantiated, D26), whatever build
        does afterwards.  The first poison is kept; construct() raises
        ConstructionError from it.
        """
        if self._state != _HOOK:
            raise RuntimeError('_poison() runs inside the construction '
                               'hook only')
        if not isinstance(exc, BaseException):
            raise TypeError('exc must be an exception')
        if self._poison_exc is None:
            self._poison_exc = exc

    @property
    def poisoned(self):
        """Whether a component failed inside the hook (D26)."""
        return self._poison_exc is not None

    cdef c_bool _hook(self, Error **errp) noexcept:
        """
        The hook's body: run build(self).  A failure of the build
        callable (any BaseException), a poison (_poison(), D26), or a
        build that returns with a device it parented still unrealized,
        is saved on the construction, every unrealized device it
        parented is unparented (an unrealized device left in the tree
        aborts at machine-ready, hw/core/qdev.c), and *errp is set.
        """
        cdef bytes msg = _HOOK_RAISED
        try:
            msg = self._hook_build()
        except BaseException:
            msg = _HOOK_RAISED
        if self._poison_exc is not None:
            # D26: the instantiation failure is the cause, even if build
            # caught it, returned or raised something else later
            self._exc = self._poison_exc
            try:
                msg = _hook_message(_HOOK_POISONED, self._exc)
            except BaseException:
                msg = _HOOK_POISONED
        if msg is None:
            try:
                msg = self._hook_check()
            except BaseException:
                msg = _HOOK_FAILED
        if msg is None:
            return True
        try:
            self._unparent_unrealized()
        except BaseException:
            pass
        pyqemu_board_error(errp, msg)
        return False

    cdef bytes _hook_build(self):
        """None if build(self) returned, else the error message."""
        try:
            self._run_build()
            return None
        except BaseException as e:
            self._exc = e
        return _hook_message(_HOOK_RAISED, self._exc)

    cdef bytes _hook_check(self):
        """
        None if build(self) left no device it parented unrealized, else
        the error message.  A separate method: Cython's code for more
        than a try statement here shadows a local (-Wshadow).
        """
        unrealized = self._unrealized()
        if unrealized:
            self._exc = RuntimeError(
                f'build returned with unrealized devices in the QOM tree: '
                f'{", ".join(unrealized)}')
            return _hook_message(_HOOK_FAILED, self._exc)
        return None

    cdef list _unrealized(self):
        """The names of the parented devices that are not realized."""
        cdef ObjectHandle h
        cdef qom.Object *o
        names = []
        for name, h in self._parented:
            o = h._obj
            if (o != NULL and o.parent != NULL and
                    not (<qdev.DeviceState *>o).realized):
                typename = qom.object_get_typename(o).decode()
                names.append(f'{name} ({typename})')
        return names

    cdef int _run_build(self) except -1:
        self._state = _HOOK
        try:
            self._build(self)
        finally:
            self._state = _BUILDING
        return 0

    cdef int _unparent_unrealized(self) except -1:
        cdef ObjectHandle h
        cdef qom.Object *o
        for _, h in self._parented:
            o = h._obj
            if (o != NULL and o.parent != NULL and
                    not (<qdev.DeviceState *>o).realized):
                qom.object_unparent(o)
        return 0
