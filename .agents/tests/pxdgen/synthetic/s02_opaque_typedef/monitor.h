/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S02_MONITOR_H
#define S02_MONITOR_H
#include "types.h"
/*
 * Mirrors monitor/monitor.h: OBJECT_DECLARE_TYPE repeats the typedef in
 * the main header; struct Monitor has no public definition anywhere.
 */
#define DECLARE_OPAQUE(T) typedef struct T T
DECLARE_OPAQUE(Monitor);
int monitor_puts(Monitor *mon, const char *str);
Monitor *monitor_cur(void);
#endif
