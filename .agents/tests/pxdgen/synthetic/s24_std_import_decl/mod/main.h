/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S24_MAIN_H
#define S24_MAIN_H
/*
 * qemu:U103: the case dir (-p/-P) is mod/; -r -w @CASE@/../ext.h parses
 * ext.h, which lies outside every search path, so it has no pxd to
 * cimport from.  Its standard-library name sig_atomic_t is used directly
 * in the positions Cython must resolve: a typedef's underlying type, a
 * struct field and a variable.  Before the fix no import was written
 * and the cimport failed ("'sig_atomic_t' is not a type identifier");
 * the direct parameter of s24_set loaded even then.
 */
#include "../ext.h"
typedef sig_atomic_t counter_t;
typedef struct S24Holder {
    sig_atomic_t x;
} S24Holder;
extern sig_atomic_t s24_flag;
counter_t s24_get(S24Holder *h);
void s24_set(sig_atomic_t v);
#endif
