/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S12_FLAGGED_H
#define S12_FLAGGED_H
/* Visible only when the build flags reach clang through --clang-arg. */
#ifdef PXD_SYN_FLAG
int flagged_on(void);
#endif
int flagged_always(void);
#endif
