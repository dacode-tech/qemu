/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S05_LOOP_H
#define S05_LOOP_H
#include "guard.h"
/*
 * Mirrors qemu/main-loop.h:434: the tag is used only as an elaborated
 * type in prototype scope; its only declaration is in guard.h and the
 * definition (qemu/mem-reentrancy.h) is not included.
 */
void loop_set_guard(int n, struct MemReentrancyGuard *guard);
int loop_poll(void);
#endif
