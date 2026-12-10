/*
 * The qemu_main hook for the Python extensions' shared core
 *
 * system/main.c defines this hook for the qemu-system-* binaries and is
 * not linked into libpyqemu-core.so, but the linked QEMU code (the GTK
 * and SDL displays) refers to it.  It keeps the declaration in
 * include/qemu-main.h; NULL means that QEMU's main loop runs on the
 * thread that calls it.  It is defined in the core, next to its users,
 * so that the core does not depend on the extension for it.  The
 * Python-visible entry points of the extensions have their own names.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu-main.h"

int (*qemu_main)(void);
