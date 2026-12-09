/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S21_MAIN_H
#define S21_MAIN_H
/*
 * qemu:U66: parsed with -x c++, find_namespaces scans a namespace and a
 * nested one.  Its "Namespace: NAME" dump is printed only under -v; a
 * normal -o run writes nothing to stdout.  The namespaces are empty and
 * under __cplusplus, so the pxd and the C stub stay plain C.
 */
#ifdef __cplusplus
namespace s21_outer {
namespace s21_inner {
}
}
#endif
int s21_fn(int x);
#endif
