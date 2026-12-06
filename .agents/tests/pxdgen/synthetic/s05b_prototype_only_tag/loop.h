/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S05B_LOOP_H
#define S05B_LOOP_H
/* The tag appears only in prototype scope, with no other declaration. */
void loop_set_guard(struct MemReentrancyGuard *guard);
int loop_poll(void);
#endif
