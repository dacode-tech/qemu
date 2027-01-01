# SPDX-License-Identifier: GPL-2.0-or-later
#
# Build callables for tests/pyqemu/test_link_netdev_child.py (U494, D92
# Q8 T2): a pyqemu child whose STM32MP1 Ethernet NIC (stm32mp1-eth, the
# U491 C model) is on the E3 x-pyqemu-link netdev (D51-D56).
#
# - nic: one Cortex-A15, RAM at 0 with the NIC_DRIVER program, the NIC
#   at ETH_BASE (its DMA on the system memory, hclk a fixed 266.5 MHz
#   clock, its IRQ unwired: the guest polls), and the netdev "n0" of
#   kind x-pyqemu-link on a Unix socket server chardev "ethlink" at
#   ``path`` (the coordinator in the test process connects to it).  The
#   frames to send are put in RAM with their TX descriptors, one RX
#   descriptor per frame plus one for the first frame received (the
#   "go", `GO_STEP`), and the driver's step table.
# - dk2: the STM32MP157C-DK2 board (pyqemu.machines.stm32mp157c_dk2
#   construct) with its NIC on the same chardev and netdev kind: the
#   board's ``eth=`` with chardev= naming a chardev this hook makes
#   first (no guest traffic: the binding and the session only).
#
# It imports pyqemu.board (pure Python) and never an extension itself.
# The A32 program was assembled with llvm-mc -triple=armv7a
# -mcpu=cortex-a15 and linked with ld.lld at 0; the listing is next to
# it.

import struct

CPU_TYPE = 'cortex-a15-arm-cpu'
PSCI_CONDUIT_HVC = 2
ETH_BASE = 0x5800_A000
#: the chardev and netdev ids of the child
CHARDEV = 'ethlink'
NETDEV = 'n0'
#: the NIC's MAC (a locally administered 52:54:00 address)
MAC = '52:54:00:d2:00:11'
RAM_SIZE = 0x1_0000
TABLE = 0x400
TX_RING = 0x1000
RX_RING = 0x1100
TX_BUF = 0x2000
RX_BUF = 0x4000
BUF_SLOT = 0x800
RING_LEN = 4
#: the driver stores DONE here when its table ends, and the address of
#: the next table entry at RESULT + 4 after each step
RESULT = 0x8000
DONE = 0x600dd00e

# NIC_DRIVER: a table interpreter.  r4 = TABLE; each entry is four words
# (op, addr, value, mask): op 1 stores value at addr; op 2 waits until
# (word at addr) & value is 0; op 3 polls an MDIO read: stores value at
# addr (MDIOAR), waits for its GB bit (bit 0) to clear, and repeats
# until (word at addr + 4, MDIODR) & mask is non-zero; any other op
# stores DONE at RESULT and halts ("wfi; b").  After each step the
# address of the next entry is stored at RESULT + 4.  Listing:
#   _start: movw r4, #0x400
#   loop:   ldm r4!, {r0-r3}; cmp r0, #1; beq op_write; cmp r0, #2
#           beq op_wait0; cmp r0, #3; beq op_mdio
#           movw r1, #0x8000; movw r2, #0xd00e; movt r2, #0x600d
#           str r2, [r1]
#   spin:   wfi; b spin
#   op_write: str r2, [r1]; b next
#   op_wait0: ldr r5, [r1]; tst r5, r2; bne op_wait0; b next
#   op_mdio:  str r2, [r1]
#   gb:       ldr r5, [r1]; tst r5, #1; bne gb
#             ldr r5, [r1, #4]; tst r5, r3; beq op_mdio
#   next:   movw r1, #0x8004; str r4, [r1]; b loop
NIC_DRIVER = struct.pack(
    '<30I',
    0xe3004400, 0xe8b4000f, 0xe3500001, 0x0a000009,     # 0x00
    0xe3500002, 0x0a000009, 0xe3500003, 0x0a00000b,     # 0x10
    0xe3081000, 0xe30d200e, 0xe346200d, 0xe5812000,     # 0x20
    0xe320f003, 0xeafffffd,                             # 0x30 spin
    0xe5812000, 0xea00000a,                             # 0x38 op_write
    0xe5915000, 0xe1150002, 0x1afffffc, 0xea000006,     # 0x40 op_wait0
    0xe5812000, 0xe5915000, 0xe3150001, 0x1afffffc,     # 0x50 op_mdio
    0xe5915004, 0xe1150003, 0x0afffff8,
    0xe3081004, 0xe5814000, 0xeaffffe2)                 # 0x6c next

