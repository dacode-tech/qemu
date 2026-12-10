/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Synthetic pxdgen fixture input (qemu:U64, D24); not a QEMU header.
 * A register map that instantiates the real REG32/REG8/REG16/REG64 and
 * FIELD macros of include/hw/core/registerfields.h, as a device source
 * does.  Each instantiation expands to anonymous enums; the generated
 * pxd must carry the A_*, R_*, _SHIFT, _LENGTH and _MASK constants.
 */
#ifndef S22_REGMAP_H
#define S22_REGMAP_H

#include "hw/core/registerfields.h"

REG32(CTRL, 0x00)
    FIELD(CTRL, EN, 0, 1)
    FIELD(CTRL, MODE, 4, 3)
REG32(STATUS, 0x0c)
    FIELD(STATUS, BUSY, 31, 1)
REG8(BYTE, 0x10)
REG16(HALF, 0x12)
REG64(WIDE, 0x18)
    FIELD(WIDE, HI, 32, 32)

#endif
