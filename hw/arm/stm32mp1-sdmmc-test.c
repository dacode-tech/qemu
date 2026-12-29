/*
 * Minimal STM32MP1 SDMMC qtest machine
 *
 * Maps one STM32MP1 SDMMC controller, guest RAM for IDMA and a small
 * register that latches the controller interrupt line for the qtest.
 * With "kclk-gated" the controller's kernel clock input is connected to
 * a machine clock, stopped (an RCC gate left closed) until "kclk-hz"
 * starts it; reading "kclk-hz" returns the controller's input clock.
 * The controller's "card-inserted" output is latched at IRQ_LATCH_BASE + 4
 * and drives, inverted (an active-low card-detect switch with pull-up),
 * pin 7 of an STM32MP15 GPIO port at GPIOB_BASE, as on the DK2 (PB7).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qapi/qapi-builtin-type-infos.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "hw/core/boards.h"
#include "hw/core/clock.h"
#include "hw/core/cpu.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "hw/gpio/stm32l4x5_gpio.h"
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
#define GPIOB_BASE     0x50003000
#define CD_GPIO_PIN    7
#define RAM_BASE       0x10000000
/* CPU view of the same RAM, deliberately different from the DMA view. */
#define RAM_VIEW_BASE  0x11000000

struct STM32MP1SDMMCTestMachineState {
    MachineState parent_obj;

    MemoryRegion irq_latch;
    MemoryRegion dma_mem;
    MemoryRegion ram_alias;
    Clock *kclk;
    DeviceState *sdmmc;
    qemu_irq cd_pin;
    uint32_t kclk_hz;
    uint32_t irq_level;
    uint32_t card_inserted;
    bool use_dma_mem;
    bool kclk_gated;
};

static void irq_latch_set(void *opaque, int n, int level)
{
    STM32MP1SDMMCTestMachineState *s = opaque;

    s->irq_level = !!level;
}

/* The card-inserted output: latched, and the GPIO pin driven low */
static void card_inserted_set(void *opaque, int n, int level)
{
    STM32MP1SDMMCTestMachineState *s = opaque;

    s->card_inserted = !!level;
    qemu_set_irq(s->cd_pin, !level);
}

static uint64_t irq_latch_read(void *opaque, hwaddr offset, unsigned size)
{
    STM32MP1SDMMCTestMachineState *s = opaque;

    switch (offset) {
    case 0:
        return s->irq_level;
    case 4:
        return s->card_inserted;
    default:
        return 0;
    }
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
    DeviceState *dev, *gpio;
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
                          "irq-latch", 8);
    memory_region_add_subregion(get_system_memory(), IRQ_LATCH_BASE,
                                &s->irq_latch);

    if (s->use_dma_mem) {
        /*
         * A separate DMA address space containing only the test RAM.  The
         * container must cover RAM_BASE plus the configured RAM size so
         * larger -m values do not overflow it.
         */
        memory_region_init(&s->dma_mem, OBJECT(machine), "dma-mem",
                           RAM_BASE + machine->ram_size);
        if (machine->ram) {
            memory_region_add_subregion(&s->dma_mem, RAM_BASE,
                                        machine->ram);
        }
    }

    dev = qdev_new(TYPE_STM32MP1_SDMMC);
    sbd = SYS_BUS_DEVICE(dev);
    if (s->use_dma_mem) {
        object_property_set_link(OBJECT(dev), "dma-memory",
                                 OBJECT(&s->dma_mem), &error_fatal);
    }
    if (s->kclk_gated) {
        /* a source clock that never runs: the controller stays gated */
        s->kclk = clock_new(OBJECT(machine), "sdmmc-kclk");
        clock_set_hz(s->kclk, s->kclk_hz);
        qdev_connect_clock_in(dev, "kclk", s->kclk);
    }
    s->sdmmc = dev;
    irq = qemu_allocate_irq(irq_latch_set, s, 0);
    sysbus_realize_and_unref(sbd, &error_fatal);
    sysbus_mmio_map(sbd, 0, SDMMC2_BASE);
    sysbus_connect_irq(sbd, 0, irq);

    gpio = qdev_new(TYPE_STM32MP1_GPIO);
    qdev_prop_set_string(gpio, "name", "GPIOB");
    sysbus_realize_and_unref(SYS_BUS_DEVICE(gpio), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(gpio), 0, GPIOB_BASE);
    s->cd_pin = qdev_get_gpio_in(gpio, CD_GPIO_PIN);
    qdev_connect_gpio_out_named(dev, "card-inserted", 0,
                                qemu_allocate_irq(card_inserted_set, s, 0));
}

