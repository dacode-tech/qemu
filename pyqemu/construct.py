# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.construct: build a machine from a Python machine IR (U24).

The construction layer of
.agents/knowledge/patterns/machine-definition-schema.md (sections 1.2,
2, 4 and 5.1): the normalized `pyqemu.ir.MachineIR` is resolved through
an alias table, its overrides are applied (`pyqemu.overrides`), the
result is validated in pure Python before QEMU is touched, and the
validated plan is lowered through the high-level API of `pyqemu.board`
inside the ``build(m)`` construction hook (the M1 hook).  Runtime stays
C, except Python peripherals and the OC6-B register hooks (D18).

Two halves:

- `prepare` (pure Python, no extension, no QEMU) returns a frozen
  `ConstructionPlan`: alias resolution, `apply_overrides` in tuple
  order with its `MergeReport`, `validate_machine`, `validate_hooks`,
  the register-block descriptors of the ``svd_stub`` devices with their
  diagnostics, the Python peripheral classes' regions, and the
  construction order.  It runs in a coordinator before a spawn as well
  as in the machine's process.
- `construct_from_ir` (inside ``build(m)``) lowers a plan, or a
  `MachineIR` it prepares first, and returns a `Construction`: the
  wrappers it made, keyed by IR id, and the diagnostics.  `IRBuilder`
  is a ready ``build`` callable for `pyqemu.board.Machine.local`.

Errors are the `pyqemu.ir` taxonomy (section 2.7), raised before QEMU
is touched wherever the IR alone decides; inside ``build(m)`` any of
them becomes the high-level API's ``ConstructionError``.  Warnings are
`pyqemu.ir.Diagnostic` values; they never fail the construction.  In
particular the ``REG-UNMODELLED`` and ``REG-HOOK-UNBOUND`` warnings of
`pyqemu.regblock.RegBlockDescriptor.diagnostics` stay warnings
(``qemu:D42``, D3: the fallback warns, it does not fail the build):
`ConstructionPlan.diagnostics` and
`Construction.diagnostics` carry them, and `construct_from_ir` writes
each one to ``warn`` (stderr by default) once.

Validation (`validate_machine`, the U24/U285 rules)
---------------------------------------------------

The final IR (overrides applied: ``MachineIR.overrides`` must be empty)
is checked as a whole, so references from elements no override touched
and the dangling references a delete or a rename left are caught here:

- names: ``MachineIR.name``, device, memory and clock ids are QOM-safe
  (``[A-Za-z0-9_.-]+``), every other id a non-empty string; no element
  id anywhere holds ``#`` (devices, registers and their cluster path,
  fields, register blocks, hooks, memory, views, shared memory, buses,
  clocks, controllers, IRQ links), all `SchemaError`, and an IRQ link
  without an id is
  `SchemaError`: ``qemu:D42`` makes every element addressable.
- duplicates (`DuplicateNameError`): an id twice in one section, a
  device id that is also a memory id (``alias_of`` would be ambiguous)
  or that reads as a machine override target ``SECTION.ID`` of another
  element (``qemu:D38``), the ``/machine`` children (device ids other
  than a CPU's, clock ids and the firmware loaders ``firmware.N``), MMIO
  region indices of one device, register and field names, IRQ input and
  output names of one device, port names.
- references (`UnknownReferenceError`): memory ``container`` (a
  container memory node or a view) and ``alias_of`` (a memory node, a
  shared memory id or a device), a derived clock's ``source``, a bus
  ``provider``, a controller ``device``, a device ``bus``, ``clock_in``
  (a clock node, or an enabled device and its output),
  ``mmio.container`` (a container memory node or a view), IRQ link
  devices and named lines, firmware ``cpu`` and ``view``, device
  ``links`` targets (view, memory/shared memory id, enabled device or
  CAN bus),
  and boot ``entry_cpu``/image ``cpu``/image ``view``.  A disabled
  device is not built, so a reference to it does not resolve either.
- memory (`SchemaError`): kinds, ranges without a 64-bit wrap, int32
  priorities, ``owner`` None (v0), ``alias_of`` iff ``alias``, a RAM/ROM
  ``base`` that is a multiple of pyqemu's 4 KiB ``_REGION_ALIGN`` (the
  offset in its container; not the target page size) with any positive
  ``size`` (QEMU rounds the RAMBlock up to max(host page,
  TARGET_PAGE_SIZE), the region keeps ``size``), a ``container`` of kind
  ``container`` (a view has no upper chain or fit check), no
  containment cycle, the fit in the container, an alias of itself, an
  ``alias_of``
  cycle, an alias window inside its target (for a device target, its
  MMIO region 0 mapping, whose size is the IR's or the one `prepare`
  resolves; an unknown size is refused there), any cycle of the
  render graph (container to content, alias to target) such as an
  alias that reaches its own container through other aliases,
  ``read_only`` only where the target is ROM; an alias of shared memory
  fits its ``size`` and is not ``read_only``.  Views are validated by
  ``base`` (``"system"`` or None) and int32 ``base_priority``;
  ``SharedRAM`` by id and size (multiple of 4096); ``BootSpec``/
  ``DirectBoot`` by mode, direct presence, entry CPU and types.
- CAN buses (D77 O12, `SchemaError`): an id that is a QOM object id
  (``Machine.add_can_bus``), a host that is None or a ``socketcan``
  `pyqemu.ir.CanHostSpec` with a valid interface name, and one bus per
  host interface.
- network backends (D92 Q7, `SchemaError`): each `pyqemu.ir.NetdevSpec`
  as `pyqemu.ir.netdev_problem` checks it (a QEMU id, a known kind,
  its QAPI members; ``user`` only with ``slirp``).
- buses: a provided bus names its ``local_name`` (the provider's child
  bus, ``dev.bus(local_name)``); the schema defines no default.
