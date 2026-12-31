/*
 * Minimal STM32MP1 Ethernet qtest machine
 *
 * Maps the ETH1 MAC (stm32mp1-eth) at its STM32MP157 address with RAM
 * at the DDR base, a fixed 256 MHz application clock (one RX watchdog
 * unit is then 1 us) and a small register that latches the MAC
 * interrupt line for the qtest.  The MAC masters the system address
 * space through its "dma-memory" link and takes the first -nic.
 *
 * A "stuck descriptor" window ignores writes and reads back, for every
 * 16-byte slot, a TX descriptor that the DMA owns and that is a whole
 * one-byte packet from the start of RAM: a ring placed there never
 * gets its descriptors back, which tests the bound on a DMA kick.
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
#include "hw/net/stm32mp1_eth.h"
#include "net/net.h"
#include "system/address-spaces.h"
#include "system/memory.h"
#include "target/arm/cpu-qom.h"

#define TYPE_STM32MP1_ETH_TEST_MACHINE MACHINE_TYPE_NAME("stm32mp1-eth-test")
OBJECT_DECLARE_SIMPLE_TYPE(STM32MP1EthTestMachineState,
                           STM32MP1_ETH_TEST_MACHINE)

#define ETH_BASE        0x5800a000
#define IRQ_LATCH_BASE  0x58020000
#define STUCK_BASE      0x58030000
#define STUCK_SIZE      0x1000
#define DDR_BASE        0xc0000000
#define ETH_HCLK_HZ     256000000

struct STM32MP1EthTestMachineState {
    MachineState parent_obj;

    MemoryRegion irq_latch;
    MemoryRegion stuck;
    Clock *hclk;
    uint32_t irq_level;
};

static void irq_latch_set(void *opaque, int n, int level)
{
    STM32MP1EthTestMachineState *s = opaque;

    s->irq_level = level ? 1 : 0;
}

static uint64_t irq_latch_read(void *opaque, hwaddr offset, unsigned size)
{
    STM32MP1EthTestMachineState *s = opaque;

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

static uint64_t stuck_read(void *opaque, hwaddr offset, unsigned size)
{
    switch (offset & 0xf) {
    case 0x0:
        return DDR_BASE;        /* TDES0: buffer 1 */
    case 0x8:
        return 1;               /* TDES2: B1L = 1 */
    case 0xc:
        return 0xb0000000;      /* TDES3: OWN | FD | LD */
    default:
        return 0;
    }
}

static void stuck_write(void *opaque, hwaddr offset, uint64_t value,
                        unsigned size)
{
}

static const MemoryRegionOps stuck_ops = {
    .read = stuck_read,
    .write = stuck_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 4,
        .max_access_size = 4,
        .unaligned = false,
    },
};

static void stm32mp1_eth_test_init(MachineState *machine)
{
    STM32MP1EthTestMachineState *s = STM32MP1_ETH_TEST_MACHINE(machine);
    DeviceState *dev;
    SysBusDevice *sbd;
    CPUState *cpu;

    /* qtest MMIO helpers require a first_cpu whose AS is system memory. */
    cpu = cpu_create(machine->cpu_type);
    if (!cpu) {
        error_report("Unable to initialize CPU");
        exit(1);
    }

    memory_region_add_subregion(get_system_memory(), DDR_BASE, machine->ram);
    memory_region_init_io(&s->irq_latch, OBJECT(machine), &irq_latch_ops, s,
                          "irq-latch", 4);
    memory_region_add_subregion(get_system_memory(), IRQ_LATCH_BASE,
                                &s->irq_latch);

    memory_region_init_io(&s->stuck, OBJECT(machine), &stuck_ops, s,
                          "stuck-descriptors", STUCK_SIZE);
    memory_region_add_subregion(get_system_memory(), STUCK_BASE, &s->stuck);

    s->hclk = clock_new(OBJECT(machine), "eth-hclk");
    clock_set_hz(s->hclk, ETH_HCLK_HZ);

    dev = qdev_new(TYPE_STM32MP1_ETH);
    sbd = SYS_BUS_DEVICE(dev);
    object_property_add_child(OBJECT(machine), "eth", OBJECT(dev));
    object_property_set_link(OBJECT(dev), "dma-memory",
                             OBJECT(get_system_memory()), &error_fatal);
    qemu_configure_nic_device(dev, true, NULL);
    qdev_connect_clock_in(dev, "hclk", s->hclk);
    sysbus_realize_and_unref(sbd, &error_fatal);
    sysbus_mmio_map(sbd, 0, ETH_BASE);
    sysbus_connect_irq(sbd, 0, qemu_allocate_irq(irq_latch_set, s, 0));
}

static void stm32mp1_eth_test_class_init(ObjectClass *oc, const void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);
    static const char * const valid_cpu_types[] = {
        ARM_CPU_TYPE_NAME("cortex-a7"),
        NULL
    };

    mc->desc = "STM32MP1 Ethernet qtest machine (test harness only)";
    mc->hide_from_help = true;
    mc->init = stm32mp1_eth_test_init;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a7");
    mc->valid_cpu_types = valid_cpu_types;
    mc->default_ram_size = 16 * MiB;
    mc->default_ram_id = "stm32mp1-eth-test.ram";
    mc->max_cpus = 1;
    mc->no_serial = 1;
    mc->no_parallel = 1;
    mc->no_floppy = 1;
    mc->no_cdrom = 1;
}

static const TypeInfo stm32mp1_eth_test_types[] = {
    {
        .name = TYPE_STM32MP1_ETH_TEST_MACHINE,
        .parent = TYPE_MACHINE,
        .instance_size = sizeof(STM32MP1EthTestMachineState),
        .class_init = stm32mp1_eth_test_class_init,
    },
};

DEFINE_TYPES(stm32mp1_eth_test_types)
