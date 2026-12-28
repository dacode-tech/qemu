/*
 * Minimal STM32MP1 I2C qtest machine
 *
 * Maps one STM32 I2C v2 controller on the I2C4 address, attaches one
 * STPMIC1 I2C slave at its default address and provides a small
 * register that latches the controller interrupt line for the qtest.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "hw/core/boards.h"
#include "hw/core/cpu.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/sysbus.h"
#include "hw/i2c/i2c.h"
#include "hw/i2c/stm32-i2c-v2.h"
#include "hw/misc/stpmic1.h"
#include "qemu/units.h"
#include "system/address-spaces.h"
#include "system/memory.h"
#include "target/arm/cpu-qom.h"

#define TYPE_STM32MP1_I2C_TEST_MACHINE \
    MACHINE_TYPE_NAME("stm32mp1-i2c-test")
OBJECT_DECLARE_SIMPLE_TYPE(STM32MP1I2CTestMachineState,
                           STM32MP1_I2C_TEST_MACHINE)

#define I2C4_BASE      0x5c002000
#define IRQ_LATCH_BASE 0x5c003000

struct STM32MP1I2CTestMachineState {
    MachineState parent_obj;

    MemoryRegion irq_latch;
    uint32_t irq_level;
};

static void irq_latch_set(void *opaque, int n, int level)
{
    STM32MP1I2CTestMachineState *s = opaque;

    s->irq_level = !!level;
}

static uint64_t irq_latch_read(void *opaque, hwaddr offset, unsigned size)
{
    STM32MP1I2CTestMachineState *s = opaque;

    return offset == 0 ? s->irq_level : 0;
}

static void irq_latch_write(void *opaque, hwaddr offset,
                            uint64_t value, unsigned size)
{
}

static const MemoryRegionOps irq_latch_ops = {
    .read = irq_latch_read,
    .write = irq_latch_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 4,
        .max_access_size = 4,
        .unaligned = false,
    },
};

static void stm32mp1_i2c_test_init(MachineState *machine)
{
    STM32MP1I2CTestMachineState *s =
        STM32MP1_I2C_TEST_MACHINE(machine);
    DeviceState *dev;
    SysBusDevice *sbd;
    I2CBus *bus;
    CPUState *cpu;
    qemu_irq irq;

    /* qtest MMIO helpers require a first_cpu whose AS is system memory. */
    cpu = cpu_create(machine->cpu_type);
    if (!cpu) {
        error_report("Unable to initialize CPU");
        exit(1);
    }

    memory_region_init_io(&s->irq_latch, OBJECT(machine), &irq_latch_ops, s,
                          "irq-latch", 4);
    memory_region_add_subregion(get_system_memory(), IRQ_LATCH_BASE,
                                &s->irq_latch);

    dev = qdev_new(TYPE_STM32_I2C_V2);
    sbd = SYS_BUS_DEVICE(dev);
    irq = qemu_allocate_irq(irq_latch_set, s, 0);
    sysbus_realize_and_unref(sbd, &error_fatal);
    sysbus_mmio_map(sbd, 0, I2C4_BASE);
    sysbus_connect_irq(sbd, 0, irq);

    bus = I2C_BUS(qdev_get_child_bus(dev, "i2c"));
    if (!bus) {
        error_report("STM32 I2C test machine: missing I2C bus");
        exit(1);
    }
    i2c_slave_create_simple(bus, TYPE_STPMIC1, STPMIC1_I2C_ADDR);
}

static void stm32mp1_i2c_test_machine_init(MachineClass *mc)
{
    static const char * const valid_cpu_types[] = {
        ARM_CPU_TYPE_NAME("cortex-a7"),
        NULL
    };

    mc->desc = "STM32MP1 I2C qtest machine (test harness only)";
    mc->hide_from_help = true;
    mc->init = stm32mp1_i2c_test_init;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a7");
    mc->valid_cpu_types = valid_cpu_types;
    mc->default_ram_size = 16 * MiB;
    mc->default_ram_id = "stm32mp1-i2c-test.ram";
    mc->max_cpus = 1;
    mc->no_serial = 1;
    mc->no_parallel = 1;
    mc->no_floppy = 1;
    mc->no_cdrom = 1;
}

DEFINE_MACHINE_EXTENDED("stm32mp1-i2c-test", MACHINE,
                        STM32MP1I2CTestMachineState,
                        stm32mp1_i2c_test_machine_init,
                        false, false, NULL)
