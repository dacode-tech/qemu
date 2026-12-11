/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S25_MAIN_H
#define S25_MAIN_H
/*
 * qemu:U147: -r -w over the case directory parses ext.h, which has a
 * module path.  counter_p is forwarded from ext.h, and the import of its
 * sig_atomic_t is resolved against counter_p, in the same file:
 * get_import_string writes none (its same-file warning goes to stderr),
 * and, unlike s19's counter_t, the closure does not declare
 * sig_atomic_t either.  Before the fix the pxd had no import and the
 * cimport failed ("'sig_atomic_t' is not a type identifier"); file mode
 * cimports it from libc.
 */
#include "ext.h"
void s25_set(counter_p p);
#endif
