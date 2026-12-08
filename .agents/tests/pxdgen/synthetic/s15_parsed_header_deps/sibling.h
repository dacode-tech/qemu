/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S15_SIBLING_H
#define S15_SIBLING_H
/*
 * A sibling header that is itself parsed under -r -w: the types a
 * forwarded function typedef names live here, next to a defined record
 * and an undefined one (qemu:U85, qemu:U86).
 */
typedef int gboolean;
typedef void *gpointer;
typedef gpointer SibHandle;
struct IRQState;
typedef struct IRQState *SibIrq;
typedef gboolean (*SibCallback)(SibHandle handle, SibIrq irq);
typedef struct SibRecord {
    int value;
} SibRecord;
struct SibExternal;
#endif
