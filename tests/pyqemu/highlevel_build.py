# SPDX-License-Identifier: GPL-2.0-or-later
#
# Build callables for tests/pyqemu/test_highlevel.py (U17).  They run
# inside the pyqemu-board construction hook of a child process: the
# in-process children import this module directly, and Machine.spawn
# imports it by its "highlevel_build:<function>" reference.  It never
# imports an extension itself.

import os
import struct

# An A-profile Arm program at address 0: r0 = PSCI SYSTEM_OFF
# (0x84000008), "hvc #0", then "b .".  With the CPU's psci-conduit set
# to HVC, QEMU handles the call and requests a guest shutdown.
SYSTEM_OFF = struct.pack('<4I', 0xe3000008, 0xe3480400, 0xe1400070,
                         0xeafffffe)

CPU_TYPE = 'cortex-a15-arm-cpu'
PSCI_CONDUIT_HVC = 2


def cpu_and_ram(m, cpu_type=CPU_TYPE, ram_base=0, ram_size=0x100000,
                psci=False):
    """One CPU and one RAM region."""
    props = {'psci-conduit': PSCI_CONDUIT_HVC} if psci else {}
    m.add_cpu(cpu_type, **props)
    m.add_ram('sram', ram_base, ram_size)


def system_off(m):
    """cpu_and_ram() whose RAM holds the SYSTEM_OFF program."""
    cpu_and_ram(m, psci=True)
    m.memory.write(0, SYSTEM_OFF)


def failing(m, message='build failed'):
    """Add a CPU, then raise ValueError."""
    m.add_cpu(CPU_TYPE)
    raise ValueError(message)


def spin(m):
    """cpu_and_ram() whose RAM holds "b ." at 0: the guest idles."""
    cpu_and_ram(m)
    m.memory.write(0, struct.pack('<I', 0xeafffffe))


def caught_cpu_failure(m):
    """
    A CPU whose realize fails (an A15 with Neon but without VFP-D32), the
    QEMUError caught, then a good CPU and RAM: D26 makes the construction
    fail anyway.
    """
    try:
        m.add_cpu(CPU_TYPE, neon=False)
    except Exception:  # pylint: disable=broad-except
        pass
    cpu_and_ram(m)


# U18: a CMSDK APB timer clocked by a machine clock, its IRQ into an
# or-irq, and a PL011, all on the system bus
TIMER_BASE = 0x4000_0000
UART_BASE = 0x4000_1000
SYSCLK_HZ = 25_000_000


def devices(m):
    """cpu_and_ram() plus a clocked timer, an or-irq and a PL011."""
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Device
    cpu_and_ram(m)
    clk = m.clock('sysclk', SYSCLK_HZ)
    timer = Device('cmsdk-apb-timer')
    timer.clock_in('pclk').connect(clk)
    m.attach(timer, name='timer0')
    timer.mmio[0].map(TIMER_BASE)
    intc = Device('or-irq', **{'num-lines': 2})
    m.attach(intc, name='intc')
    timer.irq_out[0].connect(intc.gpio_in(0))
    uart = Device('pl011', **{'migrate-clk': False})
    uart.clock_in('clk').connect(clk)
    m.attach(uart, name='uart0')
    uart.mmio[0].map(UART_BASE)
    return clk, timer, intc, uart


# U121: a guest program that sets a RAM flag and the PL011 IBRD once,
# then idles.  A system reset clears IBRD but not RAM; the guest sees
# the flag on the next boot and leaves IBRD at its reset value, so the
# coordinator can observe the reset through QMP.  Assembled from:
#   movw r1, #0; movt r1, #0x0008   @ r1 = RESET_FLAG
#   ldr r0, [r1]; cmp r0, #1; beq loop
#   movw r0, #1; str r0, [r1]       @ flag = 1
#   movw r1, #0x1024; movt r1, #0x4000  @ PL011 IBRD
#   movw r0, #5; str r0, [r1]; loop: b loop
RESET_FLAG = 0x0008_0000
RESET_PROBE_PROGRAM = struct.pack(
    '<12I',
    0xE3001000,  # movw r1, #0
    0xE3401008,  # movt r1, #0x0008
    0xE5910000,  # ldr  r0, [r1]
    0xE3500001,  # cmp  r0, #1
    0x0A000005,  # beq  loop
    0xE3000001,  # movw r0, #1
    0xE5810000,  # str  r0, [r1]
    0xE3011024,  # movw r1, #0x1024
    0xE3441000,  # movt r1, #0x4000
    0xE3000005,  # movw r0, #5
    0xE5810000,  # str  r0, [r1]
    0xEAFFFFFE,  # loop: b loop
)


def reset_probe(m):
    """devices() whose guest sets the PL011 IBRD exactly once."""
    devices(m)
    m.memory.write(0, RESET_PROBE_PROGRAM)


def exit_before_report(m):
    """Exit the child before its ready report (the report-EOF path)."""
    os._exit(0)


def failed_attach(m):
    """devices(), then a timer without pclk whose attach fails (D26)."""
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Device
    devices(m)
    try:
        m.attach(Device('cmsdk-apb-timer'), name='timer1')
    except Exception:  # pylint: disable=broad-except
        pass
