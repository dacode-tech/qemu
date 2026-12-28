/*
 * STM32MP15 FDCAN controller (a Bosch M_CAN core)
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_NET_STM32MP1_FDCAN_H
#define HW_NET_STM32MP1_FDCAN_H

#include "hw/net/m_can.h"

#define TYPE_STM32MP1_FDCAN "stm32mp1-fdcan"
OBJECT_DECLARE_SIMPLE_TYPE(STM32MP1FdcanState, STM32MP1_FDCAN)

/**
 * STM32MP1FdcanState:
 * @ttcan: the instance carries the (unmodelled) TTCAN registers
 */
struct STM32MP1FdcanState {
    MCanState parent_obj;

    bool ttcan;
};

#endif /* HW_NET_STM32MP1_FDCAN_H */
