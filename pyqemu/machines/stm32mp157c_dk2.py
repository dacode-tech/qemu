# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines.stm32mp157c_dk2: the STM32MP157C-DK2 board definition
(E11 W4/W5, U368, U446, U461; D59, D61, D65, D74, D76, D79, D80, D81,
D84, D86, D87, G1, G7, G11).

Layering (D79)
--------------

The board layer of the D79 SoC/board/script layering.  The chip is the
SoC file `pyqemu.machines.stm32mp157` (`soc_ir`: CPUs, GIC, memories,
TrustZone controllers, peripherals; its module doc describes the
machine, its secure map and its direct-boot variant).  This file
imports it and adds what the DK2 board decides:

- the DDR fitted (`DDR_SIZE`, 512 MiB) and the crystals (HSE 24 MHz, LSE
  32.768 kHz; `pyqemu.machines.stm32mp1`), so the direct boot's
  ``RCC_BDCR`` selects the LSE (`DIRECT_RCC_BDCR`);
- the console: UART4 (`CONSOLE_UART`, the pinned DTB's ``serial0``/
  ``stdout-path``) is the C ``stm32mp1-usart`` (`UART_TYPE`; the MP15
  subtype with polling plus the D83 FIFO/interrupt mode, `usart=False`
  for this UARTx instance), connected to the chardev `CONSOLE_CHARDEV`
  that ``console=`` makes (D80, U443; D83, U450);
- the microSD slot: SDMMC1 (`SDCARD_SDMMC`, ``mmc@58005000``) is the C
  host, with the card of ``sdcard=`` (D81, D84, D86): a given image or
  the OP-TEE card `generate_sdcard` makes or reuses; SDMMC2 (the Wi-Fi
  SDIO) and SDMMC3 stay SVD stubs (D84);
- the slot's card-detect switch (`SDCARD_DETECT`, U451/U455): PB7,
  active low, the pinned DTB's ``mmc@58005000`` ``cd-gpios`` (phandle
  0x2a, ``gpio@50003000``, pin 7, flags 0x11), so GPIOB is the C
  ``stm32mp1-gpio`` whose ``GPIOB_IDR`` bit 7 reads 0 with a card in the
  slot and 1 without, following insertion and removal;
- the USER button (`USER_BUTTON`, ``qemu:U472``, D89 1A): PA14, active
  low with a pull-up, the pinned U-Boot DTS ``button-user`` (``gpios =
  <&gpioa 14 0x11>``, the key U-Boot's STM32CubeProgrammer check
  reads), driven by the board inputs device (`BOARD_INPUTS`, name
  ``user``, `pyqemu.machines.inputs.BoardInputs`), so GPIOA is the C
  ``stm32mp1-gpio`` and ``GPIOA_IDR`` bit 14 reads 1 (released) unless
  the board is built with it pressed (``pressed=('user',)``: U-Boot
  then enters STM32CubeProgrammer USB download mode);
- the PMIC (`PMIC_I2C`, `PMIC`; U461, D87 D8(a)): the STPMIC1 at
  0x33 on I2C4 (the pinned DTB's ``i2c@5c002000`` ``pmic@33``,
  ``st,stpmic1``), so I2C4 is the C ``stm32-i2c-v2`` with an ``stpmic1``
  (device id `PMIC_ID`) on its ``i2c-bus`` `PMIC_BUS`, its one IRQ on
  GIC SPI 95 (``I2C4_EVT``; ``I2C4_ERR`` SPI 96 unwired, debt), behind
  the DECPROT 5 gate; the other I2C controllers stay SVD stubs;
- the board constructors: `machine_ir`/`prepare_machine` (pure Python,
  the IR and its plan) and `construct` (the live board, inside a
  `pyqemu.board.Machine` construction hook), with `build` its
  importable ``module:function`` form for `Machine.spawn`.

