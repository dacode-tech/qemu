/*
 * Target-info selection for the Python extension qemu._qemu_<target>
 *
 * The extensions share libpyqemu-core.so, which holds the target-info
 * QOM base type and the target_info() pointer (target-info-qom.c), and
 * each extension registers its own target-info-<target> type from
 * target-info-def.c.  qemu-system-* selects the target with
 * target_info_qom_set_target(), which exits the process unless exactly
 * one target-info type is registered.  The extension selects its own
 * target by name instead and reports a second target as an error: one
 * target per process (D23).  Both the module init list and the selected
 * pointer are the core's existing per-process state; this file adds
 * none.
 *
 * PYQEMU_TARGET_NAME is the target's TARGET_NAME, set by
 * pyqemu/qemu/meson.build.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qemu/target-info-qom.h"
#include "qom/object.h"
#include "pyqemu-target.h"

const char *pyqemu_select_target(Error **errp)
{
    const TargetInfo *ti = target_info();
    g_autoptr(GSList) list = NULL;
    ObjectClass *oc;

    if (ti) {
        if (!strcmp(ti->target_name, PYQEMU_TARGET_NAME)) {
            return ti->target_name;
        }
        error_setg(errp, "target %s is already selected in this process; "
                   "qemu._qemu_" PYQEMU_TARGET_NAME " needs a process of "
                   "its own", ti->target_name);
        return NULL;
    }

    /* Runs once per process: module_call_init() is one-shot per type. */
    module_call_init(MODULE_INIT_TARGET_INFO);
    list = object_class_get_list(TYPE_TARGET_INFO, false);
    oc = object_class_by_name(TYPE_TARGET_INFO "-" PYQEMU_TARGET_NAME);
    if (g_slist_length(list) != 1 || !oc || list->data != oc) {
        error_setg(errp, "%u target-info types are registered; "
                   "qemu._qemu_" PYQEMU_TARGET_NAME " needs a process of "
                   "its own", g_slist_length(list));
        return NULL;
    }
    target_info_qom_set_target_info(TARGET_INFO_CLASS(oc)->target_info);
    return target_info()->target_name;
}
