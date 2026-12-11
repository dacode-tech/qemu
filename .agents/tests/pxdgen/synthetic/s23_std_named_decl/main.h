/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S23_MAIN_H
#define S23_MAIN_H
/*
 * qemu:U102: top-level declarations of the main header that reuse
 * standard-library names, with no standard header included.  They are
 * this header's own declarations (D15), so the pxd declares them
 * locally and cimports nothing.  Before the fix each was a
 * standard-library import with no parent and get_import_string(None)
 * raised: no pxd, exit 1 since U107 (exit 0 before it).
 */
struct tm;
typedef int sig_atomic_t;
int s23_use_tm(struct tm *t);
sig_atomic_t s23_get_sig(void);
#endif
