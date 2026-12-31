# SPDX-License-Identifier: GPL-2.0-or-later
"""
A small hand-written STM32MP157-shaped SVD for the U368 tests.

It holds only the peripherals and registers the STM32MP157C-DK2
machine file names (RCC ready rules, D74 ready values, ready hooks)
plus a few plain blocks, at their RM0436 addresses, with the reset
values the tests check.  Written for these tests from the register
names and addresses alone; it is not derived from the ST SVD file.
`INTERRUPTS` gives I2C4 its two interrupts at their RM0436 positions
(I2C4 event 95, error 96), so the DK2's I2C4 controller (U461) is
wired over this SVD too; the Ethernet blocks (U492) have ETH1 61,
ETH1_WKUP 62 and ETH1_LPI 142, so the DK2's ETH node is too.
`svd()` returns it parsed with `pyqemu.svd.parse_svd`, pinned by its
own sha256.
"""

import hashlib

from pyqemu.svd import SvdImport, parse_svd

RO, RW = 'read-only', 'read-write'

# (name, base, size, [(register, offset, reset, access,
#                      [(field, lsb, width, access)])])
PERIPHERALS = (
    ('RCC', 0x5000_0000, 0x1000, [
        ('RCC_OCENSETR', 0x0C, 0x1, RW,
         [('HSION', 0, 1, RW), ('CSION', 4, 1, RW), ('HSEON', 8, 1, RW)]),
        ('RCC_OCENCLRR', 0x10, 0x1, RW,
         [('HSION', 0, 1, RW), ('CSION', 4, 1, RW), ('HSEON', 8, 1, RW)]),
        ('RCC_MPCKSELR', 0x20, 0x8000_0000, RW,
         [('MPUSRC', 0, 2, RW), ('MPUSRCRDY', 31, 1, RO)]),
        ('RCC_PLL1CR', 0x80, 0, RW, [('PLLON', 0, 1, RW),
                                     ('PLL1RDY', 1, 1, RO)]),
        ('RCC_PLL2CR', 0x94, 0, RW, [('PLLON', 0, 1, RW),
                                     ('PLL2RDY', 1, 1, RO)]),
        ('RCC_RTCDIVR', 0x44, 0, RW, [('RTCDIV', 0, 6, RW)]),
        ('RCC_BDCR', 0x140, 0x20, RW, [('LSEON', 0, 1, RW),
                                       ('LSERDY', 2, 1, RO),
                                       ('RTCSRC', 16, 2, RO),
                                       ('RTCCKEN', 20, 1, RW),
                                       ('VSWRST', 31, 1, RW)]),
        ('RCC_RDLSICR', 0x144, 0, RW, [('LSION', 0, 1, RW),
                                       ('LSIRDY', 1, 1, RO)]),
        ('RCC_BR_RSTSCLRR', 0x400, 0x15, RW, []),
        ('RCC_MP_RSTSSETR', 0x404, 0, RW, []),
        ('RCC_MP_RSTSCLRR', 0x408, 0, RW, []),
        ('RCC_OCRDYR', 0x808, 0, RO,
         [('HSIRDY', 0, 1, RO), ('HSIDIVRDY', 2, 1, RO),
          ('CSIRDY', 4, 1, RO), ('HSERDY', 8, 1, RO),
          ('MPUCKRDY', 23, 1, RO), ('AXICKRDY', 24, 1, RO)]),
        ('RCC_PLL3CR', 0x880, 0, RW, [('PLLON', 0, 1, RW),
                                      ('PLL3RDY', 1, 1, RO)]),
        ('RCC_PLL4CR', 0x894, 0, RW, [('PLLON', 0, 1, RW),
                                      ('PLL4RDY', 1, 1, RO)]),
        ('RCC_MP_APB1ENSETR', 0xA00, 0, RW, []),
        ('RCC_MP_APB1ENCLRR', 0xA04, 0, RW, []),
    ]),
    ('PWR', 0x5000_1000, 0x400, [
        ('PWR_CR2', 0x8, 0, RW, [('BREN', 0, 1, RW), ('RREN', 1, 1, RW),
                                 ('BRRDY', 16, 1, RO),
                                 ('RRRDY', 17, 1, RO)]),
        ('PWR_CR3', 0xC, 0x5000_0000, RW,
         [('USB33DEN', 24, 1, RW), ('USB33RDY', 26, 1, RO),
          ('REG18EN', 28, 1, RW), ('REG18RDY', 29, 1, RO),
          ('REG11EN', 30, 1, RW), ('REG11RDY', 31, 1, RO)]),
    ]),
    ('SYSCFG', 0x5002_0000, 0x400, [
        ('SYSCFG_CMPCR', 0x20, 0x87_0000, RW,
         [('SW_CTRL', 1, 1, RW), ('READY', 8, 1, RO)]),
    ]),
    ('DDRCTRL', 0x5A00_3000, 0x1000, [
        ('DDRCTRL_STAT', 0x4, 0, RO, [('OPERATING_MODE', 0, 3, RO)]),
        ('DDRCTRL_DBGCAM', 0x308, 0, RO, []),
        ('DDRCTRL_SWSTAT', 0x324, 0x1, RO, [('SW_DONE_ACK', 0, 1, RO)]),
    ]),
    ('DDRPHYC', 0x5A00_4000, 0x1000, [
        ('DDRPHYC_PGSR', 0xC, 0, RO, [('IDONE', 0, 1, RO)]),
        ('DDRPHYC_ZQ0SR0', 0x188, 0x14A, RO,
         [('ZCTRL', 0, 20, RO), ('ZERR', 30, 1, RO), ('ZDONE', 31, 1, RO)]),
    ]),
    ('TZC', 0x5C00_6000, 0x1000, [
        ('TZC_GATE_KEEPER', 0x8, 0, RW,
         [('OPENREQ', 0, 2, RW), ('OPENSTAT', 16, 2, RO)]),
    ]),
    ('BSEC', 0x5C00_5000, 0x1000, [('BSEC_OTP_CONFIG', 0x0, 0xE, RW, [])]),
    ('TAMP', 0x5C00_A000, 0x400, [
        ('TAMP_CR1', 0x0, 0xFFFF_0000, RW, []),
        ('TAMP_BKP4R', 0x110, 0, RW, [('BKP', 0, 32, RW)]),
        ('TAMP_BKP5R', 0x114, 0, RW, [('BKP', 0, 32, RW)]),
    ]),
    ('USART2', 0x4000_E000, 0x400, [('USART_CR1', 0x0, 0, RW, [])]),
    ('GICD', 0xA002_1000, 0x1000, [('GICD_CTLR', 0x0, 0, RW, [])]),
    # U492: the Ethernet MAC's three blocks (RM0436 memory map, the
    # DK2 DTB's ethernet@5800a000 reg 0x2000), which the SoC makes one
    # C stm32mp1-eth node behind the ETH gate (DECPROT 94)
    ('ETH_MAC_MMC', 0x5800_A000, 0xBD4,
     [('ETH_MACVR', 0x110, 0x4042, RO, [])]),
    ('ETH_MTL', 0x5800_AC00, 0x400, [('ETH_MTLOMR', 0x0, 0, RW, [])]),
    ('ETH_DMA', 0x5800_B000, 0x400, [('ETH_DMAMR', 0x0, 0, RW, [])]),
    # the peripherals the ETZPC makes secure at reset (U380), one plain
    # register each
    *((name, base, size, [(f'{name}_R0', 0x0, 0, RW, [])])
      for name, base, size in (
          ('USART1', 0x5C00_0000, 0x400), ('SPI6', 0x5C00_1000, 0x400),
          ('I2C4', 0x5C00_2000, 0x400), ('IWDG1', 0x5C00_3000, 0x400),
          ('STGENC', 0x5C00_8000, 0x1000), ('I2C6', 0x5C00_9000, 0x400),
          ('CRYP1', 0x5400_1000, 0x400), ('HASH1', 0x5400_2000, 0x400),
          ('RNG1', 0x5400_3000, 0x400), ('GPIOZ', 0x5400_4000, 0x400))),
)