- overlaps (`AddressOverlapError`): two mappings (memory nodes and the
  devices' MMIO mappings whose size is known) in one container that
  overlap at equal priority.
- clocks (`SchemaError`): a source's ``0 <= hz <= 2**32 - 1`` and no
  ``source``, a derived clock's ``source`` and no ``hz``,
  ``0 <= period_mul``, ``0 < period_div``, both 32-bit, no cycle.
- devices: ``impl`` set (an unresolved node is `SchemaError`; resolve it
  through the alias table), ``qom`` with ``qom_type``, ``python`` with
  ``python``, ``svd_stub`` with ``registers`` naming the node, at least
  one and at most 512 enabled CPU nodes (the ``pyqemu-board`` limit;
  D67: the CPU count is the number of enabled ``role="cpu"`` nodes,
  plus one per enabled CPU-creating ``qom`` node, U506: an ``armv7m``,
  which is not ``role="cpu"`` and needs its ``cpu-type`` str prop, its
  ``memory`` link and its ``cpuclk`` input clock);
  scalar ``props`` (none on a
  ``python``, ``svd_stub`` or ``unimp`` node: their QOM properties are
  the lowering's), a ``bus_address`` that the device's bus can lower
  (below), a ``clock_out`` mapping names to names (``qemu:D42``: local
  output name to QOM output clock name); the ports each implementation
  has: a ``python`` node has no ``irq_in`` and its clock ports
  (``qemu:U393``) name its class's ``CLOCK_INPUTS``/``CLOCK_OUTPUTS``
  (``clock_out`` local name to output name; a ``ClockRef`` may name a
  ``python`` device's output as a ``qom`` one's), its
  ``irq_out`` (``qemu:D45``) names sysbus IRQ outputs by an int line in
  ``0 .. MAX_IRQ_OUTPUTS - 1`` (a named or ``NAME[N]`` line is
  `SchemaError`), ``svd_stub`` and ``unimp`` have no clock or IRQ port,
  a CPU no MMIO; a ``unimp`` node one MMIO
  mapping of region 0 with a size, an ``svd_stub`` node at most one.
- bus addresses (``qemu:D43``, `SchemaError`): ``bus_address`` is an
  int (not a bool) in ``0 .. 0xffff_ffff`` and needs a ``bus`` that is
  not a ``sysbus`` (a sysbus device is placed by its ``mmio``) and whose
  ``kind`` has a QOM property convention in ``_BUS_ADDRESS``: ``i2c``
  and ``i2c-bus`` (QEMU's ``TYPE_I2C_BUS``) set the ``address``
  property of ``TYPE_I2C_SLAVE`` (``uint8``), ``ssi``, ``SSI``
  (``TYPE_SSI_BUS``) and ``spi`` the ``cs`` property of
  ``TYPE_SSI_PERIPHERAL`` (``uint8``, the chip select).  Any other bus
  kind is refused, as is a value above the property's range and a
  ``props`` entry that sets the same property.  Only ``qom`` devices
  sit on a non-sysbus bus, so only they have a ``bus_address``.
- registers: the normal form (`NormalizeError` for ``dim`` or
  ``derived_from`` left), `RegisterSchemaError` for widths, offsets,
  reset values and field ranges, `RegisterConflictError` for
  overlapping registers or fields.
- IRQ links: devices that have the line kind (an IRQ source is a QOM
  device or, with kind ``irq`` only, a Python peripheral (``qemu:D45``;
  a ``gpio`` source on one is `SchemaError`); a CPU source is
  ``kind="gpio"`` only, its line an int or ``NAME[N]`` checked at build
  time; a target is a QOM device or a CPU); a numbered line must be a
  line the device declares in ``irq_out`` (source) or ``irq_in``
  (target), or below a controller's ``num_lines``: an undeclared line
  is out of range, `SchemaError` (the IR knows no other range).  A named
  line is a declared ``irq_out``/``irq_in`` name, a controller
  ``line_names`` entry, or a declared ``NAME[N]`` GPIO line value, else
  `UnknownReferenceError`; one link per output line (`SchemaError`).
  A declared ``irq_out`` that no link uses is an ``IRQ-UNCONNECTED``
  warning.
- Python peripheral classes (`prepare` with ``check_classes``, and
  again when ``build`` lowers the node): ``REGIONS`` against ``mmio``,
  and every declared ``irq_out`` line below the class's ``IRQ_OUTPUTS``
  (``qemu:D45``), `SchemaError`.
- firmware: an existing file, ``elf`` (ELF magic, and an ``EI_CLASS``
  and ``e_machine`` the target runs, per ``_ELF_TARGETS``; a target
  that table does not list accepts no ELF image, fail-closed; no
  ``load_address``; ``offset`` 0; ``load_address_offset`` >= 0)
  or ``raw`` (``load_address`` set, ``offset`` < file size, the loaded
  range inside one RAM or ROM leaf of the target flatview or an alias
  of one, ``load_address_offset`` 0), ``cpu`` an enabled CPU, ``view``
  a view id (D68).  The flatview model renders leaves in priority order
  with transparent containers/aliases (chained aliases accumulate their
  offsets), the view base alias at its priority and device MMIO leaves;
  a range straddling leaves or covered by a non-RAM leaf is
  `SchemaError`.  `prepare` re-checks raw ranges after Python peripheral
  and `svd_stub` sizes are resolved; a `qom` MMIO size omitted from the
  IR stays skipped.  A raw image with a
  ``cpu`` at address 0 is `SchemaError` (the ``loader`` device that
  sets the PC cannot express it; leave ``cpu`` None when the CPU resets
  there).
- machine ``props``: names of `pyqemu.board.WRITABLE_PROPS` (D27) with
  their type, `SchemaError`.  They are set before the hook:
  `ConstructionPlan.machine_props` is the ``props=`` of
  `Machine.local`/``spawn``; `construct_from_ir` checks that they hold.
  `ConstructionPlan.cpus` is the number of enabled ``role="cpu"``
  nodes and CPU-creating nodes (``armv7m``, U506), passed as
  ``cpus=plan.cpus`` (D67); `Construction.build`
  refuses a machine whose configured CPU count differs.

Overrides keep the ``qemu:D42`` error split of `pyqemu.overrides`: a
bad target, op or allowlist key, and a bad value of an OC8 device,
register or field merge key, is `OverrideError`; a bad value of a
``qemu:D38`` target (machine elements, a device's ``clock_out``,
``bus``, ``bus_address``) is `SchemaError`.  Whatever the overrides
leave is then validated here.

Lowering (`construct_from_ir`)
------------------------------

In this order, inside ``build(m)``:

1. the construction hooks' callables are imported; schema-only inputs
   that cannot be lowered yet raise `NotImplementedError` before QEMU
   is touched (a ``firmware`` boot, a direct boot with ``images`` or on
   a target without a direct-boot layout, a firmware ``view``/non-zero
   offset, a view ``base_priority`` other than -1); each
   ``shared_memory`` entry must have been handed to this instance
   (``Machine.shared_memory``, from ``Machine.spawn(shared_memory=)``)
   with a window at least its size and a host-page multiple size, else
   `SchemaError` (D70); one window per memfd and instance (windows are
   handed by name);
2. clocks: a source is ``m.clock(id, hz)``; a derived clock is a
   machine clock driven by its source with ``clock_set_mul_div`` on it,
   as ``stm32f405-soc``'s ``refclk``: QEMU applies the multiplier and
   divider to the *period* of the clock's children (period * mul /
   div), so every input connected to it runs at ``source_hz *
   period_div / period_mul``, while the derived clock object itself
   (``Construction.clocks[id].hz``) reports its source's frequency,
   exactly as the C board's ``refclk`` does;
3. views (``m.add_view``), before memory because memory nodes and MMIO
   mappings may name a view as their container; then each CAN bus
   (``m.add_can_bus(id)``, D77 O12) with its host bridge
   (``m.add_can_host``), which a device's ``LinkRef(can_bus=id)`` link
   (a CAN controller's ``canbus``) names (``Construction.can_buses``
   and ``can_hosts``, by bus id); then each network backend
   (``m.add_netdev(id, kind, **options)``, D92 Q7), in IR order, which
   a NIC's ``netdev`` property names (``Construction.netdevs``); then
   each
   ``shared_memory`` entry as an unmapped shared RAM backing
   (``m.add_shared_ram(id, None, size, fd=grant)``), which the memory
   nodes with ``alias_of`` its id show as this instance's windows;
4. memory other than aliases, containers before their contents:
   ``add_ram``/``add_rom``/``add_container`` with ``container=`` the
   region built for that node or the view (``_container`` resolves
   both) and ``priority``: 0 is passed as None (an overlap is refused)
   unless the plan found the mapping overlapping another one, then
   explicitly;
5. aliases whose target is already built (memory-node ancestry) are
   created before devices, so a device link may name one; devices then
   follow in dependency order (``plan.devices``): a CPU is a
   ``role="cpu"`` node in this same order, not a separate pass, and a
   clock output's, a link target's (a device, or the device an alias
   chain ends at), or a bus provider's device comes first.  A device
   linking to an alias of another device's MMIO region builds that
   alias on demand once its target device exists.  Each device is built
   after its construction hooks (below): ``qom`` as
   ``Device(qom_type, **props)`` (or the device a hook constructed),
   its ``clock_in`` connected, its ``links`` resolved and passed to
   ``Device``/``add_cpu`` before realize, its ``bus_address`` set as
   the bus kind's property (``Device.props``, which checks that the
   device has it and that the value is in its range, before realize: no
   ``error_abort``), attached as ``/machine/<id>`` on its bus (a
   provided bus is ``provider.bus(local_name)``), ``clock_out`` resolved
   with ``dev.clock_out(name)``; a CPU is ``m.add_cpu(qom_type,
   **props)``; a CPU-creating ``armv7m`` node (U506) is a ``qom`` device
   as above (its ``memory`` link and ``cpuclk`` set before its realize,
   its NVIC inputs the unnamed GPIO lines an `InterruptController` on it
   numbers), and once realized its child CPU is adopted
   (``Machine._adopt_cpu``: counted towards ``cpus=``, registered with
   the system reset, which ``armv7m`` leaves to the board) as
   ``Construction.cpus[id]``; ``python`` as an instance of
   ``python.class_ref`` (its declared ``irq_out`` lines checked against
   the class's ``IRQ_OUTPUTS`` first) with ``python.init`` through
   ``m.add_peripheral``, its ``clock_in`` connected before its
   realize (``clocks=``, U393); ``svd_stub`` through ``m.add_register_block``
   with the plan's descriptor; ``unimp`` as an ``unimplemented-device``
   through the error-returning ``Device``/``attach`` wrapper (never
   ``create_unimplemented_device``'s ``error_fatal``); then the MMIO
   mappings, a declared ``size`` checked against the region and
   ``container=`` resolved from the memory region or view;
6. the remaining aliases (those of a device's MMIO region 0);
7. IRQ links: an ``irq`` source line is a sysbus IRQ output
   (``Device.irq_out[n]``, a Python peripheral's ``IRQ_OUTPUTS`` too), a
   ``gpio`` one a qdev GPIO output (unnamed, or ``NAME[N]``); a CPU
   source is a gpio line; the target is the device's (or CPU's) input
   GPIO line;
8. firmware: an ``elf`` image through QEMU's ``loader`` device (loaded
   into its ROM blobs, reloaded at every reset; with ``cpu`` the PC is
   set to the entry at every reset); a ``raw`` image written once with
   ``Memory.write_rom`` at construction, *not* restored by a reset
   (unlike the ELF path's ROM blobs: a guest that changed RAM keeps its
   change), and, with ``cpu``, a ``loader`` device that sets the PC to
   ``load_address`` at every reset;
9. a direct boot (D69; no ``arm_load_kernel``), planned by `prepare`
   as a `DirectBootPlan`, which reads the kernel, initrd and DTB
   files there: the images go to the largest ``ram`` node of
   the system memory (a view's RAM is not taken), each range checked
   to resolve to one RAM leaf of the system flatview, placed as
   hw/arm/boot.c places an AArch32 Linux (``_DIRECT_TARGETS``).  A CPU
   with a ``memory`` or ``secure-memory`` link does not see the system
   memory as its address space, so such a machine is refused
   (NotImplementedError): this layer does not load into a view.  A
   machine whose RAM sits behind a view supplies a direct-boot variant
   of its own instead, with the RAM in the system memory and no CPU
   view links (D78, ``qemu:U417``; e.g. the STM32MP157C-DK2's
   ``prepare_machine(direct=...)``).  A
   ``firmware`` image that sets a CPU's PC, or a raw one overlapping
   the kernel, initrd or DTB, is `SchemaError`.  The
   DTB (a file, or a ``SourceRef`` whose compiled DTB is passed as
   ``prepare(dtbs=)``; a direct boot needs one) is patched with
   `pyqemu.dts.fixup_boot_fdt` (memory node, ``/chosen`` bootargs, kept
   from the DT for a None or empty ``cmdline`` as hw/arm/boot.c does,
   and the initrd range) and, for an ``smc``/``hvc`` conduit, a
   ``/psci`` node for QEMU's PSCI (PSCI 1.0 compatible: TCG implements
   1.1).  ``psci_conduit`` other than None sets every CPU's
   ``psci-conduit`` and the other CPUs' ``start-powered-off`` before
   their realize (the secondaries wait for a PSCI CPU_ON; with
   ``disabled`` they stay off); None leaves the CPUs as the IR builds
   them (a machine with its own bring-up: without one the secondaries
   run from their reset vector, as there is no secondary boot stub).
   More than one CPU with ``disabled`` or None is a
   ``DIRECT-SMP-NO-PSCI`` warning.  M-profile machines cannot take
   this path: a ``role="cpu"`` node is a bare ``add_cpu``, and an
   M-profile CPU without its NVIC fails its realize ("This board cannot
   be used with Cortex-M CPUs", target/arm/cpu.c); an M-profile core is
   built by an ``armv7m`` node instead (U506, below), which is no
   ``entry_cpu``, and boots from its vector table, not by the Linux
   protocol below.
   Once built, the kernel's exception level follows hw/arm/boot.c's
   ``do_cpu_reset()``: Secure SVC (EL3) for ``secure_boot`` on a CPU
   with EL3, else non-secure Hyp (EL2) if the CPU has EL2, else
   non-secure SVC (EL1) (``Construction.entry_el``).  Below the CPU's
   highest EL (a non-secure entry on a CPU with EL3; D69 amendment
   1A), every CPU takes the Arm boot-firmware emulation at each reset
   (``arm_emulate_firmware_reset()`` through the target hook of
   pyqemu-arm-boot.c: SCR.NS, NSACR, the mode).  An ``hvc`` conduit
   with the kernel at EL2 or above or an ``smc`` one at EL3 is
   `SchemaError` (hw/arm/boot.c disables PSCI there instead).  The
   kernel and initrd (whose SHA-256 must still be `prepare`'s) and the
   patched DTB are boot images (``Machine._add_boot_image``): written
   now and again at every system reset, as ``arm_load_kernel``'s ROM
   blobs are (D69 amendment 2B), and the entry CPU's reset state sets
   r0 = 0, r1 = 0xffffffff, r2 = the DTB address and the PC = the
   kernel at every reset, after the CPU's own reset.  Every device of
   the machine built so far (the plan's, and any the caller's hook
   attached before `construct_from_ir`) that implements the target's
   direct-Linux-boot interface (Arm: ``arm-linux-boot-if``, the GICs) is
   then told of the boot, as ``do_arm_linux_init()`` tells it for
   ``-kernel`` (``qemu:U440``; ``Construction.linux_boot_devices``):
   Secure only for a kernel entered at EL3.  A GIC with the security
   extensions under a non-secure entry resets every interrupt as group
   1, so the kernel can enable and take its interrupts.  A device the
   caller's hook attaches after `construct_from_ir` returns is not told
   (as a ``-device`` created after ``arm_load_kernel()`` is not).

Construction hooks (``qemu:D43``)
--------------------------------

A construction hook has ``phase="construct"`` and ``mode="construct"``
(any other mode on that phase is `UnsupportedHookError`, raised by
`pyqemu.overrides.validate_hooks`).  `prepare` also requires that it
targets a device (not a register or field) whose ``impl`` is ``qom``
or ``python`` and whose ``role`` is not ``cpu`` (`UnsupportedHookError`:
an ``svd_stub`` or ``unimp`` node and the CPU have no construction
input a hook could change).

Each such hook is called once, as ``construct(ctx)``, in ``build(m)``
just before its target device is lowered (the devices it depends on
are built, see ``ConstructContext.construction``); ``ctx`` is a
`ConstructContext`.  What it returns decides the lowering:

- ``None``: the normal lowering goes on;
- a ``Mapping``: updates the ``props`` of a ``qom`` node or the
  ``python.init`` of a ``python`` node (values as in the IR: int,
  bool, str, and None in ``init``); the lowering then builds the
  device from the updated node;
- a `pyqemu.board.Device` (``qom`` nodes only): an unrealized,
  unparented device the hook made with ``Device(...)``, used instead
  of ``Device(qom_type, **props)``.  The lowering does everything
  else exactly as for its own device (``clock_in``, ``bus_address``,
  ``attach`` as ``/machine/<id>`` on its bus, MMIO mappings,
  ``clock_out``): the hook must not attach or map it;
- anything else is `SchemaError`.

Several construction hooks on one device run in the order of
`ConstructionPlan.hooks` (the machine's hooks, then each device's, in
tuple order).  Each sees the node with the earlier mappings applied
and, in ``ctx.device``, the device an earlier hook constructed (else
None).  Once a hook has constructed the device, a later mapping or a
second device is `SchemaError`; None is fine.
``Construction.hook_results`` keeps every return value by hook id.

Runtime hooks need no lowering here: a Python peripheral's are its
own methods, an ``svd_stub`` block's are in its descriptor (U266); a
runtime register hook on a ``qom`` device has no C surface and is
`UnsupportedHookError`.

The module holds no mutable state (D1, OC11): the plan is frozen and
every wrapper belongs to one `Construction`.
"""

import dataclasses
import hashlib
import importlib
import os
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .board import WRITABLE_PROPS, _get_prop
from .ir import (
    AliasLookupError, BootSpec, BusNode, ClockNode, ClockRef,
    DeviceNode, AddressOverlapError, Diagnostic, DirectBoot,
    DuplicateNameError, FirmwareImage, FrozenMap, FrozenValue,
    InterruptController, IRQInput, IRQLink, IRQOutput, IRQRef, LINK_KINDS,
    LinkRef, MachineIR, MemoryNode, MMIOMapping, NetdevSpec, NormalizeError,
    PortDecl,
    Provenance, PythonImpl, RegisterBlock, RegisterConflictError,
    RegisterSchemaError, SchemaError, SharedRAM, SourceRef,
    UnknownReferenceError, UnsupportedHookError, ViewNode, _alias_table,
    _link_ref, netdev_problem,
)
from .overrides import (
    HookBinding, MergeReport, _element_ids, apply_overrides,
    can_bus_problem, import_callable, validate_hooks,
)
from .peripheral import MAX_IRQ_OUTPUTS, MMIORegion, Peripheral
from .regblock import RegBlockDescriptor, descriptor

__all__ = ('ConstructionPlan', 'Construction', 'ConstructContext',
           'DirectBootPlan', 'IRBuilder', 'construct_from_ir', 'prepare',
           'resolve_aliases', 'validate_machine')

_NAME = re.compile(r'[A-Za-z0-9_.-]+\Z')
_TARGET = re.compile(r'[a-z0-9_]+\Z')
_CLASS_REF = re.compile(r'[A-Za-z_]\w*(\.[A-Za-z_]\w*)*:[A-Za-z_]\w*\Z')
_GPIO_LINE = re.compile(r'([^\[\]#]+)\[(\d+)\]\Z')
_UINT64 = (1 << 64) - 1
_UINT32 = (1 << 32) - 1
_CLOCK_HZ_MAX = (1 << 32) - 1        # pyqemu/board.py _CLOCK_HZ_MAX
_REGION_ALIGN = 4096                 # pyqemu/board.py _REGION_ALIGN
_PRIO_MIN, _PRIO_MAX = -(1 << 31), (1 << 31) - 1
_SMP_MAX_CPUS = 512                  # pyqemu/board.py _SMP_MAX_CPUS
_IMPLS = ('qom', 'python', 'svd_stub', 'unimp')
_ROLES = ('device', 'cpu', 'soc')
_SECTIONS = ('memory', 'views', 'shared_memory', 'buses', 'clocks',
             'controllers', 'irq_links', 'can_buses', 'netdevs')
_UNIMP_TYPE = 'unimplemented-device'
_LOADER_TYPE = 'loader'
_ELF_MAGIC = b'\x7fELF'
# (EI_CLASS, e_machine) a target's firmware may have: EM_ARM 40,
# EM_AARCH64 183, EM_386 3, EM_X86_64 62, EM_RISCV 243.  Fail-closed: an
# ELF image for a target this table does not list is SchemaError; add
# the target here to accept one.
_ELF_TARGETS = FrozenMap({
    'arm': frozenset({(1, 40)}),
    'aarch64': frozenset({(1, 40), (2, 183)}),
    'i386': frozenset({(1, 3)}),
    'x86_64': frozenset({(1, 3), (2, 62)}),
    'riscv32': frozenset({(1, 243)}),
    'riscv64': frozenset({(2, 243)}),
})
# bus kind: (QOM property of the device on it, its maximum) for
# DeviceNode.bus_address (qemu:D43).  hw/i2c/core.c: I2CSlave "address"
# (DEFINE_PROP_UINT8); hw/ssi/ssi.c: SSIPeripheral "cs" (UINT8).  The
# QOM type names of the buses are "i2c-bus" (TYPE_I2C_BUS) and "SSI"
# (TYPE_SSI_BUS); "i2c", "ssi" and "spi" are their schema spellings.
# U506 (qemu:D95 C1): QOM types that create one CPU of their own at
# realize, as a QOM child, so the IR has no role="cpu" node for it: the
# type, then the CPU's child name, the props, links and input clocks
# its realize needs.  hw/arm/armv7m.c: the "memory" link and a
# connected "cpuclk" (armv7m_realize), the "cpu-type" string
# (object_new_with_props of s->cpu_type), the CPU as child "cpu" (with
# the NVIC its realize checks, target/arm/cpu.c).  Each such node counts
# as one CPU (ConstructionPlan.cpus) and its CPU is adopted into the
# machine once the node is realized (Machine._adopt_cpu: the smp count
# and the system reset).
_CPU_CONTAINERS = FrozenMap({
    'armv7m': FrozenMap({'child': 'cpu', 'props': ('cpu-type',),
                         'links': ('memory',), 'clocks': ('cpuclk',)}),
})


def _cpu_container(d: DeviceNode) -> Any:
    """The `_CPU_CONTAINERS` entry of the qom node ``d``, or None."""
    if d.impl != 'qom' or not isinstance(d.qom_type, str):
        return None
    return _CPU_CONTAINERS.get(d.qom_type)


_I2C_ADDRESS = ('address', 0xff)
_SSI_CS = ('cs', 0xff)
_BUS_ADDRESS = FrozenMap({
    'i2c': _I2C_ADDRESS, 'i2c-bus': _I2C_ADDRESS,
    'ssi': _SSI_CS, 'SSI': _SSI_CS, 'spi': _SSI_CS,
})


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _sid(v: Any) -> bool:
    return isinstance(v, str) and bool(v)


def _need(ok: bool, err: type, msg: str, at: str) -> None:
    if not ok:
        raise err(f'{at}: {msg}', at=at)


def _firmware_name(i: int) -> str:
    return f'firmware.{i}'


def _unsupported(at: str, msg: str) -> 'None':
    """A schema-only item this construction cannot lower yet."""
    raise NotImplementedError(f'{at}: {msg}')


def _normalize_links(machine: MachineIR) -> MachineIR:
    """Turn the ``"view:<id>"`` link sugar into `LinkRef` values."""
    changed = False
    devices = []
    for d in machine.devices:
        if d.links:
            links = {k: _link_ref(v) for k, v in d.links.items()}
            if any(a is not b for a, b in zip(links.values(),
                                              d.links.values())):
                changed = True
            devices.append(dataclasses.replace(d, links=links))
        else:
            devices.append(d)
    if not changed:
        return machine
    return dataclasses.replace(machine, devices=tuple(devices))


# Alias resolution (section 2.6, OC9)


def resolve_aliases(machine: MachineIR, aliases: Any = None, *,
                    allow_fallback: bool = False) -> tuple:
    """
    Resolve the ``impl`` of every enabled device that has none through
    the alias table (exact ``compatible`` match); returns ``(machine,
    diagnostics)``.  A device whose compatibles match two entries is
    ambiguous, one that matches none is `AliasLookupError` unless
    ``allow_fallback`` makes it ``unimp`` with an ``ALIAS-FALLBACK``
    warning (OC9).  An entry sets ``impl``, ``qom_type``, ``python``,
    its literal ``props`` (the node's own win) and appends its hooks.
    Its mappers and its ``dts:``/``svd:`` property expressions bind DTS
    cells.  The DTS/DTB importer (`pyqemu.dts.import_dtb`, returning a
    `DtsImport`) applies those mappers and ``dts:`` props; this
    function does not, leaving each unapplied with an
    ``ALIAS-MAPPER-UNUSED`` warning.  A device that has an ``impl`` is
    left alone.
    """
    table = _alias_table(aliases)
    diags = []
    devices = []
    for d in machine.devices:
        if d.impl is not None or not d.enabled:
            devices.append(d)
            continue
        at = f'devices.{d.id}'
        hits = list(dict.fromkeys(c for c in d.compatible if c in table))
        if len(hits) > 1:
            raise AliasLookupError(f'{at}: compatibles {hits} match several '
                                   'alias entries (ambiguous)', at=at)
        if not hits:
            if not allow_fallback:
                raise AliasLookupError(
                    f'{at}: no alias entry for {list(d.compatible)} and no '
                    'impl; add one or allow_fallback=True', at=at)
            diags.append(Diagnostic(
                'warning', 'ALIAS-FALLBACK', at,
                f'{at}: no alias for {list(d.compatible)}: built as unimp'))
            devices.append(dataclasses.replace(d, impl='unimp'))
            continue
        e = table[hits[0]]
        props = dict(d.props)
        unused = []
        for name, expr in e.props.items():
            if expr.source is not None:
                unused.append(f'prop {name} from {expr.source}')
            elif name not in props and expr.value is not None:
                props[name] = expr.value
        unused += [f'{len(getattr(e, k))} {k} mapper(s)'
                   for k in ('mmio', 'irq', 'clocks') if getattr(e, k)]
        if unused:
            diags.append(Diagnostic(
                'warning', 'ALIAS-MAPPER-UNUSED', at,
                f'{at}: alias {e.compatible!r}: {", ".join(unused)} not '
                'applied (no DTS importer); the node carries its wiring'))
        devices.append(dataclasses.replace(
            d, impl=e.impl,
            qom_type=d.qom_type if d.qom_type is not None else e.qom_type,
            python=d.python if d.python is not None else e.python,
            props=props, hooks=d.hooks + e.hooks))
    return dataclasses.replace(machine, devices=tuple(devices)), tuple(diags)


# Validation

class _Memory:
    """The memory nodes by id, with containment and absolute addresses."""

    def __init__(self, nodes: tuple, views: Any = None):
        self.by_id = {n.id: n for n in nodes}
        self.views = frozenset(views or ())

    def chain(self, node: MemoryNode) -> list:
        """The containers of ``node``, innermost first (no cycle)."""
        out, cur = [], node
        while cur.container is not None:
            if cur.container in self.views:
                break
            cur = self.by_id[cur.container]
            out.append(cur)
        return out

    def absolute(self, node: MemoryNode) -> int:
        return node.base + sum(c.base for c in self.chain(node))

    def alias_target(self, node: MemoryNode) -> Any:
        """The non-alias end of an alias chain: a node or a device id."""
        cur = node
        while cur.kind == 'alias':
            nxt = self.by_id.get(cur.alias_of)
            if nxt is None:
                return cur.alias_of
            cur = nxt
        return cur


def _check_elf(path: str, target: str, at: str) -> None:
    """
    `SchemaError` unless ``path`` is an ELF file of a class and machine
    the target runs (QEMU's loader device accepts any ELF machine and
    falls back to other formats).
    """
    with open(path, 'rb') as fh:
        head = fh.read(20)
    _need(len(head) == 20 and head[:4] == _ELF_MAGIC, SchemaError,
          f'{path!r} is not an ELF file', at)
    _need(head[5] in (1, 2), SchemaError,
          f'{path!r}: bad EI_DATA {head[5]}', at)
    order = 'little' if head[5] == 1 else 'big'
    cls, machine = head[4], int.from_bytes(head[18:20], order)
    ok = _ELF_TARGETS.get(target)
    _need(ok is not None, SchemaError,
          f'no ELF class/machine is known for target {target!r}', at)
    _need((cls, machine) in ok, SchemaError,
          f'{path!r}: ELF class {cls}, machine {machine} does not run on '
          f'target {target!r} (expected one of {sorted(ok)})', at)


def _device_alias_window(n: MemoryNode, dev: DeviceNode, sizes: Mapping,
                         strict: bool) -> None:
    """
    The window of the alias ``n`` on ``dev``'s MMIO region 0: its size
    is the mapping's, else the resolved one in ``sizes``; with
    ``strict`` (`prepare`) an unknown size is `SchemaError`.
    """
    at = f'memory.{n.id}'
    x = next(x for x in dev.mmio if getattr(x, 'region', None) == 0)
    size = x.size if x.size is not None else sizes.get((dev.id, 0))
    if not _is_int(size):
        _need(not strict, SchemaError,
              f'alias_of device {dev.id!r}: the size of its MMIO region 0 '
              'is unknown before construction; give mmio[0].size', at)
        return
    _need(n.alias_offset + n.size <= size, SchemaError,
          f'window {n.alias_offset:#x}+{n.size:#x} is outside the device '
          f'region (size {size:#x})', at)


class _Validator:
    """One validation pass; collects warnings."""

    def __init__(self, machine: MachineIR, sizes: Mapping):
        self.m = machine
        self.sizes = sizes
        self.diags = []
        self.devs = {d.id: d for d in machine.devices}
        self.enabled = {d.id: d for d in machine.devices if d.enabled}
        self.view_ids = set()
        self.view_by_id = {}
        self.shared_ids = set()
        self.shared_sizes = {}
        self.can_bus_ids = set()

    def warn(self, code: str, at: str, msg: str) -> None:
        self.diags.append(Diagnostic('warning', code, at, f'{at}: {msg}'))

    # names

    def check_ids(self) -> None:
        m = self.m
        _need(isinstance(m.name, str) and bool(_NAME.match(m.name)),
              SchemaError, f'machine name {m.name!r} is not [A-Za-z0-9_.-]+',
              'name')
        _need(isinstance(m.target, str) and bool(_TARGET.match(m.target)),
              SchemaError, f'target {m.target!r} is not [a-z0-9_]+',
              'target')
        _need(not m.overrides, SchemaError,
              'the overrides are not applied yet; validate the result of '
              'apply_overrides (prepare() does)', 'overrides')
        for sec in _SECTIONS:
            seen = set()
            for i, e in enumerate(getattr(m, sec)):
                at = f'{sec}[{i}]'
                ident = getattr(e, 'id', None)
                if sec == 'irq_links' and ident is None:
                    raise SchemaError(
                        f'{at}: an IRQ link needs an id (qemu:D42: '
                        'an anonymous link is not addressable)', at=at)
                _need(_sid(ident), SchemaError, 'id must be a non-empty str',
                      at)
                _need('#' not in ident, SchemaError,
                      f'id {ident!r} must not contain "#" (reserved for hook '
                      'paths)', at)
                if sec in ('memory', 'clocks', 'views', 'shared_memory'):
                    _need(bool(_NAME.match(ident)), SchemaError,
                          f'id {ident!r} is not [A-Za-z0-9_.-]+', at)
                if ident in seen:
                    raise DuplicateNameError(f'{sec}.{ident}: duplicate id',
                                             at=f'{sec}.{ident}')
                seen.add(ident)
        seen = set()
        for i, d in enumerate(m.devices):
            at = f'devices[{i}]'
            _need(isinstance(d, DeviceNode), SchemaError,
                  'not a DeviceNode', at)
            for what, ident in _element_ids(d):
                _need(not isinstance(ident, str) or '#' not in ident,
                      SchemaError, f'{what} {ident!r} must not contain "#" '
                      '(reserved for hook paths)', f'devices.{d.id}')
            _need(_sid(d.id) and bool(_NAME.match(d.id)), SchemaError,
                  f'device id {d.id!r} is not [A-Za-z0-9_.-]+', at)
            if d.id in seen:
                raise DuplicateNameError(f'devices.{d.id}: duplicate id',
                                         at=f'devices.{d.id}')
            seen.add(d.id)
        for h in m.hooks:
            for _, ident in _element_ids(h):
                _need(not isinstance(ident, str) or '#' not in ident,
                      SchemaError, f'hook {ident!r} must not contain "#"',
                      'hooks')
        mem = {e.id for e in m.memory}
        views = {e.id for e in m.views}
        shared = {e.id for e in m.shared_memory}
        for what, ids in (('a view id', views), ('a shared memory id',
                                                 shared)):
            both = mem & ids
            if both:
                raise DuplicateNameError(
                    f'memory.{sorted(both)[0]}: also {what} (ambiguous '
                    'reference)', at=f'memory.{sorted(both)[0]}')
        both = views & shared
        if both:
            raise DuplicateNameError(
                f'views.{sorted(both)[0]}: also a shared memory id',
                at=f'views.{sorted(both)[0]}')
        for d in m.devices:
            if d.id in mem:
                raise DuplicateNameError(
                    f'devices.{d.id}: also a memory id (alias_of would be '
                    'ambiguous)', at=f'devices.{d.id}')
            if d.id in shared:
                raise DuplicateNameError(
                    f'devices.{d.id}: also a shared memory id (alias_of '
                    'would be ambiguous)', at=f'devices.{d.id}')
            if d.id in views:
                raise DuplicateNameError(
                    f'devices.{d.id}: also a view id', at=f'devices.{d.id}')
            sec, dot, rest = d.id.partition('.')
            if dot and sec in _SECTIONS and any(
                    getattr(e, 'id', None) == rest for e in getattr(m, sec)):
                raise DuplicateNameError(
                    f'devices.{d.id}: reads as the override target of '
                    f'{sec}.{rest} too (qemu:D38: ambiguous)',
                    at=f'devices.{d.id}')
        # the /machine children: devices (not the CPU: cpu[n]), clocks,
        # views and the firmware loaders
        names = {}
        kids = [(d.id, f'devices.{d.id}') for d in self.enabled.values()
                if d.role != 'cpu']
        kids += [(c.id, f'clocks.{c.id}') for c in m.clocks]
        kids += [(v.id, f'views.{v.id}') for v in m.views]
        kids += [(_firmware_name(i), f'firmware[{i}]')
                 for i in range(len(m.firmware))]
        for name, at in kids:
            if name in names:
                raise DuplicateNameError(
                    f'{at}: /machine/{name} is also {names[name]}', at=at)
            names[name] = at
        ports = set()
        for i, p in enumerate(m.ports):
            at = f'ports[{i}]'
            _need(isinstance(p, PortDecl) and _sid(p.name)
                  and '#' not in p.name and _sid(p.kind)
                  and p.direction in ('in', 'out', 'inout'), SchemaError,
                  'a port is a PortDecl with a name, a kind and in/out/inout',
                  at)
            if p.name in ports:
                raise DuplicateNameError(f'ports.{p.name}: duplicate',
                                         at=at)
            ports.add(p.name)

    def check_top(self) -> None:
        m = self.m
        for i, c in enumerate(m.compatible):
            _need(_sid(c), SchemaError, 'a compatible is a non-empty str',
                  f'compatible[{i}]')
        _need(m.description is None or isinstance(m.description, str),
              SchemaError, 'description must be a str or None',
              'description')
        for k, v in m.props.items():
            at = f'props.{k}'
            _need(k in WRITABLE_PROPS, SchemaError,
                  f'machine property {k!r} is not writable (D27; writable: '
                  f'{", ".join(WRITABLE_PROPS)})', at)
            want = WRITABLE_PROPS[k]
            ok = (isinstance(v, bool) if want is bool
                  else _is_int(v) if want is int else isinstance(v, want))
            _need(ok, SchemaError, f'value must be a {want.__name__}', at)
        for i, s in enumerate(m.sources):
            _need(isinstance(s, SourceRef) and _sid(s.catalog_id)
                  and s.kind in ('dts', 'svd', 'overlay'), SchemaError,
                  'a source is a SourceRef(catalog_id, dts|svd|overlay)',
                  f'sources[{i}]')

    # CAN buses (D77 O12)

    def check_can_buses(self) -> None:
        hosts = {}
        for b in self.m.can_buses:
            at = f'can_buses.{b.id}'
            problem = can_bus_problem(b)
            _need(problem is None, SchemaError, problem or '', at)
            if b.host is not None:
                # one bridge per host interface: two buses on one
                # interface would merge through the host (and loop
                # frames between them)
                _need(b.host.ifname not in hosts, SchemaError,
                      f'host interface {b.host.ifname!r} is bridged by '
                      f'{hosts.get(b.host.ifname)!r} already', at)
                hosts[b.host.ifname] = b.id
            self.can_bus_ids.add(b.id)

    # network backends (D92 Q7, N3)

    def check_netdevs(self) -> None:
        for n in self.m.netdevs:
            at = f'netdevs.{n.id}'
            _need(isinstance(n, NetdevSpec), SchemaError,
                  'not a NetdevSpec', at)
            problem = netdev_problem(n.id, n.kind, n.options, n.slirp)
            _need(problem is None, SchemaError, problem or '', at)

    # views and shared memory

    def check_views(self) -> None:
        for v in self.m.views:
            at = f'views.{v.id}'
            _need(isinstance(v, ViewNode), SchemaError, 'not a ViewNode', at)
            _need(v.base in ('system', None), SchemaError,
                  f'base must be "system" or None, got {v.base!r}', at)
            _need(_is_int(v.base_priority) and
                  _PRIO_MIN <= v.base_priority <= _PRIO_MAX, SchemaError,
                  'base_priority must be a 32-bit int', at)
            self.view_ids.add(v.id)
            self.view_by_id[v.id] = v

    def check_shared(self) -> None:
        for r in self.m.shared_memory:
            at = f'shared_memory.{r.id}'
            _need(isinstance(r, SharedRAM), SchemaError, 'not a SharedRAM',
                  at)
            _need(_is_int(r.size) and r.size > 0 and r.size <= _UINT64,
                  SchemaError, 'size must be an int in (0, 2**64)', at)
            _need(r.size % _REGION_ALIGN == 0, SchemaError,
                  f'size must be a multiple of {_REGION_ALIGN:#x}', at)
            self.shared_ids.add(r.id)
            self.shared_sizes[r.id] = r.size

    # memory

    def check_memory(self) -> None:
        m = self.m
        self.mem = _Memory(m.memory, self.view_ids)
        for n in m.memory:
            at = f'memory.{n.id}'
            _need(isinstance(n, MemoryNode), SchemaError,
                  'not a MemoryNode', at)
            _need(n.kind in ('ram', 'rom', 'alias', 'container'),
                  SchemaError, f'unknown kind {n.kind!r}', at)
            _need(_is_int(n.base) and n.base >= 0, SchemaError,
                  'base must be an int >= 0', at)
            _need(_is_int(n.size) and n.size > 0, SchemaError,
                  'size must be an int > 0', at)
            _need(n.base + n.size - 1 <= _UINT64, SchemaError,
                  'base + size wraps 64 bits', at)
            _need(_is_int(n.priority) and
                  _PRIO_MIN <= n.priority <= _PRIO_MAX, SchemaError,
                  'priority must be a 32-bit int', at)
            _need(n.owner is None, SchemaError,
                  'owner must be None in v0 (every region is the '
                  'machine\'s)', at)
            _need((n.kind == 'alias') == (n.alias_of is not None),
                  SchemaError, 'alias_of is required iff kind is "alias"', at)
            _need(_is_int(n.alias_offset) and n.alias_offset >= 0,
                  SchemaError, 'alias_offset must be an int >= 0', at)
            _need(isinstance(n.read_only, bool), SchemaError,
                  'read_only must be a bool', at)
            if n.kind in ('ram', 'rom'):
                _need(n.base % _REGION_ALIGN == 0, SchemaError,
                      f'{n.kind} base must be a multiple of '
                      f'{_REGION_ALIGN:#x}', at)
        for n in m.memory:
            at = f'memory.{n.id}'
            if n.container is not None:
                if n.container in self.view_ids:
                    continue
                c = self.mem.by_id.get(n.container)
                _need(c is not None, UnknownReferenceError,
                      f'container {n.container!r} does not resolve', at)
                _need(c.kind == 'container', SchemaError,
                      f'container {c.id!r} is a {c.kind!r} node', at)
                self._no_cycle(n, 'container', self.mem.by_id, at)
                _need(n.base + n.size <= c.size, SchemaError,
                      f'{n.base:#x}+{n.size:#x} does not fit in container '
                      f'{c.id!r} (size {c.size:#x})', at)
        for n in m.memory:
            if n.kind != 'alias':
                _need(not n.read_only or n.kind == 'rom', SchemaError,
                      f'read_only is lowered for ROM only, not '
                      f'{n.kind!r}', f'memory.{n.id}')
                continue
            self._check_alias(n)
        self._no_render_cycle()

    def _no_render_cycle(self) -> None:
        """
        `SchemaError` for a cycle in what QEMU renders: a container shows
        its contents, an alias its target.  An alias that reaches its
        own container (or one above it), directly or through other
        aliases, would make QEMU recurse.
        """
        edges = {i: [] for i in self.mem.by_id}
        for n in self.mem.by_id.values():
            if n.container is not None and n.container in edges:
                edges[n.container].append(n.id)
            if n.kind == 'alias' and n.alias_of in self.mem.by_id:
                edges[n.id].append(n.alias_of)
        state = {}
        for start in edges:
            stack = [(start, iter(edges[start]))]
            path = [start]
            if state.get(start):
                continue
            state[start] = 1
            while stack:
                node, it = stack[-1]
                nxt = next(it, None)
                if nxt is None:
                    state[node] = 2
                    stack.pop()
                    path.pop()
                elif state.get(nxt) == 1:
                    cyc = path[path.index(nxt):] + [nxt]
                    at = f'memory.{cyc[0]}'
                    raise SchemaError(
                        f'{at}: render cycle {" -> ".join(cyc)} (an alias '
                        'reaches its own container; QEMU would recurse)',
                        at=at)
                elif not state.get(nxt):
                    state[nxt] = 1
                    stack.append((nxt, iter(edges[nxt])))
                    path.append(nxt)

    def _no_cycle(self, start: Any, link: str, nodes: Mapping,
                  at: str) -> None:
        seen, cur = {start.id}, start
        while getattr(cur, link) is not None:
            nxt = nodes.get(getattr(cur, link))
            if nxt is None:
                return
            if nxt.id in seen:
                raise SchemaError(f'{at}: {link} cycle through {nxt.id!r}',
                                  at=at)
            seen.add(nxt.id)
            cur = nxt

    def _check_alias(self, n: MemoryNode) -> None:
        at = f'memory.{n.id}'
        _need(n.alias_of != n.id, SchemaError, 'an alias of itself', at)
        if n.alias_of in self.shared_ids:
            _need(not n.read_only, SchemaError,
                  'read_only is lowered for an alias of ROM only', at)
            size = self.shared_sizes[n.alias_of]
            _need(n.alias_offset + n.size <= size, SchemaError,
                  f'window {n.alias_offset:#x}+{n.size:#x} is outside shared '
                  f'memory {n.alias_of!r} (size {size:#x})', at)
            return
        target = self.mem.by_id.get(n.alias_of)
        if target is None:
            _need(n.alias_of in self.enabled, UnknownReferenceError,
                  f'alias_of {n.alias_of!r} is no memory node and no '
                  'enabled device', at)
            dev = self.enabled[n.alias_of]
            _need(dev.role != 'cpu' and any(
                getattr(x, 'region', None) == 0 for x in dev.mmio),
                SchemaError, f'alias_of device {dev.id!r}: the alias shows '
                'its MMIO region 0, which it does not map', at)
            _device_alias_window(n, dev, self.sizes, False)
            _need(not n.read_only, SchemaError,
                  'read_only is lowered for an alias of ROM only', at)
            return
        self._no_cycle(n, 'alias_of', self.mem.by_id, at)
        _need(n.alias_offset + n.size <= target.size, SchemaError,
              f'window {n.alias_offset:#x}+{n.size:#x} is outside the '
              f'target {target.id!r} (size {target.size:#x})', at)
        end = self.mem.alias_target(n)
        _need(not n.read_only or (isinstance(end, MemoryNode) and
                                  end.kind == 'rom'), SchemaError,
              'read_only is lowered for an alias of ROM only', at)

    # clocks and buses

    def check_clocks(self) -> None:
        by = {c.id: c for c in self.m.clocks}
        for c in self.m.clocks:
            at = f'clocks.{c.id}'
            _need(isinstance(c, ClockNode), SchemaError,
                  'not a ClockNode', at)
            _need(c.kind in ('source', 'derived'), SchemaError,
                  f'unknown kind {c.kind!r}', at)
            if c.kind == 'source':
                _need(_is_int(c.hz) and 0 <= c.hz <= _CLOCK_HZ_MAX,
                      SchemaError, f'a source clock needs 0 <= hz <= '
                      f'{_CLOCK_HZ_MAX}', at)
                _need(c.source is None, SchemaError,
                      'a source clock has no source', at)
            else:
                _need(c.hz is None, SchemaError,
                      'a derived clock has no hz', at)
                _need(_sid(c.source), SchemaError,
                      'a derived clock needs a source clock id', at)
                _need(c.source in by, UnknownReferenceError,
                      f'source {c.source!r} does not resolve', at)
                self._no_cycle(c, 'source', by, at)
            _need(_is_int(c.period_mul) and 0 <= c.period_mul <= _UINT32,
                  SchemaError, 'period_mul must be a 32-bit int >= 0', at)
            _need(_is_int(c.period_div) and 0 < c.period_div <= _UINT32,
                  SchemaError, 'period_div must be a 32-bit int > 0', at)
        self.clocks = by

    def check_buses(self) -> None:
        self.buses = {}
        for b in self.m.buses:
            at = f'buses.{b.id}'
            _need(isinstance(b, BusNode) and _sid(b.kind), SchemaError,
                  'a bus is a BusNode with a kind', at)
            if b.kind == 'sysbus':
                _need(b.provider is None, SchemaError,
                      'a sysbus has no provider', at)
            else:
                _need(_sid(b.provider), SchemaError,
                      f'a {b.kind!r} bus needs a provider device id', at)
                _need(b.provider in self.enabled, UnknownReferenceError,
                      f'provider {b.provider!r} is no enabled device', at)
                _need(_sid(b.local_name), SchemaError,
                      f'a {b.kind!r} bus needs local_name, the provider\'s '
                      'child bus name (the schema defines no default)', at)
            _need(b.local_name is None or _sid(b.local_name), SchemaError,
                  'local_name must be None or a name', at)
            self.buses[b.id] = b

    def check_controllers(self) -> None:
        self.ctrl = {}
        for c in self.m.controllers:
            at = f'controllers.{c.id}'
            _need(isinstance(c, InterruptController), SchemaError,
                  'not an InterruptController', at)
            _need(c.device in self.enabled, UnknownReferenceError,
                  f'device {c.device!r} is no enabled device', at)
            _need(_is_int(c.num_lines) and c.num_lines > 0, SchemaError,
                  'num_lines must be an int > 0', at)
            _need(all(_sid(x) for x in c.line_names) and
                  len(set(c.line_names)) == len(c.line_names) and
                  len(c.line_names) <= c.num_lines, SchemaError,
                  'line_names must be distinct names, at most num_lines', at)
            self.ctrl.setdefault(c.device, []).append(c)

    # devices

    def check_devices(self) -> None:
        cpus = [d for d in self.enabled.values()
                if d.role == 'cpu' or _cpu_container(d) is not None]
        if not cpus:
            raise SchemaError('devices: no enabled role="cpu" node; the CPU '
                              'count is the number of enabled role=cpu '
                              'nodes and CPU-creating nodes '
                              f'({", ".join(_CPU_CONTAINERS)}; at least '
                              f'one, at most {_SMP_MAX_CPUS})', at='devices')
        if len(cpus) > _SMP_MAX_CPUS:
            raise SchemaError(f'devices: {len(cpus)} CPUs; the pyqemu-board '
                              f'machine supports at most {_SMP_MAX_CPUS}',
                              at='devices')
        for d in self.enabled.values():
            self._check_device(d)

    def _check_device(self, d: DeviceNode) -> None:
        at = f'devices.{d.id}'
        _need(d.role in _ROLES, SchemaError, f'unknown role {d.role!r}', at)
        _need(d.impl is not None, SchemaError,
              'impl is unresolved; resolve it through an alias table', at)
        _need(d.impl in _IMPLS, SchemaError, f'unknown impl {d.impl!r}', at)
        _need(d.impl == 'qom' or d.qom_type is None, SchemaError,
              f'qom_type goes with impl "qom", not {d.impl!r}', at)
        _need(d.impl == 'python' or d.python is None, SchemaError,
              f'python goes with impl "python", not {d.impl!r}', at)
        if d.impl == 'qom':
            _need(_sid(d.qom_type), SchemaError, 'impl "qom" needs qom_type',
                  at)
        box = _cpu_container(d)
        if box is not None:
            # U506: the node makes its CPU itself at realize
            _need(d.role != 'cpu', SchemaError,
                  f'a {d.qom_type} node is not role="cpu": it creates its '
                  'CPU itself (give it role "device" or "soc"; it counts '
                  'as one CPU)', at)
            for p in box['props']:
                _need(_sid(d.props.get(p)), SchemaError,
                      f'a {d.qom_type} node needs the str prop {p!r}', at)
            for k in box['links']:
                _need(k in d.links, SchemaError,
                      f'a {d.qom_type} node needs its {k!r} link (its '
                      'realize refuses it unset)', at)
            for c in box['clocks']:
                _need(c in d.clock_in, SchemaError,
                      f'a {d.qom_type} node needs its {c!r} input clock '
                      '(its realize refuses it unconnected)', at)
        if d.role == 'cpu':
            _need(d.impl == 'qom', SchemaError, 'a CPU is impl "qom"', at)
            _need(not d.mmio and d.bus is None and not d.clock_in and
                  not d.clock_out and not d.irq_out, SchemaError,
                  'a CPU has no MMIO mapping, bus, clock or IRQ output in v0',
                  at)
        if d.links:
            _need(d.impl == 'qom', SchemaError,
                  f'impl {d.impl!r} has no link properties', at)
        self._check_links(d, at)
        for k, v in d.props.items():
            _need(_sid(k) and isinstance(v, (int, bool, str)), SchemaError,
                  f'prop {k!r}: a value is an int, bool or str', at)
        if d.impl in ('python', 'svd_stub', 'unimp'):
            _need(not d.props, SchemaError,
                  f'impl {d.impl!r} takes no props (the lowering sets the '
                  'device\'s own; a Python peripheral takes python.init)', at)
            _need(not d.irq_in, SchemaError,
                  f'impl {d.impl!r} has no IRQ input port', at)
            # U393: a Python peripheral has clock inputs and outputs
            _need(d.impl == 'python' or (not d.clock_in and
                                         not d.clock_out), SchemaError,
                  f'impl {d.impl!r} has no clock port', at)
            if d.impl != 'python':
                _need(not d.irq_out, SchemaError,
                      f'impl {d.impl!r} has no IRQ output', at)
        if d.impl == 'python':
            p = d.python
            _need(isinstance(p, PythonImpl) and isinstance(p.class_ref, str)
                  and bool(_CLASS_REF.match(p.class_ref)), SchemaError,
                  'impl "python" needs python=PythonImpl("module:Class")', at)
            for k, v in p.init.items():
                _need(_sid(k) and (v is None or
                                   isinstance(v, (int, bool, str))),
                      SchemaError, f'python.init {k!r}: a value is an int, '
                      'bool, str or None', at)
        if d.impl == 'svd_stub':
            _need(isinstance(d.registers, RegisterBlock), SchemaError,
                  'impl "svd_stub" needs registers', at)
            _need(d.registers.peripheral == d.id, SchemaError,
                  f'registers.peripheral {d.registers.peripheral!r} is not '
                  'the device id', at)
            _need(all(x.region == 0 for x in d.mmio) and len(d.mmio) <= 1,
                  SchemaError, 'a register block has one MMIO region (0)', at)
        if d.impl == 'unimp':
            _need(len(d.mmio) == 1 and d.mmio[0].region == 0 and
                  d.mmio[0].size is not None, SchemaError,
                  'impl "unimp" needs one MMIO mapping of region 0 with a '
                  'size', at)
        if d.bus_address is not None:
            _need(_is_int(d.bus_address) and
                  0 <= d.bus_address <= _UINT32, SchemaError,
                  'bus_address must be an int in [0, 0xffffffff]', at)
            _need(d.bus is not None, SchemaError,
                  'bus_address needs a bus (the device\'s address on it)',
                  at)
        if d.bus is not None:
            _need(d.bus in self.buses, UnknownReferenceError,
                  f'bus {d.bus!r} does not resolve', at)
            b = self.buses[d.bus]
            _need(d.impl == 'qom' or b.kind == 'sysbus', SchemaError,
                  f'impl {d.impl!r} is a sysbus device, not on a '
                  f'{b.kind!r} bus', at)
            _need(b.provider != d.id, SchemaError,
                  'a device is not on the bus it provides', at)
            if d.bus_address is not None:
                _check_bus_address(d, b, at)
        for k, v in d.clock_out.items():
            _need(_sid(k) and _sid(v), SchemaError,
                  'clock_out maps local output names to QOM output clock '
                  'names', at)
        for name, ref in d.clock_in.items():
            self._check_clock_ref(d, name, ref, at)
        regions = set()
        for x in d.mmio:
            self._check_mmio(d, x, at)
            if x.region in regions:
                raise DuplicateNameError(f'{at}: MMIO region {x.region} '
                                         'mapped twice', at=at)
            regions.add(x.region)
        for what, items, typ in (('irq_out', d.irq_out, IRQOutput),
                                 ('irq_in', d.irq_in, IRQInput)):
            names = set()
            for x in items:
                _need(isinstance(x, typ) and _sid(x.name) and
                      ((_is_int(x.line) and x.line >= 0) or _sid(x.line)),
                      SchemaError, f'{what}: a {typ.__name__} with a name '
                      'and a line >= 0 or a name', at)
                if d.impl == 'python':
                    # qemu:D45: a sysbus IRQ output index, no GPIO list
                    _need(_is_int(x.line) and x.line < MAX_IRQ_OUTPUTS,
                          SchemaError, f'{what} {x.name!r}: a Python '
                          'peripheral\'s line is its sysbus IRQ output '
                          f'index, an int below {MAX_IRQ_OUTPUTS}, not '
                          f'{x.line!r}', at)
                if x.name in names:
                    raise DuplicateNameError(f'{at}: {what} {x.name!r} '
                                             'declared twice', at=at)
                names.add(x.name)
        if d.registers is not None:
            _check_registers(d.registers, at)

    def _check_links(self, d: DeviceNode, at: str) -> None:
        for name, ref in d.links.items():
            where = f'{at}.links.{name}'
            _need(_sid(name), SchemaError,
                  'links map names to LinkRefs', at)
            _need(name not in d.props, SchemaError,
                  f'{name!r} is set by both props and links', at)
            _need(isinstance(ref, LinkRef), SchemaError,
                  'links map names to LinkRefs', where)
            fields = [f for f in LINK_KINDS if getattr(ref, f) is not None]
            _need(len(fields) == 1, SchemaError,
                  'a LinkRef names exactly one of view, memory, device or '
                  'can_bus', where)
            val = getattr(ref, fields[0])
            _need(_sid(val), SchemaError,
                  f'LinkRef.{fields[0]} must be a non-empty id', where)
            if fields[0] == 'view':
                _need(val in self.view_ids, UnknownReferenceError,
                      f'view {val!r} does not resolve', where)
            elif fields[0] == 'memory':
                _need(val in self.mem.by_id or val in self.shared_ids,
                      UnknownReferenceError,
                      f'memory {val!r} does not resolve', where)
            elif fields[0] == 'can_bus':
                _need(val in self.can_bus_ids, UnknownReferenceError,
                      f'CAN bus {val!r} does not resolve', where)
            else:
                _need(val in self.enabled, UnknownReferenceError,
                      f'device {val!r} is no enabled device', where)
                _need(val != d.id, SchemaError,
                      'a device link cannot target itself', where)
                _need(self.enabled[val].role != 'cpu', SchemaError,
                      f'a device link cannot target CPU {val!r}: QOM link '
                      'properties take a Region, View or Device', where)

    def _check_clock_ref(self, d: DeviceNode, name: str, ref: Any,
                         at: str) -> None:
        where = f'{at}.clock_in.{name}'
        _need(_sid(name) and isinstance(ref, ClockRef), SchemaError,
              'clock_in maps input names to ClockRefs', where)
        _need((ref.clock is None) != (ref.device is None), SchemaError,
              'a ClockRef names a clock or a device, exactly one', where)
        if ref.clock is not None:
            _need(ref.clock in self.clocks, UnknownReferenceError,
                  f'clock {ref.clock!r} does not resolve', where)
            _need(ref.output is None, SchemaError,
                  'output goes with device', where)
            return
        _need(_sid(ref.output), SchemaError,
              'a device ClockRef needs its output name', where)
        _need(ref.device in self.enabled, UnknownReferenceError,
              f'device {ref.device!r} is no enabled device', where)
        src = self.enabled[ref.device]
        _need(src.id != d.id, SchemaError,
              'a device input clock is not driven by its own output', where)
        _need(src.impl in ('qom', 'python'), SchemaError,
              f'device {src.id!r} (impl {src.impl!r}) has no output clock',
              where)

    def _check_mmio(self, d: DeviceNode, x: Any, at: str) -> None:
        _need(isinstance(x, MMIOMapping), SchemaError,
              'mmio holds MMIOMapping values', at)
        _need(_is_int(x.region) and x.region >= 0, SchemaError,
              'mmio region must be an int >= 0', at)
        where = f'{at}.mmio[{x.region}]'
        _need(_is_int(x.base) and x.base >= 0, SchemaError,
              'base must be an int >= 0', where)
        _need(x.size is None or (_is_int(x.size) and x.size > 0),
              SchemaError, 'size must be None or an int > 0', where)
        _need(x.base + (x.size or 1) - 1 <= _UINT64, SchemaError,
              'base + size wraps 64 bits', where)
        _need(_is_int(x.priority) and _PRIO_MIN <= x.priority <= _PRIO_MAX,
              SchemaError, 'priority must be a 32-bit int', where)
        if x.container is not None:
            if x.container in self.view_ids:
                return
            c = self.mem.by_id.get(x.container)
            _need(c is not None, UnknownReferenceError,
                  f'container {x.container!r} does not resolve', where)
            _need(c.kind == 'container', SchemaError,
                  f'container {c.id!r} is a {c.kind!r} node', where)
            if x.size is not None:
                _need(x.base + x.size <= c.size, SchemaError,
                      f'does not fit in container {c.id!r}', where)

    # IRQ links

    def check_irq_links(self) -> None:
        used = {}
        linked = set()
        for link in self.m.irq_links:
            at = f'irq_links.{link.id}'
            _need(isinstance(link, IRQLink), SchemaError, 'not an IRQLink',
                  at)
            _need(isinstance(link.invert, bool), SchemaError,
                  'invert must be a bool', f'{at}.invert')
            src = self._irq_end(link.source, 'source', at)
            self._irq_end(link.target, 'target', at)
            if src in used:
                raise SchemaError(f'{at}: output {src} already drives '
                                  f'{used[src]} (one input per output line; '
                                  'use a splitter)', at=at)
            used[src] = at
            linked.add((link.source.device, link.source.line))
        for d in self.enabled.values():
            for o in d.irq_out:
                if (d.id, o.name) not in linked and \
                        (d.id, o.line) not in linked:
                    self.warn('IRQ-UNCONNECTED', f'devices.{d.id}',
                              f'irq_out {o.name!r} (line {o.line!r}) has no '
                              'link')

    def _irq_end(self, ref: Any, what: str, at: str) -> tuple:
        where = f'{at}.{what}'
        _need(isinstance(ref, IRQRef) and _sid(ref.device) and
              ((_is_int(ref.line) and ref.line >= 0) or _sid(ref.line)) and
              ref.kind in ('irq', 'gpio'), SchemaError,
              'an IRQRef(device, line >= 0 or name, irq|gpio)', where)
        _need(ref.device in self.enabled, UnknownReferenceError,
              f'device {ref.device!r} is no enabled device', where)
        dev = self.enabled[ref.device]
        line = _irq_line(dev, ref, what, self.ctrl.get(dev.id, ()), where)
        return (dev.id, ref.kind) + line

    # firmware

    def check_firmware(self) -> None:
        for i, f in enumerate(self.m.firmware):
            self._check_firmware_image(f, f'firmware[{i}]')

    def _check_firmware_image(self, f: Any, at: str) -> None:
        _need(isinstance(f, FirmwareImage), SchemaError,
              'not a FirmwareImage', at)
        _need(isinstance(f.provenance, Provenance), SchemaError,
              'provenance must be a Provenance', at)
        _need(isinstance(f.path, str) and os.path.isfile(f.path),
              SchemaError, f'{f.path!r} is not a file', at)
        _need(f.format in ('elf', 'raw'), SchemaError,
              f'unknown format {f.format!r}', at)
        if f.view is not None:
            _need(_sid(f.view), SchemaError, 'view must be a view id', at)
            _need(f.view in self.view_ids, UnknownReferenceError,
                  f'view {f.view!r} does not resolve', at)
        _need(_is_int(f.offset) and 0 <= f.offset <= _UINT64, SchemaError,
              'offset must be an int >= 0', at)
        _need(_is_int(f.load_address_offset) and
              0 <= f.load_address_offset <= _UINT64, SchemaError,
              'load_address_offset must be an int >= 0', at)
        if f.cpu is not None:
            _need(f.cpu in self.enabled, UnknownReferenceError,
                  f'cpu {f.cpu!r} is no enabled device', at)
            _need(self.enabled[f.cpu].role == 'cpu', SchemaError,
                  f'{f.cpu!r} is not a CPU', at)
        if f.format == 'elf':
            _need(f.load_address is None, SchemaError,
                  'an ELF image has no load_address', at)
            _need(f.offset == 0, SchemaError,
                  'an ELF image has no file offset (use '
                  'load_address_offset)', at)
            _check_elf(f.path, self.m.target, at)
            return
        _need(_is_int(f.load_address) and
              0 <= f.load_address <= _UINT64, SchemaError,
              'a raw image needs a load_address', at)
        _need(f.load_address_offset == 0, SchemaError,
              'a raw image has no load_address_offset (use load_address)',
              at)
        _need(f.cpu is None or f.load_address != 0, SchemaError,
              'a raw image at 0 with a cpu: the loader device cannot set '
              'the PC to 0; leave cpu None if the CPU resets there', at)
        full = os.path.getsize(f.path)
        _need(full > 0, SchemaError, 'the image is empty', at)
        _need(f.offset < full, SchemaError,
              'offset is at or past the end of the image', at)
        self._in_ram(f.load_address, full - f.offset, at, f.view)

    def _in_ram(self, base: int, size: int, at: str,
                view_id: str | None = None) -> None:
        """
        `SchemaError` unless [base, base+size) resolves to one RAM/ROM
        leaf in the QEMU flatview of the target address space: leaves
        are rendered in priority order (containers and aliases are
        transparent, view base and device MMIO mappings are leaves).
        """
        lo, hi = base, base + size
        view = None if view_id is None else self.view_by_id[view_id]
        mem = self.mem.by_id
        mem_order = {n.id: i for i, n in enumerate(self.m.memory)}
        children: dict = {}
        for n in self.m.memory:
            children.setdefault(n.container, []).append(n)
        mmios: dict = {}
        order = len(self.m.memory)
        for d in self.m.devices:
            if not d.enabled:
                continue
            for x in d.mmio:
                mmios.setdefault(x.container, []).append((d, x, order))
                order += 1
        segments: list = []     # sorted disjoint (start, end, ram id|None)

        def clip_range(start, end, clip):
            a, b = max(start, clip[0]), min(end, clip[1])
            return (a, b) if a < b else None

        def fill(start, end, leaf):
            nonlocal segments
            if start >= end:
                return
            out, cur = [], start
            for s, e, old in segments:
                if e <= cur:
                    out.append((s, e, old))
                    continue
                if s >= end:
                    if cur < end:
                        out.append((cur, end, leaf))
                        cur = end
                    out.append((s, e, old))
                    continue
                if s > cur:
                    out.append((cur, min(s, end), leaf))
                out.append((s, e, old))
                cur = max(cur, e)
            if cur < end:
                out.append((cur, end, leaf))
            segments = out

        def render_mmio(d, x, origin, clip):
            start = origin + x.base
            size = x.size if x.size is not None else self.sizes.get(
                (d.id, x.region))
            if size is None:
                # skipped in this pass, as by _overlaps; prepare re-runs
                # the firmware range check after Python peripheral and
                # svd_stub sizes are resolved (qom sizes unknown to the
                # IR stay skipped)
                return
            end = start + size
            cl = clip_range(start, end, clip)
            if cl is not None:
                fill(cl[0], cl[1], None)

        def render_node(node_id, origin, clip):
            n = mem[node_id]
            cl = clip_range(origin, origin + n.size, clip)
            if cl is None:
                return
            if n.kind == 'alias':
                # follow one alias step: each alias maps target offset
                # alias_offset at its own address; the target origin is
                # shifted by it (chained aliases keep their own shifts)
                end = n.alias_of
                if end in mem:
                    render_node(end, origin - n.alias_offset, cl)
                elif end in self.shared_ids:
                    fill(cl[0], cl[1], f'shared:{n.id}')
                else:
                    fill(cl[0], cl[1], None)
                return
            if n.kind == 'container':
                render_children(node_id, origin, cl)
                return
            fill(cl[0], cl[1], n.id)

        def render_children(container, origin, clip):
            items = [(n.priority, mem_order[n.id], n)
                     for n in children.get(container, ())]
            items += [(x.priority, ins, (d, x))
                      for d, x, ins in mmios.get(container, ())]
            items.sort(key=lambda it: (-it[0], -it[1]))
            for _, _ins, obj in items:
                if isinstance(obj, MemoryNode):
                    render_node(obj.id, origin + obj.base, clip)
                else:
                    render_mmio(obj[0], obj[1], origin, clip)

        def render_system(clip):
            render_children(None, 0, clip)

        def render_view(view, clip):
            items = [(n.priority, mem_order[n.id], n)
                     for n in children.get(view.id, ())]
            items += [(x.priority, ins, (d, x))
                      for d, x, ins in mmios.get(view.id, ())]
            if view.base == 'system':
                items.append((view.base_priority, -1, None))
            items.sort(key=lambda it: (-it[0], -it[1]))
            for _, _ins, obj in items:
                if obj is None:
                    render_system(clip)
                elif isinstance(obj, MemoryNode):
                    render_node(obj.id, obj.base, clip)
                else:
                    render_mmio(obj[0], obj[1], 0, clip)

        if view is None:
            render_system((lo, hi))
        else:
            render_view(view, (lo, hi))
        segments.sort()
        cur, ram_id = lo, None
        for s, e, leaf in segments:
            if s != cur or leaf is None:
                cur = -1
                break
            if ram_id is None:
                ram_id = leaf
            elif leaf != ram_id:
                cur = -1
                break
            cur = e
        if cur == hi and ram_id is not None:
            return
        where = ('the system memory' if view is None
                 else f'view {view.id!r}')
        raise SchemaError(f'{at}: {base:#x}+{size:#x} is not inside one RAM '
                          f'or ROM node (or an alias of one) in {where}',
                          at=at)

    def check_boot(self) -> None:
        b = self.m.boot
        if b is None:
            return
        at = 'boot'
        _need(isinstance(b, BootSpec), SchemaError, 'not a BootSpec', at)
        _need(b.mode in ('firmware', 'direct'), SchemaError,
              f'unknown boot mode {b.mode!r}', at)
        _need(b.entry_cpu is None or _sid(b.entry_cpu), SchemaError,
              'entry_cpu must be None or a CPU id', at)
        if b.entry_cpu is not None:
            _need(b.entry_cpu in self.enabled, UnknownReferenceError,
                  f'entry_cpu {b.entry_cpu!r} is no enabled device', at)
            _need(self.enabled[b.entry_cpu].role == 'cpu', SchemaError,
                  f'{b.entry_cpu!r} is not a CPU', at)
        for i, im in enumerate(b.images):
            self._check_firmware_image(im, f'boot.images[{i}]')
        if b.mode == 'firmware':
            _need(b.direct is None, SchemaError,
                  'a firmware boot has no direct block', at)
        else:
            _need(b.direct is not None, SchemaError,
                  'a direct boot needs its direct block', at)
            _need(b.entry_cpu is not None, SchemaError,
                  'a direct boot needs entry_cpu', at)
        if b.direct is not None:
            d = b.direct
            _need(isinstance(d, DirectBoot), SchemaError,
                  'direct must be a DirectBoot', at)
            _need(_sid(d.kernel), SchemaError,
                  'direct.kernel must be a non-empty str', at)
            _need(d.initrd is None or _sid(d.initrd), SchemaError,
                  'direct.initrd must be None or a non-empty str', at)
            _need(d.dtb is None or _sid(d.dtb) or
                  isinstance(d.dtb, SourceRef), SchemaError,
                  'direct.dtb must be None, a non-empty str or a SourceRef',
                  at)
            _need(d.cmdline is None or isinstance(d.cmdline, str),
                  SchemaError, 'direct.cmdline must be None or a str', at)
            _need(isinstance(d.secure_boot, bool), SchemaError,
                  'direct.secure_boot must be a bool', at)
            _need(d.psci_conduit in ('disabled', 'smc', 'hvc', None),
                  SchemaError, f'unknown psci_conduit {d.psci_conduit!r}',
                  at)


def _check_bus_address(d: DeviceNode, b: BusNode, at: str) -> str:
    """
    `SchemaError` unless the bus ``b`` of ``d`` lowers ``d.bus_address``
    (module docstring); returns the QOM property it sets.
    """
    _need(b.kind != 'sysbus', SchemaError,
          f'bus_address on the sysbus {b.id!r}: a sysbus device is placed '
          'by its mmio mappings', at)
    conv = _BUS_ADDRESS.get(b.kind)
    _need(conv is not None, SchemaError,
          f'bus {b.id!r} of kind {b.kind!r} has no bus_address convention '
          f'(known kinds: {", ".join(sorted(_BUS_ADDRESS))})', at)
    prop, high = conv
    _need(d.bus_address <= high, SchemaError,
          f'bus_address {d.bus_address:#x} is out of range for the '
          f'{b.kind!r} property {prop!r} (at most {high:#x})', at)
    _need(prop not in d.props, SchemaError,
          f'props.{prop} and bus_address both set the {b.kind!r} address; '
          'give bus_address only', at)
    return prop


def _irq_line(dev: DeviceNode, ref: IRQRef, what: str, ctrls: Any,
              at: str) -> tuple:
    """
    The (list name or None, index) ``ref`` names on ``dev``: an ``irq``
    source is a sysbus IRQ output (name ``sysbus``), anything else a
    qdev GPIO line of the unnamed or a named list.
    """
    if what == 'source':
        if dev.role == 'cpu':
            _need(dev.impl == 'qom' and ref.kind == 'gpio', SchemaError,
                  f'{dev.id!r} is a CPU: its output lines are gpio lines '
                  f'(kind "gpio"), not {ref.kind!r}', at)
            line = ref.line
            if isinstance(line, str):
                mt = _GPIO_LINE.match(line)
                _need(mt is not None, SchemaError,
                      f'line {line!r} of CPU {dev.id!r} is not NAME[N]', at)
                num = int(mt.group(2))
                _need(num <= _PRIO_MAX, SchemaError,
                      f'line {line!r} of CPU {dev.id!r} is out of range '
                      f'(0..{_PRIO_MAX})', at)
                return (mt.group(1), num)
            _need(line <= _PRIO_MAX, SchemaError,
                  f'line {line} of CPU {dev.id!r} is out of range '
                  f'(0..{_PRIO_MAX})', at)
            return (None, line)
        _need(dev.impl in ('qom', 'python'), SchemaError,
              f'{dev.id!r} (impl {dev.impl!r}, role '
              f'{dev.role!r}) has no wired output', at)
        _need(dev.impl != 'python' or ref.kind == 'irq', SchemaError,
              f'{dev.id!r} is a Python peripheral: its outputs are sysbus '
              f'IRQs (kind "irq"), not {ref.kind!r} lines (qemu:D45)', at)
        decl = dev.irq_out
    else:
        _need(dev.impl == 'qom', SchemaError,
              f'{dev.id!r} (impl {dev.impl!r}) has no input line', at)
        decl = dev.irq_in
    line = ref.line
    if isinstance(line, str):
        hit = next((x.line for x in decl if x.name == line), None)
        if hit is None and what == 'target':
            for c in ctrls:
                if line in c.line_names:
                    hit = c.line_names.index(line)
        if hit is None and ref.kind == 'gpio' and \
                any(x.line == line for x in decl):
            hit = line          # a declared NAME[N] line value
        _need(hit is not None, UnknownReferenceError,
              f'line {line!r} is declared nowhere on {dev.id!r}', at)
        if isinstance(hit, str):
            mt = _GPIO_LINE.match(hit)
            _need(ref.kind == 'gpio' and mt is not None, SchemaError,
                  f'line {line!r} names {hit!r}, not a number', at)
            return (mt.group(1), int(mt.group(2)))
        line = hit
    else:
        nums = [x.line for x in decl if _is_int(x.line)]
        if not (what == 'target' and ctrls):
            _need(line in nums, SchemaError,
                  f'line {line} is out of range: not among the declared '
                  f'{what} lines {nums} of {dev.id!r} (declare it in '
                  f'{"irq_out" if what == "source" else "irq_in"})', at)
    if what == 'target' and ctrls:
        n = max(c.num_lines for c in ctrls)
        _need(line < n, SchemaError,
              f'line {line} is outside the controller\'s {n} lines', at)
    if what == 'source' and ref.kind == 'irq':
        return ('sysbus', line)
    return (None, line)


def _check_registers(block: RegisterBlock, at: str) -> None:
    """The normal form of a register block (section 2.4)."""
    where = f'{at}.registers'
    _need(_sid(block.id), SchemaError, 'a register block needs an id', where)
    _need(block.endian in ('little', 'big'), RegisterSchemaError,
          f'endian {block.endian!r}', where)
    _need(block.width in (8, 16, 32, 64), RegisterSchemaError,
          f'width {block.width}', where)
    names = set()
    spans = []
    for r in block.registers:
        qn = '.'.join(r.cluster_path + (r.name,))
        rat = f'{at}.registers.{qn}'
        _need(r.dim is None and r.derived_from is None, NormalizeError,
              'dim/derived_from left: normalize the block first', rat)
        if qn in names:
            raise DuplicateNameError(f'{rat}: duplicate register name',
                                     at=rat)
        names.add(qn)
        _need(r.width in (8, 16, 32, 64), RegisterSchemaError,
              f'width {r.width} is not 8, 16, 32 or 64', rat)
        _need(_is_int(r.offset) and r.offset >= 0, RegisterSchemaError,
              'offset must be an int >= 0', rat)
        lim = 1 << r.width
        _need(_is_int(r.reset) and 0 <= r.reset < lim and
              _is_int(r.reset_mask) and 0 <= r.reset_mask < lim,
              RegisterSchemaError, 'reset and reset_mask are resolved '
              f'{r.width}-bit values', rat)
        spans.append((r.offset, r.offset + r.width // 8, qn))
        fnames, fbits = set(), 0
        for f in r.fields:
            fat = f'{at}.{qn}.{f.name}'
            _need(f.dim is None, NormalizeError,
                  'dim left: normalize the block first', fat)
            if f.name in fnames:
                raise DuplicateNameError(f'{fat}: duplicate field name',
                                         at=fat)
            fnames.add(f.name)
            _need(_is_int(f.lsb) and _is_int(f.width) and f.lsb >= 0 and
                  f.width > 0 and f.lsb + f.width <= r.width,
                  RegisterSchemaError, f'bits {f.lsb}+{f.width} outside the '
                  f'{r.width}-bit register', fat)
            m = ((1 << f.width) - 1) << f.lsb
            if fbits & m:
                raise RegisterConflictError(f'{fat}: overlaps another field',
                                            at=fat)
            fbits |= m
    spans.sort()
    for (a0, a1, an), (b0, _, bn) in zip(spans, spans[1:]):
        if b0 < a1:
            raise RegisterConflictError(f'{where}: {an} and {bn} overlap',
                                        at=where)


def _mappings(machine: MachineIR, sizes: Mapping) -> dict:
    """
    Every mapping with a known size by container (None: the system
    memory): (label, start, end, priority).  ``sizes`` adds the size of
    a device region the IR does not state.
    """
    out = {}
    for n in machine.memory:
        out.setdefault(n.container, []).append(
            (f'memory.{n.id}', n.base, n.base + n.size, n.priority))
    for d in machine.devices:
        if not d.enabled:
            continue
        for x in d.mmio:
            size = x.size if x.size is not None else sizes.get(
                (d.id, x.region))
            if size is None:
                continue
            out.setdefault(x.container, []).append(
                (f'devices.{d.id}.mmio[{x.region}]', x.base, x.base + size,
                 x.priority))
    return out


def _overlaps(machine: MachineIR, sizes: Mapping) -> frozenset:
    """
    `AddressOverlapError` for two mappings of one container that overlap
    at equal priority; else the labels of the mappings that overlap
    another one (at another priority), which are mapped with an
    explicit priority.
    """
    hit = set()
    for cont, items in _mappings(machine, sizes).items():
        items.sort(key=lambda x: x[1])
        for i, (la, a0, a1, pa) in enumerate(items):
            for lb, b0, b1, pb in items[i + 1:]:
                if b0 >= a1:
                    break
                if pa == pb:
                    where = cont or 'the system memory'
                    raise AddressOverlapError(
                        f'{la} [{a0:#x}, {a1:#x}) and {lb} [{b0:#x}, '
                        f'{b1:#x}) overlap in {where} at the same priority '
                        f'{pa}', at=la)
                hit.update((la, lb))
    return frozenset(hit)


def validate_machine(machine: MachineIR, *,
                     sizes: Mapping | None = None) -> tuple:
    """
    Validate a final `MachineIR` (overrides applied) in pure Python; see
    the module docstring for the rules.  Returns the warnings as
    `Diagnostic`s and raises the first error.  ``sizes`` maps ``(device
    id, region)`` to a region size the IR does not state, for the
    overlap and device alias window checks; a mapping whose size stays
    unknown is skipped by both here.  `prepare` calls this without
    ``sizes``, then, once it has the register blocks' descriptors and
    the Python peripherals' regions, repeats the overlap check with
    their sizes and checks every alias of a device region strictly (an
    unknown size is `SchemaError` there).
    """
    if not isinstance(machine, MachineIR):
        raise TypeError(f'not a MachineIR: {type(machine).__name__}')
    m = _normalize_links(machine)
    v = _Validator(m, sizes or {})
    v.check_ids()
    v.check_top()
    v.check_views()
    v.check_shared()
    v.check_memory()
    v.check_clocks()
    v.check_buses()
    v.check_controllers()
    v.check_can_buses()
    v.check_netdevs()
    v.check_devices()
    v.check_irq_links()
    v.check_firmware()
    v.check_boot()
    _overlaps(m, sizes or {})
    return tuple(v.diags)


def _shadow_validator(machine: MachineIR, sizes: Mapping) -> '_Validator':
    """A validator whose `_Validator._in_ram` sees ``sizes``."""
    v = _Validator(machine, sizes)
    v.check_views()
    v.check_shared()
    v.mem = _Memory(machine.memory, v.view_ids)
    return v


def _check_firmware_shadow(machine: MachineIR, sizes: Mapping) -> None:
    """
    Re-run the raw firmware range check with the region sizes `prepare`
    resolved (Python peripheral REGIONS and svd_stub descriptors).  The
    pure validation pass skipped device MMIO mappings whose IR size is
    None; here those known sizes take part in flatview shadowing.
    """
    v = _shadow_validator(machine, sizes)

    def check(f, at):
        if not isinstance(f, FirmwareImage) or f.format != 'raw' or \
                not isinstance(f.path, str) or not os.path.isfile(f.path):
            return
        v._in_ram(f.load_address, os.path.getsize(f.path) - f.offset, at,
                  f.view)
    for i, f in enumerate(machine.firmware):
        check(f, f'firmware[{i}]')
    if machine.boot is not None:
        for i, im in enumerate(machine.boot.images):
            check(im, f'boot.images[{i}]')


# Direct boot (D69)

# The targets whose direct boot is lowered, and their layout (the
# AArch32 Linux boot protocol, as hw/arm/boot.c places it): the kernel
# at RAM base + KERNEL_LOAD_ADDR, the initrd at the page above
# max(base + min(size / 2, 128 MiB), kernel end), the DTB at the page
# after the initrd; r0 = 0, r1 = 0xffffffff (no machine number: the DTB
# names the board), r2 = the DTB address, PC = the kernel.
_DIRECT_TARGETS = frozenset({'arm'})
_ARM_KERNEL_OFFSET = 0x10000
_ARM_INITRD_MAX = 128 << 20
_BOOT_PAGE = 0x1000
_PSCI_CONDUITS = FrozenMap({'disabled': 0, 'smc': 1, 'hvc': 2})
# the PSCI 0.2+ function ids of QEMU's PSCI (target/arm/kvm-consts.h)
# for an AArch32 kernel, written to /psci as hw/arm/boot.c does.  The
# compatible claims PSCI 1.0: QEMU's TCG implements PSCI 1.1
# (arm_cpu_initfn sets psci_version to 1.1 under TCG, and no property
# lowers it); the PSCI version a KVM CPU reports is not consulted, as
# pyqemu runs TCG.
_PSCI_FN = (('cpu_suspend', 0x8400_0001), ('cpu_off', 0x8400_0002),
            ('cpu_on', 0x8400_0003), ('migrate', 0x8400_0005))
_PSCI_COMPAT = b'arm,psci-1.0\x00arm,psci-0.2\x00arm,psci\x00'


@dataclass(frozen=True)
class DirectBootPlan(FrozenValue):
    """
    The lowering of a direct `BootSpec` (D69), computed by `prepare`
    without QEMU: ``ram`` the memory node the images go to (``ram_base``,
    ``ram_size``), ``kernel``/``initrd`` (address, size, SHA-256 of the
    file, checked again when the build loads it), ``dtb`` the patched
    DTB and ``dtb_address``, ``entry`` the entry CPU's PC and
    ``registers`` its reset registers (gdb stub numbers), ``cpu_props``
    the QOM properties each CPU node gets for the secondary-CPU bring-up
    (``psci-conduit``, ``start-powered-off``).
    """

    ram: str
    ram_base: int
    ram_size: int
    kernel_address: int
    kernel_size: int
    kernel_sha256: str
    initrd_address: int | None
    initrd_size: int
    initrd_sha256: str | None
    dtb_address: int
    dtb: bytes
    entry: int
    registers: Mapping[int, int]
    cpu_props: Mapping[str, Mapping[str, Any]]


def _read_boot_file(path: str, what: str, at: str) -> bytes:
    _need(isinstance(path, str) and os.path.isfile(path), SchemaError,
          f'direct.{what} {path!r} is not a file', at)
    with open(path, 'rb') as fh:
        data = fh.read()
    _need(len(data) > 0, SchemaError, f'direct.{what} {path!r} is empty',
          at)
    return data


def _boot_dtb(d: DirectBoot, dtbs: Mapping, at: str) -> bytes:
    """The unpatched DTB bytes of ``d.dtb``: a file or a compiled DTS."""
    _need(d.dtb is not None, SchemaError,
          'a direct boot needs a dtb: the Python direct boot passes no '
          'ATAGs (D69)', at)
    if isinstance(d.dtb, str):
        return _read_boot_file(d.dtb, 'dtb', at)
    _need(d.dtb.kind == 'dts', SchemaError,
          f'direct.dtb names a {d.dtb.kind} input, not a dts', at)
    art = dtbs.get(d.dtb.catalog_id)
    _need(art is not None, SchemaError,
          f'direct.dtb {d.dtb.catalog_id!r}: pass its compiled DTB as '
          f'prepare(dtbs={{{d.dtb.catalog_id!r}: '
          'InputCache.compile_dtb(...)}) (D63)', at)
    data = art if isinstance(art, (bytes, bytearray)) else \
        getattr(art, 'data', None)
    _need(isinstance(data, (bytes, bytearray)), SchemaError,
          f'dtbs[{d.dtb.catalog_id!r}] is not a DtbArtifact or bytes', at)
    return bytes(data)


def _boot_ram(machine: MachineIR, v: '_Validator', at: str) -> MemoryNode:
    """The largest RAM node mapped in the system memory (not a view)."""
    best = None
    for n in machine.memory:
        if n.kind != 'ram':
            continue
        chain = v.mem.chain(n)
        top = chain[-1] if chain else n
        if top.container is not None:
            continue
        if best is None or n.size > best.size:
            best = n
    _need(best is not None, SchemaError,
          'a direct boot needs a RAM node in the system memory', at)
    return best


def _page_up(x: int) -> int:
    return (x + _BOOT_PAGE - 1) & ~(_BOOT_PAGE - 1)


def _boot_cpu_links(machine: MachineIR, at: str) -> None:
    """
    NotImplementedError if an enabled CPU has a ``memory`` or
    ``secure-memory`` link: its address space is then not the system
    memory the images are written to and the RAM is chosen from, so the
    kernel could land where the CPU does not see it (STM32MP1: DDR only
    behind a view).  This layer does not load into a view: such a
    machine provides a direct-boot variant with its RAM in the system
    memory and no CPU view links (D78, U417; the STM32MP157C-DK2's
    ``prepare_machine(direct=...)``).
    """
    for n in machine.devices:
        if not n.enabled or n.role != 'cpu':
            continue
        linked = sorted(k for k in n.links
                        if k in ('memory', 'secure-memory'))
        if linked:
            _unsupported(at, f'CPU {n.id!r} links {", ".join(linked)}: '
                         'the Python direct boot writes the system memory, '
                         'which is not that CPU\'s address space; a direct '
                         'boot into a view is not lowered: use the '
                         'machine\'s direct-boot variant, its RAM in the '
                         'system memory and no CPU view links (D78, U417)')


def _boot_firmware(machine: MachineIR, ranges: tuple, at: str) -> None:
    """
    `SchemaError` for a ``firmware`` image beside a direct boot that
    sets a PC (two PC setters at reset) or a raw one that overlaps the
    kernel, initrd or DTB.  An ELF image's ranges are not read here.
    """
    for i, f in enumerate(machine.firmware):
        fat = f'firmware[{i}]'
        _need(f.cpu is None, SchemaError,
              f'{fat} sets the PC of {f.cpu!r} beside the direct boot, '
              'which sets the entry CPU\'s', at)
        if f.format != 'raw':
            continue
        lo = f.load_address
        hi = lo + os.path.getsize(f.path) - f.offset
        for what, a, size in ranges:
            if not size:
                continue    # no initrd: its slot is the DTB's address
            _need(hi <= a or a + size <= lo, SchemaError,
                  f'{fat} [{lo:#x}, {hi:#x}) overlaps the direct-boot '
                  f'{what} [{a:#x}, {a + size:#x})', at)


def _direct_boot_plan(machine: MachineIR, dtbs: Mapping,
                      sizes: Mapping) -> tuple:
    """
    ``(plan, diagnostics)``: the `DirectBootPlan` of ``machine.boot`` if
    it is a direct boot on a target in ``_DIRECT_TARGETS`` (else None;
    the build refuses an unlowered direct boot) and its warnings.
    Reads and checks the files, patches the DTB
    (`pyqemu.dts.fixup_boot_fdt`, ``/psci`` for an ``smc``/``hvc``
    conduit) and checks that every image lands in one RAM leaf of the
    system memory; `SchemaError`, `DtsCompileError` for a bad DTB,
    NotImplementedError for a CPU that links a view (`_boot_cpu_links`).
    """
    b = machine.boot
    if b is None or b.mode != 'direct' or \
            machine.target not in _DIRECT_TARGETS:
        return None, ()
    # pylint: disable-next=import-outside-toplevel
    from .dts import FdtEditor, fixup_boot_fdt, read_fdt, write_fdt
    at = 'boot.direct'
    d = b.direct
    _boot_cpu_links(machine, at)
    v = _shadow_validator(machine, sizes)
    kernel = _read_boot_file(d.kernel, 'kernel', at)
    initrd = None if d.initrd is None else \
        _read_boot_file(d.initrd, 'initrd', at)
    tree = read_fdt(_boot_dtb(d, dtbs, at))
    ram = _boot_ram(machine, v, at)
    base = v.mem.absolute(ram)
    end = base + ram.size
    kaddr = base + _ARM_KERNEL_OFFSET
    _need(kaddr + len(kernel) <= end, SchemaError,
          f'the kernel ({len(kernel):#x} bytes at {kaddr:#x}) does not fit '
          f'RAM node {ram.id!r} ({base:#x}+{ram.size:#x})', at)
    iaddr = _page_up(max(base + min(ram.size // 2, _ARM_INITRD_MAX),
                         kaddr + len(kernel)))
    isize = 0 if initrd is None else len(initrd)
    _need(iaddr + isize <= end, SchemaError,
          f'the initrd ({isize:#x} bytes at {iaddr:#x}) does not fit RAM '
          f'node {ram.id!r}', at)
    # hw/arm/boot.c keeps the DT's bootargs for an empty command line
    tree = fixup_boot_fdt(tree, memory=(base, ram.size),
                          cmdline=d.cmdline or None,
                          initrd=None if initrd is None else (iaddr, isize))
    if d.psci_conduit in ('smc', 'hvc'):
        ed = FdtEditor(tree)
        ed.del_node('/psci')
        ed.add_node('/psci')
        ed.set_prop('/psci', 'compatible', _PSCI_COMPAT)
        ed.set_prop('/psci', 'method', d.psci_conduit.encode() + b'\x00')
        for name, fn in _PSCI_FN:
            ed.set_prop('/psci', name, fn.to_bytes(4, 'big'))
        tree = ed.tree()
    dtb = write_fdt(tree)
    daddr = _page_up(iaddr + isize)
    _need(daddr + len(dtb) <= end, SchemaError,
          f'the DTB ({len(dtb):#x} bytes at {daddr:#x}) does not fit RAM '
          f'node {ram.id!r}', at)
    v._in_ram(kaddr, len(kernel), f'{at}.kernel')
    if initrd is not None:
        v._in_ram(iaddr, isize, f'{at}.initrd')
    v._in_ram(daddr, len(dtb), f'{at}.dtb')
    _boot_firmware(machine, (('kernel', kaddr, len(kernel)),
                             ('initrd', iaddr, isize),
                             ('DTB', daddr, len(dtb))), at)
    cpus = [n for n in machine.devices if n.enabled and n.role == 'cpu']
    props = {}
    diags = []
    if d.psci_conduit is not None:
        for n in cpus:
            p = {'psci-conduit': _PSCI_CONDUITS[d.psci_conduit]}
            if n.id != b.entry_cpu:
                p['start-powered-off'] = True
            for k in p:
                _need(k not in n.props, SchemaError,
                      f'CPU {n.id!r} sets {k!r}, which '
                      'boot.direct.psci_conduit sets', at)
            props[n.id] = p
    if len(cpus) > 1 and d.psci_conduit in (None, 'disabled'):
        what = ('the secondary CPUs start at their reset vector as the IR '
                'builds them (no secondary boot stub)'
                if d.psci_conduit is None else
                'the secondary CPUs stay powered off (no PSCI CPU_ON)')
        diags.append(Diagnostic(
            'warning', 'DIRECT-SMP-NO-PSCI', at,
            f'{at}: {len(cpus)} CPUs and psci_conduit '
            f'{d.psci_conduit!r}: {what}'))
    plan = DirectBootPlan(
        ram=ram.id, ram_base=base, ram_size=ram.size,
        kernel_address=kaddr, kernel_size=len(kernel),
        kernel_sha256=hashlib.sha256(kernel).hexdigest(),
        initrd_address=None if initrd is None else iaddr,
        initrd_size=isize,
        initrd_sha256=(None if initrd is None else
                       hashlib.sha256(initrd).hexdigest()),
        dtb_address=daddr, dtb=dtb, entry=kaddr,
        registers={0: 0, 1: 0xffff_ffff, 2: daddr}, cpu_props=props)
    return plan, tuple(diags)


# The plan

@dataclass(frozen=True)
class ConstructionPlan(FrozenValue):
    """
    A validated machine, ready to lower (`prepare`).  ``machine`` is the
    final IR (aliases resolved, overrides applied), ``report`` the merge
    report, ``hooks`` the validated hook bindings, ``descriptors`` the
    register-block descriptor of every enabled ``svd_stub`` device,
    ``diagnostics`` every warning (alias resolution, validation, the
    descriptors' ``REG-UNMODELLED``/``REG-HOOK-UNBOUND``), ``devices``
    the construction order of the enabled devices, ``clocks`` that of
    the clocks, ``memory`` that of the non-alias memory nodes and
    ``aliases`` that of the aliases, ``cpus`` the number of enabled
    ``role="cpu"`` devices and CPU-creating (``armv7m``) devices, U506
    (the ``cpus=`` option of
    `Machine.local`/``spawn``, D67), ``overlapping`` the mappings that
    overlap another one (mapped with an explicit priority),
    ``direct_boot`` the `DirectBootPlan` of a direct boot (D69) or None.
    """

    machine: MachineIR
    report: MergeReport
    hooks: tuple[HookBinding, ...]
    descriptors: Mapping[str, RegBlockDescriptor]
    diagnostics: tuple[Diagnostic, ...]
    devices: tuple[str, ...]
    clocks: tuple[str, ...]
    memory: tuple[str, ...]
    aliases: tuple[str, ...]
    cpus: int
    overlapping: frozenset = frozenset()
    direct_boot: DirectBootPlan | None = None

    @property
    def machine_props(self) -> dict:
        """The ``props=`` option of `Machine.local`/``spawn`` (D27)."""
        return dict(self.machine.props)


def _topo(items: list, deps: Callable, what: str) -> tuple:
    """``items`` (ids) ordered so that ``deps(id)`` come first."""
    order, state = [], {}

    def visit(i, path):
        if state.get(i) == 2:
            return
        if state.get(i) == 1:
            raise SchemaError(f'{what}: dependency cycle {path + [i]}',
                              at=f'{what}.{i}')
        state[i] = 1
        for j in deps(i):
            visit(j, path + [i])
        state[i] = 2
        order.append(i)
    for i in items:
        visit(i, [])
    return tuple(order)


def _check_hook_rules(machine: MachineIR, bindings: tuple) -> None:
    """The construction rules of hooks beyond `validate_hooks`."""
    devs = {d.id: d for d in machine.devices}
    for b in bindings:
        at = b.path
        dev = devs[b.device]
        if b.hook.phase == 'runtime':
            if b.kind != 'device' and dev.impl == 'qom':
                raise UnsupportedHookError(
                    f'{at}: runtime register/field hook {b.hook.id!r} on a '
                    'QOM device: only an svd_stub block has a C hook surface',
                    at=at)
            continue
        # validate_hooks refuses any other construct-phase mode (D43)
        _need(b.hook.mode == 'construct', UnsupportedHookError,
              f'construct-phase hook mode {b.hook.mode!r} is not '
              '"construct"', at)
        _need(b.kind == 'device', UnsupportedHookError,
              f'construct hook {b.hook.id!r} targets a {b.kind}: a '
              'construction hook targets a device', at)
        _need(dev.impl in ('qom', 'python') and dev.role != 'cpu',
              UnsupportedHookError,
              f'construct hook {b.hook.id!r} on {dev.id!r} (impl '
              f'{dev.impl!r}, role {dev.role!r}): only a qom or python '
              'device that is not the CPU has a construction a hook can '
              'change', at)


def _import_class(ref: str, at: str) -> type:
    mod, _, name = ref.partition(':')
    try:
        cls = getattr(importlib.import_module(mod), name)
    except Exception as e:   # pylint: disable=broad-except
        raise UnknownReferenceError(f'{at}: cannot import {ref!r}: {e}',
                                    at=at) from e
    _need(isinstance(cls, type) and issubclass(cls, Peripheral),
          SchemaError, f'{ref!r} is not a pyqemu Peripheral class', at)
    return cls


def _peripheral_sizes(machine: MachineIR) -> dict:
    """Region sizes of the Python peripherals, checked against mmio."""
    sizes = {}
    for d in machine.devices:
        if not d.enabled or d.impl != 'python':
            continue
        at = f'devices.{d.id}'
        cls = _import_class(d.python.class_ref, at)
        regions = getattr(cls, 'REGIONS', None)
        _need(isinstance(regions, (tuple, list)) and
              all(isinstance(r, MMIORegion) for r in regions), SchemaError,
              f'{d.python.class_ref}.REGIONS is not a tuple of MMIORegion',
              at)
        for x in d.mmio:
            _need(x.region < len(regions), SchemaError,
                  f'mmio region {x.region}: the class has {len(regions)} '
                  'regions', at)
            size = regions[x.region].size
            _need(x.size is None or x.size == size, SchemaError,
                  f'mmio region {x.region} size {x.size!r} is not the '
                  f'class region\'s {size:#x}', at)
            sizes[(d.id, x.region)] = size
        _check_irq_outputs(cls, d, at)
        _check_clock_ports(cls, d, at)
    return sizes


def _check_irq_outputs(cls: type, d: DeviceNode, at: str) -> None:
    """
    `SchemaError` unless every ``irq_out`` line the Python node ``d``
    declares is below its class's ``IRQ_OUTPUTS`` (``qemu:D45``).
    ``IRQ_OUTPUTS`` must be a class attribute: the IR declares the
    outputs before the instance exists, so this reads the class, while
    `pyqemu.peripheral` reads the instance at ``add_peripheral``; an
    instance that sets its own value is not what was checked here.
    """
    if not d.irq_out:
        return
    n = getattr(cls, 'IRQ_OUTPUTS', 0)
    _need(_is_int(n) and 0 <= n <= MAX_IRQ_OUTPUTS, SchemaError,
          f'{d.python.class_ref}.IRQ_OUTPUTS {n!r} is not an int in '
          f'[0, {MAX_IRQ_OUTPUTS}]', at)
    for o in d.irq_out:
        _need(o.line < n, SchemaError,
              f'irq_out {o.name!r} line {o.line}: {d.python.class_ref} has '
              f'{n} IRQ outputs (IRQ_OUTPUTS)', at)


def _check_clock_ports(cls: type, d: DeviceNode, at: str) -> None:
    """
    U393: `SchemaError` unless every ``clock_in`` name of the Python
    node ``d`` is in its class's ``CLOCK_INPUTS`` and every
    ``clock_out`` value in its ``CLOCK_OUTPUTS`` (class attributes, read
    before the instance exists, as `_check_irq_outputs`).
    """
    ins = getattr(cls, 'CLOCK_INPUTS', ())
    outs = getattr(cls, 'CLOCK_OUTPUTS', ())
    for name in d.clock_in:
        _need(isinstance(ins, tuple) and name in ins, SchemaError,
              f'clock_in {name!r}: {d.python.class_ref} has no such clock '
              f'input (CLOCK_INPUTS)', at)
    for local, qname in d.clock_out.items():
        _need(isinstance(outs, tuple) and qname in outs, SchemaError,
              f'clock_out {local!r}: {d.python.class_ref} has no clock '
              f'output {qname!r} (CLOCK_OUTPUTS)', at)


def _descriptor(machine: MachineIR, d: DeviceNode) -> RegBlockDescriptor:
    """
    The register-block descriptor of the svd_stub node ``d``.  The
    region size is the mapping's ``size``; without one, the origin of
    the absolute address blocks is the guest address the mapping puts
    register offset 0 at (its base, plus its containers' addresses).
    An unmapped node has neither: `pyqemu.regblock.descriptor`'s rule
    applies (the origin is never guessed: address blocks without a size
    are `RegisterSchemaError`).
    """
    size = origin = None
    if d.mmio:
        x = d.mmio[0]
        size = x.size
        if size is None:
            mem = _Memory(machine.memory, {v.id for v in machine.views})
            origin = x.base
            if x.container is not None:
                c = mem.by_id.get(x.container)
                if c is not None:
                    origin += mem.absolute(c)
    return descriptor(d, size=size, origin=origin)


def prepare(machine: MachineIR, aliases: Any = None, *, extra: tuple = (),
            mismatches: tuple = (), allow_fallback: bool = False,
            check_classes: bool = True,
            dtbs: Mapping | None = None) -> ConstructionPlan:
    """
    Resolve aliases, apply ``machine.overrides + extra`` in tuple order
    (`pyqemu.overrides.apply_overrides`, with the importer's
    ``mismatches``), resolve the aliases of devices the overrides added,
    validate the result (`validate_machine`) and its hooks, compute the
    register-block descriptors and, with ``check_classes``, import the
    Python peripheral classes and check their regions against ``mmio``.
    A direct boot (D69) is planned here (`DirectBootPlan`): ``dtbs``
    maps the catalogue id of a ``SourceRef`` ``direct.dtb`` to its
    compiled DTB (a `pyqemu.catalogue.DtbArtifact` or bytes).  Unlike
    `validate_machine`, which checks a direct block's types only,
    `prepare` then reads the kernel, initrd and DTB host files: a
    direct boot whose files are absent on this host fails here.
    Pure Python; raises the `pyqemu.ir` errors (module docstring):
    for a direct boot, `SchemaError` (files, layout, RAM, firmware
    beside it, conduit properties), `DtsCompileError` for a bad DTB,
    and NotImplementedError for one this layer does not lower (a CPU
    that links a view; a machine with its RAM behind a view provides a
    direct-boot variant without view links, D78).  A direct boot on a
    target without a
    layout is planned as None and refused by the build.
    """
    if not isinstance(machine, MachineIR):
        raise TypeError(f'not a MachineIR: {type(machine).__name__}')
    machine = _normalize_links(machine)
    machine, diags = resolve_aliases(machine, aliases,
                                     allow_fallback=allow_fallback)
    result = apply_overrides(machine, extra, mismatches=mismatches)
    final, more = resolve_aliases(result.machine, aliases,
                                  allow_fallback=allow_fallback)
    final = _normalize_links(final)
    diags += more
    diags += validate_machine(final)
    bindings = validate_hooks(final)
    _check_hook_rules(final, bindings)
    sizes = _peripheral_sizes(final) if check_classes else {}
    descs = {}
    for d in final.devices:
        if d.enabled and d.impl == 'svd_stub':
            desc = _descriptor(final, d)
            descs[d.id] = desc
            diags += desc.diagnostics
            if d.mmio:
                _need(d.mmio[0].size is None or
                      d.mmio[0].size == desc.size, SchemaError,
                      f'mmio size {d.mmio[0].size!r} is not the block\'s '
                      f'{desc.size:#x}', f'devices.{d.id}')
                sizes[(d.id, 0)] = desc.size
    _check_firmware_shadow(final, sizes)
    if dtbs is not None and not isinstance(dtbs, Mapping):
        raise TypeError('dtbs must be a mapping of catalogue id to DTB')
    direct, more = _direct_boot_plan(final, dtbs or {}, sizes)
    diags += more
    overlapping = _overlaps(final, sizes)
    enabled_all = {d.id: d for d in final.devices if d.enabled}
    for n in final.memory:
        if n.kind == 'alias' and n.alias_of in enabled_all:
            _device_alias_window(n, enabled_all[n.alias_of], sizes, True)
    enabled = {d.id: d for d in final.devices if d.enabled}
    buses = {b.id: b for b in final.buses}
    mem = {n.id: n for n in final.memory}

    def alias_device(mid: str) -> str | None:
        """The device an alias chain ends at, if any."""
        seen = set()
        while mid in mem and mem[mid].kind == 'alias':
            if mid in seen:
                return None
            seen.add(mid)
            nxt = mem[mid].alias_of
            if nxt in mem:
                mid = nxt
                continue
            return nxt if nxt in enabled else None
        return None

    def dev_deps(i):
        d = enabled[i]
        out = [r.device for r in d.clock_in.values() if r.device is not None]
        for r in d.links.values():
            if not isinstance(r, LinkRef):
                continue
            if r.device is not None:
                out.append(r.device)
            elif r.memory is not None:
                tgt = alias_device(r.memory)
                if tgt is not None:
                    out.append(tgt)
        if d.bus is not None and buses[d.bus].provider is not None:
            out.append(buses[d.bus].provider)
        return out
    cpus = [i for i, d in enabled.items() if d.role == 'cpu']
    order = _topo(cpus + [i for i in enabled if i not in cpus], dev_deps,
                  'devices')
    clocks = {c.id: c for c in final.clocks}
    corder = _topo(list(clocks), lambda i: [clocks[i].source]
                   if clocks[i].source else [], 'clocks')
    plain = [i for i, n in mem.items() if n.kind != 'alias']
    morder = _topo(plain, lambda i: [mem[i].container]
                   if mem[i].container in mem else [], 'memory')

    def alias_deps(i):
        n = mem[i]
        out = [n.container] if n.container in mem else []
        if n.alias_of in mem and mem[n.alias_of].kind == 'alias':
            out.append(n.alias_of)
        return out
    aorder = _topo([i for i, n in mem.items() if n.kind == 'alias'],
                   alias_deps, 'memory')
    aorder = tuple(i for i in aorder if mem[i].kind == 'alias')
    return ConstructionPlan(
        machine=final, report=result.report, hooks=bindings,
        descriptors=descs, diagnostics=tuple(diags), devices=order,
        clocks=corder, memory=morder, aliases=aorder,
        cpus=len(cpus) + sum(1 for d in enabled.values()
                             if _cpu_container(d) is not None),
        overlapping=overlapping, direct_boot=direct)


# Construction (inside build(m))

def _construct_result(node: DeviceNode, device: Any, ret: Any,
                      b: HookBinding, bus: BusNode | None,
                      device_type: type) -> tuple:
    """
    Apply what the construction hook ``b`` returned (module docstring,
    ``qemu:D43``) to ``node`` and ``device`` (what an earlier hook
    constructed, or None); returns the new ``(node, device)``.
    ``device_type`` is `pyqemu.board.Device` (a parameter so that the
    rule is testable without QEMU).
    """
    at = b.path
    what = f'construct hook {b.hook.id!r}'
    if ret is None:
        return node, device
    if isinstance(ret, Mapping):
        _need(device is None, SchemaError,
              f'{what} returned a mapping after a hook constructed the '
              'device: its properties are the hook\'s own', at)
        items = dict(ret)
        python = node.impl == 'python'
        for k, v in items.items():
            _need(_sid(k) and (isinstance(v, (int, bool, str)) or
                               (python and v is None)), SchemaError,
                  f'{what}: {k!r}: a value is an int, bool or str'
                  f'{", or None" if python else ""}', at)
        if python:
            return dataclasses.replace(node, python=dataclasses.replace(
                node.python, init={**node.python.init, **items})), None
        node = dataclasses.replace(node, props={**node.props, **items})
        if node.bus_address is not None and bus is not None:
            _check_bus_address(node, bus, at)
        return node, None
    if isinstance(ret, device_type):
        _need(node.impl == 'qom', SchemaError,
              f'{what} returned a Device for a {node.impl!r} node: only a '
              'qom node is constructed by a hook', at)
        _need(device is None, SchemaError,
              f'{what}: an earlier hook constructed the device already', at)
        _need(not ret.realized and ret.path is None, SchemaError,
              f'{what} returned an attached Device: return it unrealized '
              'and unparented; the lowering attaches and maps it', at)
        return node, ret
    raise SchemaError(f'{at}: {what} returned {type(ret).__name__}: None, a '
                      'mapping or a pyqemu.board.Device', at=at)


class ConstructContext:
    """
    The argument of a construction hook's ``construct(ctx)`` call
    (module docstring, ``qemu:D43``), made for that one call:

    - ``machine``: the `pyqemu.board.Machine` being built;
    - ``construction``: the `Construction` so far (the devices built
      before this one, in ``devices``);
    - ``hook`` and ``binding``: the IR `Hook` and its `HookBinding`;
    - ``node``: the target's `DeviceNode`, with the mappings that
      earlier hooks of the same device returned applied;
    - ``device``: the unrealized `pyqemu.board.Device` an earlier hook
      of the same device constructed, else None (the lowering has not
      built the target yet);
    - ``config``: a dict copy of the hook's ``config``.
    """

    __slots__ = ('machine', 'construction', 'hook', 'binding', 'node',
                 'device', 'config')

    def __init__(self, **kw: Any):
        for k in self.__slots__:
            setattr(self, k, kw[k])


class Construction:
    """
    One machine built from a plan, owned by the build that made it
    (no global): ``plan``, ``machine``, ``devices`` (IR device id: the
    `Device` or, for the CPU, `CPU`), ``cpus`` (U506: the `CPU` of
    each CPU-bearing node by IR id: a ``role="cpu"`` node's, the same
    wrapper as in ``devices``, and the one an ``armv7m`` node created,
    whose ``devices`` entry is its `Device`), ``regions`` (memory id:
    `Region`),
    ``views`` (view id: `View`), ``can_buses`` and ``can_hosts`` (CAN
    bus id: `pyqemu.board.CanBus`, its `pyqemu.board.CanHost`; D77 O12),
    ``netdevs`` (netdev id: `pyqemu.board.Netdev`; D92 Q7),
    ``clocks`` (clock id: `Clock`),
    ``clock_outputs`` ((device id, local output name): `Clock`),
    ``loaders`` (the firmware loader devices),
    ``hook_results`` (hook id: what its ``construct(ctx)`` call
    returned), ``diagnostics`` (the plan's warnings), ``entry_el``
    (the exception level a direct boot enters the kernel at, else None)
    and ``linux_boot_devices`` (how many devices of the machine built so
    far a direct boot told of its Linux entry, U440; else None).
    """

    def __init__(self, machine: Any, plan: ConstructionPlan):
        self.machine = machine
        self.plan = plan
        self.devices: dict = {}
        self.cpus: dict = {}
        self.regions: dict = {}
        self.views: dict = {}
        self.can_buses: dict = {}
        self.can_hosts: dict = {}
        self.netdevs: dict = {}
        self.clocks: dict = {}
        self.clock_outputs: dict = {}
        self.loaders: list = []
        self.hook_results: dict = {}
        self.entry_el: int | None = None
        self.linux_boot_devices: int | None = None
        self.diagnostics = plan.diagnostics
        self._nodes = {d.id: d for d in plan.machine.devices if d.enabled}
        self._mem = {n.id: n for n in plan.machine.memory}
        self._hooks: dict = {}

    # helpers

    def _prio(self, label: str, priority: int) -> Any:
        if priority == 0 and label not in self.plan.overlapping:
            return None
        return priority

    def _container(self, cid: Any) -> Any:
        if cid is None:
            return None
        if cid in self.regions:
            return self.regions[cid]
        return self.views[cid]

    def _link_value(self, node: DeviceNode, name: str,
                    ref: LinkRef) -> Any:
        if ref.view is not None:
            if ref.view not in self.views:
                raise SchemaError(
                    f'devices.{node.id}.links.{name}: view {ref.view!r} is '
                    'not built', at=f'devices.{node.id}')
            return self.views[ref.view]
        if ref.memory is not None:
            if ref.memory not in self.regions:
                n = self._mem.get(ref.memory)
                if n is not None and n.kind == 'alias':
                    self._ensure_alias(ref.memory)
            if ref.memory not in self.regions:
                raise SchemaError(
                    f'devices.{node.id}.links.{name}: memory '
                    f'{ref.memory!r} is not built before the device',
                    at=f'devices.{node.id}')
            return self.regions[ref.memory]
        if ref.can_bus is not None:
            return self.can_buses[ref.can_bus]
        if ref.device not in self.devices:
            raise SchemaError(
                f'devices.{node.id}.links.{name}: device {ref.device!r} is '
                'not built yet (link targets come first)',
                at=f'devices.{node.id}')
        return self.devices[ref.device]

    def _links(self, node: DeviceNode) -> dict:
        return {name: self._link_value(node, name, ref)
                for name, ref in node.links.items()}

    def _clock(self, owner: str, ref: ClockRef) -> Any:
        if ref.clock is not None:
            return self.clocks[ref.clock]
        node = self._nodes[ref.device]
        return self._clock_out(node, ref.output, owner)

    def _clock_out(self, node: DeviceNode, local: str, at: str) -> Any:
        key = (node.id, local)
        if key not in self.clock_outputs:
            qname = node.clock_out.get(local, local)
            try:
                clk = self.devices[node.id].clock_out(qname)
            except KeyError as e:
                raise SchemaError(f'devices.{node.id}: no output clock '
                                  f'{qname!r} (local {local!r}; for '
                                  f'{at})', at=f'devices.{node.id}') from e
            self.clock_outputs[key] = clk
        return self.clock_outputs[key]

    def _construct_hooks(self, node: DeviceNode) -> tuple:
        """
        Call the construction hooks of ``node`` once each, in plan
        order; returns the node with their mappings applied and the
        device one of them constructed, or None.
        """
        # pylint: disable=import-outside-toplevel
        from .board import Device
        device = None
        for b, fn in self._hooks.get(node.id, ()):
            ctx = ConstructContext(machine=self.machine, construction=self,
                                   hook=b.hook, binding=b, node=node,
                                   device=device,
                                   config=dict(b.hook.config))
            ret = fn(ctx)
            self.hook_results[b.hook.id] = ret
            node, device = _construct_result(node, device, ret, b,
                                             self._bus_of(node), Device)
        return node, device

    def _bus_of(self, node: DeviceNode) -> Any:
        if node.bus is None:
            return None
        return next(x for x in self.plan.machine.buses if x.id == node.bus)

    # the steps

    def build(self) -> 'Construction':
        m = self.machine
        ir = self.plan.machine
        _need(ir.target == m._target, SchemaError,
              f'the IR is for target {ir.target!r}, the machine is '
              f'{m._target!r}', 'target')
        _need(self.plan.cpus == m._smp_cpus, SchemaError,
              f'the IR has {self.plan.cpus} CPU(s) (enabled role=cpu '
              f'nodes); the machine was configured for {m._smp_cpus} '
              '(pass cpus=plan.cpus to Machine.local/spawn)', 'cpus')
        for k, v in ir.props.items():
            got = m.props[k]
            _need(got == v and type(got) is type(v), SchemaError,
                  f'machine property {k} is {got!r}, not {v!r}: pass '
                  'props=plan.machine_props to Machine.local/spawn (set '
                  'before the hook, D27)', f'props.{k}')
        for v in ir.views:
            if v.base_priority != -1:
                _unsupported(f'views.{v.id}',
                             f'base_priority {v.base_priority} is not '
                             'lowered: Machine.add_view maps the system '
                             'memory at -1 (D65)')
        # D60, D70: each SharedRAM is the window of shared memory that
        # the coordinator handed to this instance (Machine.spawn
        # shared_memory=), checked before anything is built.  The schema
        # takes 4 KiB multiples; mapping needs host pages too, checked
        # here (16/64 KiB page hosts).  One window per memfd and
        # instance: windows are handed by name, unique per instance.
        # pylint: disable-next=import-outside-toplevel
        from .shared import PAGE_SIZE
        granted = getattr(m, 'shared_memory', None) or {}
        for r in ir.shared_memory:
            at = f'shared_memory.{r.id}'
            _need(r.size % PAGE_SIZE == 0, SchemaError,
                  f'shared memory {r.id!r}: size {r.size:#x} is not a '
                  f'multiple of the host page size {PAGE_SIZE:#x}', at)
            grant = granted.get(r.id)
            _need(grant is not None, SchemaError,
                  f'shared memory {r.id!r} was not handed to this instance '
                  '(Machine.spawn shared_memory=, D70)', at)
            _need(r.size <= grant.size, SchemaError,
                  f'shared memory {r.id!r} of {r.size:#x} bytes is larger '
                  f'than the window of {grant.size:#x} bytes handed to this '
                  'instance', at)
        if ir.boot is not None and ir.boot.mode != 'direct':
            _unsupported('boot',
                         'a firmware boot is schema-only here; firmware '
                         'view loading is W5 (D68)')
        if ir.boot is not None and ir.boot.mode == 'direct':
            if ir.boot.images:
                _unsupported('boot.images', 'firmware images beside a '
                             'direct boot need the D68 loader (W5)')
            if self.plan.direct_boot is None:
                _unsupported('boot', 'the Python direct boot (D69) is '
                             f'lowered for {sorted(_DIRECT_TARGETS)}, not '
                             f'{ir.target!r}')
        for k, f in enumerate(ir.firmware):
            at = f'firmware[{k}]'
            if f.view is not None:
                _unsupported(at, 'loading firmware into a view needs the '
                             'D68 C loader helper (W5)')
            if f.offset:
                _unsupported(at, 'raw firmware offset needs the D68 C '
                             'loader helper (W5)')
            if f.load_address_offset:
                _unsupported(at, 'ELF load_address_offset needs the D68 C '
                             'loader helper (W5)')
        for b in self.plan.hooks:
            if b.hook.phase == 'construct' and b.device in self._nodes:
                self._hooks.setdefault(b.device, []).append(
                    (b, import_callable(b.hook.callable)))
        for i in self.plan.clocks:
            c = next(x for x in ir.clocks if x.id == i)
            if c.kind == 'source':
                self.clocks[i] = m.clock(i, c.hz)
            else:
                self.clocks[i] = m._derived_clock(
                    i, self.clocks[c.source], c.period_mul, c.period_div)
        for v in ir.views:
            self.views[v.id] = m.add_view(v.id, base=v.base)
        # D77 O12: CAN buses and their host bridges, before the devices
        # that link them
        for b in ir.can_buses:
            bus = self.can_buses[b.id] = m.add_can_bus(b.id)
            if b.host is not None:
                self.can_hosts[b.id] = m.add_can_host(
                    bus, b.host.kind, ifname=b.host.ifname,
                    ensure_fd=b.host.ensure_fd,
                    error_frames=b.host.error_frames)
        # D92 Q7 (N3): the network backends, in IR order (a hubport's
        # netdev names an earlier one), before the NICs whose netdev
        # property names them
        for n in ir.netdevs:
            self.netdevs[n.id] = m.add_netdev(n.id, n.kind, slirp=n.slirp,
                                              **n.options)
        # the shared backings are unmapped: the memory nodes that alias
        # them (alias_of the SharedRAM id) are the instance's windows
        for r in ir.shared_memory:
            self.regions[r.id] = m.add_shared_ram(
                r.id, None, r.size, fd=granted[r.id])
        mem = {n.id: n for n in ir.memory}
        for i in self.plan.memory:
            n = mem[i]
            args = (i, n.base, n.size)
            kw = {'priority': self._prio(f'memory.{i}', n.priority),
                  'container': self._container(n.container)}
            fn = {'ram': m.add_ram, 'rom': m.add_rom,
                  'container': m.add_container}[n.kind]
            self.regions[i] = fn(*args, **kw)
        # aliases of memory nodes are built before devices: a device
        # link may name one (link targets exist first)
        waiting = []
        for i in self.plan.aliases:
            n = mem[i]
            if n.alias_of in self.regions:
                self._alias(i, n)
            else:
                waiting.append(i)
        for i in self.plan.devices:
            self._device(self._nodes[i])
        for i in waiting:
            if i not in self.regions:
                self._alias(i, mem[i])
        for link in ir.irq_links:
            self._link(link)
        for k, f in enumerate(ir.firmware):
            self._firmware(k, f)
        if self.plan.direct_boot is not None:
            self._direct_boot(self.plan.direct_boot)
        return self

    def _ensure_alias(self, i: str) -> None:
        if i in self.regions:
            return
        n = self._mem.get(i)
        if n is None or n.kind != 'alias':
            raise SchemaError(f'memory.{i}: not an alias', at=f'memory.{i}')
        if n.alias_of in self._mem and self._mem[n.alias_of].kind == 'alias':
            self._ensure_alias(n.alias_of)
        self._alias(i, n)

    def _alias(self, i: str, n: MemoryNode) -> None:
        if n.alias_of in self.regions:
            target = self.regions[n.alias_of]
        else:
            target = self._device_region(n.alias_of, i)
        self.regions[i] = self.machine.add_alias(
            i, n.base, target, offset=n.alias_offset, size=n.size,
            priority=self._prio(f'memory.{i}', n.priority),
            container=self._container(n.container))

    def _device_region(self, dev_id: str, alias_id: str) -> Any:
        # pylint: disable=import-outside-toplevel
        from .board import Region
        dev = self.devices.get(dev_id)
        _need(dev is not None, SchemaError,
              f'device {dev_id!r} is not built yet: an alias of its region '
              'must follow the device', f'memory.{alias_id}')
        path = self.machine._ext.sysbus_mmio_info(dev.handle, 0)['path']
        _need(path is not None, SchemaError,
              f'device {dev_id!r}: its MMIO region 0 has no QOM path',
              f'devices.{dev_id}')
        return Region(self.machine, path)

    def _device(self, node: DeviceNode) -> None:
        # pylint: disable=import-outside-toplevel
        from .board import Device
        m = self.machine
        at = f'devices.{node.id}'
        node, hooked = self._construct_hooks(node)
        links = self._links(node)
        if node.role == 'cpu':
            boot = self.plan.direct_boot
            extra = {} if boot is None else boot.cpu_props.get(node.id, {})
            self.devices[node.id] = m.add_cpu(
                node.qom_type, **{**node.props, **extra, **links})
            self.cpus[node.id] = self.devices[node.id]
        elif node.impl == 'qom':
            dev = hooked
            if dev is None:
                dev = Device(node.qom_type, **{**node.props, **links})
            else:
                for name, value in links.items():
                    dev.props[name] = value
            for name, ref in node.clock_in.items():
                try:
                    clk = dev.clock_in(name)
                except KeyError as e:
                    raise SchemaError(f'{at}: {node.qom_type} has no input '
                                      f'clock {name!r}', at=at) from e
                clk.connect(self._clock(at, ref))
            bus = None
            b = self._bus_of(node)
            if b is not None:
                if node.bus_address is not None:
                    self._set_bus_address(node, b, dev)
                if b.provider is None:
                    bus = m.sysbus
                else:
                    bus = self.devices[b.provider].bus(b.local_name)
            m.attach(dev, bus=bus, name=node.id)
            self.devices[node.id] = dev
            box = _cpu_container(node)
            if box is not None:
                # U506: the CPU the node made at its realize
                self.cpus[node.id] = m._adopt_cpu(dev, box['child'])
            self._map(node, dev)
        elif node.impl == 'python':
            cls = _import_class(node.python.class_ref, at)
            _check_irq_outputs(cls, node, at)
            _check_clock_ports(cls, node, at)
            init = {k: v for k, v in node.python.init.items()}
            clocks = {name: self._clock(at, ref)
                      for name, ref in node.clock_in.items()}
            dev = m.add_peripheral(cls(**init), name=node.id,
                                   clocks=clocks)
            self.devices[node.id] = dev
            self._map(node, dev)
        elif node.impl == 'svd_stub':
            desc = self.plan.descriptors[node.id]
            x = node.mmio[0] if node.mmio else None
            if x is None:
                dev = m.add_register_block(desc, name=node.id)
            else:
                dev = m.add_register_block(
                    desc, name=node.id, base=x.base,
                    priority=self._prio(f'{at}.mmio[0]', x.priority),
                    container=self._container(x.container))
            self.devices[node.id] = dev
        else:
            x = node.mmio[0]
            dev = Device(_UNIMP_TYPE, name=node.id, size=x.size)
            m.attach(dev, name=node.id)
            self.devices[node.id] = dev
            self._map(node, dev)
        for local in node.clock_out:
            self._clock_out(node, local, at)

    def _set_bus_address(self, node: DeviceNode, b: BusNode,
                         dev: Any) -> None:
        """
        Set ``node.bus_address`` as the bus kind's property of the
        unrealized ``dev`` (``Device.props``: the property's type and
        range are checked before QEMU is called); `SchemaError` for a
        device that has no such property or refuses the value.
        """
        at = f'devices.{node.id}'
        prop = _check_bus_address(node, b, at)
        _need(prop in dev.props, SchemaError,
              f'{dev.type} has no {prop!r} property: it does not sit on a '
              f'{b.kind!r} bus at an address', at)
        try:
            dev.props[prop] = node.bus_address
        except (TypeError, ValueError) as e:
            raise SchemaError(f'{at}: bus_address {node.bus_address:#x}: '
                              f'{e}', at=at) from e

    def _map(self, node: DeviceNode, dev: Any) -> None:
        at = f'devices.{node.id}'
        for x in node.mmio:
            _need(x.region < len(dev.mmio), SchemaError,
                  f'{dev.type} has {len(dev.mmio)} MMIO regions, not region '
                  f'{x.region}', at)
            mmio = dev.mmio[x.region]
            _need(x.size is None or mmio.size == x.size, SchemaError,
                  f'MMIO region {x.region} of {dev.type} is {mmio.size:#x} '
                  f'bytes, not {x.size!r}', at)
            mmio.map(x.base, self._prio(f'{at}.mmio[{x.region}]',
                                        x.priority),
                     self._container(x.container))

    def _link(self, link: IRQLink) -> None:
        nodes = self._nodes
        at = f'irq_links.{link.id}'
        tgt_node = nodes[link.target.device]
        ctrls = [c for c in self.plan.machine.controllers
                 if c.device == tgt_node.id]
        tname, tn = _irq_line(tgt_node, link.target, 'target', ctrls, at)
        tdev = self.devices[tgt_node.id]
        if tgt_node.role == 'cpu':
            line = tdev._gpio_in(tn, tname)
        else:
            line = tdev.gpio_in(tn, tname)
        if link.invert:
            line = line._inverted()
        src_node = nodes[link.source.device]
        sname, sn = _irq_line(src_node, link.source, 'source', (), at)
        sdev = self.devices[src_node.id]
        if sname == 'sysbus':
            sdev.irq_out[sn].connect(line)
        else:
            try:
                sdev._connect_gpio_out(sn, sname, line)
            except (IndexError, OverflowError) as e:
                raise SchemaError(
                    f'{at}: {src_node.id!r} has no GPIO output line '
                    f'{link.source.line!r}: {e}', at=at) from e

    def _firmware(self, k: int, f: FirmwareImage) -> None:
        # pylint: disable=import-outside-toplevel
        from .board import Device
        m = self.machine
        props = {}
        if f.cpu is not None:
            props['cpu-num'] = self.devices[f.cpu].index
        if f.format == 'elf':
            props['file'] = f.path
        else:
            with open(f.path, 'rb') as fh:
                m.memory.write_rom(f.load_address, fh.read())
            if f.cpu is None:
                return
            props['addr'] = f.load_address
        dev = Device(_LOADER_TYPE, **props)
        m.attach(dev, name=_firmware_name(k))
        self.loaders.append(dev)

    def _cpu_flag(self, cpu: Any, name: str) -> bool:
        """A bool QOM property of ``cpu``; False if it has none."""
        try:
            return bool(_get_prop(self.machine._ext, cpu.handle, name))
        except KeyError:
            return False

    def _direct_boot(self, p: DirectBootPlan) -> None:
        """
        Lower the direct boot (D69, module docstring step 9): the entry
        exception level and conduit rules on the realized entry CPU, the
        images as boot images (written now and at every reset, 2B), the
        firmware drop of every CPU to a non-secure EL when the kernel is
        entered below EL3 on a CPU with EL3 (1A), the entry CPU's reset
        registers, and the devices that emulate firmware for a direct
        Linux boot told of it (U440).
        """
        b = self.plan.machine.boot
        d = b.direct
        at = 'boot.direct'
        cpu = self.devices[b.entry_cpu]
        el3 = self._cpu_flag(cpu, 'has_el3')
        el2 = self._cpu_flag(cpu, 'has_el2')
        # hw/arm/boot.c do_cpu_reset() for an AArch32 Linux: Secure SVC
        # (EL3) for a secure boot on a CPU with EL3, else non-secure Hyp
        # (EL2) when the CPU has EL2, else non-secure SVC (EL1)
        highest = 3 if el3 else 2 if el2 else 1
        target_el = 3 if el3 and d.secure_boot else 2 if el2 else 1
        _need(not (d.psci_conduit == 'hvc' and target_el >= 2), SchemaError,
              f'psci_conduit "hvc" with the kernel entered at EL{target_el}:'
              ' its HVCs are its own (hw/arm/boot.c disables PSCI here)', at)
        _need(not (d.psci_conduit == 'smc' and target_el == 3), SchemaError,
              'psci_conduit "smc" with the kernel entered at EL3: its SMCs '
              'are its own (hw/arm/boot.c disables PSCI here)', at)
        for what, path, addr, digest in (
                ('kernel', d.kernel, p.kernel_address, p.kernel_sha256),
                ('initrd', d.initrd, p.initrd_address, p.initrd_sha256)):
            if path is None:
                continue
            with open(path, 'rb') as fh:
                data = fh.read()
            _need(hashlib.sha256(data).hexdigest() == digest, SchemaError,
                  f'direct.{what} {path!r} changed since prepare()', at)
            self.machine._add_boot_image(addr, data)
        self.machine._add_boot_image(p.dtb_address, p.dtb)
        # as do_cpu_reset() runs for every CPU: the secondaries a PSCI
        # CPU_ON starts enter at the EL of their caller
        drop = target_el if target_el < highest else None
        for n in self.plan.machine.devices:
            if not n.enabled or n.role != 'cpu':
                continue
            if n.id == b.entry_cpu:
                cpu._set_boot_state(dict(p.registers), p.entry, drop)
            elif drop is not None:
                self.devices[n.id]._set_boot_state({}, None, drop)
        self.entry_el = target_el
        # hw/arm/boot.c's do_arm_linux_init() for -kernel, after every
        # device of the plan is built and before the first system reset
        # (devices attached later are not told): each arm-linux-boot-if
        # device (the GICs) is told whether the kernel is entered Secure;
        # a GIC with the security extensions and a non-secure entry then
        # resets every interrupt as group 1 (NonSecure), as the secure
        # firmware would leave it.  The device decides (security_extn &&
        # !secure_boot), not the board.  The flag is the effective entry,
        # target_el == 3, not d.secure_boot: secure_boot on a CPU without
        # EL3 enters the kernel non-secure (target_el 2 or 1 above), and
        # hw/arm/linux-boot-if.h passes false for a CPU without TrustZone.
        self.linux_boot_devices = self.machine._linux_boot_init(
            target_el == 3)


def construct_from_ir(m: Any, source: Any, aliases: Any = None, *,
                      warn: Any = sys.stderr, **kw: Any) -> Construction:
    """
    Lower ``source`` (a `ConstructionPlan`, or a `MachineIR` that
    `prepare` takes with ``aliases`` and ``kw``) into the machine ``m``
    inside its ``build(m)`` construction hook; returns the
    `Construction`.  Every warning of the plan is written to ``warn``
    (a text stream, or None) once, and none fails the construction
    (``qemu:D42``, D3).  Errors propagate (``ConstructionError`` from
    `Machine.local`).
    """
    if isinstance(source, ConstructionPlan):
        if aliases is not None or kw:
            raise TypeError('a ConstructionPlan is prepared already')
        plan = source
    else:
        plan = prepare(source, aliases, **kw)
    m._check_hook('construct_from_ir()')
    if warn is not None:
        for d in plan.diagnostics:
            warn.write(f'pyqemu: {d.severity} {d.code}: {d.message}\n')
    return Construction(m, plan).build()


class IRBuilder:
    """
    A ``build`` callable for `pyqemu.board.Machine.local`: the plan is
    prepared (validated) when the builder is made, before QEMU; calling
    it inside the hook lowers it and keeps the `Construction` in
    ``result``.  ``local_options()`` gives the ``cpus=`` and ``props=``
    options the plan needs.  One builder per machine: it holds that
    machine's result.
    """

    def __init__(self, machine: Any, aliases: Any = None, *,
                 warn: Any = sys.stderr, **kw: Any):
        self.plan = (machine if isinstance(machine, ConstructionPlan)
                     else prepare(machine, aliases, **kw))
        self.warn = warn
        self.result: Construction | None = None

    def local_options(self) -> dict:
        opts = {'cpus': self.plan.cpus}
        props = self.plan.machine_props
        if props:
            opts['props'] = props
        return opts

    def __call__(self, m: Any) -> None:
        if self.result is not None:
            raise RuntimeError('this IRBuilder built a machine already')
        self.result = construct_from_ir(m, self.plan, warn=self.warn)
