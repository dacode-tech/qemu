/*
 * STPMIC1 power management IC (minimal I2C slave model)
 *
 * This is a minimal register-file model for the boot chain and the
 * Linux MFD/regulator probe: a 256-byte register file with VERSION_SR
 * reading 0x21 and the register pointer kept as the last addressed
 * register across transfers.  Reads and writes auto-increment the
 * pointer.  VERSION_SR is read-only.  There is no regulator, IRQ or
 * NVM behaviour.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/module.h"
#include "hw/i2c/i2c.h"
#include "hw/misc/stpmic1.h"
#include "migration/vmstate.h"
#include "qom/object.h"

static int stpmic1_event(I2CSlave *i2c, enum i2c_event event)
{
    STPMIC1State *s = STPMIC1(i2c);

    switch (event) {
    case I2C_START_SEND:
    case I2C_START_SEND_ASYNC:
        s->expect_reg = true;
        break;
    case I2C_START_RECV:
        /*
         * A read returns data from the last addressed register; a
         * repeated start keeps the pointer written by the preceding
         * write transfer.
         */
        s->expect_reg = false;
        break;
    case I2C_FINISH:
    case I2C_NACK:
        s->expect_reg = false;
        break;
    default:
        return -1;
    }
    return 0;
}

static int stpmic1_send(I2CSlave *i2c, uint8_t data)
{
    STPMIC1State *s = STPMIC1(i2c);

    if (s->expect_reg) {
        s->reg = data;
        s->expect_reg = false;
        return 0;
    }
    if (s->reg != STPMIC1_VERSION_SR) {
        s->regs[s->reg] = data;
    }
    s->reg = (s->reg + 1) & (STPMIC1_NUM_REGS - 1);
    return 0;
}

static uint8_t stpmic1_recv(I2CSlave *i2c)
{
    STPMIC1State *s = STPMIC1(i2c);
    uint8_t value;

    s->expect_reg = false;
    value = s->regs[s->reg];
    s->reg = (s->reg + 1) & (STPMIC1_NUM_REGS - 1);
    return value;
}

static void stpmic1_reset(DeviceState *dev)
{
    STPMIC1State *s = STPMIC1(dev);

    memset(s->regs, 0, sizeof(s->regs));
    s->regs[STPMIC1_VERSION_SR] = STPMIC1_VERSION_SR_VALUE;
    s->reg = 0;
    s->expect_reg = false;
}

static const VMStateDescription vmstate_stpmic1 = {
    .name = TYPE_STPMIC1,
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_I2C_SLAVE(parent_obj, STPMIC1State),
        VMSTATE_UINT8_ARRAY(regs, STPMIC1State, STPMIC1_NUM_REGS),
        VMSTATE_UINT8(reg, STPMIC1State),
        VMSTATE_BOOL(expect_reg, STPMIC1State),
        VMSTATE_END_OF_LIST()
    },
};

static void stpmic1_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(klass);

    dc->desc = "STPMIC1 power management IC";
    dc->vmsd = &vmstate_stpmic1;
    device_class_set_legacy_reset(dc, stpmic1_reset);
    sc->event = stpmic1_event;
    sc->send = stpmic1_send;
    sc->recv = stpmic1_recv;
}

static const TypeInfo stpmic1_info = {
    .name = TYPE_STPMIC1,
    .parent = TYPE_I2C_SLAVE,
    .instance_size = sizeof(STPMIC1State),
    .class_init = stpmic1_class_init,
};

static void stpmic1_register_types(void)
{
    type_register_static(&stpmic1_info);
}

type_init(stpmic1_register_types)
