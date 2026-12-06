/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S13_USER_H
#define S13_USER_H
#include "deps.h"
/*
 * Typedefs of pointer/function types from another header are forwarded
 * ("Forward_Decl 1.5") without the types they name (U7 finding N1:
 * chardev/char.h GSourceFunc, hw/core/qdev.h qemu_irq,
 * hw/core/qdev-properties.h ObjectPropertyAccessor).
 */
void user_add_timeout(GSourceFunc fn);
void user_raise(qemu_irq irq);
#endif
