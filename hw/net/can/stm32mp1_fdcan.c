/*
 * STM32MP15 FDCAN controller
 *
 * FDCAN1 and FDCAN2 of the STM32MP15 are Bosch M_CAN 3.2.1 cores; the
 * register map and reset values follow the pinned STM32MP157x SVD.
 *
 * Integration choices:
 * - NBTP resets to 0x00000a33 as in the SVD, where the Bosch M_CAN
 *   User's Manual (revision 3.3.1) gives 0x06000a03 for the core.
 * - TTCAN is part of FDCAN1 only (RM0436); the SVD derives FDCAN2 from
 *   FDCAN1 and lists the TTCAN registers for both.  With the "ttcan"
 *   property set, the TTCAN registers (0x100-0x140 and 0x300) are not
 *   modelled: they read as their SVD reset values and writes are
 *   logged.  Without it, those offsets are reserved.
 * - The clock calibration unit is a separate block, not part of this
 *   device.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/module.h"
#include "hw/core/qdev-properties.h"
#include "hw/net/m_can.h"
#include "hw/net/stm32mp1_fdcan.h"

/* NBTP reset value of the STM32MP157x SVD */
#define STM32MP1_FDCAN_NBTP_RESET 0x00000a33U

static const MCanStubReg stm32mp1_fdcan_tt_regs[] = {
    { 0x100, 0x00000000 },  /* TTTMC */
    { 0x104, 0x00000000 },  /* TTRMC */
    { 0x108, 0x00010000 },  /* TTOCF */
    { 0x10c, 0x00000000 },  /* TTMLM */
    { 0x110, 0x00000000 },  /* TURCF */
    { 0x114, 0x00000000 },  /* TTOCN */
    { 0x118, 0x00000000 },  /* TTGTP */
    { 0x11c, 0x00000000 },  /* TTTMK */
    { 0x120, 0x00000000 },  /* TTIR */
    { 0x124, 0x00000000 },  /* TTIE */
    { 0x128, 0x00000000 },  /* TTILS */
    { 0x12c, 0x00000080 },  /* TTOST */
    { 0x130, 0x00000000 },  /* TURNA */
    { 0x134, 0x00000000 },  /* TTLGT */
    { 0x138, 0x003f0000 },  /* TTCTC */
    { 0x13c, 0x00000000 },  /* TTCPT */
    { 0x140, 0x00000000 },  /* TTCSM */
    { 0x300, 0x00000000 },  /* TTTS */
};

static const MCanStubReg *stm32mp1_fdcan_find_stub_reg(MCanState *s,
                                                       hwaddr offset)
{
    STM32MP1FdcanState *f = STM32MP1_FDCAN(s);
    size_t i;

    if (!f->ttcan) {
        return NULL;
    }
    for (i = 0; i < ARRAY_SIZE(stm32mp1_fdcan_tt_regs); i++) {
        if (stm32mp1_fdcan_tt_regs[i].offset == offset) {
            return &stm32mp1_fdcan_tt_regs[i];
        }
    }
    return NULL;
}

static const Property stm32mp1_fdcan_properties[] = {
    DEFINE_PROP_BOOL("ttcan", STM32MP1FdcanState, ttcan, false),
};

static void stm32mp1_fdcan_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    MCanClass *mc = M_CAN_CLASS(oc);

    dc->desc = "STM32MP15 FDCAN controller";
    device_class_set_props(dc, stm32mp1_fdcan_properties);
    mc->find_stub_reg = stm32mp1_fdcan_find_stub_reg;
    mc->nbtp_reset = STM32MP1_FDCAN_NBTP_RESET;
}

static const TypeInfo stm32mp1_fdcan_types[] = {
    {
        .name = TYPE_STM32MP1_FDCAN,
        .parent = TYPE_M_CAN,
        .instance_size = sizeof(STM32MP1FdcanState),
        .class_init = stm32mp1_fdcan_class_init,
    },
};

DEFINE_TYPES(stm32mp1_fdcan_types)