static bool stm32mp1_sdmmc_test_get_dma_memory(Object *obj, Error **errp)
{
    STM32MP1SDMMCTestMachineState *s =
        STM32MP1_SDMMC_TEST_MACHINE(obj);

    return s->use_dma_mem;
}

static void stm32mp1_sdmmc_test_set_dma_memory(Object *obj, bool value,
                                               Error **errp)
{
    STM32MP1SDMMCTestMachineState *s =
        STM32MP1_SDMMC_TEST_MACHINE(obj);

    s->use_dma_mem = value;
}

static bool stm32mp1_sdmmc_test_get_kclk_gated(Object *obj, Error **errp)
{
    return STM32MP1_SDMMC_TEST_MACHINE(obj)->kclk_gated;
}

static void stm32mp1_sdmmc_test_set_kclk_gated(Object *obj, bool value,
                                               Error **errp)
{
    STM32MP1_SDMMC_TEST_MACHINE(obj)->kclk_gated = value;
}

static void stm32mp1_sdmmc_test_get_kclk_hz(Object *obj, Visitor *v,
                                            const char *name, void *opaque,
                                            Error **errp)
{
    STM32MP1SDMMCTestMachineState *s = STM32MP1_SDMMC_TEST_MACHINE(obj);
    uint32_t hz = s->kclk_hz;

    if (s->sdmmc) {
        hz = clock_get_hz(qdev_get_clock_in(s->sdmmc, "kclk"));
    }
    visit_type_uint32(v, name, &hz, errp);
}

static void stm32mp1_sdmmc_test_set_kclk_hz(Object *obj, Visitor *v,
                                            const char *name, void *opaque,
                                            Error **errp)
{
    STM32MP1SDMMCTestMachineState *s = STM32MP1_SDMMC_TEST_MACHINE(obj);
    uint32_t hz;

    if (!visit_type_uint32(v, name, &hz, errp)) {
        return;
    }
    s->kclk_hz = hz;
    if (s->kclk) {
        clock_update_hz(s->kclk, hz);
    }
}

static void stm32mp1_sdmmc_test_machine_init(MachineClass *mc)
{
    static const char * const valid_cpu_types[] = {
        ARM_CPU_TYPE_NAME("cortex-a7"),
        NULL
    };

    mc->desc = "STM32MP1 SDMMC qtest machine (test harness only)";
    mc->hide_from_help = true;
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

static void stm32mp1_sdmmc_test_instance_init(Object *obj)
{
    STM32MP1SDMMCTestMachineState *s =
        STM32MP1_SDMMC_TEST_MACHINE(obj);

    s->use_dma_mem = true;
}

static void stm32mp1_sdmmc_test_class_init(ObjectClass *oc, const void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);

    stm32mp1_sdmmc_test_machine_init(mc);
    object_class_property_add_bool(oc, "dma-memory",
                                   stm32mp1_sdmmc_test_get_dma_memory,
                                   stm32mp1_sdmmc_test_set_dma_memory);
    object_class_property_set_description(oc, "dma-memory",
        "Connect the controller dma-memory link to the test DMA space");
    object_class_property_add_bool(oc, "kclk-gated",
                                   stm32mp1_sdmmc_test_get_kclk_gated,
                                   stm32mp1_sdmmc_test_set_kclk_gated);
    object_class_property_set_description(oc, "kclk-gated",
        "Connect the controller kernel clock to a machine clock");
    object_class_property_add(oc, "kclk-hz", "uint32", &uint32_type_info,
                              stm32mp1_sdmmc_test_get_kclk_hz,
                              stm32mp1_sdmmc_test_set_kclk_hz, NULL, NULL);
    object_class_property_set_description(oc, "kclk-hz",
        "Kernel clock rate in Hz (0: stopped), settable at run time");
}

static const TypeInfo stm32mp1_sdmmc_test_machine_info = {
    .name = MACHINE_TYPE_NAME("stm32mp1-sdmmc-test"),
    .parent = TYPE_MACHINE,
    .class_init = stm32mp1_sdmmc_test_class_init,
    .instance_init = stm32mp1_sdmmc_test_instance_init,
    .instance_size = sizeof(STM32MP1SDMMCTestMachineState),
};

static void stm32mp1_sdmmc_test_register_types(void)
{
    type_register_static(&stm32mp1_sdmmc_test_machine_info);
}

type_init(stm32mp1_sdmmc_test_register_types)
