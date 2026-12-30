# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines.stm32mp15_etzpc: the STM32MP15x ETZPC securable
peripheral table (E11 W4, ``qemu:U380``; D65, G6, G11).

The ETZPC (``hw/misc/stm32mp1_etzpc.c``, ``stm32mp1-etzpc``) holds a
two-bit DECPROT field per securable peripheral index 0..95 and drives,
per index n, the GPIO lines ``deny-secure[n]``, ``deny-nonsecure-read[n]``
and ``deny-nonsecure-write[n]``; which peripheral an index protects is
SoC wiring, recorded here.

Provenance: the index of each peripheral is the RM0436 ETZPC DECPROT
assignment (RM0436 section 15.6, Table 94), as also published by ST in
the public firmware headers, checked against both:

- OP-TEE OS, ``core/include/dt-bindings/firewall/stm32mp15-etzpc.h``:
  the 80 assigned ids of `DECPROT`, the reserved ones marked;
- Trusted Firmware-A, ``plat/st/stm32mp1/stm32mp1_def.h``
  (``STM32MP1_ETZPC_<NAME>_ID``, ``STM32MP1_ETZPC_TZMA_ROM`` 0 and
  ``STM32MP1_ETZPC_TZMA_SYSRAM`` 1): the same ids where it has them.

Index 6 is reserved (D90, ``qemu:U472``): RM0436 Table 94 assigns it to
no peripheral, and RM0436 Table 87 and section 13.3.16 make GPIOZ a
TrustZone-aware peripheral with pin-level security of its own
(``GPIOZ_SECCFGR`` at ``0x54004030``, modelled by the C
``stm32mp1-gpio``, ``secure-pins``).  The OP-TEE header's
``STM32MP1_ETZPC_GPIOZ_ID`` 6 contradicts the manual (the pinned OP-TEE
``st,decprot`` list does not use it, and mainline TF-A has no such id),
so GPIOZ has no DECPROT index here; an earlier table took it from that
header and gated GPIOZ behind DECPROT 6, which made a non-secure Linux
read of GPIOZ an external abort.

Only the numbers (facts about the hardware) are used; no code is
copied.  `DECPROT` uses those firmware names; `SVD_NAME` maps the ones
whose ST SVD (``stm32mp157-svd``) peripheral name differs, and
`SVD_GROUP` the ones the ST SVD splits into several peripheral blocks
(TT_FDCAN, ADC, ETH); `svd_names` gives the SVD blocks of any name.
Six names are on-chip memories, not SVD peripherals (BKPSRAM,
SRAM1..4, RETRAM).

TT_FDCAN (`0x4400E000`) spans the three SVD blocks FDCAN1
(`0x4400E000`), FDCAN2 (`0x4400F000`) and CCU (`0x44010000`, the FDCAN
clock calibration unit, `FCCAN_CCU_*`).  The FDCAN message RAM
(``0x44011000``+``0x2800``, shared by FDCAN1 and FDCAN2; source: the
pinned catalogue DTB member ``stm32mp157c-dk2.dtb``, its two
``bosch,m_can`` nodes' shared message RAM base, boundary and
``bosch,mram-cfg`` offsets ``0x0``/``0x1400``) is not in the ST SVD, so
it has no SVD block here: the DK2 machine models it as a memory node
behind the same TT_FDCAN gate (``GATE_MEMORY`` of
`pyqemu.machines.stm32mp157c_dk2`, ``qemu:U402``), whose window is then
``0x4400E000``+``0x6000``.

Reset: DECPROT0 resets to 0 (every index 0..15 secure read/write,
``0b00``) and DECPROT1..5 to all ones (``0b11``, non-secure), so the
peripherals secure at reset are those of the assigned indices 0..12
(6 and 13..15 are reserved), `RESET_SECURE`; the secure firmware
reprograms any index later, so a machine gates every one of them
(``qemu:U383``).

TAMP, BSEC and GPIOZ have no DECPROT index: they are TrustZone-aware
peripherals whose secure access rules are their own
registers (TAMP ``TAMP_SMCR`` and its backup-register zones; the BSEC
OTP/shadow rules; GPIOZ ``SECCFGR``, D90), modelled by those
peripherals (``qemu:U373``, user decision 2026-12-25), so the ETZPC
does not gate them.  The ROM
and the SYSRAM are the TZMA0 and TZMA1 memories, not DECPROT indices.

