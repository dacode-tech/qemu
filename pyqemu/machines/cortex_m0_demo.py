# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines.cortex_m0_demo: a minimal Cortex-M0 board with one
nRF51 UART (qemu:D95 C1-C3, U506;
.agents/knowledge/patterns/cortex-m0-uart-link.md sections 3, 4).

The SoC and its only board in one file (D79 layering; the SoC has one
board):

- an ``armv7m`` container (`ARMV7M_ID`) with a ``cortex-m0-arm-cpu``
  (`CPU_TYPE`) and `NUM_IRQ` (32) NVIC inputs, its ``memory`` link the
  view `VIEW_ID` of the system memory and its ``cpuclk`` the fixed
  `SYSCLK_HZ` (16 MHz, the nRF51's HCLK) source clock `SYSCLK_ID`.  The
  node makes its CPU itself; the construction adopts it (U506:
  ``Construction.cpus[ARMV7M_ID]``, counted as the machine's one CPU,
  so the board is built with ``cpus=1``);
- the flash (`FLASH_ID`): ROM, `FLASH_SIZE` (256 KiB) at `FLASH_BASE`
  (0), where the core's vector table is read at reset;
- the SRAM (`SRAM_ID`): `SRAM_SIZE` (16 KiB) at `SRAM_BASE`
  (0x20000000);
- the in-tree nRF51 UART (`UART_TYPE`, ``nrf51_soc.uart``) at
  `UART_BASE` (0x40002000), its interrupt on NVIC input `UART_IRQ` (2),
  as on the nRF51 (``BASE_TO_IRQ``), and its ``chardev`` the one
  ``uart=`` makes (`UART_CHARDEV`).

The memory map and UART are the nRF51822's (``hw/arm/nrf51_soc.c``), so
a program for this board runs unchanged on the stock ``microbit``
machine; nothing else of the nRF51 is modelled, and an access outside
the flash, the SRAM, the UART and the core's own PPB faults as on any
pyqemu board.  No SVD is used.

Firmware is loaded through the board's one load target, ``'system'``
(`pyqemu.firmware.MemoryTarget` over the system memory,
`pyqemu.board.Machine.load`: ROM blobs written at machine-ready and at
every system reset, where the M-profile reset reads the initial SP and
PC from the blob at 0).  `demo_firmware` is the load of the build's
UART demo program (``pyqemu/machines/cortex_m0_uart_demo.S``, the
``pyqemu-m0-uart-demo`` target; `default_firmware_path`).

Constructors, as the DK2's: `soc_ir`/`machine_ir`/`prepare_machine`
(pure Python, the IR and its plan), `construct` (the live board inside a
`pyqemu.board.Machine` construction hook, returning a `M0Board`) and
`build`, its importable ``module:function`` form for `Machine.spawn`::

    Machine.spawn('arm', 'pyqemu.machines.cortex_m0_demo:build', cpus=1,
                  build_args={'uart': {'kind': 'socket', 'path': sock},
                              'firmware': 'demo'})

No module state (D1): every value here is read-only data.
"""

import importlib.util
import os

from pyqemu.construct import construct_from_ir, prepare
from pyqemu.firmware import Board, FirmwareLoad, MemoryTarget
from pyqemu.ir import (
    ClockNode, ClockRef, DeviceNode, InterruptController, IRQLink,
    IRQOutput, IRQRef, LinkRef, MachineIR, MemoryNode, MMIOMapping,
    Provenance, ViewNode,
)

__all__ = (
    'NAME', 'TARGET', 'CPUS', 'CPU_TYPE', 'NUM_IRQ', 'SYSCLK_HZ',
    'ARMV7M_ID', 'SYSCLK_ID', 'VIEW_ID', 'FLASH_ID', 'FLASH_BASE',
    'FLASH_SIZE', 'SRAM_ID', 'SRAM_BASE', 'SRAM_SIZE', 'UART_ID',
    'UART_TYPE', 'UART_BASE', 'UART_SIZE', 'UART_IRQ', 'UART_CHARDEV',
    'SYSTEM_TARGET', 'FIRMWARE_NAME', 'FIRMWARE_ENV',
    'soc_ir', 'machine_ir', 'prepare_machine', 'default_firmware_path',
    'demo_firmware', 'M0Board', 'construct', 'build',
)

NAME = 'cortex-m0-demo'
TARGET = 'arm'
#: the ``cpus=`` the board is built with: the armv7m node's one CPU
CPUS = 1
CPU_TYPE = 'cortex-m0-arm-cpu'
#: NVIC external inputs, as the nRF51 (hw/arm/nrf51_soc.c)
NUM_IRQ = 32
#: the nRF51's fixed HCLK (hw/arm/nrf51_soc.c HCLK_FRQ)
SYSCLK_HZ = 16_000_000
ARMV7M_ID = 'armv7m'
SYSCLK_ID = 'sysclk'
#: the system-memory view the armv7m ``memory`` link names
VIEW_ID = 'm0'
FLASH_ID = 'flash'
FLASH_BASE = 0x0000_0000
FLASH_SIZE = 256 << 10
SRAM_ID = 'sram'
SRAM_BASE = 0x2000_0000
SRAM_SIZE = 16 << 10
UART_ID = 'uart0'
UART_TYPE = 'nrf51_soc.uart'
UART_BASE = 0x4000_2000
UART_SIZE = 0x1000
#: NVIC input of the UART (nRF51 BASE_TO_IRQ(0x40002000))
UART_IRQ = 2
#: the chardev id ``uart=`` makes (and its key in `M0Board.chardevs`)
UART_CHARDEV = 'uart'
SYSTEM_TARGET = 'system'
FIRMWARE_NAME = 'cortex_m0_uart_demo.bin'
FIRMWARE_ENV = 'PYQEMU_M0_UART_DEMO'

_PROV = Provenance('ir', 'pyqemu.machines.cortex_m0_demo',
                   'cortex-m0-uart-link.md section 3 (qemu:D95 C1)')


def soc_ir(*, chardev: 'str | None' = None) -> MachineIR:
    """
    The SoC's `MachineIR` (module doc); ``chardev`` the id of the
    chardev for the UART's ``chardev`` property (made by the caller
    inside the hook before the plan is lowered), or None (no chardev:
    the UART's output is dropped and it receives nothing).
    """
    if chardev is not None and (not isinstance(chardev, str) or
                                not chardev):
        raise TypeError('chardev must be a non-empty str or None')
    armv7m = DeviceNode(
        ARMV7M_ID, role='soc', impl='qom', qom_type='armv7m',
        props={'cpu-type': CPU_TYPE, 'num-irq': NUM_IRQ},
        links={'memory': LinkRef(view=VIEW_ID)},
        clock_in={'cpuclk': ClockRef(clock=SYSCLK_ID)},
        provenance=_PROV)
    uart = DeviceNode(
        UART_ID, impl='qom', qom_type=UART_TYPE,
        props={} if chardev is None else {'chardev': chardev},
        mmio=(MMIOMapping(0, UART_BASE, UART_SIZE),),
        irq_out=(IRQOutput('irq', 0),), provenance=_PROV)
    return MachineIR(
        name=NAME, target=TARGET,
        description='Cortex-M0 with an nRF51 UART (qemu:D95)',
        memory=(MemoryNode(FLASH_ID, 'rom', FLASH_BASE, FLASH_SIZE,
                           provenance=_PROV),
                MemoryNode(SRAM_ID, 'ram', SRAM_BASE, SRAM_SIZE,
                           provenance=_PROV)),
        views=(ViewNode(VIEW_ID, 'system', provenance=_PROV),),
        clocks=(ClockNode(SYSCLK_ID, 'source', hz=SYSCLK_HZ,
                          provenance=_PROV),),
        controllers=(InterruptController('nvic', ARMV7M_ID, NUM_IRQ,
                                         provenance=_PROV),),
        devices=(armv7m, uart),
        irq_links=(IRQLink(f'{UART_ID}_irq', IRQRef(UART_ID, 'irq'),
                           IRQRef(ARMV7M_ID, UART_IRQ), provenance=_PROV),))


def machine_ir(*, chardev: 'str | None' = None) -> MachineIR:
    """The board's `MachineIR`: the SoC as is (the board adds only the
    chardev, ``chardev`` as `soc_ir`)."""
    return soc_ir(chardev=chardev)


def prepare_machine(*, chardev: 'str | None' = None):
    """The validated `pyqemu.construct.ConstructionPlan` of
    `machine_ir` (pure Python)."""
    return prepare(machine_ir(chardev=chardev))


def default_firmware_path() -> str:
    """
    The build's demo firmware (`FIRMWARE_NAME` under
    ``<build>/pyqemu/machines``, beside the extension), or the path in
    ``PYQEMU_M0_UART_DEMO``.  FileNotFoundError if it is not found or
    no extension is available to locate the build tree.
    """
    env = os.environ.get(FIRMWARE_ENV)
    if env:
        return env
    spec = importlib.util.find_spec('qemu._qemu_arm')
    if spec is None or not spec.origin:
        raise FileNotFoundError(
            f'cannot find qemu._qemu_arm to locate {FIRMWARE_NAME}; '
            f'give the path or set {FIRMWARE_ENV}')
    build_dir = os.path.dirname(os.path.dirname(os.path.dirname(
        spec.origin)))
    path = os.path.join(build_dir, 'pyqemu', 'machines', FIRMWARE_NAME)
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f'the M0 UART demo firmware {path} is not built; build '
            'pyqemu-m0-uart-demo (needs llvm-mc and llvm-objcopy) or give '
            'the path')
    return path


def demo_firmware(path=None) -> FirmwareLoad:
    """The `FirmwareLoad` of the demo firmware (``path``, default
    `default_firmware_path`): raw, at `FLASH_BASE`, into
    `SYSTEM_TARGET`."""
    if path is None:
        path = default_firmware_path()
    return FirmwareLoad(SYSTEM_TARGET, os.fspath(path), 'raw',
                        address=FLASH_BASE)


class M0Board(Board):
    """
    The live Cortex-M0 demo board (`construct`; `pyqemu.firmware.Board`):
    its load target `system`, its `uart` chardev (None without
    ``uart=``) and its `cpu` (the CPU the armv7m node created).
    """

    @property
    def system(self) -> MemoryTarget:
        """The system memory as a load target."""
        return self.target(SYSTEM_TARGET)

    @property
    def uart(self):
        """The UART's `pyqemu.board.Chardev`, or None."""
        return self.chardevs.get(UART_CHARDEV)

    @property
    def cpu(self):
        """The Cortex-M0 `pyqemu.board.CPU`."""
        return self.construction.cpus[ARMV7M_ID]


