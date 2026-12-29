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
 * Reset: the enter phase restores the reset values (DECPROT0 the
 * "decprot0-reset" property, default 0, see below; the others all
 * 0b11; TZMA sizes 0x3FF; no locks) and the exit phase
 * drives every output line to the level of that configuration.  A gate
 * that clears its deny inputs in its own reset (the tz-ppc precedent)
 * is therefore re-driven after a system reset, whose exit phases all
 * run after every hold phase.
 *
 * The "decprot0-reset" property (uint32, default 0, the RM0436 reset
 * value) replaces the DECPROT0 reset value, indices 0..15.  A board
 * without secure firmware (a direct boot of a non-secure kernel) sets
 * the fields of the peripherals it opens to 0b11, so that the
 * registers and the firewalls agree: DECPROT0 reads that value and
 * the lines are driven from it at every reset, as if a firmware had
 * programmed it.  The registers stay write-secure (a secure write can
 * still close an index until the next reset), nothing is locked, and
 * the TZMA sizes keep their reset values.
 *
 * The registers are write-secure: a non-secure write (and a write with
 * MEMTXATTRS_UNSPECIFIED, which counts as non-secure) is ignored with a
 * bus error (MEMTX_ERROR); reads are allowed to both worlds.  A write
 * to a locked setting is ignored silently.  Reads may be 8, 16 or 32
 * bits wide (firmware reads VERR by byte); writes must be 32 bits.
 *
 * TZMA ports: the two TrustZone memory adapters that TZMA0_SIZE (the
 * ROM) and TZMA1_SIZE (the SYSRAM) configure are modelled in this
 * device, as filter ports in front of a memory:
 *
 *  + sysbus MMIO region 0: the registers (0x400 bytes);
 *  + sysbus MMIO region 1 + i: the TZMAi port, "tzmai-size" bytes
 *    (defaults 0x20000 for TZMA0 and 0x40000 for TZMA1, the STM32MP15x
 *    ROM and SYSRAM sizes), forwarding to the memory region of the
 *    "tzmai-downstream" link at the same offset.
 *
 * The region 0 of a TZMA, from offset 0 up to R0SIZE * 4 KiB (clamped
 * to the port size), is secure: a non-secure access to it fails with a
 * bus error (MEMTX_ERROR) and never reaches the memory; the rest of the
 * port is open to both worlds, and a secure access passes everywhere.
 * R0SIZE 0 makes the whole port non-secure; the reset value 0x3FF makes
 * it all secure.  R0SIZE counts 4 KiB pages as the OP-TEE driver reads
 * it (secure size = R0SIZE * 4 KiB); the Trusted Firmware-A sp_min
 * setup writes the number of secure pages minus one, so under this
 * model a TF-A-configured SYSRAM has one secure page less than TF-A
 * intends (a known bring-up risk, to be checked against firmware).
 * The ports use the IOMMU memory region pattern of
 * tz-mpc, with a 4 KiB granule: a permitted access is translated to the
 * memory itself, so RAM behind a port stays on the fast path and code
 * runs from it; a TZMAi_SIZE write or a reset that changes the secure
 * size unmaps the port's translations.
 *
 * Unspecified attributes: as in tz-mpc, an access with
 * MEMTXATTRS_UNSPECIFIED counts as secure on a port, so the image
 * loaders that write at reset and DMA masters that issue no attributes
 * reach the memory.  This is an exception: the registers of this
 * device, its DECPROT firewalls and the TZC-400 treat an unspecified
 * access as non-secure.
 *
 * A port whose downstream link is not set answers every access with a
 * decode error.  Mapping a port is optional; the sysbus region numbers
 * do not depend on which ports are used.
 *
 * Lifecycle: realize checks the port properties and creates the ports;
 * unrealize unmaps the sysbus regions and frees the address spaces
 * after an RCU grace period.  As with tz-mpc, a port that a vCPU has
 * used holds the vCPU's IOMMU notifier, so the device is not unrealized
 * once the guest has run (no hot-unplug); unrealize covers the
 * construction-time teardown.
 */

#ifndef HW_MISC_STM32MP1_ETZPC_H
#define HW_MISC_STM32MP1_ETZPC_H

#include "hw/core/sysbus.h"
#include "qom/object.h"

#define TYPE_STM32MP1_ETZPC "stm32mp1-etzpc"
OBJECT_DECLARE_SIMPLE_TYPE(STM32MP1EtzpcState, STM32MP1_ETZPC)

#define TYPE_STM32MP1_ETZPC_TZMA_IOMMU_MEMORY_REGION \
    "stm32mp1-etzpc-tzma-iommu-memory-region"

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

/* The TZMA granule: R0SIZE counts 4 KiB pages */
#define STM32MP1_ETZPC_TZMA_GRANULE 0x1000

/* One TZMA port (see above) */
typedef struct STM32MP1EtzpcTzma {
    IOMMUMemoryRegion upstream;
    MemoryRegion blocked;
    /* heap-allocated: an RCU reader may outlive the unrealize */
    AddressSpace *downstream_as;
    AddressSpace *blocked_as;
    STM32MP1EtzpcState *etzpc;
    unsigned index;

    /* properties */
    MemoryRegion *downstream;
    uint64_t size;
} STM32MP1EtzpcTzma;

struct STM32MP1EtzpcState {
    /*< private >*/
    SysBusDevice parent_obj;

    /*< public >*/
    MemoryRegion mmio;
    STM32MP1EtzpcTzma port[STM32MP1_ETZPC_NUM_TZMA];
    bool ports_init;

    uint32_t tzma[STM32MP1_ETZPC_NUM_TZMA];
    uint32_t decprot[STM32MP1_ETZPC_NUM_DECPROT];
    uint32_t decprot_lock[STM32MP1_ETZPC_NUM_LOCK];

    /* property: the value DECPROT0 takes at every reset */
    uint32_t decprot0_reset;

    qemu_irq deny_secure[STM32MP1_ETZPC_NUM_PER];
    qemu_irq deny_nonsecure_read[STM32MP1_ETZPC_NUM_PER];
    qemu_irq deny_nonsecure_write[STM32MP1_ETZPC_NUM_PER];
};

#endif /* HW_MISC_STM32MP1_ETZPC_H */
