# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines.stm32mp157c_dk2: the STM32MP157C-DK2 L3 machine file
(E11 W4, U368; D59, D61, D65, D74, D76, G1, G7, G11).

The Cortex-A7 side of the board in one pyqemu instance (D59; the
Cortex-M4 runs in a second instance after A7 boot, G9), as a
`pyqemu.ir.MachineIR` built from the pinned ST SVD (catalogue entry
``stm32mp157-svd``, D76) plus this file's hand-written parts and L3
overrides.  Pure Python: building and preparing the IR touches no
extension and no QEMU (`prepare_machine`); `build` is the M1
construction hook.

Inputs
------

`load_svd` resolves the pinned ``STM32MP157x.svd`` (ST v1.7,
Apache-2.0) through a `pyqemu.catalogue.InputCache`, by default the
per-user cache with fetching disabled: the catalogue URL is ST's zip
archive, which the catalogue cannot extract, so seed the cache with the
extracted file (``<state>/qemu/inputs/sha256/<sha256>/STM32MP157x.svd``)
or pass ``local=``.  The SVD states no endianness; the SoC is
little-endian, passed as ``default_endian`` (``SVD-ENDIAN-CALLER``).

Machine
-------

- CPUs: two ``cortex-a7-arm-cpu`` (D59, D67) with EL3/EL2, the generic
  timer at `CNTFRQ_HZ` (the 24 MHz HSE that clocks STGEN on the DK2)
  and ``reset-cbar`` the MPCore base; PSCI is the firmware's (TF-A/
  OP-TEE, D61), so no ``psci-conduit``.  Their ``memory`` link is the
  ``nonsecure`` view and ``secure-memory`` the ``secure`` view (D65).
- GIC: ``a15mpcore_priv`` at `GIC_BASE` (GICD at +0x1000, GICC at
  +0x2000), 256 interrupts (QEMU's limit; the SoC's highest SVD
  interrupt is 213, so all SPIs fit); its IRQ/FIQ/VIRQ/VFIQ outputs
  drive the CPUs; it wires the CPU timers itself.  The SVD's GICC/GICD/
  GICH/GICV blocks are not mapped, nor the Cortex-M4 NVIC.
- Memory (`MEMORY`): ROM, SYSRAM, MCU SRAM1-4 and RETRAM at their A7
  addresses, BKPSRAM, and the DDR (`DDR_SIZE`, 512 MiB on the DK2) at
  0xC0000000 repeated by aliases over the 1 GiB DDR window, so TF-A's
  DDR size check sees the aliasing of a real part (D74 3(a)).
- Devices: every SVD peripheral is an ``svd_stub`` register block that
  answers its SVD reset values (Renode ApplySVD-style, G7), except RCC,
  a Python peripheral (`pyqemu.machines.stm32mp1.Rcc`; user decision
  2026-12-25), and the blocks above; DBGMCU, absent from the SVD, is a
  hand-written block (`DBGMCU_IDC`).
- Ready values and hooks (`ready_overrides`, D74 3(a), G7): DDRCTRL
  STAT=1 (normal mode), DBGCAM=0x36000000 (queues and pipelines
  empty), SWSTAT=1, DDRPHYC PGSR.IDONE=1, SYSCFG CMPCR.READY=1 as
  read-only reset values; PWR CR2/CR3 and TZC GATE_KEEPER ready bits
  follow their enable bits (`pyqemu.machines.stm32mp1.mirror_ready`).
  TAMP, STGEN and the rest answer their SVD reset values.
- Static secure map (`secure_overrides`, G11, narrowed by the user on
  2026-12-25): only what is secure-only for good is mapped into the
  ``secure`` view alone, permanently: the boot ROM.  SYSRAM, BKPSRAM,
  TAMP and BSEC, and the peripherals the ETZPC makes secure at reset
  (its DECPROT/TZMA reset values), are in the system memory both views
  show: their reset-time and run-time security is the gate/TZMA devices'
  work (``qemu:U380``, with the ETZPC/TZC-400 gates of ``qemu:U371``),
  not a view mapping.  Until U380 lands they are reachable from both
  worlds.

The ready and secure overrides are `pyqemu.ir.Override`s in the IR, so
`prepare` applies them and its merge report names each with its reason.

Boot (W5)
---------