Every SoC constant and function stays importable from this module
(``dk2.MEMORY``, ``dk2.secure_overrides``, ...) for existing callers.

Board instance and firmware loading (D79)
------------------------------------------

`construct` returns a `Dk2Board` (`pyqemu.firmware.Board`): the
`Construction`, its devices by IR id, its chardev (`Dk2Board.console`)
and its load targets, which a target script uses to load firmware
without reaching into private structures:

- ``'secure'``, ``'nonsecure'`` (the CPUs' ``secure-memory``/``memory``
  views) and ``'system'`` (the system memory):
  `pyqemu.firmware.MemoryTarget` over `pyqemu.board.Machine.load` (D68,
  U442): raw blobs at an address, ELF images with a
  ``load_address_offset``, reloaded at every reset;
- ``'sdcard'`` (with ``sdcard=``): `pyqemu.firmware.MediaTarget` over
  the card's `pyqemu.board.Drive` (`Dk2Board.sdcard`): raw images
  written at a byte offset or into a GPT partition by name, persisting
  in the image unless it is a fresh-run ``snapshot``;
- ``'rom'`` (`ROM_TARGET`, D87 D6, U460): `pyqemu.firmware.MaskRomTarget`
  over the SoC's `pyqemu.machines.stm32mp157.Stm32Mp15MaskRom` with the
  board's `BOOT_CONTEXT` (`Dk2Board.rom`): an STM32 v1 image (format
  ``'stm32-v1'``, e.g. the pinned TF-A BL2 FSBL) handed over as the
  mask ROM would after reading it from the card: the ROM stub at 0,
  the image at its load address, the BootAPIContext at 0x2FFC0000
  (secure-view ROM blobs reloaded at every system reset, D87 D5(b),
  D89, ``qemu:U472``; so loaded inside the construction hook only).
  The stub blob is the build's ``pyqemu/machines/stm32mp1_rom_stub.bin``
  (or ``PYQEMU_STM32MP1_ROM_STUB``), read at the load.

`BOOT_CONTEXT` (D87 D2(a)) is the DK2's BootAPIContext: boot interface
SD (1), instance 1 (SDMMC1, the microSD slot), the SoC defaults
otherwise (``auth_status`` the D74/G2 ``0x7CFDD351``, kept for unsigned
images by D87 D3).  The pinned BL2 panics on any boot interface but SD.

