# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines.stm32mp157: the STM32MP157 SoC definition (E11 W5,
U446; D79, D59, D61, D65, D74, D76, D78, G1, G7, G11).

The Cortex-A7 side of the STM32MP157 SoC (the STM32MP15x family's
dual-A7 part) as a `pyqemu.ir.MachineIR` built from the pinned ST SVD
(catalogue entry ``stm32mp157-svd``, D76) plus this file's hand-written
parts and L3 overrides.  Pure Python: building and preparing the IR
touches no extension and no QEMU.

Layering (D79)
--------------

This is the SoC layer of the D79 SoC/board/script layering: `soc_ir` is
the SoC constructor; it knows the chip (CPUs, GIC, on-chip memories, DDR
window, TrustZone controllers, peripherals and their interrupts) and
takes what a board decides as parameters: the DDR size, the oscillators
(``hse_hz``, ``lse_hz``, ``lsi_hz``, ``cntfrq_hz``), which U(S)ARTs are
modelled as the C UART and their chardevs (``uarts``), which SD/MMC
hosts are the C host and the card in each slot (``sdmmc``, `SdSlot`),
which I2C controllers are the C controller and the devices on each bus
(``i2c``, `I2cDevice`), and the machine name and ``compatible``.  A
board file imports it and provides the board constructor
(`pyqemu.machines.stm32mp157c_dk2`, the STM32MP157C-DK2); the
high-level runtime script assembles boards, interconnects them and
loads firmware through the board's instances (`pyqemu.firmware`).  The
constants and functions below are re-exported by the DK2 board module
for its existing callers.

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
  addresses, BKPSRAM, the FDCAN message RAM (``qemu:U402``, below),
  and the DDR (the board's ``ddr_size`` of `soc_ir`, 512 MiB on the
  DK2)
  repeated by aliases over the 1 GiB DDR window (the container
  ``ddr-window`` in the view ``ddr-bus``), so TF-A's DDR size check
  sees the aliasing of a real part (D74 3(a)).
