/*
 * Target-info selection for the Python extension qemu._qemu_<target>
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef PYQEMU_TARGET_H
#define PYQEMU_TARGET_H

#include "qapi/error.h"

/*
 * Select this extension's target in the process (target-select.c).
 * Returns the target name, owned by the target's static TargetInfo,
 * or NULL with @errp set if another target is registered or selected.
 */
const char *pyqemu_select_target(Error **errp);

#endif /* PYQEMU_TARGET_H */
