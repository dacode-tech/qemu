/*
 * Minimal STM32MP1 FDCAN qtest machine
 *
 * Maps FDCAN1 and FDCAN2 at their STM32MP157 addresses with the shared
 * FDCAN message RAM, a fixed kernel clock, and a small register that
 * latches the four controller interrupt lines for the qtest.  The
 * controllers join the can-bus objects given by the canbus0/canbus1
 * machine properties.  Both controllers address the whole message RAM
 * (mram-offset 0, as the Linux m_can driver programs the STM32MP157C-DK2
 * slices); fdcan2-mram-offset overrides the FDCAN2 offset.  FDCAN1 has
 * the TTCAN registers.  With generic-m-can set, both controllers are
 * the bare M_CAN core instead of the STM32MP1 integration.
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
#include "hw/net/stm32mp1_fdcan.h"
#include "net/can_emu.h"
#include "system/address-spaces.h"
#include "system/memory.h"
#include "target/arm/cpu-qom.h"

#define TYPE_STM32MP1_FDCAN_TEST_MACHINE \
    MACHINE_TYPE_NAME("stm32mp1-fdcan-test")
OBJECT_DECLARE_SIMPLE_TYPE(STM32MP1FdcanTestMachineState,
                           STM32MP1_FDCAN_TEST_MACHINE)

#define FDCAN_NUM        2
#define FDCAN1_BASE      0x4400e000
#define FDCAN2_BASE      0x4400f000
#define FDCAN_MRAM_BASE  0x44011000
#define FDCAN_MRAM_SIZE  0x2800
#define IRQ_LATCH_BASE   0x44020000
#define FDCAN_KCLK_HZ    10000000

struct STM32MP1FdcanTestMachineState {
    MachineState parent_obj;

    MemoryRegion mram;
    MemoryRegion irq_latch;
    Clock *kclk;
    CanBusState *canbus[FDCAN_NUM];
    uint64_t fdcan2_mram_offset;
    bool generic_m_can;
    uint32_t irq_level;
};

static void irq_latch_set(void *opaque, int n, int level)
{
    STM32MP1FdcanTestMachineState *s = opaque;

    if (level) {
        s->irq_level |= BIT(n);
    } else {
        s->irq_level &= ~BIT(n);
    }
}

static uint64_t irq_latch_read(void *opaque, hwaddr offset, unsigned size)
{
    STM32MP1FdcanTestMachineState *s = opaque;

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

static void stm32mp1_fdcan_test_init(MachineState *machine)
{
    STM32MP1FdcanTestMachineState *s =
        STM32MP1_FDCAN_TEST_MACHINE(machine);
    static const hwaddr base[FDCAN_NUM] = { FDCAN1_BASE, FDCAN2_BASE };
    CPUState *cpu;
    unsigned i, j;

    /* qtest MMIO helpers require a first_cpu whose AS is system memory. */
    cpu = cpu_create(machine->cpu_type);
    if (!cpu) {
        error_report("Unable to initialize CPU");
        exit(1);
    }

    memory_region_init_ram(&s->mram, NULL, "fdcan-mram",
                           FDCAN_MRAM_SIZE, &error_fatal);
    memory_region_add_subregion(get_system_memory(), FDCAN_MRAM_BASE,
                                &s->mram);
    memory_region_init_io(&s->irq_latch, OBJECT(machine), &irq_latch_ops, s,
                          "irq-latch", 4);
    memory_region_add_subregion(get_system_memory(), IRQ_LATCH_BASE,
                                &s->irq_latch);

    s->kclk = clock_new(OBJECT(machine), "fdcan-kclk");
    clock_set_hz(s->kclk, FDCAN_KCLK_HZ);

    for (i = 0; i < FDCAN_NUM; i++) {
        DeviceState *dev = qdev_new(s->generic_m_can ? TYPE_M_CAN
                                                     : TYPE_STM32MP1_FDCAN);
        SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
        g_autofree char *name = g_strdup_printf("fdcan%u", i + 1);

        object_property_add_child(OBJECT(machine), name, OBJECT(dev));
        object_property_set_link(OBJECT(dev), "mram", OBJECT(&s->mram),
                                 &error_fatal);
        qdev_prop_set_uint64(dev, "mram-offset",
                             i ? s->fdcan2_mram_offset : 0);
        if (s->canbus[i]) {
            object_property_set_link(OBJECT(dev), "canbus",
                                     OBJECT(s->canbus[i]), &error_fatal);
        }
        if (!s->generic_m_can) {
            qdev_prop_set_bit(dev, "ttcan", i == 0);
        }
        qdev_connect_clock_in(dev, "kclk", s->kclk);
        sysbus_realize_and_unref(sbd, &error_fatal);
        sysbus_mmio_map(sbd, 0, base[i]);
        for (j = 0; j < M_CAN_NUM_IRQS; j++) {
            sysbus_connect_irq(sbd, j,
                               qemu_allocate_irq(irq_latch_set, s,
                                                 i * M_CAN_NUM_IRQS + j));
        }
    }
}

static bool stm32mp1_fdcan_test_get_generic(Object *obj, Error **errp)
{
    return STM32MP1_FDCAN_TEST_MACHINE(obj)->generic_m_can;
}

static void stm32mp1_fdcan_test_set_generic(Object *obj, bool value,
                                            Error **errp)
{
    STM32MP1_FDCAN_TEST_MACHINE(obj)->generic_m_can = value;
}

static void stm32mp1_fdcan_test_instance_init(Object *obj)
{
    STM32MP1FdcanTestMachineState *s = STM32MP1_FDCAN_TEST_MACHINE(obj);
    unsigned i;

    for (i = 0; i < FDCAN_NUM; i++) {
        g_autofree char *prop = g_strdup_printf("canbus%u", i);

        object_property_add_link(obj, prop, TYPE_CAN_BUS,
                                 (Object **)&s->canbus[i],
                                 object_property_allow_set_link, 0);
    }
    object_property_add_bool(obj, "generic-m-can",
                             stm32mp1_fdcan_test_get_generic,
                             stm32mp1_fdcan_test_set_generic);
    object_property_add_uint64_ptr(obj, "fdcan2-mram-offset",
                                   &s->fdcan2_mram_offset,
                                   OBJ_PROP_FLAG_READWRITE);
}

static void stm32mp1_fdcan_test_class_init(ObjectClass *oc,
                                          const void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);
    static const char * const valid_cpu_types[] = {
        ARM_CPU_TYPE_NAME("cortex-a7"),
        NULL
    };

    mc->desc = "STM32MP1 FDCAN qtest machine (test harness only)";
    mc->hide_from_help = true;
    mc->init = stm32mp1_fdcan_test_init;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a7");
    mc->valid_cpu_types = valid_cpu_types;
    mc->default_ram_size = 16 * MiB;
    mc->default_ram_id = "stm32mp1-fdcan-test.ram";
    mc->max_cpus = 1;
    mc->no_serial = 1;
    mc->no_parallel = 1;
    mc->no_floppy = 1;
    mc->no_cdrom = 1;
}

static const TypeInfo stm32mp1_fdcan_test_types[] = {
    {
        .name = TYPE_STM32MP1_FDCAN_TEST_MACHINE,
        .parent = TYPE_MACHINE,
        .instance_size = sizeof(STM32MP1FdcanTestMachineState),
        .instance_init = stm32mp1_fdcan_test_instance_init,
        .class_init = stm32mp1_fdcan_test_class_init,
    },
};

DEFINE_TYPES(stm32mp1_fdcan_test_types)
