/*
 * Minimal STM32MP1 USART qtest machine
 *
 * Maps one STM32MP15 USART (stm32mp1-usart) at the UART4 address of the
 * STM32MP157 with a fixed 64 MHz kernel clock, connected to the first
 * serial chardev, and a small register that latches its interrupt line
 * for the qtest.  The device keeps its property defaults (a USARTx
 * instance) so that -global can set them.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/units.h"
#include "hw/core/boards.h"
#include "hw/core/clock.h"
#include "hw/core/cpu.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-clock.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "hw/char/stm32l4x5_usart.h"
#include "system/address-spaces.h"
#include "system/memory.h"
#include "system/system.h"
#include "target/arm/cpu-qom.h"

#define TYPE_STM32MP1_USART_TEST_MACHINE \
    MACHINE_TYPE_NAME("stm32mp1-usart-test")
OBJECT_DECLARE_SIMPLE_TYPE(STM32MP1UsartTestMachineState,
                           STM32MP1_USART_TEST_MACHINE)

#define UART4_BASE       0x40010000
#define IRQ_LATCH_BASE   0x40020000
#define UART_KCLK_HZ     64000000

struct STM32MP1UsartTestMachineState {
    MachineState parent_obj;

    MemoryRegion irq_latch;
    Clock *kclk;
    uint32_t irq_level;
};

static void irq_latch_set(void *opaque, int n, int level)
{
    STM32MP1UsartTestMachineState *s = opaque;

    if (level) {
        s->irq_level |= BIT(n);
    } else {
        s->irq_level &= ~BIT(n);
    }
}

static uint64_t irq_latch_read(void *opaque, hwaddr offset, unsigned size)
{
    STM32MP1UsartTestMachineState *s = opaque;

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

static void stm32mp1_usart_test_init(MachineState *machine)
{
    STM32MP1UsartTestMachineState *s =
        STM32MP1_USART_TEST_MACHINE(machine);
    DeviceState *dev;
    SysBusDevice *sbd;
    CPUState *cpu;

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

    s->kclk = clock_new(OBJECT(machine), "uart-kclk");
    clock_set_hz(s->kclk, UART_KCLK_HZ);

    dev = qdev_new(TYPE_STM32MP1_USART);
    sbd = SYS_BUS_DEVICE(dev);
    object_property_add_child(OBJECT(machine), "uart4", OBJECT(dev));
    qdev_prop_set_chr(dev, "chardev", serial_hd(0));
    qdev_connect_clock_in(dev, "clk", s->kclk);
    sysbus_realize_and_unref(sbd, &error_fatal);
    sysbus_mmio_map(sbd, 0, UART4_BASE);
    sysbus_connect_irq(sbd, 0, qemu_allocate_irq(irq_latch_set, s, 0));
}

static void stm32mp1_usart_test_class_init(ObjectClass *oc,
                                           const void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);
    static const char * const valid_cpu_types[] = {
        ARM_CPU_TYPE_NAME("cortex-a7"),
        NULL
    };

    mc->desc = "STM32MP1 USART qtest machine (test harness only)";
    mc->hide_from_help = true;
    mc->init = stm32mp1_usart_test_init;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a7");
    mc->valid_cpu_types = valid_cpu_types;
    mc->default_ram_size = 16 * MiB;
    mc->default_ram_id = "stm32mp1-usart-test.ram";
    mc->max_cpus = 1;
    mc->no_parallel = 1;
    mc->no_floppy = 1;
    mc->no_cdrom = 1;
}

static const TypeInfo stm32mp1_usart_test_types[] = {
    {
        .name = TYPE_STM32MP1_USART_TEST_MACHINE,
        .parent = TYPE_MACHINE,
        .instance_size = sizeof(STM32MP1UsartTestMachineState),
        .class_init = stm32mp1_usart_test_class_init,
    },
};

DEFINE_TYPES(stm32mp1_usart_test_types)
