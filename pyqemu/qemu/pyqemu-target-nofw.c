/*
 * No boot-firmware emulation for the Python direct boot (D69 1A)
 *
 * The pyqemu_target_firmware_reset() of the targets without one; the
 * Arm extension has pyqemu-arm-boot.c instead.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "pyqemu-target.h"

PyqemuBoardFirmwareReset pyqemu_target_firmware_reset(CPUState *cpu,
                                                      int level,
                                                      Error **errp)
{
    error_setg(errp, "the target " PYQEMU_TARGET_NAME " has no boot "
               "firmware emulation for a direct boot");
    return NULL;
}
