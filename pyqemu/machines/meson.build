# SPDX-License-Identifier: GPL-2.0-or-later

# The STM32MP157C-DK2 mask-ROM stub (D74 2(a'), G2, U374): the in-tree
# A32 source is assembled to the flat blob the machine handoff loads at
# address 0.  llvm-mc and llvm-objcopy are enough for a bare-metal A32
# object (no C library or arm-none-eabi toolchain); both are optional,
# as dtc is for the DTS importer (D73): without them the blob target is
# absent and the machine tests that need it skip.  The generated blob
# is a build output and is never checked in.  The default build makes
# it whenever both tools are found (D87 D7(a), U460: the DK2 build()
# hook hands an STM32 image over through its 'rom' load target), and
# "meson compile pyqemu-stm32mp1-rom-stub" builds it alone; the machine
# handoff finds <build>/pyqemu/machines/stm32mp1_rom_stub.bin next to
# the extension.
pyqemu_llvm_mc = find_program('llvm-mc', required: false)
pyqemu_llvm_objcopy = find_program('llvm-objcopy', required: false)
have_stm32mp1_rom_stub = (pyqemu_llvm_mc.found() and
                          pyqemu_llvm_objcopy.found())
pyqemu_stm32mp1_rom_stub = disabler()
if have_stm32mp1_rom_stub
  pyqemu_stm32mp1_rom_stub_obj = custom_target(
    'stm32mp1-rom-stub-obj',
    input: files('stm32mp1_rom_stub.S'),
    output: 'stm32mp1_rom_stub.o',
    command: [pyqemu_llvm_mc, '-triple=armv7a-none-eabi',
              '-mcpu=cortex-a7', '-filetype=obj',
              '-o', '@OUTPUT@', '@INPUT@'],
    build_by_default: have_stm32mp1_rom_stub)
  pyqemu_stm32mp1_rom_stub = custom_target(
    'stm32mp1-rom-stub-bin',
    input: pyqemu_stm32mp1_rom_stub_obj,
    output: 'stm32mp1_rom_stub.bin',
    command: [pyqemu_llvm_objcopy, '-O', 'binary', '@INPUT@', '@OUTPUT@'],
    build_by_default: have_stm32mp1_rom_stub)
  alias_target('pyqemu-stm32mp1-rom-stub', pyqemu_stm32mp1_rom_stub)
endif

# The Cortex-M0 UART demo firmware (qemu:D95 C3, U506): the in-tree
# Thumb-1 source is assembled the same way, with the same two optional
# tools, to the flat image that pyqemu.machines.cortex_m0_demo loads at
# address 0 (and that the stock microbit board runs unchanged).  The
# default build makes it whenever both tools are found; "meson compile
# pyqemu-m0-uart-demo" builds it alone; the board finds
# <build>/pyqemu/machines/cortex_m0_uart_demo.bin next to the extension.
# Never checked in.
have_m0_uart_demo = have_stm32mp1_rom_stub
pyqemu_m0_uart_demo = disabler()
if have_m0_uart_demo
  pyqemu_m0_uart_demo_obj = custom_target(
    'm0-uart-demo-obj',
    input: files('cortex_m0_uart_demo.S'),
    output: 'cortex_m0_uart_demo.o',
    command: [pyqemu_llvm_mc, '-triple=thumbv6m-none-eabi',
              '-mcpu=cortex-m0', '-filetype=obj',
              '-o', '@OUTPUT@', '@INPUT@'],
    build_by_default: have_m0_uart_demo)
  pyqemu_m0_uart_demo = custom_target(
    'm0-uart-demo-bin',
    input: pyqemu_m0_uart_demo_obj,
    output: 'cortex_m0_uart_demo.bin',
    command: [pyqemu_llvm_objcopy, '-O', 'binary', '@INPUT@', '@OUTPUT@'],
    build_by_default: have_m0_uart_demo)
  alias_target('pyqemu-m0-uart-demo', pyqemu_m0_uart_demo)
endif

# The STM32MP157C-DK2 direct-boot T5 client of the M0 UART demo
# (qemu:D95 C8, U507; cortex-m0-uart-link.md section 8 T5): an A32
# bare-metal program that runs the demo's line protocol on the DK2's
# UART7 and reports on its UART4 console, assembled the same way with
# the same two optional tools to the flat image the test
# tests/pyqemu/test_stm32mp157c_m0uart.py hands the DK2 direct boot as
# its kernel.  The default build makes it whenever both tools are
# found; "meson compile pyqemu-m0uart-blob" builds it alone, as
# <build>/pyqemu/machines/stm32mp1_m0uart_blob.bin.  Never checked in.
have_m0uart_blob = have_stm32mp1_rom_stub
pyqemu_m0uart_blob = disabler()
if have_m0uart_blob
  pyqemu_m0uart_blob_obj = custom_target(
    'm0uart-blob-obj',
    input: files('stm32mp1_m0uart_blob.S'),
    output: 'stm32mp1_m0uart_blob.o',
    command: [pyqemu_llvm_mc, '-triple=armv7a-none-eabi',
              '-mcpu=cortex-a7', '-filetype=obj',
              '-o', '@OUTPUT@', '@INPUT@'],
    build_by_default: have_m0uart_blob)
  pyqemu_m0uart_blob = custom_target(
    'm0uart-blob-bin',
    input: pyqemu_m0uart_blob_obj,
    output: 'stm32mp1_m0uart_blob.bin',
    command: [pyqemu_llvm_objcopy, '-O', 'binary', '@INPUT@', '@OUTPUT@'],
    build_by_default: have_m0uart_blob)
  alias_target('pyqemu-m0uart-blob', pyqemu_m0uart_blob)
endif
