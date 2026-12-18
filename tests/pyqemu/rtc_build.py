# SPDX-License-Identifier: GPL-2.0-or-later
#
# Build callables for tests/pyqemu/test_rtc.py (U48).  They run inside
# the pyqemu-board construction hook of a child process: the in-process
# children import this module directly, and Machine.spawn imports it by
# its "rtc_build:<function>" reference.  It never imports an extension
# itself.

import struct

CPU_TYPE = 'cortex-a15-arm-cpu'
# A PL031 on the system bus; RTCDR (offset 0) reads the RTC in seconds
# from the Unix epoch, computed from QEMU's rtc_clock and -rtc base=
# (hw/rtc/pl031.c).
RTC_BASE = 0x4000_2000


def pl031(m):
    """One CPU idling at "b ." in RAM at 0, and a PL031 at RTC_BASE."""
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Device
    m.add_cpu(CPU_TYPE)
    m.add_ram('sram', 0, 0x100000)
    m.memory.write(0, struct.pack('<I', 0xeafffffe))
    rtc = Device('pl031')
    m.attach(rtc, name='rtc0')
    rtc.mmio[0].map(RTC_BASE)
