/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S20_MAIN_H
#define S20_MAIN_H
/*
 * qemu:U66: the case dir (-p/-P) is mod/; -r -w @CASE@/../ext.h parses
 * ext.h, which lies outside every search path.  The forward typedef
 * closure walks counter_t (ext2.h, not parsed), whose sig_atomic_t is a
 * standard-library import from ext.h: get_import_string's module-path
 * warning ("WARN: Could not find module path for ...") goes to stderr,
 * never to stdout.
 */
#include "../ext2.h"
void bump(counter_t c);
#endif
