/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S09_CONSTS_H
#define S09_CONSTS_H
#define MAC_INT 42
#define MAC_HEX 0x1F
#define MAC_FLOAT 1.5
#define MAC_STR "pxdgen"
#define MAC_FN(x) ((x) + 1)
#define MAC_EXPR (MAC_INT << 2)
int consts_dummy(void);
#endif
