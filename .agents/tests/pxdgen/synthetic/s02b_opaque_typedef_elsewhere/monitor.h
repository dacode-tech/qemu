/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S02_MONITOR_H
#define S02_MONITOR_H
#include "types.h"
int monitor_puts(Monitor *mon, const char *str);
Monitor *monitor_cur(void);
#endif
