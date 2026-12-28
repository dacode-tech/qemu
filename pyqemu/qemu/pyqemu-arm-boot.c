/*
 * The Arm boot-firmware emulation of the Python direct boot (D69 1A)
 *
 * The one Arm-specific hook of the direct boot: a kernel entered at a
 * lower exception level than the CPU resets to (non-secure EL2 or EL1
 * on a CPU with EL3) needs the CPU state that boot firmware would leave
 * (SCR.NS, NSACR, HCR, the mode), which arm_emulate_firmware_reset()
 * sets as hw/arm/boot.c's do_cpu_reset() uses it.  Built into the Arm
 * extension only (pyqemu/qemu/meson.build); the shared core calls it
 * through the PyqemuBoardFirmwareReset pointer the glue passes.  No
 * arm_load_kernel() and no arm_boot_info.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/core/cpu.h"
#include "system/tcg.h"
#include "cpu.h"
#include "pyqemu-target.h"

static void pyqemu_arm_firmware_reset(CPUState *cs, int level)
{
    ARMCPU *cpu = ARM_CPU(cs);

    arm_emulate_firmware_reset(cs, level);
    /* the caller's duty (target/arm/cpu.h), as do_cpu_reset() does it */
    if (tcg_enabled()) {
        arm_rebuild_hflags(&cpu->env);
    }
}

PyqemuBoardFirmwareReset pyqemu_target_firmware_reset(CPUState *cs,
                                                      int level,
                                                      Error **errp)
{
    CPUARMState *env;

    if (!object_dynamic_cast(OBJECT(cs), TYPE_ARM_CPU)) {
        error_setg(errp, "%s is not an Arm CPU",
                   object_get_typename(OBJECT(cs)));
        return NULL;
    }
    env = &ARM_CPU(cs)->env;
    /* arm_emulate_firmware_reset() asserts these */
    if (arm_feature(env, ARM_FEATURE_M)) {
        error_setg(errp, "an M-profile CPU has no firmware reset to emulate");
        return NULL;
    }
    if (level < 1 || level > 3 ||
        (level == 3 && !arm_feature(env, ARM_FEATURE_EL3)) ||
        (level == 2 && !arm_feature(env, ARM_FEATURE_EL2))) {
        error_setg(errp, "the CPU %s has no EL%d to enter",
                   object_get_typename(OBJECT(cs)), level);
        return NULL;
    }
    return pyqemu_arm_firmware_reset;
}