OP_WRITE, OP_WAIT0, OP_MDIO, OP_END = 1, 2, 3, 0

# DWC EQoS registers (tests/qtest/stm32-eth-test.c)
MACCR = 0x000
MACCR_RE = 1 << 0
MACCR_TE = 1 << 1
MACCR_ACS = 1 << 20
MACCR_CST = 1 << 21
MACRXQC0R = 0x0a0
MDIOAR = 0x200
MACA0HR = 0x300
MACA0LR = 0x304
DMAMR = 0x1000
C0TXCR = 0x1104
C0RXCR = 0x1108
C0TXDLAR = 0x1114
C0RXDLAR = 0x111c
C0TXDTPR = 0x1120
C0RXDTPR = 0x1128
C0TXRLR = 0x112c
C0RXRLR = 0x1130
ST = 1 << 0
RBSZ = 1536
OWN = 1 << 31
FD = 1 << 29
LD = 1 << 28
RDES3_IOC = 1 << 30
RDES3_BUF1V = 1 << 24
# an MDIO read of the PHY (address 0) BMSR (register 1); BMSR bit 2 is
# the link status.  On an x-pyqemu-link netdev the PHY link is down
# until the session is up (D94: the netdev starts link-down, the NIC
# realizes link-down, and WELCOME brings the netdev link up through
# net_client_set_link), so the guest stays in this poll until the
# coordinator attaches
MDIO_READ_BMSR = (0 << 21) | (1 << 16) | (3 << 2) | 1
BMSR_LINK = 1 << 2
#: the index of the PHY link poll in `driver_table`; the driver does
#: not leave it while the netdev is link-down
LINK_STEP = 14
#: the index of the wait for the first received frame in
#: `driver_table`.  The guest does not send before it: the netdev drops
#: a frame sent while its session is not up, so the stub sends GO once
#: the session is up and the guest waits for it before sending
GO_STEP = 16


def mac_bytes(mac):
    """``'52:54:...'`` as 6 bytes."""
    return bytes(int(x, 16) for x in mac.split(':'))


def driver_table(nframes, mac=MAC):
    """
    The NIC_DRIVER steps for ``nframes`` frames (TX descriptor i and RX
    descriptors 0 to ``nframes`` prepared by `nic`): software reset; the
    rings, the MAC address, RXQ0 enabled, TX and RX DMA started, the
    MAC on (FCS stripped); wait for the PHY link; make the RX
    descriptors available and wait for a first frame in RX descriptor 0
    (the "go": the link session is up, see `GO_STEP`); then for each
    frame send it (TX tail), wait for its TX descriptor and for RX
    descriptor i + 1 (one frame received per frame sent); end.
    """
    if not 1 <= nframes < RING_LEN - 1:
        raise ValueError(f'{nframes} frames (1 to {RING_LEN - 2})')
    b = mac_bytes(mac)

    def w(reg, value):
        return (OP_WRITE, ETH_BASE + reg, value, 0)
    steps = [
        w(DMAMR, 1), (OP_WAIT0, ETH_BASE + DMAMR, 1, 0),
        w(C0TXRLR, RING_LEN - 1), w(C0RXRLR, RING_LEN - 1),
        w(C0TXDLAR, TX_RING), w(C0RXDLAR, RX_RING),
        w(C0TXDTPR, TX_RING), w(C0RXDTPR, RX_RING),
        w(MACA0HR, b[4] | b[5] << 8),
        w(MACA0LR, int.from_bytes(b[:4], 'little')),
        w(MACRXQC0R, 2), w(C0TXCR, ST), w(C0RXCR, RBSZ << 1 | ST),
        w(MACCR, MACCR_CST | MACCR_ACS | MACCR_TE | MACCR_RE),
        (OP_MDIO, ETH_BASE + MDIOAR, MDIO_READ_BMSR, BMSR_LINK),
        w(C0RXDTPR, RX_RING + 16 * (nframes + 1)),
        (OP_WAIT0, RX_RING + 12, OWN, 0),
    ]
    assert steps[LINK_STEP][0] == OP_MDIO
    assert steps[GO_STEP][0] == OP_WAIT0
    for i in range(nframes):
        steps += [w(C0TXDTPR, TX_RING + 16 * (i + 1)),
                  (OP_WAIT0, TX_RING + 16 * i + 12, OWN, 0),
                  (OP_WAIT0, RX_RING + 16 * (i + 1) + 12, OWN, 0)]
    steps.append((OP_END, 0, 0, 0))
    return b''.join(struct.pack('<4I', *s) for s in steps)


