/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U83, D14); not a QEMU header. */
#ifndef S14_MACRO_TYPES_H
#define S14_MACRO_TYPES_H
#define MT_INT 42
#define MT_U 7U
#define MT_L 7L
#define MT_ULL 7ULL
#define MT_BIT (1U << 5)
#define MT_ALL_ONES (~0ULL)
#define MT_OR (1 | 2)
#define MT_CAST ((unsigned long)(1) << 40)
#define MT_ALIAS MT_BIT
#define MT_SIZEOF sizeof(int)
#define MT_FLOAT (1.5 * 2)
#define MT_STR "pxdgen"
#define MT_FN(x) ((x) + 1)
#define MT_EMPTY
int macro_types_dummy(void);
#endif