The two boot modes differ only in how firmware arrives: ``direct=`` (a
`pyqemu.ir.DirectBoot`) is the D69/D78 direct boot through the IR, and
``firmware=`` (a list of `pyqemu.firmware.FirmwareLoad`, or loads made
by the script with `Dk2Board.load` after `construct`) is the full boot
through the targets above.  Both can be given (e.g. a direct-booted
Linux with a blob in RETRAM); `Dk2Board.mode` is ``'direct'`` whenever
``direct=`` is.  A full-mode load that overlaps a direct-boot image is
not refused (the direct boot's images are not `Machine.load` ROM
blobs): the load's bytes are what memory holds at machine-ready and
after every reset (``tests/pyqemu/test_board_firmware.py``).  The
full boot of the pinned OpenSTLinux chain is ``firmware=[{'target':
'rom', 'path': <fsbl>, 'format': 'stm32-v1'}]`` with ``sdcard=
{'generate': {}}`` (``tests/pyqemu/test_stm32mp1_ostl_boot.py``).
"""

import types

from ..catalogue import InputCache
from ..construct import ConstructionPlan, construct_from_ir, prepare
from ..firmware import (
    Board, FirmwareLoad, MaskRomTarget, MediaTarget, MemoryTarget,
)
from ..ir import MachineIR, Provenance
from ..media import generate_media
from ..overrides import can_overrides
from ..svd import SvdImport
from . import stm32mp157 as soc
# the SoC layer, re-exported for the callers of this module (D79)
from .stm32mp157 import (  # noqa: F401  pylint: disable=unused-import
    SOC_NAME, SOC_COMPATIBLE, SdSlot, GpioPin, I2cDevice, soc_ir,
    SVD_ID, SVD_ENDIAN, CPU_TYPE, NUM_CPUS, CNTFRQ_HZ, GIC_BASE,
    GIC_NUM_IRQ, DDR_BASE, DDR_WINDOW, DDR_MIN_SIZE, MEMORY, SECURE_ONLY,
    NOT_MAPPED, ETZPC_BASE, ETZPC_TYPE, GATE_TYPE, PORT_TYPE, TZMA_MEMORY,
    GATED, GATE_MEMBERS, GATE_MEMORY, PORT_MEMORY, TZC_BASE, TZC_TYPE,
    TZC_IRQ, SVD_DEVICES, TIM15_CLOCKS, TIM15_TISEL, LPTIM_CLOCKS,
    INPUTS_ID,
    INPUTS_TYPE, FDCAN_TYPE, FDCAN,
    FDCAN_MMIO_SIZE, FDCAN_MRAM, FDCAN_CLOCK, FDCAN_IRQS, fdcan_node,
    UART_TYPE, UART_MMIO_SIZE, UART_CLOCK, UART_CLOCK_HZ, uart_node,
    SDMMC_TYPE, SDMMC_MMIO_SIZE,
    SDCARD_TYPE, SDMMC_DMA_VIEW, SDMMC_KERNEL_CLOCKS, sdmmc_node,
    GPIO_TYPE, GPIO_MMIO_SIZE, GPIO_NUM_PINS, SDMMC_CARD_DETECT, gpio_node,
    GPIO_SECURE_PORTS,
    I2C_TYPE, I2C_MMIO_SIZE, I2C_BUS, I2C_IRQ, I2C_ADDRESSES, i2c_node,
    DBGMCU_BASE, DBGMCU_IDC,
    RTC_CLOCK, BOOT_PLACEHOLDERS, load_svd, ready_overrides,
    secure_overrides, boot_handoff, Stm32Mp15MaskRom, MASK_ROM_FORMAT,
    DIRECT_ENTRY_CPU, DIRECT_PSCI_CONDUIT,
    DIRECT_RCC_HOOK, DIRECT_ETZPC_DECPROT0, DIRECT_GPIOZ_SECCFGR,
    direct_rcc_construct, _gate_id,
    _decprot0_open,
)
from .stm32mp1 import HSE_HZ, LSE_HZ, LSI_HZ
from .stm32mp1_boot import (
    BOOT_API_CTX_BOOT_INTERFACE_SEL_FLASH_SD, boot_api_context,
)
from .stm32mp1_media import sdcard_layout

__all__ = tuple(x for x in soc.__all__
                if x != 'direct_boot_overrides') + (
    'NAME', 'COMPATIBLE', 'DDR_SIZE', 'CONSOLE_UART', 'CONSOLE_CHARDEV',
    'SDCARD_SDMMC', 'SDCARD_DRIVE', 'SDCARD_BUS', 'SDCARD_CARD',
    'SDCARD_TARGET', 'SDCARD_DETECT', 'USER_BUTTON', 'BOARD_INPUTS',
    'PMIC_I2C', 'PMIC', 'PMIC_ID', 'PMIC_BUS', 'BOARD_I2C', 'BOOT_CONTEXT',
    'ROM_TARGET',
    'VIEW_TARGETS', 'DIRECT_RCC_BDCR', 'machine_ir',
    'direct_boot_overrides', 'prepare_machine', 'Dk2Board', 'construct',
    'build', 'generate_sdcard')

NAME = 'stm32mp157c-dk2'
COMPATIBLE = ('st,stm32mp157c-dk2', SOC_COMPATIBLE)
#: the DDR fitted on the DK2 (512 MiB)
DDR_SIZE = 512 << 20
#: the DK2 console: UART4 (the pinned DTB's ``serial0`` alias and
#: ``stdout-path``)
CONSOLE_UART = 'USART4'
#: the chardev id `build`/`construct` give the console's chardev
#: (``console=``)
CONSOLE_CHARDEV = 'console'
#: the DK2's microSD slot (D84): SDMMC1; SDMMC2 is the on-board Wi-Fi's
#: SDIO (``wifi@1``) and SDMMC3 is disabled, both SVD stubs
SDCARD_SDMMC = 'SDMMC1'
#: the card's block node (``build(sdcard=...)``, ``m.drives['sdcard']``)
SDCARD_DRIVE = 'sdcard'
#: the SDMMC1 host's ``sd-bus`` the card sits on, and the card's device
#: id (``/machine/sdcard``)
SDCARD_BUS = 'sdmmc1-sd'
SDCARD_CARD = 'sdcard'
#: the `Dk2Board` load target of the card's media
SDCARD_TARGET = 'sdcard'
#: the microSD slot's card-detect switch (U451 option b, U455): the
#: pinned DTB's mmc@58005000 cd-gpios = <0x2a 7 0x11>, phandle 0x2a the
#: GPIOB port gpio@50003000, pin 7, GPIO_ACTIVE_LOW | GPIO_PULL_UP (PB7;
#: D84's PA7 note was wrong)
SDCARD_DETECT = GpioPin('GPIOB', 7, active_low=True)
#: the USER button (U472, D89 1A; module doc): the pinned U-Boot DTS
#: button-user gpios = <&gpioa 14 0x11> (GPIO_ACTIVE_LOW |
#: GPIO_PULL_UP), PA14
USER_BUTTON = GpioPin('GPIOA', 14, active_low=True)
#: the board's ``inputs`` map (`soc_ir`), immutable
BOARD_INPUTS = types.MappingProxyType({'user': USER_BUTTON})
#: the DK2's PMIC (U461, D87 D8(a)): an STPMIC1 at 0x33 on I2C4, the
#: pinned DTB's i2c@5c002000 pmic@33 (compatible st,stpmic1, reg 0x33);
#: its device id (``/machine/i2c4-stpmic1``) and the I2C4 ``i2c-bus`` id
PMIC_I2C = 'I2C4'
PMIC = I2cDevice('stpmic1', 0x33)
PMIC_ID = 'i2c4-stpmic1'
PMIC_BUS = 'i2c4-i2c'
#: the board's ``i2c`` map (`soc_ir`), immutable: the default of
#: `machine_ir` and `prepare_machine`
BOARD_I2C = types.MappingProxyType({PMIC_I2C: (PMIC,)})
#: the DK2's BootAPIContext (D87 D2(a); module doc): boot from SD on
#: SDMMC1 (instance 1), the SoC defaults otherwise
BOOT_CONTEXT = boot_api_context(
    boot_interface_selected=BOOT_API_CTX_BOOT_INTERFACE_SEL_FLASH_SD,
    boot_interface_instance=1)
#: the `Dk2Board` mask-ROM load target (D87 D6)
ROM_TARGET = 'rom'
#: the `Dk2Board` memory load targets: target name -> view id (None:
#: the system memory)
VIEW_TARGETS = (('secure', 'secure'), ('nonsecure', 'nonsecure'),
                ('system', None))
#: the direct boot's RCC_BDCR on the DK2 (its LSE crystal; LSEON,
#: LSEDRV medium-high as at reset, RTCSRC LSE, RTCCKEN)
DIRECT_RCC_BDCR = soc.DIRECT_RCC_BDCR

_HERE = 'pyqemu/machines/stm32mp157c_dk2.py'


def _l3(what: str) -> Provenance:
    return Provenance('override', NAME, f'{_HERE}:{what}')


#: the direct boot's RCC construction hook (D43): the SoC's, looked up
#: here by its ``module:function`` path when the plan is lowered
_direct_rcc_construct = soc.direct_rcc_construct


def machine_ir(svd: SvdImport, *, ddr_size: int = DDR_SIZE,
               strict_gates: bool = True,
               console: 'str | None' = None,
               sdcard: 'str | None' = None,
               i2c=BOARD_I2C, pressed=()) -> MachineIR:
    """
    The board constructor's IR (D79): `pyqemu.machines.stm32mp157.soc_ir`
    of the imported SVD with the DK2's choices (module doc).
    ``ddr_size`` is a power of two from `DDR_MIN_SIZE` to `DDR_WINDOW`.
    ``strict_gates`` (default true) requires every DECPROT target (pass
    false only for a known subset SVD).  ``console`` is the id of the
    chardev the console UART (`CONSOLE_UART`) is connected to, made by
    the caller inside the hook before the lowering (`construct` does);
    None leaves the UART without one (its output is dropped).
    ``sdcard`` is the block node name of the media in the microSD slot
    (`SDCARD_SDMMC`), opened by the caller inside the hook before the
    lowering (`construct` does, `pyqemu.board.Machine.add_drive`); None
    leaves the slot empty.  The slot's card-detect switch
    (`SDCARD_DETECT`) is wired either way.  ``i2c`` is `soc_ir`'s
    I2C map, by default the DK2's `BOARD_I2C` (the STPMIC1 on I2C4);
    None or ``{}`` leaves every I2C controller an SVD stub.  The USER
    button (`BOARD_INPUTS`) is wired, released unless ``pressed`` (a
    sequence of `BOARD_INPUTS` names) names it.
    """
    if console is not None and not isinstance(console, str):
        raise TypeError('console must be a chardev id str or None')
    if sdcard is not None and not isinstance(sdcard, str):
        raise TypeError('sdcard must be a block node name str or None')
    return soc_ir(
        svd, name=NAME, compatible=COMPATIBLE,
        description='STM32MP157C-DK2, Cortex-A7 instance (U368)',
        ddr_size=ddr_size, strict_gates=strict_gates, hse_hz=HSE_HZ,
        lse_hz=LSE_HZ, lsi_hz=LSI_HZ, cntfrq_hz=CNTFRQ_HZ,
        uarts={CONSOLE_UART: console},
        sdmmc={SDCARD_SDMMC: None if sdcard is None else SdSlot(
            sdcard, card=SDCARD_CARD, bus=SDCARD_BUS)},
        card_detect={SDCARD_SDMMC: SDCARD_DETECT},
        i2c=i2c, inputs=BOARD_INPUTS, pressed=tuple(pressed))


def direct_boot_overrides(ir: MachineIR, direct, *,
                          before: tuple = ()) -> tuple:
    """
    `pyqemu.machines.stm32mp157.direct_boot_overrides` with the DK2's
    ``RCC_BDCR`` (`DIRECT_RCC_BDCR`) and this module's RCC hook path.
    """
    return soc.direct_boot_overrides(
        ir, direct, before=before, rcc_bdcr=DIRECT_RCC_BDCR,
        rcc_hook=f'{__name__}:_direct_rcc_construct')


def prepare_machine(svd: SvdImport | None = None, *,
                    cache: InputCache | None = None, can=None,
                    direct=None, dtbs=None, console=None,
                    sdcard=None, i2c=BOARD_I2C,
                    **kw) -> ConstructionPlan:
    """
    `pyqemu.construct.prepare` of `machine_ir` (pure Python).  ``can``
    wires the FDCAN controllers (D77 O12): a mapping of controller id
    (``fdcan1``, ``fdcan2``) to a host interface name, a bus mapping or
    None, as `pyqemu.overrides.can_overrides` takes it, applied after
    the machine's own overrides; None leaves them unconnected (O10).
    ``direct`` (a `pyqemu.ir.DirectBoot` or a mapping of its fields)
    selects the direct-boot variant (`direct_boot_overrides`, D78), its
    overrides applied after the CAN ones; the plan is complete (its RCC
    step is a construction hook), so a caller may lower it with
    `construct_from_ir` itself.  ``dtbs`` is passed to `prepare`: a
    mapping of catalogue id to compiled DTB (a
    `pyqemu.catalogue.DtbArtifact` or bytes), needed when ``direct``'s
    ``dtb`` is a `pyqemu.ir.SourceRef`.  None (the default) is the
    machine a firmware boots.  ``console`` and ``sdcard`` as
    `machine_ir`: the chardev id and block node name the caller makes
    inside the hook before lowering the plan; ``i2c`` as `machine_ir`
    (default `BOARD_I2C`; None or ``{}``: no I2C controller); ``kw``
    the other keywords of `machine_ir` (``ddr_size``,
    ``strict_gates``).
    """
    if svd is None:
        svd = load_svd(cache)
    ir = machine_ir(svd, console=console, sdcard=sdcard, i2c=i2c, **kw)
    extra = can_overrides(ir, can, provenance=_l3('can'))
    if direct is not None:
        extra += direct_boot_overrides(ir, direct, before=extra)
    return prepare(ir, extra=extra, dtbs=dtbs)


class Dk2Board(Board):
    """
    The live STM32MP157C-DK2 (`construct`; `pyqemu.firmware.Board`):
    its memory load targets `secure`, `nonsecure`, `system`, its
    mask-ROM target `rom`, its microSD media target `sdcard` (None
    without a card) and its `console` chardev (None without
    ``console=``).
    """

    @property
    def rom(self) -> MaskRomTarget:
        """The mask ROM (`BOOT_CONTEXT`, the SoC's handoff)."""
        return self.target(ROM_TARGET)

    @property
    def secure(self) -> MemoryTarget:
        """The CPUs' ``secure-memory`` view as a load target."""
        return self.target('secure')

    @property
    def nonsecure(self) -> MemoryTarget:
        """The CPUs' (non-secure) ``memory`` view as a load target."""
        return self.target('nonsecure')

    @property
    def system(self) -> MemoryTarget:
        """The system memory as a load target."""
        return self.target('system')

    @property
    def sdcard(self) -> 'MediaTarget | None':
        """The card in the microSD slot (SDMMC1), or None."""
        return self.targets.get(SDCARD_TARGET)

    @property
    def console(self):
        """The console `pyqemu.board.Chardev` on UART4, or None."""
        return self.chardevs.get('console')

    @property
    def inputs(self):
        """The board inputs (`pyqemu.machines.inputs.BoardInputs`: the
        USER button ``user``; U472, D89)."""
        return self.devices[INPUTS_ID].peripheral


def _check_args(console, sdcard, firmware) -> tuple:
    """The board arguments checked before the machine is touched:
    (add_chardev args or None, add_drive args or None, generate args or
    None, the `FirmwareLoad` tuple)."""
    chardev = drive = generate = None
    if console is not None:
        if not isinstance(console, dict) or 'kind' not in console:
            raise TypeError('console must be a mapping of add_chardev '
                            'arguments with its kind')
        chardev = dict(console)
    if sdcard is not None:
        if not isinstance(sdcard, dict) or \
                ('path' in sdcard) == ('generate' in sdcard):
            raise TypeError('sdcard must be a mapping of add_drive '
                            'arguments with its path or generate')
        drive = dict(sdcard)
        if 'generate' in drive:
            if 'format' in drive:
                raise ValueError('sdcard: a generated card is a qcow2; '
                                 'generate takes no format')
            generate = drive.pop('generate') or {}
            if not isinstance(generate, dict):
                raise TypeError('sdcard generate must be a mapping of '
                                'generate_sdcard arguments')
    if firmware is None:
        firmware = ()
    if isinstance(firmware, (str, bytes, dict)):
        raise TypeError('firmware must be a sequence of FirmwareLoad or '
                        'mappings of its fields')
    loads = tuple(FirmwareLoad.from_value(x) for x in firmware)
    for x in loads:
        if not isinstance(x.target, str):
            raise TypeError('a firmware load target is a str')
        if x.target == SDCARD_TARGET and sdcard is None:
            raise ValueError('firmware: a load into the sdcard needs '
                             'sdcard=')
        if x.target not in (SDCARD_TARGET, ROM_TARGET) and \
                x.target not in dict(VIEW_TARGETS):
            raise ValueError(f'firmware: no load target {x.target!r} (has '
                             f'{", ".join(t for t, _v in VIEW_TARGETS)}, '
                             f'{ROM_TARGET}, {SDCARD_TARGET})')
    return chardev, drive, generate, loads


def construct(m, *, can=None, direct=None, console=None, sdcard=None,
              firmware=None, svd: SvdImport | None = None,
              cache: InputCache | None = None, dtbs=None,
              **kw) -> Dk2Board:
    """
    The board constructor (D79): build the DK2 into ``m`` inside its
    construction hook (``m`` configured with ``cpus=2``) and return the
    `Dk2Board`.  ``svd`` (default `load_svd` of ``cache``, the user
    cache) and ``kw`` (``ddr_size``, ``strict_gates``, ``i2c``,
    ``pressed``: the `BOARD_INPUTS` names held from power-up, U472) are
    those of `machine_ir`; ``can``, ``direct`` and ``dtbs`` those of
    `prepare_machine`.

    ``console`` (D80, U443) attaches the console UART (`CONSOLE_UART`)
    to a chardev made first as `CONSOLE_CHARDEV`: a mapping of
    `pyqemu.board.Machine.add_chardev` keyword arguments with its
    ``kind`` (``{'kind': 'pty'}``, ``{'kind': 'socket', 'path':
    '/tmp/dk2.sock'}``, ``{'kind': 'file', 'path': 'console.log'}``);
    it is `Dk2Board.console` (``m.chardevs['console']``).

    ``sdcard`` (D81, D84, D86, U444) puts a card in the microSD slot
    (SDMMC1): a mapping of `pyqemu.board.Machine.add_drive` keyword
    arguments (``format``, ``read_only``, ``snapshot``, ``tmpdir``) with
    either the image ``path`` or ``generate``, a mapping of
    `generate_sdcard` keyword arguments, without ``format`` (always a
    qcow2; ValueError otherwise; ``{'generate': {}}`` is the DK2 OP-TEE
    card generated or reused in the user state, through the in-house
    image API; ``'snapshot': True`` for a fresh run), opened first as
    the drive `SDCARD_DRIVE`.  ``add_drive`` makes ``path`` absolute in
    the process that runs the hook.  It is `Dk2Board.sdcard`, the load
    target `SDCARD_TARGET` (its ``image`` the generated
    `pyqemu.media.MediaImage`).

    ``firmware`` (full boot, D79) is a sequence of
    `pyqemu.firmware.FirmwareLoad` (or mappings of its fields), loaded
    in order through `Dk2Board.load` once the machine is lowered; a
    target script may also call `Dk2Board.load` itself, in the hook.
    ``{'target': 'rom', 'path': <fsbl>, 'format': 'stm32-v1'}`` is the
    mask-ROM handoff of an STM32 v1 image (module doc).

    The arguments are checked before ``m`` is used: TypeError for a
    ``console``/``sdcard``/``firmware`` of the wrong shape, ValueError
    for a generated card with a ``format`` or a load into a target the
    board will not have.  Then the errors of each step (D26: a QEMU
    failure fails the construction).
    """
    chardev_args, drive_args, generate, loads = _check_args(
        console, sdcard, firmware)
    chardevs = {}
    chardev = None
    if chardev_args is not None:
        kind = chardev_args.pop('kind')
        chardevs['console'] = m.add_chardev(CONSOLE_CHARDEV, kind,
                                            **chardev_args)
        chardev = chardevs['console'].name
    drive = image = None
    if drive_args is not None:
        if generate is not None:
            image = generate_sdcard(m, **generate)
            drive_args['format'] = 'qcow2'
            path = image.path
        else:
            path = drive_args.pop('path')
        drive = m.add_drive(SDCARD_DRIVE, path, **drive_args)
    plan = prepare_machine(svd, cache=cache, can=can, direct=direct,
                           dtbs=dtbs, console=chardev,
                           sdcard=None if drive is None else drive.name,
                           **kw)
    construction = construct_from_ir(m, plan)
    targets = {}
    for name, view in VIEW_TARGETS:
        region = m.memory if view is None else construction.views[view]
        targets[name] = MemoryTarget(m, name, region)
    targets[ROM_TARGET] = MaskRomTarget(
        ROM_TARGET, soc.Stm32Mp15MaskRom(m, construction,
                                         context=BOOT_CONTEXT))
    if drive is not None:
        targets[SDCARD_TARGET] = MediaTarget(SDCARD_TARGET, drive, image)
    board = Dk2Board(NAME, construction, targets=targets,
                     chardevs=chardevs, supports_direct=True)
    board.load_all(loads)
    return board


def build(m, can=None, direct=None, console=None, sdcard=None,
          firmware=None, pressed=None) -> None:
    """
    The M1 construction hook (an importable ``module:function`` for a
    spawned child): `construct` with JSON arguments, the board instance
    dropped.  ``can`` (``build_args={'can': {'fdcan1': 'vcan0'}}``),
    ``direct`` (a mapping of `pyqemu.ir.DirectBoot` fields,
    ``build_args={'direct': {'kernel': 'zImage', 'dtb': 'board.dtb'}}``),
    ``console`` (``{'console': {'kind': 'pty'}}``; the chardev is
    ``SpawnedMachine.chardevs()['console']``), ``sdcard``
    (``{'sdcard': {'path': image.path, 'format': 'qcow2'}}`` or
    ``{'sdcard': {'generate': {}}}``; pass an absolute path when the
    build runs elsewhere: ``build_args`` are opaque JSON to
    ``Machine.spawn``) and ``firmware`` (a list of mappings of
    `pyqemu.firmware.FirmwareLoad` fields, e.g. ``[{'target': 'rom',
    'path': fsbl, 'format': 'stm32-v1'}]``) as `construct` takes them,
    and ``pressed`` (a list of `BOARD_INPUTS` names held from power-up,
    ``{'pressed': ['user']}``; U472), the SVD from the default user
    cache (`load_svd`).  A caller that needs the board instance uses
    `construct` in its own hook.
    """
    construct(m, can=can, direct=direct, console=console, sdcard=sdcard,
              firmware=firmware, pressed=tuple(pressed or ()))


def generate_sdcard(m, *, directory=None, regenerate: bool = False,
                    size=None, local=None):
    """
    The DK2 OP-TEE SD-card image (`pyqemu.machines.stm32mp1_media.
    sdcard_layout` of the pinned ``stm32mp1-openstlinux`` members, from
    the user input cache without fetching; ``local`` a local copy of the
    archive), reused when its manifest matches or generated through the
    in-house image API of ``m`` (`pyqemu.media.generate_media`; ``m`` in
    its hook or ready and not running), in ``directory`` (default the
    user state's ``media/<name>``); ``regenerate`` forces it, ``size``
    overrides the card size.  Returns the `pyqemu.media.MediaImage`.
    """
    cache = InputCache.user(allow_fetch=False)
    layout = sdcard_layout(cache, size=size, local=local)
    return generate_media(m, layout, cache, directory=directory,
                          regenerate=regenerate,
                          local=None if local is None
                          else {layout.inputs[0].entry: local})
