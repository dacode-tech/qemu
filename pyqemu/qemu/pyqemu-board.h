/*
 * The pyqemu-board machine type and its construction hook (D20, M1)
 *
 * Fork-only, private to the Python extensions: the type lives in the
 * shared core libpyqemu-core.so, so every target's extension has it.
 * See pyqemu-board.c and .agents/knowledge/patterns/high-level-api.md.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef PYQEMU_BOARD_H
#define PYQEMU_BOARD_H

#include "qapi/error.h"

/* "pyqemu-board-machine"; MACHINE_TYPE_NAME() is in hw/core/boards.h */
#define TYPE_PYQEMU_BOARD MACHINE_TYPE_NAME("pyqemu-board")

/*
 * The construction hook.  It runs once, inside the machine class's
 * init, with the BQL held, and returns false with @errp set on failure.
 */
typedef bool (*PyqemuBoardHook)(MachineState *ms, void *opaque,
                                Error **errp);

/*
 * The machine of this process if it is a pyqemu-board that has not
 * been initialized yet (the -preconfig phase), else NULL with @errp
 * set.  The machine is borrowed: QEMU never frees it.
 */
MachineState *pyqemu_board_current(Error **errp);

/*
 * Register @hook and @opaque on @ms, once, before the machine is
 * initialized.  @ms holds no reference on @opaque; the caller keeps it
 * alive until the hook has run.  The machine's init clears both.
 */
bool pyqemu_board_set_hook(MachineState *ms, PyqemuBoardHook hook,
                           void *opaque, Error **errp);

/*
 * After the machine's init: true if the hook ran and succeeded (or no
 * hook was set); false with @errp set to the hook's error, which is
 * moved out of the machine, or to an error saying that the machine is
 * not initialized.
 */
bool pyqemu_board_take_error(MachineState *ms, Error **errp);

/* error_setg(@errp, "%s", @msg): error_setg() is variadic. */
void pyqemu_board_error(Error **errp, const char *msg);

#endif /* PYQEMU_BOARD_H */
