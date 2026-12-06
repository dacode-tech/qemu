/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S06_REGS_H
#define S06_REGS_H
#include <stdint.h>
typedef struct CtrlReg {
    unsigned int en:1;
    unsigned int mode:3;
    unsigned int rsvd:28;
    uint32_t full;
} CtrlReg;
void ctrl_write(CtrlReg *r, uint32_t v);
#endif