Pure data: every table is a tuple or a read-only mapping, so the
module has no module level mutable state (D1).
"""

import types

__all__ = ('NUM_PER', 'DECPROT', 'SVD_NAME', 'SVD_GROUP', 'RESET_SECURE',
           'TZMA_ROM', 'TZMA_SYSRAM', 'index_of', 'reset_secure',
           'svd_name', 'svd_names')

#: the number of DECPROT indices of the STM32MP15x ETZPC
NUM_PER = 96

#: the TZMA ids: TZMA0 is the ROM, TZMA1 the SYSRAM
TZMA_ROM = 0
TZMA_SYSRAM = 1

#: (index, firmware name): every assigned DECPROT index (others reserved,
#: 6 included: RM0436 Table 94, D90)
DECPROT = (
    (0, 'STGENC'), (1, 'BKPSRAM'), (2, 'IWDG1'), (3, 'USART1'),
    (4, 'SPI6'), (5, 'I2C4'), (7, 'RNG1'), (8, 'HASH1'),
    (9, 'CRYP1'), (10, 'DDRCTRL'), (11, 'DDRPHYC'), (12, 'I2C6'),
    (16, 'TIM2'), (17, 'TIM3'), (18, 'TIM4'), (19, 'TIM5'), (20, 'TIM6'),
    (21, 'TIM7'), (22, 'TIM12'), (23, 'TIM13'), (24, 'TIM14'),
    (25, 'LPTIM1'), (26, 'WWDG1'), (27, 'SPI2'), (28, 'SPI3'),
    (29, 'SPDIFRX'), (30, 'USART2'), (31, 'USART3'), (32, 'UART4'),
    (33, 'UART5'), (34, 'I2C1'), (35, 'I2C2'), (36, 'I2C3'), (37, 'I2C5'),
    (38, 'CEC'), (39, 'DAC'), (40, 'UART7'), (41, 'UART8'), (44, 'MDIOS'),
    (48, 'TIM1'), (49, 'TIM8'), (51, 'USART6'), (52, 'SPI1'), (53, 'SPI4'),
    (54, 'TIM15'), (55, 'TIM16'), (56, 'TIM17'), (57, 'SPI5'),
    (58, 'SAI1'), (59, 'SAI2'), (60, 'SAI3'), (61, 'DFSDM'),
    (62, 'TT_FDCAN'), (64, 'LPTIM2'), (65, 'LPTIM3'), (66, 'LPTIM4'),
    (67, 'LPTIM5'), (68, 'SAI4'), (69, 'VREFBUF'), (70, 'DCMI'),
    (71, 'CRC2'), (72, 'ADC'), (73, 'HASH2'), (74, 'RNG2'), (75, 'CRYP2'),
    (80, 'SRAM1'), (81, 'SRAM2'), (82, 'SRAM3'), (83, 'SRAM4'),
    (84, 'RETRAM'), (85, 'OTG'), (86, 'SDMMC3'), (87, 'DLYBSD3'),
    (88, 'DMA1'), (89, 'DMA2'), (90, 'DMAMUX'), (91, 'FMC'), (92, 'QSPI'),
    (93, 'DLYBQ'), (94, 'ETH'),
)

#: firmware name -> ST SVD peripheral name, where they differ and the
#: SVD has one block for the peripheral (TT_FDCAN, ADC and ETH span
#: several SVD blocks: `SVD_GROUP`)
SVD_NAME = types.MappingProxyType({
    'UART4': 'USART4', 'UART5': 'USART5', 'UART7': 'USART7',
    'UART8': 'USART8', 'CEC': 'HDMI_CEC', 'DAC': 'DAC1',
    'DFSDM': 'DFSDM1', 'DMAMUX': 'DMAMUX1', 'QSPI': 'QUADSPI',
    'DLYBQ': 'DLYBQS',
})

#: firmware name -> the ST SVD peripheral blocks of one DECPROT index
#: (RM0436 memory map): the FDCAN block (FDCAN1 at 0x4400E000, FDCAN2
#: at 0x4400F000 and the FDCAN CCU at 0x44010000; the message RAM at
#: 0x44011000 is not in the SVD: a DK2 memory node behind the same
#: gate, qemu:U402), ADC1/ADC2 and their common registers, and the
#: Ethernet MAC/MTL/DMA
SVD_GROUP = types.MappingProxyType({
    'TT_FDCAN': ('FDCAN1', 'FDCAN2', 'CCU'),
    'ADC': ('ADC', 'ADC2', 'ADC_common'),
    'ETH': ('ETH_MAC_MMC', 'ETH_MTL', 'ETH_DMA'),
})

#: the DECPROT register reset values: DECPROT0 0, the others all ones
_DECPROT_RESET = (0x0000_0000,) + (0xffff_ffff,) * 5


def _reset_field(n: int) -> int:
    return _DECPROT_RESET[n // 16] >> (2 * (n % 16)) & 3


#: (index, firmware name) of the peripherals not non-secure (0b11) at
#: reset: the assigned indices 0..12, 6 reserved (every index of
#: `DECPROT` is gated, U383)
RESET_SECURE = tuple((n, name) for n, name in DECPROT if _reset_field(n) != 3)


def index_of(name: str) -> int:
    """The DECPROT index of firmware name ``name``; KeyError if none."""
    for n, x in DECPROT:
        if x == name:
            return n
    raise KeyError(name)


def reset_secure(n: int) -> bool:
    """Whether DECPROT index ``n`` is secure (not ``0b11``) at reset."""
    if not 0 <= n < NUM_PER:
        raise ValueError(f'DECPROT index {n} is not in 0..{NUM_PER - 1}')
    return _reset_field(n) != 3


def svd_name(name: str) -> str:
    """
    The ST SVD peripheral name of firmware name ``name``, a name of one
    SVD block (`svd_names` for the `SVD_GROUP` ones).
    """
    return SVD_NAME.get(name, name)


def svd_names(name: str) -> tuple:
    """The ST SVD peripheral blocks of firmware name ``name``."""
    return SVD_GROUP.get(name, (SVD_NAME.get(name, name),))
