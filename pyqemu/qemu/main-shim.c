/*
 * The qemu_main hook for the Python extension
 *
 * system/main.c defines this hook for the qemu-system-* binaries and is
 * not linked into the extension, but the linked QEMU code (the GTK and
 * SDL displays) refers to it.  It keeps the declaration in
 * include/qemu-main.h; NULL means that QEMU's main loop runs on the
 * thread that calls it.  The Python-visible entry points of the
 * extension have their own names.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu-main.h"

int (*qemu_main)(void);
