/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S08_LOG_H
#define S08_LOG_H
#define G_GNUC_PRINTF(fmt, args) __attribute__((__format__(__printf__, fmt, args)))
#define G_GNUC_NULL_TERMINATED __attribute__((__sentinel__))
/* Parenthesised trailing attribute: '...' is lost (contract 5). */
void log_printf(const char *fmt, ...) G_GNUC_PRINTF(1, 2);
/* Attribute without arguments: '...' survives. */
void *obj_new_props(const char *type, ...) G_GNUC_NULL_TERMINATED;
void plain_variadic(int n, ...);
#endif
