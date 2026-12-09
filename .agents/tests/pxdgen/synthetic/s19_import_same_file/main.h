/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S19_MAIN_H
#define S19_MAIN_H
/*
 * qemu:U66: -r -w over the case directory parses ext.h.  The forward typedef
 * closure walks counter_t, whose sig_atomic_t is a standard-library import
 * declared in the same file as its importer: get_import_string's
 * same-file warning ("Warning: sig_atomic_t ... == ...") goes to stderr,
 * never to stdout.
 */
#include "ext.h"
void bump(counter_t c);
#endif
