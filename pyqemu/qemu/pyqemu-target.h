/*
 * Target-info selection for the Python extension qemu._qemu_<target>
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef PYQEMU_TARGET_H
#define PYQEMU_TARGET_H

#include "qapi/error.h"
#include "pyqemu-board.h"

/*
 * Select this extension's target in the process (target-select.c).
 * Returns the target name, owned by the target's static TargetInfo,
 * or NULL with @errp set if another target is registered or selected.
 */
const char *pyqemu_select_target(Error **errp);

/*
 * The target's boot-firmware emulation for a direct boot (D69 amendment
 * 1A), for pyqemu_board_set_cpu_boot(): the function that puts the
 * freshly reset @cpu where boot firmware would leave it for a kernel
 * entered at exception level @level, or NULL with @errp set if the
 * target has none or @cpu cannot be entered at @level.  Checked here,
 * once, so that the returned function never fails at reset.  Provided
 * per target by the extension (pyqemu-arm-boot.c for Arm,
 * pyqemu-target-nofw.c elsewhere), never by the shared core.
 */
PyqemuBoardFirmwareReset pyqemu_target_firmware_reset(CPUState *cpu,
                                                      int level,
                                                      Error **errp);

/*
 * The device side of the same direct boot (qemu:U440): tell every
 * device of @ms that implements the target's direct-Linux-boot
 * interface (Arm: TYPE_ARM_LINUX_BOOT_IF, the GICs) that a Linux
 * kernel is entered directly, Secure if @secure_boot, as
 * hw/arm/boot.c's do_arm_linux_init() does it.  Called once, after
 * the devices are built and before the first system reset, with the
 * BQL held; returns the number of devices told (0 on a target without
 * such an interface: pyqemu-target-nofw.c).
 */
unsigned pyqemu_target_linux_init(MachineState *ms, bool secure_boot);

#endif /* PYQEMU_TARGET_H */