def _check_args(uart, firmware) -> tuple:
    """(add_chardev kwargs or None, the `FirmwareLoad` tuple), checked
    before the machine is touched."""
    chardev = None
    if uart is not None:
        if not isinstance(uart, dict) or 'kind' not in uart:
            raise TypeError('uart must be a mapping of add_chardev '
                            'arguments with its kind')
        chardev = dict(uart)
    if firmware is None:
        firmware = ()
    elif firmware == 'demo':
        firmware = (demo_firmware(),)
    if isinstance(firmware, (str, bytes, dict)):
        raise TypeError('firmware must be "demo" or a sequence of '
                        'FirmwareLoad or mappings of its fields')
    loads = tuple(FirmwareLoad.from_value(x) for x in firmware)
    for x in loads:
        if x.target != SYSTEM_TARGET:
            raise ValueError(f'firmware: no load target {x.target!r} (has '
                             f'{SYSTEM_TARGET})')
    return chardev, loads


def construct(m, *, uart=None, firmware=None) -> M0Board:
    """
    The board constructor (D79): build the board into ``m`` inside its
    construction hook (``m`` configured with ``cpus=1``, `CPUS`) and
    return the `M0Board`.

    ``uart`` attaches the UART to a chardev made first as
    `UART_CHARDEV`: a mapping of `pyqemu.board.Machine.add_chardev`
    keyword arguments with its ``kind`` (``{'kind': 'socket', 'path':
    '/tmp/m0.sock'}``, ``{'kind': 'pty'}``, ``{'kind': 'file', 'path':
    'm0.log'}``); it is `M0Board.uart`.  ``firmware`` is ``'demo'``
    (`demo_firmware`) or a sequence of `pyqemu.firmware.FirmwareLoad`
    (or mappings of its fields) into `SYSTEM_TARGET`, loaded in order
    once the machine is lowered; a script may also call `M0Board.load`
    itself, in the hook.

    TypeError/ValueError for an argument of the wrong shape, and
    FileNotFoundError for ``'demo'`` without a built demo, before ``m``
    is used; then the errors of each step (D26).
    """
    chardev_args, loads = _check_args(uart, firmware)
    chardevs = {}
    chardev = None
    if chardev_args is not None:
        kind = chardev_args.pop('kind')
        chardevs[UART_CHARDEV] = m.add_chardev(UART_CHARDEV, kind,
                                               **chardev_args)
        chardev = chardevs[UART_CHARDEV].name
    construction = construct_from_ir(m, prepare_machine(chardev=chardev))
    targets = {SYSTEM_TARGET: MemoryTarget(m, SYSTEM_TARGET, m.memory)}
    board = M0Board(NAME, construction, targets=targets, chardevs=chardevs)
    board.load_all(loads)
    return board


def build(m, uart=None, firmware=None) -> None:
    """
    The M1 construction hook (an importable ``module:function`` for a
    spawned child): `construct` with JSON arguments, the board instance
    dropped.  ``uart`` (``{'uart': {'kind': 'socket', 'path': sock}}``;
    the chardev is ``SpawnedMachine.chardevs()['uart']``) and
    ``firmware`` (``'demo'`` or a list of mappings of
    `pyqemu.firmware.FirmwareLoad` fields) as `construct` takes them;
    pass absolute paths when the build runs elsewhere.
    """
    construct(m, uart=uart, firmware=firmware)
