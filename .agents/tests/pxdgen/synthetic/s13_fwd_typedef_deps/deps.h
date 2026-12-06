/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S13_DEPS_H
#define S13_DEPS_H
/* Mirrors glib's GSourceFunc and qemu/typedefs.h's qemu_irq. */
typedef int gboolean;
typedef void *gpointer;
typedef gboolean (*GSourceFunc)(gpointer user_data);
typedef struct IRQState *qemu_irq;
#endif