def _cpu(m):
    return m.add_cpu(CPU_TYPE, **{'psci-conduit': PSCI_CONDUIT_HVC})


def link_netdev(m, path, peer_id, heartbeat_ms=200, port=None):
    """The chardev CHARDEV (a Unix socket server at ``path``, which
    must be in a directory only this user can enter) and the
    x-pyqemu-link netdev NETDEV on it."""
    chardev = m.add_chardev(CHARDEV, 'socket', path=path)
    opts = {'chardev': chardev.name, 'peer-id': peer_id, 'auth': 'none',
            'heartbeat-ms': heartbeat_ms}
    if port is not None:
        opts['port'] = port
    return m.add_netdev(NETDEV, 'x-pyqemu-link', **opts)


def nic(m, path, frames, peer_id='nic', mac=MAC, heartbeat_ms=200):
    """
    The NIC test machine: ``frames`` a list of hex strings (JSON
    build_args), sent once a first frame was received, each answered by
    one received frame.
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Device
    data = [bytes.fromhex(f) for f in frames]
    _cpu(m)
    m.add_ram('sram', 0, RAM_SIZE)
    m.memory.write(0, NIC_DRIVER)
    m.memory.write(TABLE, driver_table(len(data), mac))
    for i, frame in enumerate(data):
        if not 0 < len(frame) <= BUF_SLOT:
            raise ValueError(f'frame {i}: {len(frame)} bytes')
        buf = TX_BUF + i * BUF_SLOT
        m.memory.write(buf, frame)
        m.memory.write(TX_RING + 16 * i, struct.pack(
            '<4I', buf, 0, len(frame), OWN | FD | LD))
    for i in range(len(data) + 1):
        m.memory.write(RX_RING + 16 * i, struct.pack(
            '<4I', RX_BUF + i * BUF_SLOT, 0, 0,
            OWN | RDES3_IOC | RDES3_BUF1V))
    nd = link_netdev(m, path, peer_id, heartbeat_ms)
    dev = Device('stm32mp1-eth', netdev=nd, mac=mac,
                 **{'dma-memory': m.memory})
    dev.clock_in('hclk').connect(m.clock('eth_hclk', 266_500_000))
    m.attach(dev, name='eth')
    dev.mmio[0].map(ETH_BASE)


def dk2(m, path, svd_local=None, peer_id='dk2', mac='52:54:00:d2:00:12',
        heartbeat_ms=200):
    """The DK2 board with its NIC on an x-pyqemu-link netdev: the
    chardev is made first, then ``construct(eth=...)`` names it.  The
    pinned ST SVD comes from the user input cache, or from
    ``svd_local`` (a local copy, as PYQEMU_STM32MP157_SVD gives it)."""
    # pylint: disable=import-outside-toplevel
    from pyqemu.machines import stm32mp157c_dk2 as board
    svd = board.load_svd(local=svd_local)
    chardev = m.add_chardev(CHARDEV, 'socket', path=path)
    eth = {'kind': 'x-pyqemu-link', 'chardev': chardev.name,
           'peer-id': peer_id, 'auth': 'none',
           'heartbeat-ms': heartbeat_ms, 'mac': mac}
    board.construct(m, svd=svd, eth=eth)
