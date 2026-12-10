# SPDX-License-Identifier: GPL-2.0-or-later
#
# Build callables for tests/pyqemu/test_highlevel.py (U17).  They run
# inside the pyqemu-board construction hook of a child process: the
# in-process children import this module directly, and Machine.spawn
# imports it by its "highlevel_build:<function>" reference.  It never
# imports an extension itself.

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