`BOOT_PLACEHOLDERS` names the images W5 pins (G1: prebuilt ST images,
BL32 is OP-TEE); the IR has no `pyqemu.ir.BootSpec` yet and loads no
firmware.
"""

import dataclasses
import os

from ..catalogue import InputCache
from ..construct import ConstructionPlan, construct_from_ir, prepare
from ..ir import (
    Access, AddressBlock, DeviceNode, Field, Hook, IRQInput, IRQLink,
    IRQOutput, IRQRef, LinkRef, MachineIR, MemoryNode, MMIOMapping,
    Override, Provenance, PythonImpl, Register, RegisterBlock, SourceRef,
    ViewNode,
)
from ..svd import SvdImport, parse_svd
from .stm32mp1 import rcc_init

__all__ = ('SVD_ID', 'NAME', 'CPU_TYPE', 'CNTFRQ_HZ', 'GIC_BASE',
           'GIC_NUM_IRQ', 'DDR_BASE', 'DDR_SIZE', 'DDR_WINDOW',
           'DDR_MIN_SIZE', 'MEMORY', 'SECURE_ONLY', 'NOT_MAPPED',
           'DBGMCU_BASE', 'DBGMCU_IDC',
           'BOOT_PLACEHOLDERS', 'load_svd', 'machine_ir', 'ready_overrides',
           'secure_overrides', 'prepare_machine', 'build')

NAME = 'stm32mp157c-dk2'
SVD_ID = 'stm32mp157-svd'
SVD_ENDIAN = 'little'
CPU_TYPE = 'cortex-a7-arm-cpu'
NUM_CPUS = 2
CNTFRQ_HZ = 24_000_000
GIC_BASE = 0xA002_0000
GIC_NUM_IRQ = 256
DDR_BASE = 0xC000_0000
DDR_SIZE = 512 << 20
DDR_WINDOW = 1 << 30
#: the smallest DDR accepted: at most 15 aliases tile the window
DDR_MIN_SIZE = 64 << 20
DBGMCU_BASE = 0x5008_1000
#: DBGMCU_IDC: REV_ID 0x2000 (revision B), DEV_ID 0x500 (STM32MP15x)
DBGMCU_IDC = 0x2000_0500

#: (id, kind, base, size): the A7 view of the on-chip memories
MEMORY = (
    ('rom', 'rom', 0x0000_0000, 0x2_0000),
    ('sysram', 'ram', 0x2FFC_0000, 0x4_0000),
    ('sram1', 'ram', 0x3000_0000, 0x2_0000),
    ('sram2', 'ram', 0x3002_0000, 0x2_0000),
    ('sram3', 'ram', 0x3004_0000, 0x1_0000),
    ('sram4', 'ram', 0x3005_0000, 0x1_0000),
    ('retram', 'ram', 0x3800_0000, 0x1_0000),
    ('bkpsram', 'ram', 0x5400_0000, 0x1000),
)

#: permanently secure-only (G11, narrowed 2026-12-25): memory node ids
SECURE_ONLY = ('rom',)

#: SVD peripherals this instance does not map as register blocks
NOT_MAPPED = ('GICC', 'GICD', 'GICH', 'GICV', 'NVIC')

#: image slots W5 pins (G1, D74); none is wired yet
BOOT_PLACEHOLDERS = (
    ('rom_stub', 'rewritten A32 mask-ROM stub blob at address 0 (D74 2(a\'))'),
    ('fsbl', 'TF-A BL2 STM32 image (eMMC boot partition or file)'),
    ('fip', 'FIP with OP-TEE BL32 and U-Boot BL33 (eMMC user area)'),
)

_HERE = 'pyqemu/machines/stm32mp157c_dk2.py'
_IR = Provenance('ir', NAME, _HERE)


def _l3(what: str) -> Provenance:
    return Provenance('override', NAME, f'{_HERE}:{what}')


def load_svd(cache: InputCache | None = None, *,
             local: 'str | os.PathLike | None' = None) -> SvdImport:
    """
    Resolve, verify and import the pinned STM32MP157 SVD (module doc).
    ``cache`` defaults to ``InputCache.user(allow_fetch=False)``.
    """
    if cache is None:
        cache = InputCache.user(allow_fetch=False)
    resolved, data = cache.resolve_bytes(SVD_ID, local=local)
    return parse_svd(data, source_id=SVD_ID,
                     catalog_sha256=resolved.sha256,
                     origin=resolved.entry.path,
                     default_endian=SVD_ENDIAN)


def _dev_id(name: str) -> str:
    return name.lower()


def _dbgmcu() -> DeviceNode:
    ro, rw = Access.RO, Access.RW
    block = RegisterBlock(
        id='dbgmcu-block', peripheral='dbgmcu', endian='little', width=32,
        address_blocks=(AddressBlock(DBGMCU_BASE, 0x1000),),
        registers=(
            Register('DBGMCU_IDC', 0x0, 32, ro, DBGMCU_IDC, _U32,
                     fields=(Field('DEV_ID', 0, 12, ro),
                             Field('REV_ID', 16, 16, ro)),
                     provenance=_IR),
            Register('DBGMCU_CR', 0x4, 32, rw, 0, _U32,
                     fields=(Field('DBGSLEEP', 0, 1, rw),
                             Field('DBGSTOP', 1, 1, rw),
                             Field('DBGSTBY', 2, 1, rw)),
                     provenance=_IR),
        ),
        provenance=_IR)
    return DeviceNode('dbgmcu', impl='svd_stub', registers=block,
                      mmio=(MMIOMapping(0, DBGMCU_BASE),), provenance=_IR)


_U32 = 0xffff_ffff


def _cpus_and_gic() -> tuple:
    links = {'memory': LinkRef(view='nonsecure'),
             'secure-memory': LinkRef(view='secure')}
    props = {'has_el3': True, 'cntfrq': CNTFRQ_HZ, 'reset-cbar': GIC_BASE}
    lines = ('irq', 'fiq', 'virq', 'vfiq')
    cpus = tuple(
        DeviceNode(f'cpu{i}', role='cpu', impl='qom', qom_type=CPU_TYPE,
                   props=props, links=links,
                   irq_in=tuple(IRQInput(n, k) for k, n in enumerate(lines)),
                   provenance=_IR)
        for i in range(NUM_CPUS))
    outs = tuple(IRQOutput(f'{n}{i}', k * NUM_CPUS + i)
                 for k, n in enumerate(lines) for i in range(NUM_CPUS))
    gic = DeviceNode('gic', impl='qom', qom_type='a15mpcore_priv',
                     props={'num-cpu': NUM_CPUS, 'num-irq': GIC_NUM_IRQ},
                     mmio=(MMIOMapping(0, GIC_BASE),), irq_out=outs,
                     provenance=_IR)
    wires = tuple(
        IRQLink(f'gic_{n}{i}', IRQRef('gic', f'{n}{i}'),
                IRQRef(f'cpu{i}', n), provenance=_IR)
        for n in lines for i in range(NUM_CPUS))
    return cpus + (gic,), wires


def _memory(ddr_size: int) -> tuple:
    nodes = [MemoryNode(i, k, b, s, provenance=_IR)
             for i, k, b, s in MEMORY]
    nodes.append(MemoryNode('ddr', 'ram', DDR_BASE, ddr_size,
                            provenance=_IR))
    for n in range(1, DDR_WINDOW // ddr_size):
        nodes.append(MemoryNode(f'ddr.alias{n}', 'alias',
                                DDR_BASE + n * ddr_size, ddr_size,
                                alias_of='ddr', provenance=_IR))
    return tuple(nodes)


def machine_ir(svd: SvdImport, *, ddr_size: int = DDR_SIZE) -> MachineIR:
    """
    The DK2 machine IR from the imported SVD, with `ready_overrides`
    and `secure_overrides` as its ``overrides`` (applied by `prepare`).
    ``ddr_size`` is a power of two from `DDR_MIN_SIZE` to `DDR_WINDOW`.
    """
    if isinstance(ddr_size, bool) or not isinstance(ddr_size, int) or \
            not DDR_MIN_SIZE <= ddr_size <= DDR_WINDOW or \
            ddr_size & (ddr_size - 1):
        raise ValueError(f'ddr_size {ddr_size!r} is not a power of two in '
                         f'[{DDR_MIN_SIZE:#x}, {DDR_WINDOW:#x}]')
    devices, wires = _cpus_and_gic()
    devices = list(devices)
    for p in svd.peripherals:
        if p.name in NOT_MAPPED:
            continue
        did = _dev_id(p.name)
        block = dataclasses.replace(p.registers, id=f'{did}-block',
                                    peripheral=did)
        mmio = (MMIOMapping(0, p.base, provenance=p.provenance),)
        if p.name == 'RCC':
            devices.append(DeviceNode(
                did, impl='python', registers=block, mmio=mmio,
                python=PythonImpl('pyqemu.machines.stm32mp1:Rcc',
                                  rcc_init(block)),
                provenance=p.provenance))
        else:
            devices.append(DeviceNode(did, impl='svd_stub', registers=block,
                                      mmio=mmio, provenance=p.provenance))
    devices.append(_dbgmcu())
    return MachineIR(
        name=NAME, target='arm',
        compatible=('st,stm32mp157c-dk2', 'st,stm32mp157'),
        description='STM32MP157C-DK2, Cortex-A7 instance (U368)',
        sources=(SourceRef(SVD_ID, 'svd'),),
        memory=_memory(ddr_size),
        views=(ViewNode('secure', 'system', provenance=_IR),
               ViewNode('nonsecure', 'system', provenance=_IR)),
        devices=tuple(devices), irq_links=wires,
        overrides=ready_overrides() + secure_overrides())


def _reset(target: str, value: int, why: str) -> Override:
    return Override(target, 'merge', {'reset': value}, why,
                    _l3('ready_overrides'))


def _mirror(device: str, reg: str, pairs: str, why: str) -> Override:
    hook = Hook(f'{reg.lower()}_rdy', 'runtime', f'{device}.{reg}',
                'pyqemu.machines.stm32mp1:mirror_ready', 'after',
                {'pairs': pairs}, _l3('ready_overrides'))
    return Override(device, 'add', hook, why, _l3('ready_overrides'))


def ready_overrides() -> tuple:
    """The D74 ready values and hooks (module doc), in order."""
    return (
        _reset('ddrctrl.DDRCTRL_STAT', 0x1,
               'D74: DDR controller in normal operating mode'),
        _reset('ddrctrl.DDRCTRL_DBGCAM', 0x3600_0000,
               'D74: DDR queues and data pipelines empty'),
        _reset('ddrctrl.DDRCTRL_SWSTAT', 0x1,
               'D74: quasi-dynamic register programming done'),
        _reset('ddrphyc.DDRPHYC_PGSR', 0x1,
               'D74: DDR PHY initialization done (IDONE)'),
        _reset('syscfg.SYSCFG_CMPCR', 0x0087_0100,
               'G7: I/O compensation cell ready (READY, bit 8)'),
        _reset('pwr.PWR_CR3', 0xF000_0000,
               'G7: REG18/REG11 enabled at reset report ready'),
        _mirror('pwr', 'PWR_CR2', '0:16,1:17',
                'G7: backup/retention regulators ready follow enable'),
        _mirror('pwr', 'PWR_CR3', '24:26,28:29,30:31',
                'G7: USB33/REG18/REG11 ready follow enable'),
        _mirror('tzc', 'TZC_GATE_KEEPER', '0:16,1:17',
                'D74: TZC-400 gate keeper status follows the request'),
    )


def secure_overrides() -> tuple:
    """
    The G11 permanent secure map: each `SECURE_ONLY` memory node moved
    into the ``secure`` view (module doc; everything else is gated at
    run time by U380).
    """
    why = 'G11: permanently secure-only (boot ROM)'
    return tuple(Override(f'memory.{name}', 'merge', {'container': 'secure'},
                          why, _l3('secure_overrides'))
                 for name in SECURE_ONLY)


def prepare_machine(svd: SvdImport | None = None, *,
                    cache: InputCache | None = None,
                    **kw) -> ConstructionPlan:
    """`pyqemu.construct.prepare` of `machine_ir` (pure Python)."""
    if svd is None:
        svd = load_svd(cache)
    return prepare(machine_ir(svd, **kw))


def build(m) -> None:
    """
    The M1 construction hook (an importable ``module:function`` for a
    spawned child): lower the DK2 IR, from the SVD of the default cache
    (`load_svd`), into ``m``, which must be configured with ``cpus=2``.
    A caller that needs the `Construction` uses
    `pyqemu.construct.IRBuilder` over `machine_ir` instead.
    """
    construct_from_ir(m, prepare_machine())
