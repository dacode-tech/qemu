/*
 * STPMIC1 power management IC (minimal I2C slave model)
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_MISC_STPMIC1_H
#define HW_MISC_STPMIC1_H

#include "hw/i2c/i2c.h"
#include "qom/object.h"

#define TYPE_STPMIC1 "stpmic1"
OBJECT_DECLARE_SIMPLE_TYPE(STPMIC1State, STPMIC1)

/* Default 7-bit I2C slave address on the STM32MP1 boards */
#define STPMIC1_I2C_ADDR 0x33

/* Register addresses used by the boot firmware and Linux */
#define STPMIC1_VERSION_SR       0x06
#define STPMIC1_MAIN_CR          0x10
#define STPMIC1_BUCK2_ACTIVE_CR  0x21
#define STPMIC1_LDO3_ACTIVE_CR   0x27
#define STPMIC1_BUCK4_STDBY_CR   0x33

#define STPMIC1_VERSION_SR_VALUE 0x21
#define STPMIC1_NUM_REGS         0x100

struct STPMIC1State {
    /*< private >*/
    I2CSlave parent_obj;

    /*< public >*/
    uint8_t regs[STPMIC1_NUM_REGS];
    uint8_t reg;      /* last addressed register */
    bool expect_reg;  /* next received byte is a register address */
};

#endif /* HW_MISC_STPMIC1_H */
