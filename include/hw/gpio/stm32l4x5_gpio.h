/*
 * STM32L4x5 GPIO (General Purpose Input/Ouput)
 *
 * Copyright (c) 2024 Arnaud Minier <arnaud.minier@telecom-paris.fr>
 * Copyright (c) 2024 Inès Varhol <ines.varhol@telecom-paris.fr>
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * This work is licensed under the terms of the GNU GPL, version 2 or later.
 * See the COPYING file in the top-level directory.
 */

/*
 * The reference used is the STMicroElectronics RM0351 Reference manual
 * for STM32L4x5 and STM32L4x6 advanced Arm ® -based 32-bit MCUs.
 * https://www.st.com/en/microcontrollers-microprocessors/stm32l4x5/documentation.html
 *
 * TYPE_STM32MP1_GPIO is the STM32MP15 GPIO port (RM0436, ST STM32MP157x
 * SVD GPIOA..GPIOK): the same MODER..BRR registers at 0x00..0x28, no
 * ASCR, the hardware configuration and identification registers at
 * 0x3C8..0x3FC, MODER resetting to all-analog, and an optional "clk".
 * A TrustZone-aware port (GPIOZ, RM0436 section 13.3.16) sets
 * "secure-pins": the pins with a SECy bit in its SECCFGR at 0x30.
 */

#ifndef HW_STM32L4X5_GPIO_H
#define HW_STM32L4X5_GPIO_H

#include "hw/core/sysbus.h"
#include "qom/object.h"

#define TYPE_STM32L4X5_GPIO "stm32l4x5-gpio"
OBJECT_DECLARE_TYPE(Stm32l4x5GpioState, Stm32l4x5GpioClass, STM32L4X5_GPIO)

#define TYPE_STM32MP1_GPIO "stm32mp1-gpio"

#define NUM_GPIOS 8
#define GPIO_NUM_PINS 16

struct Stm32l4x5GpioState {
    SysBusDevice parent_obj;

    MemoryRegion mmio;

    /* GPIO registers */
    uint32_t moder;
    uint32_t otyper;
    uint32_t ospeedr;
    uint32_t pupdr;
    uint32_t idr;
    uint32_t odr;
    uint32_t lckr;
    uint32_t afrl;
    uint32_t afrh;
    uint32_t ascr;
    /* STM32MP15 GPIOZ secure configuration (RM0436 13.4.12) */
    uint32_t seccfgr;

    /* GPIO registers reset values */
    uint32_t moder_reset;
    uint32_t ospeedr_reset;
    uint32_t pupdr_reset;
    uint32_t seccfgr_reset;

    /* The pins with a SECCFGR bit; 0: not TrustZone-aware, no SECCFGR */
    uint32_t secure_pins;

    /*
     * External driving of pins.
     * The pins can be set externally through the device
     * anonymous input GPIOs lines under certain conditions.
     * The pin must not be in push-pull output mode,
     * and can't be set high in open-drain mode.
     * Pins driven externally and configured to
     * output mode will in general be "disconnected"
     * (see `get_gpio_pinmask_to_disconnect()`)
     */
    uint16_t disconnected_pins;
    uint16_t pins_connected_high;

    char *name;
    Clock *clk;
    qemu_irq pin[GPIO_NUM_PINS];
};

struct Stm32l4x5GpioClass {
    SysBusDeviceClass parent_class;

    /* The STM32MP15 register set and rules (TYPE_STM32MP1_GPIO) */
    bool mp15;
};

#endif
