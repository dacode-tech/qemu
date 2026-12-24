/*
 * Minimal STM32MP1 SDMMC qtest machine
 *
 * Maps one STM32MP1 SDMMC controller, guest RAM for IDMA and a small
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
#include "hw/sd/stm32-sdmmc.h"
#include "qemu/units.h"
#include "system/address-spaces.h"
#include "system/memory.h"
#include "target/arm/cpu-qom.h"

#define TYPE_STM32MP1_SDMMC_TEST_MACHINE \
    MACHINE_TYPE_NAME("stm32mp1-sdmmc-test")
OBJECT_DECLARE_SIMPLE_TYPE(STM32MP1SDMMCTestMachineState,
                           STM32MP1_SDMMC_TEST_MACHINE)

#define SDMMC2_BASE    0x58007000
#define IRQ_LATCH_BASE 0x58008000
#define RAM_BASE       0x10000000
/* CPU view of the same RAM, deliberately different from the DMA view. */
#define RAM_VIEW_BASE  0x11000000

struct STM32MP1SDMMCTestMachineState {
    MachineState parent_obj;

    MemoryRegion irq_latch;
    MemoryRegion dma_mem;
    MemoryRegion ram_alias;
    uint32_t irq_level;
};

static void irq_latch_set(void *opaque, int n, int level)
{
    STM32MP1SDMMCTestMachineState *s = opaque;

    s->irq_level = !!level;
}

static uint64_t irq_latch_read(void *opaque, hwaddr offset, unsigned size)
{
    STM32MP1SDMMCTestMachineState *s = opaque;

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

static void stm32mp1_sdmmc_test_init(MachineState *machine)
{
    STM32MP1SDMMCTestMachineState *s =
        STM32MP1_SDMMC_TEST_MACHINE(machine);
    DeviceState *dev;
    SysBusDevice *sbd;
    CPUState *cpu;
    qemu_irq irq;

    if (machine->ram) {
        memory_region_init_alias(&s->ram_alias, OBJECT(machine),
                                 "ram-alias", machine->ram, 0,
                                 machine->ram_size);
        memory_region_add_subregion(get_system_memory(), RAM_VIEW_BASE,
                                    &s->ram_alias);
    }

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

    /* A separate DMA address space containing only the test RAM. */
    memory_region_init(&s->dma_mem, OBJECT(machine), "dma-mem", 0x20000000);
    if (machine->ram) {
        memory_region_add_subregion(&s->dma_mem, RAM_BASE, machine->ram);
    }

    dev = qdev_new(TYPE_STM32MP1_SDMMC);
    sbd = SYS_BUS_DEVICE(dev);
    object_property_set_link(OBJECT(dev), "dma-memory", OBJECT(&s->dma_mem),
                             &error_fatal);
    irq = qemu_allocate_irq(irq_latch_set, s, 0);
    sysbus_realize_and_unref(sbd, &error_fatal);
    sysbus_mmio_map(sbd, 0, SDMMC2_BASE);
    sysbus_connect_irq(sbd, 0, irq);
}

static void stm32mp1_sdmmc_test_machine_init(MachineClass *mc)
{
    static const char * const valid_cpu_types[] = {
        ARM_CPU_TYPE_NAME("cortex-a7"),
        NULL
    };

    mc->desc = "STM32MP1 SDMMC qtest machine (test harness only)";
    mc->init = stm32mp1_sdmmc_test_init;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a7");
    mc->valid_cpu_types = valid_cpu_types;
    mc->default_ram_size = 16 * MiB;
    mc->default_ram_id = "stm32mp1-sdmmc-test.ram";
    mc->max_cpus = 1;
    mc->no_serial = 1;
    mc->no_parallel = 1;
    mc->no_floppy = 1;
    mc->no_cdrom = 1;
}

DEFINE_MACHINE_EXTENDED("stm32mp1-sdmmc-test", MACHINE,
                        STM32MP1SDMMCTestMachineState,
                        stm32mp1_sdmmc_test_machine_init,
                        false, false, NULL)
