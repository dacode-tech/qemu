/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S03_BOARD_H
#define S03_BOARD_H
#include "hwaddr.h"
#include "cpu-common.h"
/* Mirrors hw/boards.h: scalar typedefs from other whitelisted headers. */
typedef struct MachineClass {
    ram_addr_t default_ram_size;
    hwaddr base;
} MachineClass;
void machine_set_base(MachineClass *mc, hwaddr base);
#endif
