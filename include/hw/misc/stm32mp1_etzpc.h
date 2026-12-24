/*
 * STM32MP15x Extended TrustZone Protection Controller (ETZPC)
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

/*
 * This is a model of the ETZPC of the STM32MP15x (RM0436, chapter
 * "Extended TrustZone protection controller").  It holds the security
 * configuration of the securable peripherals (DECPROT, two bits each),
 * the secure sizes of the ROM and SYSRAM (TZMA0/TZMA1) and their lock
 * bits.  The firewalls themselves sit in front of each peripheral; this
 * device drives them through GPIO outputs, one line per peripheral
 * index n (0..95) in each of three named lists:
 *
 *  + "deny-secure"[n]: high while secure accesses of the Cortex-A
 *    domain must be refused (DECPROT 0b10, MCU isolation: only the
 *    Cortex-M domain, modelled elsewhere, may access the peripheral)
 *  + "deny-nonsecure-read"[n]: high while non-secure reads must be
 *    refused (DECPROT 0b00 and 0b10)
 *  + "deny-nonsecure-write"[n]: high while non-secure writes must be
 *    refused (DECPROT 0b00, 0b01 and 0b10)
 *
 * A gate that filters by security world only can be driven by
 * "deny-secure" and by one of the non-secure lists: the read list lets
 * non-secure writes through to a write-secure (0b01) peripheral, the
 * write list also refuses its non-secure reads.
 *
 * Reset: the enter phase restores the reset values (DECPROT0 0, the
 * others all 0b11; TZMA sizes 0x3FF; no locks) and the exit phase
 * drives every output line to the level of that configuration.  A gate
 * that clears its deny inputs in its own reset (the tz-ppc precedent)
 * is therefore re-driven after a system reset, whose exit phases all
 * run after every hold phase.
 *
 * The registers are write-secure: a non-secure write (and a write with
 * MEMTXATTRS_UNSPECIFIED, which counts as non-secure) is ignored with a
 * bus error (MEMTX_ERROR); reads are allowed to both worlds.  A write
 * to a locked setting is ignored silently.  Reads may be 8, 16 or 32
 * bits wide (firmware reads VERR by byte); writes must be 32 bits.
 */

#ifndef HW_MISC_STM32MP1_ETZPC_H
#define HW_MISC_STM32MP1_ETZPC_H

#include "hw/core/sysbus.h"
#include "qom/object.h"

#define TYPE_STM32MP1_ETZPC "stm32mp1-etzpc"
OBJECT_DECLARE_SIMPLE_TYPE(STM32MP1EtzpcState, STM32MP1_ETZPC)

#define STM32MP1_ETZPC_NUM_TZMA 2
#define STM32MP1_ETZPC_NUM_PER 96
#define STM32MP1_ETZPC_NUM_DECPROT (STM32MP1_ETZPC_NUM_PER / 16)
#define STM32MP1_ETZPC_NUM_LOCK (STM32MP1_ETZPC_NUM_PER / 32)

/* DECPROT field values */
#define STM32MP1_ETZPC_DECPROT_S_RW          0
#define STM32MP1_ETZPC_DECPROT_NS_R_S_W      1
#define STM32MP1_ETZPC_DECPROT_MCU_ISOLATION 2
#define STM32MP1_ETZPC_DECPROT_NS_RW         3

/* The named GPIO output lists */
#define STM32MP1_ETZPC_DENY_SECURE          "deny-secure"
#define STM32MP1_ETZPC_DENY_NONSECURE_READ  "deny-nonsecure-read"
#define STM32MP1_ETZPC_DENY_NONSECURE_WRITE "deny-nonsecure-write"

struct STM32MP1EtzpcState {
    /*< private >*/
    SysBusDevice parent_obj;

    /*< public >*/
    MemoryRegion mmio;

    uint32_t tzma[STM32MP1_ETZPC_NUM_TZMA];
    uint32_t decprot[STM32MP1_ETZPC_NUM_DECPROT];
    uint32_t decprot_lock[STM32MP1_ETZPC_NUM_LOCK];

    qemu_irq deny_secure[STM32MP1_ETZPC_NUM_PER];
    qemu_irq deny_nonsecure_read[STM32MP1_ETZPC_NUM_PER];
    qemu_irq deny_nonsecure_write[STM32MP1_ETZPC_NUM_PER];
};

#endif /* HW_MISC_STM32MP1_ETZPC_H */
