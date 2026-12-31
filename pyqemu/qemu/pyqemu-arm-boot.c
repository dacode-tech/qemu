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
 * The second is the device side of the same boot (qemu:U440): the
 * devices that implement TYPE_ARM_LINUX_BOOT_IF (the GICs) told that a
 * Linux kernel is entered directly, as arm_setup_direct_kernel_boot()
 * tells them through do_arm_linux_init(), so that their reset is the
 * state boot firmware would leave (a TrustZone GIC: every interrupt
 * NonSecure, group 1).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/core/boards.h"
#include "hw/core/cpu.h"
#include "hw/arm/linux-boot-if.h"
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

typedef struct PyqemuArmLinuxInit {
    bool secure_boot;
    unsigned count;
} PyqemuArmLinuxInit;

/* hw/arm/boot.c's do_arm_linux_init(), with a count */
static int pyqemu_arm_linux_init_one(Object *obj, void *opaque)
{
    PyqemuArmLinuxInit *li = opaque;

    if (object_dynamic_cast(obj, TYPE_ARM_LINUX_BOOT_IF)) {
        ARMLinuxBootIfClass *albifc = ARM_LINUX_BOOT_IF_GET_CLASS(obj);

        if (albifc->arm_linux_init) {
            albifc->arm_linux_init(ARM_LINUX_BOOT_IF(obj), li->secure_boot);
            li->count++;
        }
    }
    return 0;
}

unsigned pyqemu_target_linux_init(MachineState *ms, bool secure_boot)
{
    PyqemuArmLinuxInit li = { .secure_boot = secure_boot };

    /*
     * hw/arm/boot.c walks object_get_root(); every device of this
     * machine is below it (/machine/<name>, /machine/unattached), and
     * walking only the machine keeps the call to this machine's devices
     */
    object_child_foreach_recursive(OBJECT(ms), pyqemu_arm_linux_init_one,
                                   &li);
    return li.count;
}
