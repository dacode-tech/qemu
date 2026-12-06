/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S11_SIZES_H
#define S11_SIZES_H
#include <stddef.h>
#include <stdbool.h>
#include <stdarg.h>
/* Generated without the clang resource dir: stddef.h is not found. */
size_t sizes_len(const char *s);
bool sizes_ok(void);
void sizes_vlog(const char *fmt, va_list ap);
#endif