- TZC: the DDR window is reached only through the Arm TZC-400
  (``tzc400``, the C device of ``qemu:U371``, D74, in place of the SVD
  block): its registers at `TZC_BASE`, its filter 0 port mapped at
  `DDR_BASE` over the whole window (``base-address`` `DDR_BASE`), its
  ``tzcint`` on GIC SPI `TZC_IRQ`.  Its gate keeper is closed at reset:
  until the secure firmware programs it, the DDR answers a DECERR.
  Filter 1 (the second DDR port used by the SoC's other bus masters)
  stays unmapped: the machine is filter-0-only (the CPU path) until a
  non-CPU DDR master is modelled (deferred ``qemu:U420``, user decision
  2026-12-28; ``qemu:U405`` a2).  Because the gate keeper is closed at
  reset, a D69 direct boot does not go through the TZC: it uses the
  direct-boot variant of the machine (`Direct boot` below; D78), which
  has no TZC.  The TZC-400 illegal-access interrupt (``ACTION`` INT,
  ``tzcint`` on GIC SPI `TZC_IRQ`) is wired and exercised by the DK2
  runtime test.
- Devices: every SVD peripheral is an ``svd_stub`` register block that
  answers its SVD reset values (Renode ApplySVD-style, G7), except RCC,
  a Python peripheral (`pyqemu.machines.stm32mp1.Rcc`; user decision
  2026-12-25), BSEC, HSEM, IPCC, RNG1/2, RTC and TAMP, Python
  peripherals (`pyqemu.machines.stm32mp1_peripherals`, G9, U373) whose
  A7 interrupts go to the GIC SPIs of RM0436's interrupt list
  (`pyqemu.machines.stm32mp1_peripherals.PERIPHERALS`), the ETZPC and
  the TZC, C devices (`SVD_DEVICES`), FDCAN1/FDCAN2 (below), the
  console U(S)ARTs, SD/MMC hosts, card-detect GPIO ports and I2C
  controllers a board names (below: ``uarts``, ``sdmmc``,
  ``card_detect``, ``i2c``), and the blocks
  above; DBGMCU, absent from the SVD, is a hand-written block
  (`DBGMCU_IDC`).
- FDCAN (``qemu:U425``, D77): FDCAN1 and FDCAN2 are the C
  ``stm32mp1-fdcan`` (Bosch M_CAN 3.2.1, `FDCAN_TYPE`, `fdcan_node`)
  in place of their SVD blocks: a 0x400 window each at the SVD base
  (``0x4400E000``, ``0x4400F000``; behind the TT_FDCAN gate like the
  stubs before them), interrupt lines 0/1 on GIC SPIs 19/21 (FDCAN1)
  and 20/22 (FDCAN2), the TTCAN register stub on FDCAN1 only (O11),
  and both ``mram`` links to the whole shared message RAM
  (`FDCAN_MRAM`) at ``mram-offset`` 0 (below).  Their ``kclk`` is the
  fixed source clock `FDCAN_CLOCK` at the 24 MHz HSE, the reset choice
  of RCC_FDCANCKSELR; it does not follow a later FDCANSRC write.  By
  default neither joins a CAN bus (O10): each runs alone and completes
  its transmissions with a virtual acknowledge (O4).  ``can=`` of the
  board's ``prepare_machine``/``build``/``construct``
  (`pyqemu.overrides.can_overrides`) wires them: ``{'fdcan1':
  'vcan0'}`` bridges FDCAN1 to the host SocketCAN interface ``vcan0``,
  ``{'fdcan1': {'bus': 'can0'}, 'fdcan2': {'bus': 'can0'}}`` puts both
  on one internal bus.  The CCU stays an SVD stub.
- Ethernet (``qemu:U492``, D92 Q6/Q7/Q11): ETH1 is the C
  ``stm32mp1-eth`` (the DWC Ethernet QoS 4.20a core with its embedded
  RTL8211F PHY at MDIO address 0, ``hw/net/stm32mp1_eth.c``, U491;
  `ETH_TYPE`, `eth_node`, device id `ETH_ID`) in place of the three SVD
  blocks `ETH_SVD` (ETH_MAC_MMC at ``0x5800A000``, ETH_MTL at
  ``+0xC00``, ETH_DMA at ``+0x1000``): one `ETH_MMIO_SIZE` window
  (``0x2000``, the pinned DTB's ``reg``) at the MAC block's base, behind
  the ETH gate (DECPROT 94, `GATE_MEMBERS` ``eth``), its sysbus IRQ 0
  on GIC SPI 61 (SVD ``ETH1``; ``ETH1_WKUP`` 62 and ``ETH1_LPI`` 142
  are not modelled and stay unwired), its DMA mastering the
  `ETH_DMA_VIEW` view (``dma-memory``, the SDMMC precedent) and its
  ``hclk`` the fixed source clock `ETH_CLOCK` at `ETH_CLOCK_HZ`
  (266.5 MHz, the DK2's AXI clock as the pinned U-Boot printed it in a
  full-chain boot, ``AXI : 266.500 MHz``, inferred to be the ETHMAC
  clock, to verify in ``qemu:U493``; the stmmac driver times the RX
  watchdog by its ``stmmaceth`` clock; D92 Q11: no RCC gate yet).  The
  board's ``eth_mac`` (`soc_ir`) is the NIC's ``mac`` property and is
  fused in BSEC OTP words 57-58 (`ETH_MAC_OTP`, `mac_otp`: the pinned
  DTB's nvmem cell ``mac@e4``, 6 bytes little-endian), where U-Boot and
  Linux read it (D92 Q6); without one the OTP words stay 0 and QEMU
  picks the NIC's MAC.  ``eth_netdev`` (a `pyqemu.ir.NetdevSpec`) is
  the machine's netdev the NIC's ``netdev`` property names (D92 Q7,
  N3); without it the NIC has no peer.  SYSCFG_PMCSETR stays a stub
  bit (the model does not read ETH_SEL).
- Console UART (``qemu:U443``, D80 console option A; ``qemu:U450``,
  D83): each U(S)ART the board names in ``uarts`` (the DK2: UART4, SVD
  ``USART4`` at ``0x40010000``, GIC SPI 52; the pinned DTB's
  ``serial0``/``stdout-path``) is QEMU's ``stm32mp1-usart``
  (`UART_TYPE`, `uart_node`), the STM32MP15 subtype of the STM32L4x5
  USART model, in place of its SVD block, behind its DECPROT 32 gate
  like the stub before it, its ``clk`` the fixed `UART_CLOCK`.  With
  FIFOEN clear it is the polled one-byte console of the TF-A, OP-TEE
  and U-Boot consoles and Linux earlycon/printk; with FIFOEN set it has
  the 16-entry TX/RX FIFOs, thresholds, RTOF and interrupts that Linux's
  ``st,stm32h7-uart`` tty driver uses (`uart_node`).  The ``uarts``
  value is the id of a chardev the board makes
  (`pyqemu.board.Machine.add_chardev`: file, pty or socket; the DK2's
  ``console=``) and the UART is connected to it; None leaves the UART
  without a chardev (its output is dropped).  The other U(S)ARTs stay
  SVD stubs.
- SD/MMC slots (``qemu:U444``, D74, D81): each SD/MMC host the board
  names in ``sdmmc`` (the DK2: SDMMC1, SVD ``SDMMC1`` at
  ``0x58005000``, GIC SPI 49; the pinned DTB's ``mmc@58005000``, the
  DK2's card slot) is the C ``stm32mp1-sdmmc`` (`SDMMC_TYPE`,
  `sdmmc_node`) in place of its SVD block (not DECPROT-gated: SDMMC1
  has no ETZPC index; D84).  Its `SdSlot` names the block node of the
  card's media, which the board opens
  (`pyqemu.board.Machine.add_drive`; the DK2's ``sdcard=``: a given
  image, or the qcow2 of
  `pyqemu.machines.stm32mp1_media.sdcard_layout` its ``generate_sdcard``
  makes or reuses in the hook through the in-house image API, D86),
  and puts an ``sd-card`` with it on the host's ``sd-bus``; None leaves
  the slot empty.  The IDMA masters the `SDMMC_DMA_VIEW` view
  (``nonsecure``: the system memory, so the DDR through the TZC-400 and
  SYSRAM through its TZMA1 port, without the secure-only boot ROM) by
  its ``dma-memory`` link (``qemu:U453``, a generic IR `LinkRef`), with
  unspecified transaction attributes (the TZC sees non-secure NSAID 0,
  the TZMA1 port a secure access).  Its ``kclk`` input is the RCC's
  kernel clock output of `SDMMC_KERNEL_CLOCKS` (``sdmmc1_k``,
  ``qemu:U454``, a generic ``clock_in`` `ClockRef`): gated by
  ``RCC_MP_AHB6ENSETR.SDMMC1EN``, 0 Hz at reset, so the host sends no
  command and starts no transfer until the firmware enables it
  (`pyqemu.machines.stm32mp1`).  On the DK2, SDMMC2 (the Wi-Fi SDIO)
  and SDMMC3 stay SVD stubs (D84).
- Card detect (``qemu:U455``, U451 option b): RM0436 SDMMC has no
  card-detect input or status; a board reports the slot through a GPIO
  pin (the DK2: PB7, active low, the pinned DTB's ``cd-gpios``).  For
  each host the board names in ``card_detect`` (a `GpioPin`), the host
  declares its generic SDBus ``card-inserted`` output (pl181 style:
  high while the slot holds a card with media, following insertion and
  removal; ``hw/sd/core.c`` `sdbus_init_card_inserted_gpio`), the GPIO
  port of the pin is QEMU's ``stm32mp1-gpio`` (`GPIO_TYPE`, `gpio_node`:
  the STM32MP15 subtype of the STM32L4x5 GPIO model, MODER..BRR, IDR
  from the external pin levels, the SVD ID registers) in place of its
  SVD block, and an IR `IRQLink` wires the output to the pin's input,
  with ``invert`` for an active-low switch (card present reads 0 in
  ``GPIOx_IDR``, an empty slot 1).  The other GPIO ports stay SVD
  stubs, except a TrustZone-aware one.
- GPIOZ security (D90, ``qemu:U472``): GPIOZ (``0x54004000``) has no
  ETZPC DECPROT index (RM0436 Table 94: index 6 is reserved); it is
  TrustZone-aware with pin-level security (RM0436 Table 87, section
  13.3.16, ``GPIOZ_SECCFGR`` at offset ``0x30``).  A GPIO port whose SVD
  block has a ``SECCFGR`` register (`GPIO_SECURE_PORTS`: GPIOZ; with
  ``strict_gates`` a missing GPIOZ block, or one without ``SECCFGR``,
  is a `SchemaError`) is
  always the C `GPIO_TYPE` (`gpio_node`) with ``secure-pins`` the
  register's ``SEC<n>`` fields (0xFF) and ``seccfgr-reset`` its SVD
  reset value (0xFF: every pin secure at reset): a non-secure access to
  the MODER..BRR bits of a secure pin reads zero and its write is
  ignored, without a bus error, SECCFGR reads in both worlds and only a
  secure write changes it.
- I2C controllers (``qemu:U461``, D87 D8(a); ``stm32mp1-bringup``
  S2): each I2C controller the board names in ``i2c`` (the DK2: I2C4,
  SVD ``I2C4`` at ``0x5C002000``, the pinned DTB's ``i2c@5c002000``
  with ``pmic@33``) is the C ``stm32-i2c-v2`` (`I2C_TYPE`, `i2c_node`)
  in place of its SVD block, its `I2C_MMIO_SIZE` window behind its
  DECPROT gate like the stub before it (I2C4: DECPROT 5, secure at
  reset).  The model has one interrupt line (event and error ORed),
  wired to the GIC SPI of the SVD's ``<NAME>_EVT`` (I2C4: 95); the
  ``<NAME>_ERR`` SPI (I2C4: 96) is left unwired, debt ``qemu:U465``
  (D87; the boot firmware polls).  The pinned DTB routes the I2C4
  event through EXTI line 24, which is not modelled (the event goes
  straight to the GIC SPI): a Linux (W5 S6) item, and the runtime GIC
  delivery is not exercised without a guest (``qemu:U407``).  Its
  ``i2c`` child bus is an IR ``i2c-bus`` `pyqemu.ir.BusNode` and each
  `I2cDevice` a QOM device on it at its 7-bit ``bus_address`` (the
  DK2: ``stpmic1`` at 0x33, ``hw/misc/stpmic1.c``: a register file
  whose ``VERSION_SR`` (0x06) reads 0x21).  The other I2C controllers
  stay SVD stubs.  A peripheral named by two of the board maps is a
  `SchemaError`; an `I2cDevice` id that clashes with another device id
  is refused by the IR duplicate-id check of `pyqemu.construct.prepare`.
- RTC clock (``qemu:U393``): the RCC's ``rtc_ck`` clock output drives
  the RTC's ``rtc_ck`` clock input (an IR ``clock_in`` `ClockRef`, a
  qdev clock between the two Python peripherals); the RCC derives it
  from ``RCC_BDCR``/``RCC_RTCDIVR`` and the board oscillators (HSE
  24 MHz, LSE 32.768 kHz, LSI 32 kHz), so at reset (``RTCSRC=0``,
  ``RTCCKEN=0``) the RTC has no clock until the firmware selects and
  enables one (`pyqemu.machines.stm32mp1`).
- TIM15 and the oscillator clocks (``qemu:U472``, D88 1A): TIM15 is the
  Python `pyqemu.machines.stm32mp1_peripherals.Tim` (counter and
  channel-1 input capture, no IRQ) with its ``ker_ck`` from the RCC's
  ``tim15_k`` (``timg2_ck`` gated by ``TIM15EN``) and the internal
  sources `TIM15_TISEL` selects: ``TI1SEL`` 7 the RCC's ``hsi_ck`` / 1024,
  8 its ``csi_ck`` / 128 (ti_src0, ti_src1).  The evidence for this
  mapping is the pinned DK2 OP-TEE alone (accepted by D89 3): its
  embedded DT (``counter = <&timers15 0 7>`` for the HSI,
  ``<... 0 8>`` for the CSI) and its ``PRESCAL_HSI`` 10 /
  ``PRESCAL_CSI`` 7 symbols; the RM0436 ``TIM15_TISEL`` table was not
  checked.  The other timers stay SVD stubs.
- LPTIM1-LPTIM5 (``qemu:U481``): each is the Python
  `pyqemu.machines.stm32mp1_peripherals.Lptim` (internally clocked
  up-counter, ``ARRM``/``CMPM`` and its interrupt at the SVD's GIC SPI,
  93 and 138-141) with its ``ker_ck`` from the RCC's ``lptim<n>_k``
  (`LPTIM_CLOCKS`; ``LPTIMnEN`` gating the LSE or LSI the
  ``LPTIMxSRC`` field selects).  The DK2's Linux uses LPTIM4
  (``timer@50023000``, ``st,stm32-lptimer-timer``) as the tick
  broadcast clockevent of its CPU idle state with ``local-timer-stop``:
  a stub that never sets ``ARRM`` leaves a CPU waiting for a broadcast
  tick forever (the U481 RCU stall).  The SVD routes the line to the
  GIC directly; the DT goes through EXTI direct line 52, which only
  passes it on (EXTI is not modelled).
- Guest system reset (``qemu:U472``, D88 2A): an ``RCC_MP_GRSTCSETR.
  MPSYSRST`` write resets the machine (`pyqemu.machines.stm32mp1`).
- Ready values and hooks (`ready_overrides`, D74 3(a), G7): DDRCTRL
  STAT=1 (normal mode), DBGCAM=0x36000000 (queues and pipelines
  empty), SWSTAT=1, DDRPHYC PGSR.IDONE=1, DDRPHYC ZQ0SR0.ZDONE=1
  (the SVD reset 0x14A with ZDONE set and ZERR clear: TF-A's
  ``stm32mp1_ddrphy_init`` fails without it, ``qemu:U469``),
  SYSCFG CMPCR.READY=1 as read-only reset values; PWR CR2/CR3 ready
  bits follow their enable bits
  (`pyqemu.machines.stm32mp1.mirror_ready`); the TZC-400 model
  reports its own gate keeper status.
  STGEN and the rest answer their SVD reset values.
- Static secure map (`secure_overrides`, G11, narrowed by the user on
  2026-12-25): only what is secure-only for good is mapped into the
  ``secure`` view alone, permanently: the boot ROM.  Everything else is
  in the system memory both views show, and its security is the ETZPC's
  (``stm32mp1-etzpc`` at `ETZPC_BASE`, the C device of ``qemu:U371``,
  in place of the SVD block), set by its reset values and reprogrammed
  by the secure firmware (``qemu:U380``):

  - SYSRAM sits in its own view ``sysram-bus``, behind the ETZPC's
    TZMA1 port (sysbus region 2, ``tzma1-downstream``) mapped at the
    SYSRAM address: the first ``TZMA1_SIZE.R0SIZE`` 4 KiB pages are
    secure (all of it at reset, R0SIZE 0x3FF), the rest open to both
    worlds; a non-secure access to the secure part is a bus error.
  - each peripheral and memory with a DECPROT index (all 80 assigned
    ones of `pyqemu.machines.stm32mp15_etzpc.DECPROT`, ``qemu:U383``;
    `GATED`, SVD names through
    `pyqemu.machines.stm32mp15_etzpc.svd_names`) sits in its own view
    ``<id>-bus`` behind a firewall mapped over its 4 KiB pages, whose
    deny inputs the ETZPC drives: ``deny-secure[n]`` on the firewall's
    input 0 (both directions), ``deny-nonsecure-read[n]`` and
    ``deny-nonsecure-write[n]`` on its named per-direction inputs.  A
    peripheral's firewall is a ``pyqemu-attrs-gate`` ``<id>-gate``
    (`GATE_TYPE`, MMIO); a memory with an index of its own (BKPSRAM,
    SRAM1..4, RETRAM: `PORT_MEMORY`, ``qemu:U395``) has a
    ``pyqemu-attrs-iommu`` IOMMU port ``<id>-port`` (`PORT_TYPE`) with
    the same inputs and rule: a world allowed both directions is
    translated to the RAM itself (TCG executes from it on the fast path,
    ``address_space_write_rom()`` writes it, DMA maps it), any other
    world goes through
    the port's filter region, access by access (DECPROT ``0b01``:
    non-secure reads and fetches through MMIO); a deny line change, the
    reset and a migration load unmap the port's translations.  The
    indices the ST SVD splits into
    several blocks (TT_FDCAN: FDCAN1 at ``0x4400E000``, FDCAN2 at
    ``0x4400F000`` and CCU at ``0x44010000``; ADC: ADC, ADC2,
    ADC_common; ETH: ETH_MAC_MMC, ETH_MTL, ETH_DMA, which are the one C
    node `ETH_ID` since ``qemu:U492``; `GATE_MEMBERS`) have one gate
    over the pages of all their blocks, which share its view.  The
    FDCAN message RAM (``fdcan_mram``, `MEMORY`), absent
    from the ST SVD, is one 10 KiB RAM at ``0x44011000``+``0x2800``
    shared by FDCAN1 and FDCAN2 (the pinned catalogue DTB member
    ``stm32mp157c-dk2.dtb``: both ``bosch,m_can`` nodes have their
    message RAM at the shared base ``0x44011000``, CAN2's ``reg`` size
    ``0x2800`` is the boundary, and ``bosch,mram-cfg`` gives the element
    offsets ``0x0`` (CAN1) and ``0x1400`` (CAN2), which the Linux m_can
    driver programs into each controller's start-address registers); it
    shares the TT_FDCAN
    view at offset ``0x3000`` (`GATE_MEMORY`, ``qemu:U402``), so the
    TT_FDCAN gate covers ``0x4400E000``+``0x6000``: the FDCAN1, FDCAN2
    and CCU pages and the three message RAM pages; the upper half of the
    last page (``0x44013800``..``0x44013FFF``, past the RAM's last byte
    ``0x440137FF``) is page-rounding padding with nothing behind it in
    the view, so an access there is a decode error.  The RAM keeps its
    true size ``0x2800``, not a page multiple (a RAM node needs only a
    4 KiB aligned base, ``qemu:U411``).  The FDCAN controllers are the
    C ``stm32mp1-fdcan`` (`FDCAN`, below); both master the whole RAM
    (``mram-offset`` 0), not a fixed per-controller slice: the guest's
    start addresses select its part.  The message RAM is a node of this
    file, not of the SVD, so it is gated over any SVD: over a subset
    SVD without the FDCAN blocks (and so without the controllers) the
    TT_FDCAN gate covers it alone
    (``0x44011000``+``0x3000``).  At reset
    DECPROT0 (indices 0..12, 6 reserved: STGENC, BKPSRAM, IWDG1, USART1,
    SPI6, I2C4, RNG1, HASH1, CRYP1, DDRCTRL, DDRPHYC, I2C6,
    `pyqemu.machines.stm32mp15_etzpc.RESET_SECURE`) is 0b00, denying
    non-secure reads and writes, and the other indices are 0b11, open
    to both worlds; any secure DECPROT write later closes or opens an
    index, and its gate enforces it.  The gate clears its inputs in its
    reset and the ETZPC re-drives them in its reset exit (U361).  With
    ``strict_gates`` (the default, independent of the SVD's source-id
    label) every `GATED` target and every `GATE_MEMBERS` block is
    required: a missing one is a ``SchemaError`` rather than being
    skipped, so an SVD rename or a table typo fails closed
    (``qemu:U396``).  Only an explicit subset build
    (``strict_gates=False``, the synthetic test SVD) skips the DECPROT
    targets it lacks (`secure_overrides`).

    Each gate is a view of its own, hence an extra AddressSpace whose
    FlatView is rebuilt on a topology commit.  Measured with
    ``tests/pyqemu/stm32mp157c_gate_bench.py`` on the pinned ST SVD
    (ST v1.7, sha256 ``141e7a4f...ed14f``; 81 gates and 81
    ``<id>-bus`` views): on an Intel Core i9-9900K (16 logical CPUs),
    host load average 2.3, in a debug ``-O0`` ASan+UBSan
    ``arm-softmmu`` build (GCC 15.2.0; not an optimized build),
    constructing and realizing the whole machine in a fresh child
    (``Machine.local``) took median 773 ms (5 runs, 750-817 ms),
    503 ms more than the same IR with only the 81 DECPROT gate
    overrides removed (median 270 ms, 270-272 ms; the boot-ROM
    secure-only and TZMA1 sysram-bus overrides kept; U401 dropped 492
    overrides, 493 after the FDCAN message RAM move of ``qemu:U402``
    (81 view adds, 81 gate devices, 88 target moves, 243 IRQ links),
    and the current IR, since D90, 487 (80 view adds, 80 firewalls, 87
    target moves, 240 IRQ links); the timings are U401's, not re-run);
    before that the pinned SVD import took
    median 808 ms and pure-Python override preparation 148 ms (101 ms
    without the gates); one topology commit (``Region.unmap()`` of a 4 KiB RAM
    region from the system memory on a ready machine:
    ``memory_region_del_subregion()`` ->
    ``memory_region_transaction_commit()`` -> ``flatviews_reset()``; an
    ETZPC DECPROT write only drives the deny GPIO lines and commits no
    topology) took median 4.41 ms (60 commits over 3 runs, 4.26-4.87
    ms) vs 1.58 ms for the gate-less control (1.52-1.76 ms), so the 81
    gates add about 2.83 ms per commit.  Raw run, command and
    configuration: ``.agents/knowledge/patterns/stm32mp1-bringup.md``
    section 6.7 (``qemu:U401``).  Those are 81-gate figures (before D90
    removed the false GPIOZ gate of DECPROT 6: 80 firewalls now, 74
    gates and 6 RAM ports); since
    ``qemu:U395`` (75 gates, 6 RAM ports, the same section, same host
    and build, a loaded host) a commit took median 4.59 ms with the
    ports vs 4.37 ms with 81 gates and 1.61 ms without firewalls.  The
    execution cost is measured on the bench's own small machine (one
    Cortex-A15, a 128 KiB SRAM at the SRAM1 address behind a port or a
    gate driven by an ETZPC; not this DK2 machine): a five-instruction
    loop running from the SRAM costs, per iteration (the slope between
    iteration counts, without the ~1.08 ms fixed cost of a run), about
    2.4 ns behind an open port as in plain RAM, 200.8 us behind the old
    MMIO gate and 191.1 us for non-secure code at DECPROT ``0b01``
    (through the port's filter region).

    A firewall refusal is a bus error on the gate (or the RAM or TZMA
    port), not an interrupt: the ETZPC has no interrupt output in RM0436
    or the ST SVD and ``pyqemu-attrs-gate`` and ``pyqemu-attrs-iommu``
    have none either, so an illegal-access interrupt (IAC) on a refused
    access is not modelled; only the TZC-400 ``tzcint`` above is
    modelled (follow-up, ``qemu:U404``).
  - the ROM is not gated by TZMA0 (secure-only for good).
  - TAMP and BSEC have no DECPROT index (user decision 2026-12-25):
    their security is their own registers (TAMP ``TAMP_SMCR`` and its
    backup-register zones, the BSEC OTP rules), the work of their
    peripheral models (``qemu:U373``); they stay in the system memory.
  - the TZMA1 port counts R0SIZE in 4 KiB pages (OP-TEE); TF-A sp_min
    writes pages - 1, one secure page less here: a W5 bring-up risk
    (``qemu:U406``).
    It treats unspecified attributes as secure (loaders, DMA), an
    exception to D72 that the gates, the RAM ports and the TZC do not
    make: on a RAM port an unspecified access is non-secure once the
    reset is over (an attribute-less DMA or write reaches it only while
    its DECPROT opens it to non-secure writes).  During a system
    reset's hold phase the ports have cleared their deny levels and the
    ETZPC re-drives them only in its exit phase, so the ROM blobs of
    ``rom_reset()`` (``-device loader,file=``) reach every port RAM,
    BKPSRAM at ``0b00`` included, at every reset;
    ``-device loader,data=`` runs before the ports' hold phase and sees
    their levels of before the reset (``qemu:U395``).

The ready and secure overrides are `pyqemu.ir.Override`s in the IR, so
`prepare` applies them and its merge report names each with its reason.

Boot (W4/W5)
------------

`BOOT_PLACEHOLDERS` names the images of the pinned OpenSTLinux SD boot
chain (G1: prebuilt ST images, BL32 is OP-TEE; U459): the FSBL (TF-A
BL2) in the GPT partitions ``fsbl1``/``fsbl2`` and the FIP in ``fip-a``,
which BL2 finds by the bank UUID in the FWU metadata.  The machine a
firmware boots (`soc_ir`) has no `pyqemu.ir.BootSpec` and loads no
firmware (only the direct-boot variant below adds one, a direct boot):
full-boot firmware is loaded by the runtime script through the board's
load targets (D79, `pyqemu.firmware`), not by the IR.

`boot_handoff` is the mask-ROM handoff (D74 2(a'), G2, U374): it
parses an STM32 v1 image, loads the rewritten mask-ROM stub at address
0 with its CPU0 entry pointed at the image entry, loads the image at
``load_address - sizeof(header)`` (the 256-byte header directly before
the payload, so the payload starts at ``load_address``) and writes the
BootAPIContext at 0x2FFC0000 (``context=``: the board's, e.g. the DK2's
SD/SDMMC1 one; default the SoC default of
`pyqemu.machines.stm32mp1_boot.boot_api_context`).  `Stm32Mp15MaskRom`
is the same handoff as the SoC loader of a board's
`pyqemu.firmware.MaskRomTarget` (D87 D6, U460): the board passes its
boot context, and ``firmware=[{'target': 'rom', 'format': 'stm32-v1',
...}]`` reaches it.  On hardware the mask ROM reads the FSBL from the
boot medium; here the handoff stands in for that, and the image is not
read from the card.  The stub, image and context are secure-view ROM
blobs reloaded at every system reset (D87 D5(b), D89, ``qemu:U472``),
so a guest reset re-enters fresh firmware.

Direct boot (D69, D78; ``qemu:U417``)
-------------------------------------

`direct_boot_overrides` (the board's ``direct=``, a
`pyqemu.ir.DirectBoot` or a mapping of its fields, a JSON value for a
spawn) selects the direct-boot variant: a Linux kernel, initrd and
DTB loaded by the generic D69 lowering of `pyqemu.construct`, which is
unchanged (no schema field and no reset-time register list of its
own).  The SoC IR of `soc_ir` is the same; `direct_boot_overrides`
changes only the assembly, as L3 overrides after the machine's own
and any earlier extra overrides (the CAN wiring; each named in the merge
report with its reason), which stand in for what the secure firmware
(TF-A, OP-TEE) would have set up.  Everything is in the plan: the RCC
step is a D43 construction hook of the plan (below), so the board's
``build`` and any caller that lowers the plan itself (`IRBuilder`,
`construct_from_ir` over the board's ``prepare_machine(direct=...)``)
get the same machine.

- DDR: the ``ddr-window`` container (the DDR and its aliases) is mapped
  in the system memory at `DDR_BASE`, without the TZC-400 (the ``tzc``
  device, its ``tzcint`` link and the ``ddr-bus`` view are deleted): the
  DDR is the largest system RAM, which the lowering picks as the boot
  RAM (D69), and plain RAM to every bus master.  Nothing answers at
  `TZC_BASE`.
- CPUs: no ``memory``/``secure-memory`` view links (the lowering loads
  the system memory, which is then their address space); the CPUs keep
  EL3, and a ``secure_boot=False`` boot drops them to non-secure Hyp
  through the Arm firmware reset (D69 1A).  `DirectBoot.psci_conduit`
  None becomes `DIRECT_PSCI_CONDUIT` (``smc``, QEMU's PSCI, which the
  lowering also writes to ``/psci``) for a non-secure boot.  A secure
  boot (``secure_boot=True``, EL3) keeps an explicit conduit
  (``disabled``; ``smc``/``hvc`` are refused by the lowering at EL3)
  and must name one: with None, CPU1 would start at its reset vector,
  where nothing is mapped any more (the ROM is not on its path), so
  that combination is `SchemaError`.
- Security profile: the boot ROM stays permanently secure-only in the
  ``secure`` view, which no CPU links any more, so no CPU reaches it
  (nothing at address 0 of the system memory).  SYSRAM is in the
  system memory (no TZMA1 port).  The ETZPC resets DECPROT0 to
  `DIRECT_ETZPC_DECPROT0` (its ``decprot0-reset`` property): the
  indices of `pyqemu.machines.stm32mp15_etzpc.RESET_SECURE` (DECPROT0
  0..12: STGENC, BKPSRAM, IWDG1, USART1, SPI6, I2C4, RNG1, HASH1,
  CRYP1, DDRCTRL, DDRPHYC, I2C6) are ``0b11`` (non-secure read/write),
  the reserved 6 and 13..15 keep ``0b00`` (``0x03FFCFFF``).  GPIOZ,
  which has no DECPROT index (D90), resets with every pin non-secure
  (its ``seccfgr-reset`` 0, `DIRECT_GPIOZ_SECCFGR`), as ST U-Boot's
  ``security_init`` leaves it.  The ETZPC still
  drives every gate and RAM port, so the registers and the firewalls
  agree: those targets pass both worlds, DECPROT0 reads the open value
  to a Linux that consults the ETZPC (the ``st,stm32-etzpc``
  access-controller of the pinned DTB, e.g. ``hash@54002000`` (index
  8) and ``cryp@54001000`` (index 9)), and every system reset restores
  that value and re-drives the lines.  The registers stay write-secure
  and unlocked (a secure world may still close an index until the next
  reset).  TZMA1_SIZE keeps its reset value 0x3FF although SYSRAM has
  no port; the other indices are open at reset (``0b11``) as on the
  normal machine, and TAMP/BSEC keep their own rules.
- RCC: a construction hook on ``rcc`` (`DIRECT_RCC_HOOK`, D43; it
  returns the `pyqemu.machines.stm32mp1.Rcc` init key ``preset``)
  gives ``RCC_BDCR`` the board's value (``rcc_bdcr``, default
  `DIRECT_RCC_BDCR`: ``LSEON``, ``RTCSRC`` LSE, ``RTCCKEN``; ``LSEDRV``
  at its reset value; a board with an LSE crystal) as a firmware would
  have written it, so ``rtc_ck`` runs at the LSE's 32768 Hz from the
  first reset.  ``RCC_BDCR`` is in the VSW domain: a system reset keeps
  it (``RTCSRC`` is write-once), a VSW domain reset (``VSWRST``)
  restores its SVD reset value; the direct-boot images and reset
  registers are re-applied by the lowering at every reset (D69 2B).

Not emulated: the ST SiP and OP-TEE (SCMI) services a firmware would
answer by SMC; QEMU's PSCI answers the standard PSCI calls only.
"""

import dataclasses
import os
import types
from collections.abc import Mapping

from ..catalogue import InputCache
from ..firmware import MaskRomHandoff, MaskRomLoader
from ..ir import (
    Access, AddressBlock, BootSpec, ClockNode, ClockRef, DeviceNode,
    DirectBoot, Field, Hook, InterruptController,
    BusNode, IRQInput, IRQLink, IRQOutput, IRQRef, LinkRef, MachineIR,
    MemoryNode,
    MMIOMapping, NetdevSpec, Override, Provenance, PythonImpl, Register,
    RegisterBlock, SchemaError, SourceRef, ViewNode,
)
from ..overrides import apply_overrides
from ..svd import SvdImport, parse_svd
from . import stm32mp15_etzpc as etzpc
from .stm32mp1 import (
    HSE_HZ, LSE_HZ, LSI_HZ, RCC_KERNEL_GATES, RCC_OSC_CLOCKS,
    RCC_TIMER_GATES, RCC_LPTIM_GATES, rcc_init,
)
from .stm32mp1_boot import (
    BOOT_API_CONTEXT_ADDR, BOOT_API_CONTEXT_SIZE, ROM_STUB_ADDRESS,
    handoff_boot, load_stub_blob,
)
from .inputs import MAX_INPUTS, inputs_init
from .stm32mp1_peripherals import (
    DK2_OTP, PERIPHERALS, otp_text, python_node,
)

__all__ = ('SOC_NAME', 'SOC_COMPATIBLE', 'SdSlot', 'soc_ir',
           'SVD_ID', 'CPU_TYPE', 'NUM_CPUS', 'CNTFRQ_HZ', 'GIC_BASE',
           'GIC_NUM_IRQ', 'DDR_BASE', 'DDR_WINDOW',
           'DDR_MIN_SIZE', 'MEMORY', 'SECURE_ONLY', 'NOT_MAPPED',
           'ETZPC_BASE', 'ETZPC_TYPE', 'GATE_TYPE', 'PORT_TYPE',
           'TZMA_MEMORY', 'GATED', 'GATE_MEMBERS', 'GATE_MEMORY',
           'PORT_MEMORY',
           'TZC_BASE', 'TZC_TYPE', 'TZC_IRQ', 'SVD_DEVICES',
           'TIM15_CLOCKS', 'TIM15_TISEL', 'LPTIM_CLOCKS', 'INPUTS_ID',
           'INPUTS_TYPE',
           'FDCAN_TYPE', 'FDCAN', 'FDCAN_MMIO_SIZE', 'FDCAN_MRAM',
           'FDCAN_CLOCK', 'FDCAN_IRQS', 'fdcan_node',
           'ETH_TYPE', 'ETH_ID', 'ETH_SVD', 'ETH_MMIO_SIZE', 'ETH_IRQ',
           'ETH_DMA_VIEW', 'ETH_CLOCK', 'ETH_CLOCK_HZ', 'ETH_MAC_OTP',
           'eth_node', 'mac_otp',
           'UART_TYPE', 'UART_MMIO_SIZE',
           'UART_CLOCK', 'UART_CLOCK_HZ', 'uart_node',
           'SDMMC_TYPE', 'SDMMC_MMIO_SIZE', 'SDCARD_TYPE',
           'SDMMC_DMA_VIEW', 'SDMMC_KERNEL_CLOCKS', 'sdmmc_node',
           'GpioPin', 'GPIO_TYPE', 'GPIO_MMIO_SIZE', 'GPIO_NUM_PINS',
           'SDMMC_CARD_DETECT', 'gpio_node', 'GPIO_SECURE_PORTS',
           'I2cDevice', 'I2C_TYPE', 'I2C_MMIO_SIZE', 'I2C_BUS', 'I2C_IRQ',
           'I2C_ADDRESSES', 'i2c_node',
           'DBGMCU_BASE', 'DBGMCU_IDC', 'RTC_CLOCK',
           'BOOT_PLACEHOLDERS', 'load_svd', 'ready_overrides',
           'secure_overrides', 'boot_handoff', 'Stm32Mp15MaskRom',
           'MASK_ROM_FORMAT',
           'DIRECT_ENTRY_CPU', 'DIRECT_PSCI_CONDUIT', 'DIRECT_RCC_BDCR',
           'DIRECT_RCC_HOOK', 'DIRECT_ETZPC_DECPROT0',
           'DIRECT_GPIOZ_SECCFGR',
           'direct_boot_overrides', 'direct_rcc_construct')

#: the SoC's name (provenance of its IR elements) and the compatible
#: string a board appends after its own
SOC_NAME = 'stm32mp157'
SOC_COMPATIBLE = 'st,stm32mp157'
SVD_ID = 'stm32mp157-svd'
SVD_ENDIAN = 'little'
CPU_TYPE = 'cortex-a7-arm-cpu'
NUM_CPUS = 2
CNTFRQ_HZ = 24_000_000
GIC_BASE = 0xA002_0000
GIC_NUM_IRQ = 256
DDR_BASE = 0xC000_0000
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
    # the FDCAN message RAM shared by FDCAN1 and FDCAN2 (qemu:U402): not
    # in the ST SVD; from the pinned catalogue DTB member
    # stm32mp157c-dk2.dtb, can@4400e000 reg <0x44011000 0x1400> and
    # can@4400f000 reg <0x44011000 0x2800> share the base 0x44011000,
    # the boundary 0x2800 (10 KiB) is the whole RAM, and bosch,mram-cfg
    # gives the element offsets 0x0 (CAN1) and 0x1400 (CAN2), which the
    # Linux m_can driver writes into each controller's start-address
    # registers itself; one RAM behind the TT_FDCAN gate (`GATE_MEMORY`),
    # linked whole by both controllers at mram-offset 0 (`FDCAN`, U425)
    ('fdcan_mram', 'ram', 0x4401_1000, 0x2800),
)

#: permanently secure-only (G11, narrowed 2026-12-25): memory node ids
SECURE_ONLY = ('rom',)

#: SVD peripherals this instance does not map as register blocks
NOT_MAPPED = ('GICC', 'GICD', 'GICH', 'GICV', 'NVIC')

#: the ETZPC: a C device (U371) instead of its SVD block
ETZPC_BASE = 0x5C00_7000
ETZPC_TYPE = 'stm32mp1-etzpc'
#: the TZC-400 in front of the DDR: a C device (U371, D74) instead of
#: its SVD block; TZC_IT is SPI 4 (SVD)
TZC_BASE = 0x5C00_6000
TZC_TYPE = 'tzc400'
TZC_IRQ = 4
#: the RTC kernel clock: the RCC's output, the RTC's input (U393)
RTC_CLOCK = 'rtc_ck'
#: SVD peripherals replaced by C devices
SVD_DEVICES = ('ETZPC', 'TZC')
#: the board inputs device (`soc_ir` ``inputs``, U472, D89): its id and
#: Python class
INPUTS_ID = 'inputs'
INPUTS_TYPE = 'pyqemu.machines.inputs:BoardInputs'
#: TIM15's clock inputs (U472, module doc): input -> RCC clock output
TIM15_CLOCKS = types.MappingProxyType({'ker_ck': 'tim15_k',
                                       'ti_src0': 'hsi_ck',
                                       'ti_src1': 'csi_ck'})
#: TIM15's TI1SEL table (`Tim` ``tisel``, SEL:SRC:DIV hex): 7 hsi_ck /
#: 1024, 8 csi_ck / 128, from pinned OP-TEE evidence only, RM0436 not
#: checked (module doc; D89 3)
TIM15_TISEL = '7:0:400,8:1:80'
#: U481: the low-power timers' kernel clock input -> RCC clock output
LPTIM_CLOCKS = types.MappingProxyType({
    f'LPTIM{n}': f'lptim{n}_k' for n in range(1, 6)})
#: the FDCAN controllers (D77, U423/U425): the C ``stm32mp1-fdcan``
#: (Bosch M_CAN 3.2.1) in place of the SVD blocks, as (SVD name, TTCAN);
#: TTCAN (stubbed, O11) on FDCAN1 only
FDCAN_TYPE = 'stm32mp1-fdcan'
FDCAN = (('FDCAN1', True), ('FDCAN2', False))
#: the size of one controller's register window (M_CAN_MMIO_SIZE)
FDCAN_MMIO_SIZE = 0x400
#: the message RAM node both controllers link whole (``mram``, offset 0)
FDCAN_MRAM = 'fdcan_mram'
#: the FDCAN kernel clock: RCC_FDCANCKSELR resets to hse_ck (RM0436),
#: so a fixed source clock at the board's HSE; it does not follow a
#: later FDCANSRC write nor an RCC enable gate (the RCC model has no
#: fdcan_k output, unlike the SDMMC's sdmmc1_k; qemu:U457)
FDCAN_CLOCK = 'fdcan_k'
#: (local output name, sysbus IRQ output, SVD interrupt suffix)
FDCAN_IRQS = (('it0', 0, 'IT0'), ('it1', 1, 'IT1'))
#: the Ethernet MAC (D92 Q1, U491/U492; module doc): the C
#: ``stm32mp1-eth`` in place of the SVD blocks `ETH_SVD` (the first
#: holds the base and the interrupts), device id `ETH_ID`
ETH_TYPE = 'stm32mp1-eth'
ETH_ID = 'eth'
ETH_SVD = ('ETH_MAC_MMC', 'ETH_MTL', 'ETH_DMA')
#: the controller's register window (MAC, MTL at +0xC00, DMA at
#: +0x1000; the pinned DTB's reg <0x5800a000 0x2000>)
ETH_MMIO_SIZE = 0x2000
#: the SVD interrupt on sysbus IRQ 0 (GIC SPI 61); ETH1_WKUP/ETH1_LPI
#: are not modelled
ETH_IRQ = 'ETH1'
#: the view the MAC's DMA masters (``dma-memory``; `SDMMC_DMA_VIEW`)
ETH_DMA_VIEW = 'nonsecure'
#: the MAC's ``hclk``: a fixed source (D92 Q11) at the DK2's AXI clock
#: as the pinned U-Boot printed it in a full-chain boot ("AXI : 266.500
#: MHz"; a run log, not the pinned device tree); that the ETHMAC
#: (stmmaceth) clock is the AXI one is an inference to verify in
#: qemu:U493 (stm32mp1-ethernet.md section 9.1); no RCC gate
ETH_CLOCK = 'eth_hclk'
ETH_CLOCK_HZ = 266_500_000
#: the BSEC OTP words of the MAC address (the pinned DTB's nvmem cell
#: mac@e4, reg <0xe4 6>: bytes 0-3 in word 57, 4-5 in word 58's low
#: half, little-endian, as U-Boot and Linux read them)
ETH_MAC_OTP = (57, 58)
#: a board's console UART (D80, U443; D83, U450): QEMU's
#: ``stm32mp1-usart`` (the STM32MP15 USART of RM0436 and the ST SVD,
#: a subtype of the STM32L4x5 USART model) in place of the SVD block of
#: each U(S)ART the board names (``uarts`` of `soc_ir`; the DK2 console
#: is UART4, SVD ``USART4``, 0x40010000, SPI 52)
UART_TYPE = 'stm32mp1-usart'
UART_MMIO_SIZE = 0x400
#: the UART kernel clock: a fixed source at the 64 MHz HSI (the
#: firmware's usual UART24SRC choice); the model uses it only for the
#: baud rate it reports to the chardev, and it does not follow RCC
#: (no RCC gate, unlike the SDMMC's sdmmc1_k; qemu:U457)
UART_CLOCK = 'uart_k'
UART_CLOCK_HZ = 64_000_000
#: the SD/MMC host (D74, D81, U444): the C ``stm32mp1-sdmmc`` (SDMMC v2
#: IP, ``hw/sd/stm32-sdmmc.c``, U370) in place of the SVD block of each
#: host a board names (``sdmmc`` of `soc_ir`; the DK2's microSD slot is
#: SDMMC1, SVD ``SDMMC1``, 0x58005000, SPI 49)
SDMMC_TYPE = 'stm32mp1-sdmmc'
#: the host's register window: the C model's MMIO region (its registers
#: end at the ID registers 0x3F4..0x3FC).  The pinned DTB's reg is
#: 0x1000; 0x58005400..0x58005FFF (reserved) stays unmapped, as for
#: UART4, because the lowering maps a device region at its own size
SDMMC_MMIO_SIZE = 0x400
#: the card in a slot (`SdSlot`): QEMU's ``sd-card`` on the host's
#: ``sd-bus``, its ``drive`` the slot's block node; its device id is
#: ``<host id>-card`` unless the board names it (the DK2: ``sdcard``)
SDCARD_TYPE = 'sd-card'
#: the view an SD/MMC host's IDMA masters (its ``dma-memory`` link,
#: qemu:U453): the non-secure view, the system memory every bus master
#: shares (DDR behind the TZC-400, SYSRAM behind TZMA1, the DECPROT
#: gates), without the boot ROM only the secure view maps (G11)
SDMMC_DMA_VIEW = 'nonsecure'
#: SD/MMC host SVD name -> the RCC kernel clock output driving its
#: ``kclk`` (qemu:U454, `pyqemu.machines.stm32mp1.RCC_KERNEL_GATES`); a
#: host without an entry (SDMMC3) has no clock input connected and runs
#: freely
SDMMC_KERNEL_CLOCKS = types.MappingProxyType({'SDMMC1': 'sdmmc1_k',
                                              'SDMMC2': 'sdmmc2_k'})
#: the local name of an SD/MMC host's card-detect output (`sdmmc_node`
#: ``card_detect``): its SDBus ``card-inserted`` GPIO output line 0,
#: high while the slot holds a card with media (qemu:U455)
SDMMC_CARD_DETECT = 'card_inserted'
#: a GPIO port a board wires a pin of (``card_detect`` of `soc_ir`):
#: QEMU's ``stm32mp1-gpio`` (the STM32MP15 subtype of the STM32L4x5 GPIO
#: model, ``hw/gpio/stm32l4x5_gpio.c``) in place of its SVD block
GPIO_TYPE = 'stm32mp1-gpio'
#: the TrustZone-aware GPIO ports (D90; RM0436 Table 87, section
#: 13.3.16): each has a ``SECCFGR`` register and no ETZPC DECPROT index,
#: and is always `GPIO_TYPE` (`gpio_node`, ``secure-pins``)
GPIO_SECURE_PORTS = ('GPIOZ',)
#: the port's register window (the SVD address block, MODER..SIDR)
GPIO_MMIO_SIZE = 0x400
#: the port's pins: unnamed GPIO inputs 0..15, IR inputs ``pin0``..
GPIO_NUM_PINS = 16
#: an I2C controller a board names (``i2c`` of `soc_ir`; qemu:U461, D87
#: D8(a)): the C ``stm32-i2c-v2`` (``hw/i2c/stm32-i2c-v2.c``, the
#: STM32 I2C v2 IP of RM0436) in place of its SVD block (the DK2: I2C4,
#: SVD ``I2C4``, 0x5C002000, the STPMIC1 at 0x33)
I2C_TYPE = 'stm32-i2c-v2'
#: the controller's register window (STM32_I2C_V2_MEM_SIZE; the SVD
#: address block and the pinned DTB's ``reg`` size are 0x400 too)
I2C_MMIO_SIZE = 0x400
#: the controller's child bus (``i2c_init_bus(dev, "i2c")``): an IR
#: ``i2c-bus`` `BusNode` with this ``local_name``
I2C_BUS = 'i2c'
#: the SVD interrupt suffix of the one IRQ the C model has (sysbus IRQ 0,
#: event and error ORed): ``<NAME>_EVT`` (I2C4: SPI 95).  The error line
#: ``<NAME>_ERR`` (I2C4: SPI 96) is not wired: debt qemu:U465 (D87)
I2C_IRQ = 'EVT'
#: the 7-bit addresses an `I2cDevice` may take: 0x08..0x77 (0x00..0x07
#: and 0x78..0x7F are the I2C reserved addresses)
I2C_ADDRESSES = range(0x08, 0x78)
#: the firewall in front of a DECPROT-gated peripheral
GATE_TYPE = 'pyqemu-attrs-gate'
#: the firewall in front of a DECPROT-gated memory (`PORT_MEMORY`): an
#: IOMMU port, so the RAM stays on the fast path (qemu:U395)
PORT_TYPE = 'pyqemu-attrs-iommu'
#: memory node id -> TZMA id; the TZMAi port is ETZPC sysbus region 1 + i
TZMA_MEMORY = (('sysram', etzpc.TZMA_SYSRAM),)
_MEMORY_IDS = frozenset(i for i, _k, _b, _s in MEMORY)


def _gate_id(name: str) -> str:
    """The gate id of DECPROT firmware name ``name`` (`GATED`)."""
    if name.lower() in _MEMORY_IDS or name in etzpc.SVD_GROUP:
        return name.lower()
    return etzpc.svd_name(name).lower()


#: (DECPROT index, gate id): what the ETZPC gates, every assigned index
#: of `pyqemu.machines.stm32mp15_etzpc.DECPROT` (module doc, U383); the
#: gate id is a memory node id (MEMORY), the device id of a one-block SVD
#: peripheral (its SVD name lower-cased) or, for an SVD group, the
#: firmware name lower-cased (`GATE_MEMBERS`)
GATED = tuple((n, _gate_id(name)) for n, name in etzpc.DECPROT)
#: gate id -> the device ids behind it (`GATED`; memory nodes not
#: listed); the ETH group's SVD blocks are the one C node `ETH_ID`
#: (U492)
GATE_MEMBERS = types.MappingProxyType({
    _gate_id(name): (ETH_ID,) if name == 'ETH' else
    tuple(x.lower() for x in etzpc.svd_names(name))
    for _n, name in etzpc.DECPROT if name.lower() not in _MEMORY_IDS})
#: gate id of an SVD group -> the memory nodes (`MEMORY`) that share
#: its view: the FDCAN message RAM is behind the TT_FDCAN gate (DECPROT
#: 62, qemu:U402), at its offset from the gate base
GATE_MEMORY = types.MappingProxyType({'tt_fdcan': ('fdcan_mram',)})
#: the memory nodes with a DECPROT index of their own (`GATED`), each
#: behind a `PORT_TYPE` IOMMU port ``<id>-port`` instead of a gate
#: (qemu:U395): BKPSRAM, SRAM1..4 and RETRAM, in DECPROT order
PORT_MEMORY = tuple(i for _n, i in GATED if i in _MEMORY_IDS)
_PAGE = 0x1000

#: the boot image slots of the pinned SD boot chain (G1, D74, U459):
#: the stub and the FSBL are handed over by `Stm32Mp15MaskRom` (a
#: board's mask-ROM target, U460); BL2 reads the FIP from the card
BOOT_PLACEHOLDERS = (
    ('rom_stub', 'rewritten A32 mask-ROM stub blob at address 0 (D74 2(a\'))'),
    ('fsbl', 'TF-A BL2 STM32 image (SD GPT fsbl1/fsbl2; handed over by '
             'the mask-ROM target)'),
    ('fip', 'FIP with OP-TEE BL32 and U-Boot BL33 (SD GPT fip-a, found '
            'through the FWU metadata)'),
)

#: the direct-boot variant (module doc, D78): its entry CPU, the PSCI
#: conduit of a non-secure boot that names none, and its default
#: RCC_BDCR for a board with an LSE crystal (LSEON, LSEDRV medium-high
#: as at reset, RTCSRC LSE, RTCCKEN)
DIRECT_ENTRY_CPU = 'cpu0'
DIRECT_PSCI_CONDUIT = 'smc'
DIRECT_RCC_BDCR = 0x0011_0021
#: the id of the variant's construction hook on ``rcc`` (D43)
DIRECT_RCC_HOOK = 'direct-rcc-bdcr'


def _decprot0_open(indices) -> int:
    """DECPROT0 with ``indices`` 0b11; ValueError for one not 0..15."""
    value = 0
    for n in indices:
        if not 0 <= n < 16:
            raise ValueError(f'DECPROT index {n} is not in DECPROT0 '
                             '(0..15)')
        value |= 3 << 2 * n
    return value & 0xffff_ffff


#: the variant's ETZPC DECPROT0 reset value: the reset-secure indices
#: (`pyqemu.machines.stm32mp15_etzpc.RESET_SECURE`, all in DECPROT0)
#: non-secure read/write (0b11), the reserved 13..15 kept at 0b00
#: (0x03FFCFFF, the reserved index 6 too, D90; `_decprot0_open` refuses
#: an index outside DECPROT0)
DIRECT_ETZPC_DECPROT0 = _decprot0_open(n for n, _ in etzpc.RESET_SECURE)
#: the variant's GPIOZ SECCFGR reset value (``seccfgr-reset``, D90):
#: every pin non-secure, as ST U-Boot ``security_init`` leaves it
DIRECT_GPIOZ_SECCFGR = 0

_HERE = 'pyqemu/machines/stm32mp157.py'
_IR = Provenance('ir', SOC_NAME, _HERE)


def _l3(what: str) -> Provenance:
    return Provenance('override', SOC_NAME, f'{_HERE}:{what}')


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


@dataclasses.dataclass(frozen=True)
class SdSlot:
    """
    The card in an SD/MMC slot of `soc_ir` (``sdmmc``): ``drive`` the
    block node name of its media, which the board opens inside the hook
    before the lowering (`pyqemu.board.Machine.add_drive`); ``card`` the
    card's device id (default ``<host id>-card``, so two slots never
    share one) and ``bus`` the host's ``sd-bus`` id (default ``<host
    id>-sd``).
    """

    drive: str
    card: 'str | None' = None
    bus: 'str | None' = None

    def __post_init__(self):
        if not isinstance(self.drive, str):
            raise TypeError('SdSlot.drive must be a str')
        for what in ('card', 'bus'):
            v = getattr(self, what)
            if v is not None and not isinstance(v, str):
                raise TypeError(f'SdSlot.{what} must be a str or None')


@dataclasses.dataclass(frozen=True)
class GpioPin:
    """
    A board signal on a GPIO pin (``card_detect`` of `soc_ir`): ``port``
    the GPIO port's SVD name (``GPIOB``), ``pin`` 0..15, ``active_low``
    whether the pin reads low while the signal is asserted (a card-detect
    switch to ground with a pull-up: the pinned DK2 DTB's ``cd-gpios``
    flags 0x11, ``GPIO_ACTIVE_LOW | GPIO_PULL_UP``).
    """

    port: str
    pin: int
    active_low: bool = False

    def __post_init__(self):
        if not isinstance(self.port, str) or not self.port:
            raise TypeError('GpioPin.port must be a non-empty str')
        if isinstance(self.pin, bool) or not isinstance(self.pin, int):
            raise TypeError('GpioPin.pin must be an int')
        if not 0 <= self.pin < GPIO_NUM_PINS:
            raise ValueError(f'GpioPin.pin {self.pin} is not in '
                             f'0..{GPIO_NUM_PINS - 1}')
        if not isinstance(self.active_low, bool):
            raise TypeError('GpioPin.active_low must be a bool')


@dataclasses.dataclass(frozen=True)
class I2cDevice:
    """
    A device on an I2C controller's bus (``i2c`` of `soc_ir`):
    ``qom_type`` the QOM type of an I2C slave (``stpmic1``), ``address``
    its 7-bit address in `I2C_ADDRESSES` (0x08..0x77), ``id`` its device
    id (default ``<controller id>-<qom_type>``, ``i2c4-stpmic1``).
    Whether ``qom_type`` is an I2C slave is checked by the lowering (its
    ``address`` property, `pyqemu.construct`), not here.
    """

    qom_type: str
    address: int
    id: 'str | None' = None

    def __post_init__(self):
        if not isinstance(self.qom_type, str) or not self.qom_type:
            raise TypeError('I2cDevice.qom_type must be a non-empty str')
        if isinstance(self.address, bool) or \
                not isinstance(self.address, int):
            raise TypeError('I2cDevice.address must be an int')
        if self.address not in I2C_ADDRESSES:
            raise ValueError(f'I2cDevice.address {self.address:#x} is not '
                             f'a 7-bit address in {I2C_ADDRESSES[0]:#x}..'
                             f'{I2C_ADDRESSES[-1]:#x}')
        if self.id is not None and (not isinstance(self.id, str) or
                                    not self.id):
            raise TypeError('I2cDevice.id must be a non-empty str or None')


def _cpus_and_gic(cntfrq_hz: int) -> tuple:
    links = {'memory': LinkRef(view='nonsecure'),
             'secure-memory': LinkRef(view='secure')}
    props = {'has_el3': True, 'cntfrq': cntfrq_hz, 'reset-cbar': GIC_BASE}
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
                     irq_in=(IRQInput('spi_tzc', TZC_IRQ),),
                     provenance=_IR)
    wires = tuple(
        IRQLink(f'gic_{n}{i}', IRQRef('gic', f'{n}{i}'),
                IRQRef(f'cpu{i}', n), provenance=_IR)
        for n in lines for i in range(NUM_CPUS))
    return cpus + (gic,), wires


def _memory(ddr_size: int) -> tuple:
    nodes = [MemoryNode(i, k, b, s, provenance=_IR)
             for i, k, b, s in MEMORY]
    # the DDR window behind the TZC: in a view of its own, at offset 0
    nodes.append(MemoryNode('ddr-window', 'container', 0, DDR_WINDOW,
                            container='ddr-bus', provenance=_IR))
    nodes.append(MemoryNode('ddr', 'ram', 0, ddr_size,
                            container='ddr-window', provenance=_IR))
    for n in range(1, DDR_WINDOW // ddr_size):
        nodes.append(MemoryNode(f'ddr.alias{n}', 'alias', n * ddr_size,
                                ddr_size, container='ddr-window',
                                alias_of='ddr', provenance=_IR))
    return tuple(nodes)


def _hz(what: str, hz) -> int:
    if isinstance(hz, bool) or not isinstance(hz, int) or \
            not 0 < hz <= _U32:
        raise ValueError(f'{what} {hz!r} is not an int in [1, {_U32:#x}]')
    return hz


def _board_map(what: str, value, check) -> dict:
    """``value`` (a mapping of SVD peripheral name to a board choice, or
    None) as a dict, each value passed through ``check``."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError(f'{what} must be a mapping of SVD peripheral name '
                        'to its board configuration')
    out = {}
    for name, v in value.items():
        if not isinstance(name, str):
            raise TypeError(f'{what}: SVD peripheral names are str')
        out[name] = check(name, v)
    return out


def _chardev(name: str, v) -> 'str | None':
    if v is not None and not isinstance(v, str):
        raise TypeError(f'uarts[{name!r}]: a chardev id str or None')
    return v


def _slot(name: str, v) -> 'SdSlot | None':
    if v is not None and not isinstance(v, SdSlot):
        raise TypeError(f'sdmmc[{name!r}]: an SdSlot or None')
    return v


def _pin(name: str, v) -> GpioPin:
    if not isinstance(v, GpioPin):
        raise TypeError(f'card_detect[{name!r}]: a GpioPin')
    return v


def _inputs_map(value) -> dict:
    """``inputs`` of `soc_ir` (U472): input name -> `GpioPin`."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError('inputs must be a mapping of input name to GpioPin')
    out = {}
    for name, v in value.items():
        if not isinstance(name, str) or not isinstance(v, GpioPin):
            raise TypeError('inputs: an input name str and a GpioPin')
        out[name] = v
    if len(out) > MAX_INPUTS:
        raise ValueError(f'inputs: at most {MAX_INPUTS}')
    return out


def _i2c_devices(name: str, v) -> tuple:
    if v is None:
        return ()
    if isinstance(v, (str, bytes, Mapping, I2cDevice)) or \
            not isinstance(v, (tuple, list)) or \
            not all(isinstance(x, I2cDevice) for x in v):
        raise TypeError(f'i2c[{name!r}]: a sequence of I2cDevice or None')
    seen = {}
    for x in v:
        if x.address in seen:
            raise ValueError(f'i2c[{name!r}]: address {x.address:#x} of '
                             f'{x.qom_type} is taken by '
                             f'{seen[x.address].qom_type}')
        seen[x.address] = x
    return tuple(v)


def soc_ir(svd: SvdImport, *, name: str, ddr_size: int,
           compatible: tuple = (SOC_COMPATIBLE,),
           description: str = 'STM32MP157, Cortex-A7 instance',
           strict_gates: bool = True, hse_hz: int = HSE_HZ,
           lse_hz: int = LSE_HZ, lsi_hz: int = LSI_HZ,
           cntfrq_hz: int = CNTFRQ_HZ, uarts=None,
           sdmmc=None, card_detect=None, i2c=None, inputs=None,
           pressed=(), eth_mac: 'str | None' = None,
           eth_netdev: 'NetdevSpec | None' = None) -> MachineIR:
    """
    The SoC constructor (D79): the STM32MP157 machine IR named ``name``
    from the imported SVD, with `ready_overrides` and `secure_overrides`
    as its ``overrides`` (applied by `prepare`), for the board that
    passes its choices (module doc):

    - ``ddr_size``: the DDR fitted, a power of two from `DDR_MIN_SIZE`
      to `DDR_WINDOW`, repeated by aliases over the window;
    - ``compatible``/``description``: the IR's, the board's first;
    - ``strict_gates`` (default true, regardless of the SVD's source-id
      label) requires every `GATED` target and `GATE_MEMBERS` block in
      the machine, else `SchemaError`, and every ``uarts``/``sdmmc``/
      ``i2c`` name in the SVD; pass false only for a known subset SVD
      (the synthetic test fixture), where a name it lacks is not
      modelled;
    - ``hse_hz``, ``lse_hz``, ``lsi_hz``: the oscillators the RCC model
      derives ``rtc_ck`` from (the HSE also clocks FDCAN), ``cntfrq_hz``
      the generic timer frequency (STGEN);
    - ``uarts``: a mapping of U(S)ART SVD name to the id of the chardev
      it is connected to (made by the board inside the hook before the
      lowering) or None (no chardev); each named one is `UART_TYPE`
      (`uart_node`), the others stay SVD stubs;
    - ``sdmmc``: a mapping of SD/MMC host SVD name to its `SdSlot` (a
      card on its ``sd-bus``) or None (an empty slot); each named one is
      `SDMMC_TYPE` (`sdmmc_node`), the others stay SVD stubs;
    - ``i2c``: a mapping of I2C controller SVD name to the sequence of
      `I2cDevice` on its bus (empty or None: no device); each named one
      is `I2C_TYPE` (`i2c_node`, U461) with its devices on its
      ``i2c-bus``, the others stay SVD stubs;
    - ``card_detect``: a mapping of SD/MMC host SVD name (one of
      ``sdmmc``) to the `GpioPin` its slot's card-detect switch drives,
      empty slot or not (module doc, U455): the host's
      `SDMMC_CARD_DETECT` output is linked to that pin of the port,
      inverted when ``active_low``; each port named is `GPIO_TYPE`
      (`gpio_node`), the other ports stay SVD stubs but the
      TrustZone-aware ones (`GPIO_SECURE_PORTS` with a ``SECCFGR``,
      always `GPIO_TYPE`, D90);
    - ``inputs`` (``qemu:U472``, D89): a mapping of board input name
      (a button, a strap; ``[a-z][a-z0-9_]*``) to the `GpioPin` it
      drives, ``active_low`` for a button to ground with a pull-up: a
      `pyqemu.machines.inputs.BoardInputs` device `INPUTS_ID` whose
      output of that name drives the pin (`INPUTS_TYPE`), released at
      construction unless its name is in ``pressed``; each port named is
      `GPIO_TYPE` too.  Two signals (card detects, inputs) on one pin
      are a `SchemaError`;
    - ``eth_mac`` (``qemu:U492``, D92 Q6): the board's Ethernet MAC
      (``xx:xx:xx:xx:xx:xx``, unicast, not all zero), the `ETH_TYPE`
      NIC's ``mac`` property and BSEC OTP words 57-58 (`mac_otp`);
      None leaves the OTP words 0 and the NIC's MAC to QEMU;
    - ``eth_netdev`` (D92 Q7, N3): a `pyqemu.ir.NetdevSpec`, the
      machine's one netdev (``netdevs``) that the NIC's ``netdev``
      property names; None leaves the NIC without a peer.

    The ETH node (`eth_node`) replaces the SVD blocks `ETH_SVD` when the
    SVD has ETH_MAC_MMC; an ETH_MTL/ETH_DMA block outside its window is
    `SchemaError`, as are ``eth_mac``/``eth_netdev`` for an SVD
    without ETH_MAC_MMC (``strict_gates``; otherwise they are dropped).

    TypeError for a value of the wrong type; ValueError for a bad size
    or frequency, or two `I2cDevice` at one address of a bus;
    `SchemaError` for a ``uarts``/``sdmmc``/``i2c``/``card_detect`` name
    the SVD lacks (``strict_gates``; otherwise a card detect whose host
    or port the SVD lacks is not wired), for a ``card_detect`` host not
    in ``sdmmc``, for a peripheral named by two of ``uarts``,
    ``sdmmc``, ``i2c`` and the ``card_detect`` ports, and the errors of
    `i2c_node` (two devices of one bus with one id).  An `I2cDevice` id
    that clashes with another controller's device or a SoC device id
    is not refused here: `pyqemu.construct.prepare`'s duplicate check
    refuses it (``DuplicateNameError``).  Pure Python.
    """
    if not isinstance(name, str) or not name:
        raise TypeError('name must be a non-empty str')
    if isinstance(compatible, str) or not all(
            isinstance(c, str) for c in compatible):
        raise TypeError('compatible must be a sequence of str')
    mac = None if eth_mac is None else _mac(eth_mac)
    if eth_netdev is not None and not isinstance(eth_netdev, NetdevSpec):
        raise TypeError('eth_netdev must be a NetdevSpec or None')
    uart_map = _board_map('uarts', uarts, _chardev)
    sd_map = _board_map('sdmmc', sdmmc, _slot)
    cd_map = _board_map('card_detect', card_detect, _pin)
    i2c_map = _board_map('i2c', i2c, _i2c_devices)
    in_map = _inputs_map(inputs)
    if isinstance(pressed, str) or not all(
            isinstance(x, str) for x in pressed):
        raise TypeError('pressed must be a sequence of input names')
    for x in pressed:
        if x not in in_map:
            raise ValueError(f'pressed: no board input {x!r}')
    claimed = {}
    for what, chosen in (('uarts', uart_map), ('sdmmc', sd_map),
                         ('i2c', i2c_map),
                         ('card_detect', {v.port for v in cd_map.values()}),
                         ('inputs', {v.port for v in in_map.values()} -
                          {v.port for v in cd_map.values()})):
        for n in chosen:
            if n in claimed:
                raise SchemaError(f'{what}: {n!r} is also named by '
                                  f'{claimed[n]}', at=f'devices.{n.lower()}')
            claimed[n] = what
    for n in cd_map:
        if n not in sd_map:
            raise SchemaError(f'card_detect: {n!r} is not an SD/MMC host '
                              'of sdmmc', at=f'devices.{n.lower()}')
    if isinstance(ddr_size, bool) or not isinstance(ddr_size, int) or \
            not DDR_MIN_SIZE <= ddr_size <= DDR_WINDOW or \
            ddr_size & (ddr_size - 1):
        raise ValueError(f'ddr_size {ddr_size!r} is not a power of two in '
                         f'[{DDR_MIN_SIZE:#x}, {DDR_WINDOW:#x}]')
    hse_hz = _hz('hse_hz', hse_hz)
    lse_hz = _hz('lse_hz', lse_hz)
    lsi_hz = _hz('lsi_hz', lsi_hz)
    cntfrq_hz = _hz('cntfrq_hz', cntfrq_hz)
    names = {p.name for p in svd.peripherals}
    if not strict_gates:
        # a subset SVD: a card detect whose host or port it lacks is
        # not wired, nor an input whose port it lacks
        cd_map = {n: v for n, v in cd_map.items()
                  if n in names and v.port in names}
        in_map = {n: v for n, v in in_map.items() if v.port in names}
    pins = [(v.port, v.pin) for v in (*cd_map.values(), *in_map.values())]
    for pin in pins:
        if pins.count(pin) > 1:
            raise SchemaError(f'{pin[0]} pin {pin[1]}: two board signals '
                              'drive it', at=f'devices.{pin[0].lower()}')
    gpio_ports = {v.port for v in (*cd_map.values(), *in_map.values())}
    devices, wires = _cpus_and_gic(cntfrq_hz)
    devices = list(devices)
    spis = GIC_NUM_IRQ - 32
    fdcan = dict(FDCAN)
    fdcan_clocks = ()
    eth_clocks = ()
    netdevs = ()
    eth_svd = {p.name: p for p in svd.peripherals if p.name in ETH_SVD}
    uart_clocks = ()
    buses = ()
    rcc_gates = set()
    for p in svd.peripherals:
        if p.name in NOT_MAPPED or p.name in SVD_DEVICES:
            continue
        if p.name in sd_map:
            slot = sd_map[p.name]
            nodes, more, links = sdmmc_node(
                p, 'gic', spis, drive=None if slot is None else slot.drive,
                card=None if slot is None else slot.card,
                bus=None if slot is None else slot.bus,
                dma_view=SDMMC_DMA_VIEW,
                kclk=None if p.name not in SDMMC_KERNEL_CLOCKS else
                ClockRef(device='rcc', output=SDMMC_KERNEL_CLOCKS[p.name]),
                card_detect=p.name in cd_map)
            devices.extend(nodes)
            buses += more
            wires += links
            continue
        if p.name in gpio_ports or _seccfgr(p) is not None:
            devices.append(gpio_node(p))
            continue
        if p.name in i2c_map:
            nodes, more, links = i2c_node(p, 'gic', spis,
                                          devices=i2c_map[p.name])
            devices.extend(nodes)
            buses += more
            wires += links
            continue
        if p.name in uart_map:
            node, links = uart_node(p, 'gic', spis, chardev=uart_map[p.name])
            devices.append(node)
            wires += links
            uart_clocks = (ClockNode(UART_CLOCK, 'source', hz=UART_CLOCK_HZ,
                                     provenance=_IR),)
            continue
        if p.name in ETH_SVD:
            # U492: the three ETH blocks are one C node, at the MAC's
            if p.name == ETH_SVD[0]:
                node, links = eth_node(
                    p, 'gic', spis, mac=mac,
                    netdev=None if eth_netdev is None else eth_netdev.id,
                    dma_view=ETH_DMA_VIEW)
                devices.append(node)
                wires += links
                eth_clocks = (ClockNode(ETH_CLOCK, 'source', hz=ETH_CLOCK_HZ,
                                        provenance=_IR),)
                netdevs = () if eth_netdev is None else (eth_netdev,)
                for other in ETH_SVD[1:]:
                    q = eth_svd.get(other)
                    if q is None:
                        continue
                    end = max((b.base + b.size for b in
                               q.registers.address_blocks),
                              default=q.base + 1)
                    if not p.base <= q.base < end <= \
                            p.base + ETH_MMIO_SIZE:
                        raise SchemaError(
                            f'{other} at {q.base:#x}..{end - 1:#x} is not '
                            f'inside the ETH window {p.base:#x}+'
                            f'{ETH_MMIO_SIZE:#x}', at=f'devices.{ETH_ID}')
            continue
        if p.name in fdcan:
            node, links = fdcan_node(p, fdcan[p.name], 'gic', spis)
            devices.append(node)
            wires += links
            fdcan_clocks = (ClockNode(FDCAN_CLOCK, 'source', hz=hse_hz,
                                      provenance=_IR),)
            continue
        did = _dev_id(p.name)
        block = dataclasses.replace(p.registers, id=f'{did}-block',
                                    peripheral=did)
        mmio = (MMIOMapping(0, p.base, provenance=p.provenance),)
        if p.name == 'RCC':
            init = rcc_init(block, hse_hz=hse_hz, lse_hz=lse_hz,
                            lsi_hz=lsi_hz)
            rcc_gates = {RCC_KERNEL_GATES[int(g.split(':')[0], 16)][0]
                         for g in init['gates'].split(',') if g}
            rcc_gates |= set(RCC_OSC_CLOCKS) if init['tree'] else set()
            rcc_gates |= {RCC_TIMER_GATES[int(g.split(':')[0], 16)][0]
                          for g in init['timers'].split(',')
                          if g and init['tree']}
            rcc_gates |= {RCC_LPTIM_GATES[int(g.split(':')[0], 16)][0]
                          for g in init['lptims'].split(',') if g}
            devices.append(DeviceNode(
                did, impl='python', registers=block, mmio=mmio,
                clock_out={RTC_CLOCK: RTC_CLOCK,
                           **{g: g for g in sorted(rcc_gates)}},
                python=PythonImpl('pyqemu.machines.stm32mp1:Rcc', init),
                provenance=p.provenance))
        elif p.name in PERIPHERALS:
            clocks, extra = None, None
            if p.name == 'RTC':
                clocks = {RTC_CLOCK: ClockRef(device='rcc',
                                              output=RTC_CLOCK)}
            elif p.name == 'TIM15':
                clocks = {k: ClockRef(device='rcc', output=v)
                          for k, v in TIM15_CLOCKS.items()}
                extra = {'tisel': TIM15_TISEL}
            elif p.name in LPTIM_CLOCKS:
                clocks = {'ker_ck': ClockRef(device='rcc',
                                             output=LPTIM_CLOCKS[p.name])}
            elif p.name == 'BSEC' and mac is not None and \
                    ETH_SVD[0] in eth_svd:
                # U492 (D92 Q6): the board MAC fused in OTP 57-58
                extra = {'otp': otp_text(DK2_OTP + mac_otp(mac))}
            node, links = python_node(did, p, block, mmio, 'gic', spis,
                                      clock_in=clocks, init=extra)
            devices.append(node)
            wires += links
        else:
            devices.append(DeviceNode(did, impl='svd_stub', registers=block,
                                      mmio=mmio, provenance=p.provenance))
    # U472: TIM15's clock inputs are RCC outputs the SVD RCC block
    # yields (a subset SVD may lack them: the input stays unconnected);
    # U481: the LPTIMs' too
    clocked = {_dev_id(n) for n in ('TIM15', *LPTIM_CLOCKS)}
    devices = [dataclasses.replace(d, clock_in={
        k: v for k, v in d.clock_in.items() if v.output in rcc_gates})
        if d.id in clocked else d for d in devices]
    devices.append(_dbgmcu())
    devices.append(DeviceNode('etzpc', impl='qom', qom_type=ETZPC_TYPE,
                              mmio=(MMIOMapping(0, ETZPC_BASE, 0x400),),
                              provenance=_IR))
    devices.append(DeviceNode(
        'tzc', impl='qom', qom_type=TZC_TYPE,
        props={'base-address': DDR_BASE},
        links={'downstream': LinkRef(memory='ddr-window')},
        mmio=(MMIOMapping(0, TZC_BASE, 0x1000),
              MMIOMapping(1, DDR_BASE, DDR_WINDOW)),
        irq_out=(IRQOutput('tzcint', 0),), provenance=_IR))
    wires += (IRQLink('tzc_tzcint', IRQRef('tzc', 'tzcint'),
                      IRQRef('gic', 'spi_tzc'), provenance=_IR),)
    # the strict DECPROT check (secure_overrides) first, then the board's
    # names: a subset SVD fails on its gates as before U446
    overrides = ready_overrides() + _exti_overrides(svd) + \
        secure_overrides(devices, strict=strict_gates)
    if strict_gates:
        # D90: a TrustZone-aware port absent (or renamed) or without its
        # SECCFGR fails closed, as a missing GATED target does
        blocks = {p.name: p for p in svd.peripherals}
        for port in GPIO_SECURE_PORTS:
            if port not in blocks:
                raise SchemaError(f'{port}: the SVD has no such block (a '
                                  'TrustZone-aware GPIO port, D90)',
                                  at=f'devices.{port.lower()}')
            if _seccfgr(blocks[port]) is None:
                raise SchemaError(f'{port}: the SVD block has no SECCFGR '
                                  '(a TrustZone-aware GPIO port, D90)',
                                  at=f'devices.{port.lower()}')
    if strict_gates and ETH_SVD[0] not in eth_svd and \
            (mac is not None or eth_netdev is not None):
        raise SchemaError(f'eth_mac/eth_netdev: the SVD has no '
                          f'{ETH_SVD[0]}', at=f'devices.{ETH_ID}')
    for what, chosen in (('uarts', uart_map), ('sdmmc', sd_map),
                         ('i2c', i2c_map),
                         ('card_detect', {v.port: v
                                          for v in cd_map.values()})):
        for n in chosen:
            if strict_gates and n not in names:
                raise SchemaError(f'{what}: the SVD has no peripheral '
                                  f'{n!r}', at=f'devices.{n.lower()}')
    # U455: each slot's card-detect switch on its GPIO pin
    for n, pin in sorted(cd_map.items()):
        wires += (IRQLink(
            f'{_dev_id(n)}_card_detect',
            IRQRef(_dev_id(n), SDMMC_CARD_DETECT, 'gpio'),
            IRQRef(_dev_id(pin.port), f'pin{pin.pin}', 'gpio'),
            provenance=_IR, invert=pin.active_low),)
    # U472 (D89): the board inputs, each driving its GPIO pin
    if in_map:
        order = sorted(in_map)
        devices.append(DeviceNode(
            INPUTS_ID, impl='python',
            irq_out=tuple(IRQOutput(n, i) for i, n in enumerate(order)),
            python=PythonImpl(INPUTS_TYPE, inputs_init(
                [(n, in_map[n].active_low) for n in order],
                [n for n in order if n in pressed])),
            provenance=_IR))
        for n in order:
            pin = in_map[n]
            if strict_gates and pin.port not in names:
                raise SchemaError(f'inputs: the SVD has no peripheral '
                                  f'{pin.port!r}',
                                  at=f'devices.{pin.port.lower()}')
            wires += (IRQLink(
                f'{INPUTS_ID}_{n}', IRQRef(INPUTS_ID, n),
                IRQRef(_dev_id(pin.port), f'pin{pin.pin}', 'gpio'),
                provenance=_IR),)
    # U454: an SD/MMC host's kernel clock is an RCC gate the SVD has
    for n in sd_map:
        clk = SDMMC_KERNEL_CLOCKS.get(n)
        if n in names and clk is not None and clk not in rcc_gates:
            raise SchemaError(f'sdmmc: the SVD RCC has no {clk} gate '
                              '(RCC_KERNEL_GATES) for its kclk',
                              at=f'devices.{n.lower()}')
    return MachineIR(
        name=name, target='arm',
        compatible=tuple(compatible),
        description=description,
        sources=(SourceRef(SVD_ID, 'svd'),),
        memory=_memory(ddr_size),
        views=(ViewNode('secure', 'system', provenance=_IR),
               ViewNode('nonsecure', 'system', provenance=_IR),
               ViewNode('ddr-bus', None, provenance=_IR)),
        buses=buses,
        clocks=fdcan_clocks + uart_clocks + eth_clocks,
        netdevs=netdevs,
        controllers=(InterruptController('gic-spi', 'gic', spis,
                                          provenance=_IR),),
        devices=tuple(devices), irq_links=wires, overrides=overrides)


def fdcan_node(periph, ttcan: bool, gic: str, spis: int) -> tuple:
    """
    The IR node of FDCAN SVD peripheral ``periph`` as the C
    `FDCAN_TYPE` (U425, D77 O1/O10/O11), id its SVD name lower-cased,
    and its IRQ links to the GIC device ``gic``: ``(DeviceNode,
    links)``.  Its `FDCAN_MMIO_SIZE` window at the SVD base; ``ttcan``
    (the TTCAN register stub, FDCAN1 only); the whole `FDCAN_MRAM` as
    its ``mram`` link at ``mram-offset`` 0 (the Linux m_can driver
    programs the controller's element offsets, ``bosch,mram-cfg``, in
    its start-address registers itself); ``kclk`` from `FDCAN_CLOCK`;
    sysbus IRQ outputs 0/1 (unnamed lines; the IR outputs ``it0``/
    ``it1``, selected by ILS/ILE) on the GIC SPIs of
    the SVD's ``<NAME>_IT0``/``_IT1`` (FDCAN1 19/21, FDCAN2 20/22).
    No ``canbus`` link (O10: unconnected by default; a controller alone
    completes its transmissions with a virtual acknowledge, O4), which
    `pyqemu.overrides.can_overrides` adds.  `SchemaError` for an
    interrupt the SVD lacks or one outside the GIC.
    """
    did = _dev_id(periph.name)
    irqs = {i.name: i.value for i in periph.interrupts}
    outs, links = [], []
    for out, line, suffix in FDCAN_IRQS:
        name = f'{periph.name}_{suffix}'
        if name not in irqs:
            raise SchemaError(f'{did}: the SVD has no interrupt {name}',
                              at=did)
        spi = irqs[name]
        if not 0 <= spi < spis:
            raise SchemaError(f'{did}: interrupt {name} {spi} is not a GIC '
                              f'SPI below {spis}', at=did)
        outs.append(IRQOutput(out, line))
        links.append(IRQLink(f'{did}_{out}', IRQRef(did, out),
                             IRQRef(gic, spi), provenance=periph.provenance))
    node = DeviceNode(
        did, impl='qom', qom_type=FDCAN_TYPE,
        props={'ttcan': ttcan, 'mram-offset': 0},
        links={'mram': LinkRef(memory=FDCAN_MRAM)},
        clock_in={'kclk': ClockRef(clock=FDCAN_CLOCK)},
        mmio=(MMIOMapping(0, periph.base, FDCAN_MMIO_SIZE,
                          provenance=periph.provenance),),
        irq_out=tuple(outs), provenance=periph.provenance)
    return node, tuple(links)


def _mac(mac) -> str:
    """``mac`` checked: ``xx:xx:xx:xx:xx:xx`` (hex), a unicast address
    that is not all zero; returned lower-case."""
    if not isinstance(mac, str):
        raise TypeError('eth_mac must be a str (xx:xx:xx:xx:xx:xx)')
    parts = mac.split(':')
    if len(parts) != 6 or not all(
            len(x) == 2 and all(c in '0123456789abcdefABCDEF' for c in x)
            for x in parts):
        raise ValueError(f'eth_mac {mac!r} is not xx:xx:xx:xx:xx:xx')
    octets = [int(x, 16) for x in parts]
    if octets[0] & 1 or not any(octets):
        raise ValueError(f'eth_mac {mac!r} is not a unicast address')
    return mac.lower()


def mac_otp(mac: str) -> tuple:
    """
    The BSEC OTP ``(word, value)`` pairs that fuse the MAC address
    ``mac`` (``xx:xx:xx:xx:xx:xx``) in `ETH_MAC_OTP` (D92 Q6): bytes
    0-3 little-endian in word 57, bytes 4-5 in word 58's low half (the
    DTB nvmem cell ``mac@e4``, 6 bytes at byte offset 0xe4).
    ValueError/TypeError for a bad address.
    """
    octets = bytes(int(x, 16) for x in _mac(mac).split(':'))
    lo, hi = ETH_MAC_OTP
    return ((lo, int.from_bytes(octets[:4], 'little')),
            (hi, int.from_bytes(octets[4:], 'little')))


def eth_node(periph, gic: str, spis: int, *, mac: 'str | None' = None,
             netdev: 'str | None' = None,
             dma_view: 'str | None' = None) -> tuple:
    """
    The IR node of the Ethernet MAC whose SVD MAC block is ``periph``
    (ETH_MAC_MMC) as the C `ETH_TYPE` (D92, U491/U492), id `ETH_ID`,
    and its IRQ link to the GIC device ``gic``: ``(DeviceNode,
    links)``.  Its `ETH_MMIO_SIZE` window at the SVD base (the MTL and
    DMA blocks inside it), sysbus IRQ 0 (``irq``) on the GIC SPI of the
    SVD interrupt `ETH_IRQ` (61), ``hclk`` from `ETH_CLOCK`, the PHY at
    its default MDIO address 0.  ``mac`` (checked as `soc_ir`'s
    ``eth_mac``) is its ``mac`` property, ``netdev`` (a netdev id) its
    ``netdev`` property; with ``dma_view`` its ``dma-memory`` link is
    ``LinkRef(view=dma_view)`` (`soc_ir` passes `ETH_DMA_VIEW`), else
    it masters the system memory.  `SchemaError` for an interrupt the
    SVD lacks or one outside the GIC.
    """
    irqs = {i.name: i.value for i in periph.interrupts}
    if ETH_IRQ not in irqs:
        raise SchemaError(f'{ETH_ID}: the SVD has no interrupt {ETH_IRQ}',
                          at=ETH_ID)
    spi = irqs[ETH_IRQ]
    if not 0 <= spi < spis:
        raise SchemaError(f'{ETH_ID}: interrupt {ETH_IRQ} {spi} is not a '
                          f'GIC SPI below {spis}', at=ETH_ID)
    props = {}
    if mac is not None:
        props['mac'] = _mac(mac)
    if netdev is not None:
        if not isinstance(netdev, str) or not netdev:
            raise TypeError('netdev must be a netdev id str or None')
        props['netdev'] = netdev
    node = DeviceNode(
        ETH_ID, impl='qom', qom_type=ETH_TYPE, props=props,
        links={} if dma_view is None else
        {'dma-memory': LinkRef(view=dma_view)},
        clock_in={'hclk': ClockRef(clock=ETH_CLOCK)},
        mmio=(MMIOMapping(0, periph.base, ETH_MMIO_SIZE,
                          provenance=periph.provenance),),
        irq_out=(IRQOutput('irq', 0),), provenance=periph.provenance)
    link = IRQLink(f'{ETH_ID}_irq', IRQRef(ETH_ID, 'irq'), IRQRef(gic, spi),
                   provenance=periph.provenance)
    return node, (link,)


def uart_node(periph, gic: str, spis: int, *,
              chardev: 'str | None' = None) -> tuple:
    """
    The IR node of the UART SVD peripheral ``periph`` as the C
    `UART_TYPE` (D80, U443), id its SVD name lower-cased, and its IRQ
    link to the GIC device ``gic``: ``(DeviceNode, links)``.  Its
    `UART_MMIO_SIZE` window at the SVD base, ``clk`` from `UART_CLOCK`,
    sysbus IRQ 0 (``irq``) on the GIC SPI of the SVD interrupt of the
    same name (UART4: 52), and ``chardev`` the chardev id, if any.

    With FIFOEN clear the model is what a polled console needs (TF-A,
    OP-TEE, U-Boot, Linux earlycon and printk console writes): UE/TE/RE,
    BRR, TEACK/REACK, TXE/TC, RXNE/ORE, ICR and RQR.RXFRQ, one-byte RX
    and TX, and its interrupt on TXEIE/TCIE/RXNEIE.  With FIFOEN set
    (D83, U450) it is the FIFO and interrupt mode that Linux's
    ``st,stm32h7-uart`` driver (``has_fifo``) programs: 16-entry TX and
    RX FIFOs (RXFNE/TXFNF on the RXNE/TXE bits), ISR TXFT/RXFT
    (CR3.TXFTCFG/RXFTCFG, TXFTIE/RXFTIE), TXFE/RXFF (CR1.TXFEIE/RXFFIE,
    ICR.TXFECF), RQR.TXFRQ/RXFRQ, and RTOF (CR2.RTOEN, CR1.RTOIE,
    ICR.RTOCF) raised as soon as received bytes are in, since there is no
    baud-rate timing.  The reset ISR is 0xC0, PRESC (0x2C) scales the
    baud rate reported to the chardev, and HWCFGR2/HWCFGR1/VERR/IPIDR/
    SIDR (0x3EC..0x3FC) read the RM0436 reset values; ``usart`` is False
    because UART4 is a UARTx instance (HWCFGR1 0x40110110, RM0436
    53.8.16), which the ST SVD names USART4.  Not modelled: DMA,
    baud-rate timing, the synchronous/smartcard/LIN/IrDA modes.
    `SchemaError` for an interrupt the SVD lacks or one outside the
    GIC.
    """
    did = _dev_id(periph.name)
    irqs = {i.name: i.value for i in periph.interrupts}
    if periph.name not in irqs:
        raise SchemaError(f'{did}: the SVD has no interrupt {periph.name}',
                          at=did)
    spi = irqs[periph.name]
    if not 0 <= spi < spis:
        raise SchemaError(f'{did}: interrupt {periph.name} {spi} is not a '
                          f'GIC SPI below {spis}', at=did)
    node = DeviceNode(
        did, impl='qom', qom_type=UART_TYPE,
        props={'usart': False,
               **({} if chardev is None else {'chardev': chardev})},
        clock_in={'clk': ClockRef(clock=UART_CLOCK)},
        mmio=(MMIOMapping(0, periph.base, UART_MMIO_SIZE,
                          provenance=periph.provenance),),
        irq_out=(IRQOutput('irq', 0),), provenance=periph.provenance)
    link = IRQLink(f'{did}_irq', IRQRef(did, 'irq'), IRQRef(gic, spi),
                   provenance=periph.provenance)
    return node, (link,)


def sdmmc_node(periph, gic: str, spis: int, *,
               drive: 'str | None' = None, card: 'str | None' = None,
               bus: 'str | None' = None,
               dma_view: 'str | None' = None,
               kclk: 'ClockRef | None' = None,
               card_detect: bool = False) -> tuple:
    """
    The IR nodes of the SD/MMC SVD peripheral ``periph`` as the C
    `SDMMC_TYPE` (D74, U370; U444), id its SVD name lower-cased, its
    card and its IRQ link to the GIC device ``gic``: ``(devices, buses,
    links)``.  Its `SDMMC_MMIO_SIZE` window at the SVD base, sysbus IRQ
    0 (``irq``) on the GIC SPI of the SVD interrupt of the same name
    (SDMMC1: 49).  With ``dma_view`` (a view id; `soc_ir` passes
    `SDMMC_DMA_VIEW`) its ``dma-memory`` link is ``LinkRef(view=
    dma_view)`` and its IDMA masters that view (U453); without it the
    model masters the system memory.  Either way the IDMA's transaction
    attributes are unspecified.  With ``kclk`` (a `ClockRef`; `soc_ir`
    passes the RCC output of `SDMMC_KERNEL_CLOCKS`, U454) it is the
    ``clock_in`` of the host's ``kclk`` kernel clock input: stopped, the
    host sends no command and starts no transfer (CPSMEN/DTEN wait for
    it); without it the input is unconnected and the host runs freely.
    With ``drive`` (a block node
    name), a `SDCARD_TYPE` device ``card`` (default ``<id>-card``) on
    the host's ``sd-bus`` (the bus ``bus``, default ``<id>-sd``: the
    DK2's ``sdmmc1-sd``) with that ``drive``; without it the slot is
    empty (no card answers).  With ``card_detect`` the host declares
    its generic SDBus ``card-inserted`` GPIO output as the IR output
    `SDMMC_CARD_DETECT` (high while the slot holds a card with media),
    for the board's card-detect link (U455); without it the output is
    not declared (and stays unconnected).
    `SchemaError` for an interrupt the SVD lacks or one outside the GIC.
    """
    did = _dev_id(periph.name)
    irqs = {i.name: i.value for i in periph.interrupts}
    if periph.name not in irqs:
        raise SchemaError(f'{did}: the SVD has no interrupt {periph.name}',
                          at=did)
    spi = irqs[periph.name]
    if not 0 <= spi < spis:
        raise SchemaError(f'{did}: interrupt {periph.name} {spi} is not a '
                          f'GIC SPI below {spis}', at=did)
    links = {} if dma_view is None else \
        {'dma-memory': LinkRef(view=dma_view)}
    host = DeviceNode(
        did, impl='qom', qom_type=SDMMC_TYPE, links=links,
        clock_in={} if kclk is None else {'kclk': kclk},
        mmio=(MMIOMapping(0, periph.base, SDMMC_MMIO_SIZE,
                          provenance=periph.provenance),),
        irq_out=(IRQOutput('irq', 0),) + (
            (IRQOutput(SDMMC_CARD_DETECT, 'card-inserted[0]'),)
            if card_detect else ()),
        provenance=periph.provenance)
    link = IRQLink(f'{did}_irq', IRQRef(did, 'irq'), IRQRef(gic, spi),
                   provenance=periph.provenance)
    if drive is None:
        return (host,), (), (link,)
    bus_id = f'{did}-sd' if bus is None else bus
    sd_bus = BusNode(bus_id, 'sd-bus', provider=did, local_name='sd-bus',
                     provenance=_IR)
    node = DeviceNode(f'{did}-card' if card is None else card,
                      impl='qom', qom_type=SDCARD_TYPE,
                      props={'drive': drive}, bus=bus_id,
                      provenance=_IR)
    return (host, node), (sd_bus,), (link,)


def i2c_node(periph, gic: str, spis: int, *, devices: tuple = (),
             bus: 'str | None' = None) -> tuple:
    """
    The IR nodes of the I2C SVD peripheral ``periph`` as the C
    `I2C_TYPE` (U461, D87 D8(a)), id its SVD name lower-cased, the
    devices on its bus and its IRQ link to the GIC device ``gic``:
    ``(devices, buses, links)``.  Its `I2C_MMIO_SIZE` window at the SVD
    base; sysbus IRQ 0 (``irq``, the model's one line, event and error
    ORed) on the GIC SPI of the SVD interrupt ``<NAME>_EVT``
    (`I2C_IRQ`; I2C4: 95); ``<NAME>_ERR`` (I2C4: 96) stays unwired,
    debt ``qemu:U465`` (D87): TF-A, OP-TEE and U-Boot poll the
    controller.  The pinned DK2 DTB routes the I2C4 event through EXTI
    line 24 (and the error to SPI 96); EXTI is not modelled, the event
    goes straight to the GIC SPI, a Linux (W5 S6) item.  With
    ``devices`` (`I2cDevice`), an ``i2c-bus`` `BusNode` ``bus``
    (default ``<id>-i2c``; provider the controller, ``local_name``
    `I2C_BUS`) and, per device, a QOM `DeviceNode` on it at its
    ``bus_address`` (lowered as the I2C slave ``address`` property);
    without devices no bus node.  `SchemaError` for an interrupt the
    SVD lacks or one outside the GIC, and for two devices of this bus
    with one id (a clash with any other device id is refused later by
    `pyqemu.construct.prepare`'s duplicate-id check).
    """
    did = _dev_id(periph.name)
    irqs = {i.name: i.value for i in periph.interrupts}
    name = f'{periph.name}_{I2C_IRQ}'
    if name not in irqs:
        raise SchemaError(f'{did}: the SVD has no interrupt {name}', at=did)
    spi = irqs[name]
    if not 0 <= spi < spis:
        raise SchemaError(f'{did}: interrupt {name} {spi} is not a GIC SPI '
                          f'below {spis}', at=did)
    ctrl = DeviceNode(
        did, impl='qom', qom_type=I2C_TYPE,
        mmio=(MMIOMapping(0, periph.base, I2C_MMIO_SIZE,
                          provenance=periph.provenance),),
        irq_out=(IRQOutput('irq', 0),), provenance=periph.provenance)
    link = IRQLink(f'{did}_irq', IRQRef(did, 'irq'), IRQRef(gic, spi),
                   provenance=periph.provenance)
    if not devices:
        return (ctrl,), (), (link,)
    bus_id = f'{did}-i2c' if bus is None else bus
    i2c_bus = BusNode(bus_id, 'i2c-bus', provider=did, local_name=I2C_BUS,
                      provenance=_IR)
    nodes = [ctrl]
    ids = set()
    for x in devices:
        xid = f'{did}-{x.qom_type}' if x.id is None else x.id
        if xid in ids or xid == did:
            raise SchemaError(f'{did}: two devices on its bus are {xid!r}; '
                              'give I2cDevice.id', at=f'devices.{xid}')
        ids.add(xid)
        nodes.append(DeviceNode(xid, impl='qom', qom_type=x.qom_type,
                                bus=bus_id, bus_address=x.address,
                                provenance=_IR))
    return tuple(nodes), (i2c_bus,), (link,)


def _seccfgr(periph):
    """
    The ``SECCFGR`` register of TrustZone-aware GPIO port SVD peripheral
    ``periph`` (`GPIO_SECURE_PORTS`), or None.
    """
    if periph.name not in GPIO_SECURE_PORTS:
        return None
    return next((r for r in periph.registers.registers
                 if r.name.rsplit('_', 1)[-1] == 'SECCFGR'), None)


def gpio_node(periph) -> DeviceNode:
    """
    The IR node of the GPIO port SVD peripheral ``periph`` as the C
    `GPIO_TYPE` (U455), id its SVD name lower-cased: its `GPIO_MMIO_SIZE`
    window at the SVD base, its ``name`` the SVD name, the reset values
    of its ``MODER``/``OSPEEDR``/``PUPDR`` registers from the SVD as
    ``mode-reset``/``ospeed-reset``/``pupd-reset``, and its pins as the
    IR inputs ``pin0``..``pin15`` (unnamed GPIO inputs 0..15: an external
    level on a pin not driven as an output reads in ``IDR``).  The pin
    outputs are not declared, and the bus clock input ``clk`` is not
    connected (the RCC ``GPIOxEN`` gate is not modelled).  A
    TrustZone-aware port (`GPIO_SECURE_PORTS`, D90) with a ``SECCFGR``
    also gets ``secure-pins``, the pins of its ``SEC<n>`` fields, and
    ``seccfgr-reset``, the register's SVD reset value (RM0436 13.4.12).
    `SchemaError` for a port whose SVD block lacks one of the three
    registers, or whose ``SECCFGR`` has no ``SEC<n>`` field.
    """
    did = _dev_id(periph.name)
    regs = {r.name.rsplit('_', 1)[-1]: r for r in periph.registers.registers}
    props = {'name': periph.name}
    for reg, prop in (('MODER', 'mode-reset'), ('OSPEEDR', 'ospeed-reset'),
                      ('PUPDR', 'pupd-reset')):
        if reg not in regs:
            raise SchemaError(f'{did}: the SVD block has no {reg}', at=did)
        props[prop] = regs[reg].reset & _U32
    sec = _seccfgr(periph)
    if sec is not None:
        pins = 0
        for f in sec.fields:
            if f.name.startswith('SEC') and f.name[3:].isdigit():
                pins |= ((1 << f.width) - 1) << f.lsb
        if not pins:
            raise SchemaError(f'{did}: SECCFGR has no SEC<n> field', at=did)
        props['secure-pins'] = pins
        props['seccfgr-reset'] = sec.reset & _U32
    return DeviceNode(
        did, impl='qom', qom_type=GPIO_TYPE, props=props,
        mmio=(MMIOMapping(0, periph.base, GPIO_MMIO_SIZE,
                          provenance=periph.provenance),),
        irq_in=tuple(IRQInput(f'pin{n}', n) for n in range(GPIO_NUM_PINS)),
        provenance=periph.provenance)


def _reset(target: str, value: int, why: str,
           where: str = 'ready_overrides') -> Override:
    return Override(target, 'merge', {'reset': value}, why, _l3(where))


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
        _reset('ddrphyc.DDRPHYC_ZQ0SR0', 0x8000_014A,
               'D74: DDR PHY impedance calibration done (ZDONE)'),
        _reset('syscfg.SYSCFG_CMPCR', 0x0087_0100,
               'G7: I/O compensation cell ready (READY, bit 8)'),
        _reset('pwr.PWR_CR3', 0xF000_0000,
               'G7: REG18/REG11 enabled at reset report ready'),
        _mirror('pwr', 'PWR_CR2', '0:16,1:17',
                'G7: backup/retention regulators ready follow enable'),
        _mirror('pwr', 'PWR_CR3', '24:26,28:29,30:31',
                'G7: USB33/REG18/REG11 ready follow enable'),
    )


#: (register, value, reason) of `_exti_overrides`
_EXTI_TRG_RESETS = (
    ('EXTI_HWCFGR3', 0x0001_FFFE,
     'D95 C10 X-a (U507): EXTI event 32 (UART7) direct, so the DK2 DT\'s '
     'level-high UART7 IRQ passes set_type; bit 0 of TRG2 cleared only, '
     'the rest of bank 2 (events 33-48 configurable) left at the SVD '
     'reset 0x0001FFFF; unconfirmed on silicon (RM0436), the full bank 2 '
     '(X-b) stays debt qemu:U503'),
    ('EXTI_HWCFGR4', 0x0000_0212,
     'D92 (U493): EXTI events 64-95 trigger type (TRG3) inferred from '
     'Linux v5.10 irq-stm32-exti (65/68/73 configurable, 70 ETH1 '
     'wakeup direct); unconfirmed on silicon (RM0436), see qemu:U503'),
)


def _exti_overrides(svd) -> tuple:
    """
    The EXTI (an SVD stub) hardware-configuration reset values that
    Linux reads (U493, D92 A3; U507, D95 C10): ``irq-stm32mp-exti``
    picks the direct or the configurable chip of an event by its TRG
    bit (bank 2, events 32-63: ``EXTI_HWCFGR3`` at 0x3E8; bank 3,
    events 64-95: ``EXTI_HWCFGR4`` at 0x3E4), and a level-high
    ``set_type`` of a configurable event fails -EINVAL.

    Bank 3: the SVD reset 0x0001FFFF makes event 70 (ETH1 wakeup)
    configurable, so the DK2 DT's ``<&exti 70 IRQ_TYPE_LEVEL_HIGH>``
    fails ``set_type`` and the stmmac open fails on its WoL IRQ.  0x212
    marks events 65, 68 and 73 configurable and the rest direct, as the
    STM32MP1 event table of Linux v5.10 ``irq-stm32-exti.c``
    (``stm32mp1_desc_irq``: 70 ``stm32_exti_h_chip_direct``).

    Bank 2 (D95 C10 option X-a): the SVD reset 0x0001FFFF makes event
    32 (UART7, the DK2 DT's ``<&exti 32 IRQ_TYPE_LEVEL_HIGH>``)
    configurable, so the first open of ``/dev/ttySTM2`` would fail in
    ``request_irq``.  0x0001FFFE clears bit 0 only (event 32 direct);
    events 33-48 stay configurable as in the SVD, so the IWDG (event 46,
    today's ``request_irq`` -EINVAL) and USB (events 43/44) probes keep
    their behaviour.  The v5.10 table has no configurable event in
    32-63 (option X-b), which would change those probes: it stays with
    the silicon value in debt qemu:U503.

    Neither silicon value is observed (RM0436 not checked).  Only when
    the SVD has an ``EXTI`` block with the register (a subset SVD
    without it gets none).
    """
    blocks = {p.name: p for p in svd.peripherals}
    exti = blocks.get('EXTI')
    if exti is None:
        return ()
    names = {r.name for r in exti.registers.registers}
    return tuple(_reset(f'exti.{reg}', value, why, '_exti_overrides')
                 for reg, value, why in _EXTI_TRG_RESETS if reg in names)


def _bus(node: str) -> str:
    return f'{node}-bus'


def _window(nodes: list, extents: tuple = ()) -> tuple:
    """
    (base, size) in bytes of the 4 KiB pages that hold the MMIO region 0
    of each device of ``nodes`` (at least the page of its base) and each
    ``(base, size)`` of ``extents`` (the memory nodes of `GATE_MEMORY`).
    """
    spans = []
    for node in nodes:
        x = node.mmio[0]
        size = x.size
        if size is None and node.registers is not None and \
                node.registers.address_blocks:
            size = max(b.base + b.size
                       for b in node.registers.address_blocks) - x.base
        spans.append((x.base, size))
    lo = hi = None
    for base, size in (*spans, *extents):
        end = base + max(size or 0, 1)
        lo = base if lo is None else min(lo, base)
        hi = end if hi is None else max(hi, end)
    lo -= lo % _PAGE
    return lo, -(-(hi - lo) // _PAGE) * _PAGE


def _stub_size(node: DeviceNode) -> 'int | None':
    """
    The region size of ``node``'s MMIO region 0 once it moves into a gate
    view: its mapping's, else for a register block the extent of its
    absolute address blocks from its base (the view does not put it at
    that base any more), else None (a Python peripheral's own size).
    """
    x = node.mmio[0]
    if x.size is not None or node.impl != 'svd_stub' or \
            node.registers is None or not node.registers.address_blocks:
        return x.size
    return max(b.base + b.size for b in node.registers.address_blocks) - \
        x.base


def _gate(node: str, base: int, size: int, prov: Provenance) -> DeviceNode:
    """The firewall of ``node``: a gate, or for a memory an IOMMU port."""
    qom_type = PORT_TYPE if node in PORT_MEMORY else GATE_TYPE
    return DeviceNode(
        _firewall(node), impl='qom', qom_type=qom_type,
        props={'size': size}, links={'downstream': LinkRef(view=_bus(node))},
        mmio=(MMIOMapping(0, base, size),),
        irq_in=(IRQInput('deny_s', 0),
                IRQInput('deny_ns_r', 'deny-nonsecure-read[0]'),
                IRQInput('deny_ns_w', 'deny-nonsecure-write[0]')),
        provenance=prov)


def _firewall(node: str) -> str:
    """The device id of the firewall of gate id ``node`` (`GATED`)."""
    return f'{node}-port' if node in PORT_MEMORY else f'{node}-gate'


#: (ETZPC list, local suffix, gate input) of the DECPROT wiring (U376)
_DENY = (('deny-secure', 's', 'deny_s'),
         ('deny-nonsecure-read', 'ns_r', 'deny_ns_r'),
         ('deny-nonsecure-write', 'ns_w', 'deny_ns_w'))


def secure_overrides(devices: tuple = (), *, strict: bool = True) -> tuple:
    """
    The G11 secure map (module doc), in order: each `SECURE_ONLY` memory
    node moved into the ``secure`` view; each `TZMA_MEMORY` node moved
    into its own view behind its ETZPC TZMA port; and, for each `GATED`
    index, its memory node or the devices of ``devices`` (the machine's,
    before the overrides) among its `GATE_MEMBERS`, moved into one view
    ``<gate id>-bus`` behind one `GATE_TYPE` gate ``<gate id>-gate``
    driven by the ETZPC (node ``etzpc``) and mapped over the 4 KiB pages
    of those devices and of the group's `GATE_MEMORY` nodes, which move
    into the same view at their offset from the gate base (the FDCAN
    message RAM, ``qemu:U402``).

    Missing targets: with ``strict`` true (the default, `soc_ir`),
    a missing target or a missing member of a multi-block group is
    `SchemaError`, so a typo or SVD rename cannot fail open; with
    ``strict`` false (the synthetic subset fixture) a `GATED` index none
    of whose targets the machine has (no memory node, no member in
    ``devices``, no `GATE_MEMORY` node) is skipped, so it has no gate
    and no DECPROT lines; a group with only its `GATE_MEMORY` nodes
    keeps its gate over them.  A
    member the machine has without exactly one MMIO mapping (none, or
    several the gate would not cover) is always `SchemaError`.
    """
    prov = _l3('secure_overrides')
    out = [Override(f'memory.{name}', 'merge', {'container': 'secure'},
                    'G11: permanently secure-only (boot ROM)', prov)
           for name in SECURE_ONLY]
    mem = {i: (b, s) for i, _k, b, s in MEMORY}
    devs = {d.id: d for d in devices}
    links, mmio, irq_out = {}, [], []
    for name, tzma in TZMA_MEMORY:
        why = f'G11: {name} security is the ETZPC TZMA{tzma} (U380)'
        base, size = mem[name]
        out += [Override(f'views.{_bus(name)}', 'add',
                         ViewNode(_bus(name), None, provenance=prov),
                         why, prov),
                Override(f'memory.{name}', 'merge',
                         {'container': _bus(name), 'base': 0}, why, prov)]
        links[f'tzma{tzma}-downstream'] = LinkRef(view=_bus(name))
        mmio.append(MMIOMapping(1 + tzma, base, size))
    for n, name in GATED:
        why = f'G11: {name} security is ETZPC DECPROT {n} (U380, U383)'
        if name in mem:
            base, size = mem[name]
            moved = [Override(f'memory.{name}', 'merge',
                              {'container': _bus(name), 'base': 0}, why,
                              prov)]
        else:
            member_ids = GATE_MEMBERS.get(name)
            if member_ids is None:
                if strict:
                    raise SchemaError(
                        f'G11: ETZPC DECPROT {n} gates {name!r}, which '
                        'has no GATE_MEMBERS entry', at=f'GATED.{name}')
                continue
            missing = [i for i in member_ids if i not in devs]
            if strict and missing:
                raise SchemaError(
                    f'G11: ETZPC DECPROT {n} gates {name!r}, whose SVD '
                    f'block(s) {", ".join(missing)} the machine lacks '
                    '(strict DECPROT gate check)', at=f'devices.{missing[0]}')
            members = [devs[i] for i in member_ids if i in devs]
            # the group's memory nodes are this file's, always present:
            # a subset SVD without the group's blocks still gates them
            extents = tuple((i, *mem[i]) for i in GATE_MEMORY.get(name, ()))
            if not members and not extents:
                continue
            for d in members:
                if len(d.mmio) != 1:
                    raise SchemaError(f'G11: ETZPC DECPROT {n} gates '
                                      f'{d.id!r}, a device with '
                                      f'{len(d.mmio)} MMIO mappings, not '
                                      'one', at=f'devices.{d.id}')
            base, size = _window(members, tuple(x[1:] for x in extents))
            moved = [Override(d.id, 'merge', {'mmio': (MMIOMapping(
                0, d.mmio[0].base - base, _stub_size(d),
                container=_bus(name)),)}, why, prov) for d in members]
            moved += [Override(f'memory.{i}', 'merge',
                               {'container': _bus(name), 'base': b - base},
                               why, prov) for i, b, _s in extents]
        out += [Override(f'views.{_bus(name)}', 'add',
                         ViewNode(_bus(name), None, provenance=prov),
                         why, prov),
                *moved,
                Override(_firewall(name), 'add',
                         _gate(name, base, size, prov), why, prov)]
        for line, suffix, gin in _DENY:
            irq_out.append(IRQOutput(f'{name}_{suffix}', f'{line}[{n}]'))
            link = IRQLink(f'etzpc_{name}_{suffix}',
                           IRQRef('etzpc', f'{name}_{suffix}', 'gpio'),
                           IRQRef(_firewall(name), gin, 'gpio'),
                           provenance=prov)
            out.append(Override(f'irq_links.{link.id}', 'add', link, why,
                                prov))
    out.insert(len(SECURE_ONLY), Override(
        'etzpc', 'merge', {'links': links, 'mmio': tuple(mmio),
                           'irq_out': tuple(irq_out)},
        'G11: the ETZPC TZMA ports and DECPROT lines (U380, U383)', prov))
    return tuple(out)


def _direct(direct) -> DirectBoot:
    """``direct`` as a `DirectBoot`: one, or a mapping of its fields."""
    if isinstance(direct, DirectBoot):
        return direct
    if isinstance(direct, dict) or hasattr(direct, 'keys'):
        try:
            return DirectBoot(**dict(direct))
        except TypeError as e:
            raise SchemaError(f'direct: {e}', at='boot.direct') from e
    raise TypeError(f'direct must be a DirectBoot or a mapping of its '
                    f'fields, not {type(direct).__name__}')


def direct_boot_overrides(ir: MachineIR, direct, *,
                          before: tuple = (),
                          rcc_bdcr: int = DIRECT_RCC_BDCR,
                          rcc_hook: 'str | None' = None) -> tuple:
    """
    The direct-boot variant of the machine ``ir`` (`soc_ir`) as L3
    overrides to apply after its own and after the extra overrides
    ``before`` (module doc, D78): the DDR window in the system memory at
    `DDR_BASE` without the TZC, CPUs without view links, SYSRAM in the
    system memory, the ETZPC's DECPROT0 reset value
    `DIRECT_ETZPC_DECPROT0` (the
    `pyqemu.machines.stm32mp15_etzpc.RESET_SECURE` indices open), the
    TrustZone-aware GPIO ports' ``seccfgr-reset`` `DIRECT_GPIOZ_SECCFGR`
    (every GPIOZ pin non-secure at reset, D90), the
    `DIRECT_RCC_HOOK` construction hook on ``rcc`` (``RCC_BDCR`` =
    ``rcc_bdcr``, default `DIRECT_RCC_BDCR`; ``rcc_hook`` the hook
    function's ``module:function`` path, default this module's
    `direct_rcc_construct`), and the direct boot ``direct`` (a `DirectBoot`
    or a mapping of its fields) on `DIRECT_ENTRY_CPU`, its
    ``psci_conduit`` None made `DIRECT_PSCI_CONDUIT` for a non-secure
    boot.

    The ETZPC loses its TZMA1 port and gains its ``decprot0-reset``
    property by a ``replace`` of its node as ``ir.overrides + before``
    leave it, so ``before`` must hold every extra override applied
    before these (the board's ``prepare_machine`` passes its CAN
    wiring): an earlier
    extra left out of ``before`` that changes the ``etzpc`` node would
    be undone.  Extras applied after these are not affected.

    Pure Python.  TypeError for a ``direct`` that is neither a
    `DirectBoot` nor a mapping; `SchemaError` for a mapping that is not
    one of its fields, and for a secure boot (``secure_boot=True``)
    without a ``psci_conduit`` (module doc: CPU1 would start at a reset
    vector with nothing mapped; name ``'disabled'``).  The lowering
    (`prepare`) checks the rest.
    """
    d = _direct(direct)
    if d.psci_conduit is None:
        if d.secure_boot:
            raise SchemaError(
                'the STM32MP157 direct-boot variant needs '
                'boot.direct.psci_conduit for a secure boot '
                '(secure_boot=True): with None, CPU1 '
                'starts at its reset vector, where no ROM is mapped in '
                'this variant; set psci_conduit="disabled" (CPU1 stays '
                'powered off) or boot non-secure', at='boot.direct')
        d = dataclasses.replace(d, psci_conduit=DIRECT_PSCI_CONDUIT)
    prov = _l3('direct_boot_overrides')
    final = apply_overrides(ir, extra=tuple(before)).machine
    etz = next(x for x in final.devices if x.id == 'etzpc')
    why_ddr = ('D78: direct boot, the DDR is plain RAM at DDR_BASE '
               '(no TZC-400 firewall, no firmware to open it)')
    why_cpu = ('D78: direct boot, the CPUs see the system memory the '
               'D69 lowering loads (no view links)')
    why_open = ('D78: direct boot, open to non-secure Linux at every reset '
                '(no secure firmware to program the ETZPC)')
    out = [Override('irq_links.tzc_tzcint', 'delete', None, why_ddr, prov),
           Override('tzc', 'delete', None, why_ddr, prov),
           Override('memory.ddr-window', 'merge',
                    {'container': None, 'base': DDR_BASE}, why_ddr, prov),
           Override('views.ddr-bus', 'delete', None, why_ddr, prov)]
    out += [Override(f'cpu{i}', 'merge',
                     {'links': {'memory': None, 'secure-memory': None}},
                     why_cpu, prov) for i in range(NUM_CPUS)]
    # SYSRAM: back in the system memory, its TZMA1 port and view gone
    base = next(b for i, _k, b, _s in MEMORY if i == 'sysram')
    tzma = f'tzma{etzpc.TZMA_SYSRAM}-downstream'
    out += [Override('memory.sysram', 'merge',
                     {'container': None, 'base': base}, why_open, prov),
            Override(f'views.{_bus("sysram")}', 'delete', None, why_open,
                     prov)]
    # the reset-secure DECPROT indices open in the ETZPC itself, which
    # keeps driving their firewalls (registers and gates agree)
    out.append(Override('etzpc', 'replace', dataclasses.replace(
        etz, props={**etz.props, 'decprot0-reset': DIRECT_ETZPC_DECPROT0},
        links={k: v for k, v in etz.links.items() if k != tzma},
        mmio=tuple(x for x in etz.mmio
                   if x.region != 1 + etzpc.TZMA_SYSRAM)),
        why_open, prov))
    # D90: GPIOZ has no DECPROT index; its pins open in its SECCFGR
    out += [Override(d.id, 'merge', {'props': {
        'seccfgr-reset': DIRECT_GPIOZ_SECCFGR}}, why_open, prov)
        for d in final.devices
        if d.qom_type == GPIO_TYPE and 'secure-pins' in d.props]
    out.append(Override('rcc', 'add', Hook(
        DIRECT_RCC_HOOK, 'construct', 'rcc',
        rcc_hook or f'{__name__}:direct_rcc_construct', 'construct',
        {'bdcr': rcc_bdcr}),
        'D78: direct boot, RCC_BDCR as the firmware would leave it (LSE, '
        'RTC clock on)', prov))
    out.append(Override('boot', 'add', BootSpec(
        'direct', entry_cpu=DIRECT_ENTRY_CPU, direct=d, provenance=prov),
        'D78/D69: the direct boot of the direct-boot variant', prov))
    return tuple(out)


def direct_rcc_construct(ctx) -> dict:
    """
    The `DIRECT_RCC_HOOK` construction hook (D43, module doc): the
    `pyqemu.machines.stm32mp1.Rcc` init key ``preset`` that gives
    ``RCC_BDCR`` of the ``rcc`` node ``ctx.node`` the value
    ``ctx.config["bdcr"]`` (the board's, `direct_boot_overrides`).
    `SchemaError` for a block without ``RCC_BDCR`` (the `Rcc` refuses a
    register outside its VSW domain with ValueError at construction).
    """
    regs = ctx.node.registers
    bdcr = None if regs is None else next(
        (r for r in regs.registers if r.name == 'RCC_BDCR'), None)
    if bdcr is None:
        raise SchemaError('RCC: no RCC_BDCR in the SVD block',
                          at=f'{ctx.node.id}.RCC_BDCR')
    return {'preset': f'{bdcr.offset:x}:{ctx.config["bdcr"]:x}'}


def boot_handoff(m, construction, image, *, stub_blob=None,
                 stub_path=None, context=None):
    """
    Apply the mask-ROM handoff to a built STM32MP157 machine (D74 2(a'),
    G2; module doc): parse the STM32 v1 ``image`` (bytes or path), load
    the rewritten ROM stub at 0 with CPU0's entry patched, load the
    image at ``load_address - sizeof(header)`` and write the
    BootAPIContext at 0x2FFC0000, all through the ``secure`` view.
    `stub_blob` or `stub_path` supplies the generated stub; by default
    it is found next to the extension.  ``context`` is the packed
    160-byte BootAPIContext (`pyqemu.machines.stm32mp1_boot.
    boot_api_context`; a board passes its own, e.g. the DK2's SD/SDMMC1
    ``BOOT_CONTEXT``); None is the SoC default (eMMC, instance 2).
    Returns the parsed `Stm32Image`; the errors of `handoff_boot`.
    """
    return handoff_boot(m, construction, image, stub_blob=stub_blob,
                        stub_path=stub_path, view_id='secure',
                        context=context)


#: the image format of `Stm32Mp15MaskRom` (an STM32 image header v1)
MASK_ROM_FORMAT = 'stm32-v1'


class Stm32Mp15MaskRom(MaskRomLoader):
    """
    The STM32MP15 SoC loader of a board's `pyqemu.firmware.MaskRomTarget`
    (D87 D6, U460; module doc): `handoff` is `boot_handoff` of the
    image bytes into ``construction`` of ``m`` with the board's
    ``context`` (None: the SoC default) and the stub of ``stub_blob``,
    ``stub_path`` or `pyqemu.machines.stm32mp1_boot.default_stub_path`
    (read at the handoff, so a board without the built stub can still
    be constructed).  Its ranges are the stub at `ROM_STUB_ADDRESS`, the
    BootAPIContext and the image (header and payload); its entry is the
    image entry point.  Holds the machine's wrappers only.

    Use it in the construction hook (D87 D5(b), D89, ``qemu:U472``): the
    stub, image and context are secure-view ROM blobs
    (`pyqemu.board.Machine.load_data`) written at machine-ready and
    again at every system reset, so a guest reset (RCC ``MPSYSRST``)
    restarts the chain from fresh firmware; a load after the hook is
    refused by `pyqemu.board.Machine.load_data`.

    The adapter lives here, in the SoC file, with `boot_handoff`.  The
    SoC-independent pieces stay in the pure-Python
    `pyqemu.machines.stm32mp1_boot`: the STM32 v1 parser, the stub
    patch, the BootAPIContext packing and the stub lookup.  That module
    does not import `pyqemu.firmware`, and the SoC file owns the
    ``secure`` view choice.
    """

    formats = (MASK_ROM_FORMAT,)

    def __init__(self, m, construction, *, context=None, stub_blob=None,
                 stub_path=None):
        if context is not None and \
                not isinstance(context, (bytes, bytearray, memoryview)):
            raise TypeError('context must be bytes-like or None')
        self._m = m
        self._construction = construction
        self._context = None if context is None else bytes(context)
        self._stub_blob = None if stub_blob is None else bytes(stub_blob)
        self._stub_path = stub_path

    @property
    def context(self):
        """The BootAPIContext bytes the board passes (None: default)."""
        return self._context

    def handoff(self, data, *, format, path):
        # pylint: disable=redefined-builtin,unused-argument
        """`boot_handoff` of the STM32 v1 image ``data``; ValueError
        (before any write) for an image or stub it refuses."""
        if format not in self.formats:
            raise ValueError(f'the STM32MP15 mask ROM takes '
                             f'{MASK_ROM_FORMAT} images, not {format!r}')
        stub = self._stub_blob
        if stub is None:
            stub = load_stub_blob(self._stub_path)
        img = boot_handoff(self._m, self._construction, data,
                           stub_blob=stub, context=self._context)
        ranges = ((ROM_STUB_ADDRESS, ROM_STUB_ADDRESS + len(stub)),
                  (BOOT_API_CONTEXT_ADDR,
                   BOOT_API_CONTEXT_ADDR + BOOT_API_CONTEXT_SIZE),
                  (img.load_base, img.load_base + len(img.image)))
        return MaskRomHandoff(MASK_ROM_FORMAT, ranges,
                              img.image_entry_point)