#: peripheral name -> ((interrupt name, GIC SPI), ...)
INTERRUPTS = {'I2C4': (('I2C4_EVT', 95), ('I2C4_ERR', 96)),
              'ETH_MAC_MMC': (('ETH1', 61), ('ETH1_WKUP', 62),
                              ('ETH1_LPI', 142))}


def text() -> str:
    """The SVD document."""
    out = ['<?xml version="1.0"?>\n<device schemaVersion="1.1">'
           '<name>SYNTH_MP157</name><version>0</version>'
           '<addressUnitBits>8</addressUnitBits><width>32</width>'
           '<size>32</size><resetValue>0</resetValue>'
           '<resetMask>0xFFFFFFFF</resetMask><peripherals>']
    for name, base, size, regs in PERIPHERALS:
        out.append(f'<peripheral><name>{name}</name>'
                   f'<baseAddress>{base:#x}</baseAddress><addressBlock>'
                   f'<offset>0</offset><size>{size:#x}</size>'
                   '<usage>registers</usage></addressBlock><registers>')
        for rname, off, reset, access, fields in regs:
            out.append(f'<register><name>{rname}</name>'
                       f'<addressOffset>{off:#x}</addressOffset>'
                       f'<access>{access}</access>'
                       f'<resetValue>{reset:#x}</resetValue><fields>')
            for fname, lsb, width, faccess in fields:
                out.append(f'<field><name>{fname}</name>'
                           f'<bitOffset>{lsb}</bitOffset>'
                           f'<bitWidth>{width}</bitWidth>'
                           f'<access>{faccess}</access></field>')
            out.append('</fields></register>')
        out.append('</registers>')
        for iname, value in INTERRUPTS.get(name, ()):
            out.append(f'<interrupt><name>{iname}</name>'
                       f'<value>{value}</value></interrupt>')
        out.append('</peripheral>')
    out.append('</peripherals></device>\n')
    return ''.join(out)


def svd() -> SvdImport:
    """The synthetic SVD, parsed (little-endian supplied by the caller)."""
    data = text().encode()
    return parse_svd(data, source_id='synthetic-stm32mp157',
                     catalog_sha256=hashlib.sha256(data).hexdigest(),
                     origin='synthetic-stm32mp157.svd',
                     default_endian='little')
