#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# A runnable example of the high-level pyqemu API (U20): create a
# pyqemu-board machine, attach devices, wire MMIO/IRQ/clock, reset it,
# inspect state and tear it down.  The API and its lifetime rules are in
# .agents/knowledge/patterns/high-level-api.md; the usage guide with
# this example's recorded output is
# .agents/knowledge/workflows/high-level-api.md.
#
# The script needs a build tree with the arm-softmmu Python extension
# and the source checkout on PYTHONPATH; see the usage guide for the
# exact command.  It is an example, not a test: the pytest gate is
# tests/pyqemu/test_highlevel.py.

import json
import sys

from pyqemu.board import Device, Machine

TARGET = sys.argv[1] if len(sys.argv) > 1 else 'arm'
CPU_TYPE = 'cortex-a15-arm-cpu'
TIMER_BASE = 0x4000_0000
UART_BASE = 0x4000_1000
SYSCLK_HZ = 25_000_000


def build(m):
    """Run inside the construction hook, before machine-ready."""
    m.add_cpu(CPU_TYPE)
    m.add_ram('sram', 0, 0x10_0000)

    # One source clock drives both devices' input clocks.
    clk = m.clock('sysclk', SYSCLK_HZ)

    # A timer with an MMIO window and one IRQ output.
    timer = Device('cmsdk-apb-timer')
    timer.clock_in('pclk').connect(clk)
    m.attach(timer, name='timer0')
    timer.mmio[0].map(TIMER_BASE)

    # Collect the timer's IRQ on an or-irq input line.
    intc = Device('or-irq', **{'num-lines': 2})
    m.attach(intc, name='intc')
    timer.irq_out[0].connect(intc.gpio_in(0))

    # A PL011 with its own clock and MMIO window.
    uart = Device('pl011', **{'migrate-clk': False})
    uart.clock_in('clk').connect(clk)
    m.attach(uart, name='uart0')
    uart.mmio[0].map(UART_BASE)


def main():
    state = {}
    # The context manager closes the machine (qemu_cleanup()) at exit.
    with Machine.local(TARGET, build) as m:
        state['machine'] = [m.path, m.phase]
        cpu = m.cpus[0]
        state['cpu'] = [cpu.path, cpu.pc]

        devices = {d.path: d for d in m.sysbus.devices}
        timer = devices['/machine/timer0']
        uart = devices['/machine/uart0']
        state['sysbus'] = sorted(devices)

        # The timer's PID0 register is a fixed identification value; the
        # PL011's IBRD is cleared by a reset.
        state['timer_pid0'] = m.memory.read(TIMER_BASE + 0xfe0, 4).hex()
        state['uart_pid0'] = m.memory.read(UART_BASE + 0xfe0, 4).hex()
        state['clock_hz'] = timer.clock_in('pclk').hz
        m.memory.write(UART_BASE + 0x24, b'\x05\x00\x00\x00')
        state['uart_ibrd'] = m.memory.read(UART_BASE + 0x24, 4).hex()

        # Reset the whole machine while it is stopped; the CPU PC and
        # the device registers return to their reset values.
        m.reset()
        state['pc_after_reset'] = cpu.pc
        state['uart_ibrd_after_reset'] = m.memory.read(
            UART_BASE + 0x24, 4).hex()

    state['closed_phase'] = m.phase
    print(json.dumps(state, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
