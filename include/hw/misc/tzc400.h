/*
 * Arm CoreLink TZC-400 TrustZone Address Space Controller
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

/*
 * This is a model of the Arm CoreLink TZC-400 TrustZone Address Space
 * Controller as integrated, for example, in front of the DDR controller
 * of the STM32MP15x (RM0436, chapter "TrustZone address space
 * controller for DDR"); the register interface follows the TZC-400
 * Technical Reference Manual and the Trusted Firmware-A driver.
 *
 * QEMU interface:
 *  + QOM property "downstream": the MemoryRegion the filters guard
 *    (for instance the DDR RAM); every filter forwards to it
 *  + QOM property "base-address": the physical address the downstream
 *    is mapped at in the system, i.e. the address the region registers
 *    compare against for downstream offset 0 (4 KiB aligned)
 *  + QOM properties "num-filters" (1..4), "num-regions" (1..9) and
 *    "addr-width" (32..64): the build configuration, reported by
 *    BUILD_CONFIG; the defaults are those of the STM32MP15x (2, 9, 32)
 *  + sysbus MMIO region 0: the 4 KiB register block
 *  + sysbus MMIO regions 1..num-filters: the upstream (slave) port of
 *    each filter unit, of the size of the downstream; map the port of
 *    each bus master group in its address space
 *  + sysbus IRQ 0: tzcint, high while ACTION requests an interrupt and
 *    INT_STATUS reports a failure
 *
 * Transactions are classified by their MemTxAttrs: attrs.secure is the
 * AxPROT[1] security attribute (MEMTXATTRS_UNSPECIFIED counts as
 * non-secure), attrs.requester_id provides the NSAID (bits [3:0]) and
 * the FAIL_ID ID field (bits [10:0], the AXI ID width of the STM32MP15x
 * integration), and attrs.user the privilege of FAIL_CONTROL.  An
 * access with attrs.debug set (gdbstub, monitor) is filtered like any
 * other but records no failure and raises no interrupt.
 *
 * A transaction that fails its region permission check never reaches
 * the downstream: reads return zero and writes are ignored.  The first
 * failure of a filter is recorded in its FAIL_* registers and sets its
 * INT_STATUS bit, later ones set the overrun bit until INT_CLEAR; an
 * access matching more than one of regions 1..8 enabled on its filter
 * fails and sets the overlap bit.  ACTION selects the response: bit 0
 * a DECERR bus error (MEMTX_DECODE_ERROR) instead of OKAY, bit 1 the
 * interrupt.  A filter whose gate keeper is closed (the reset state)
 * would stall its transactions; the model completes them with a DECERR
 * without touching the downstream and logs a guest error.  Until the
 * firmware opens the filters, nothing reaches the downstream through
 * them: a board that starts without such firmware must open them
 * itself or load and run from the downstream directly.
 *
 * The register block is secure-only: a non-secure access reads as zero,
 * ignores the write and returns a bus error (MEMTX_ERROR).  A register
 * reads as an aligned word, halfword or byte (the byte lanes of the
 * word); it is written by words only, a narrower write is ignored and
 * returns MEMTX_DECODE_ERROR.
 */

#ifndef HW_MISC_TZC400_H
#define HW_MISC_TZC400_H

#include "hw/core/sysbus.h"
#include "qom/object.h"

#define TYPE_TZC400 "tzc400"
OBJECT_DECLARE_SIMPLE_TYPE(TZC400State, TZC400)

#define TYPE_TZC400_IOMMU_MEMORY_REGION "tzc400-iommu-memory-region"

#define TZC400_MAX_FILTERS 4
#define TZC400_MAX_REGIONS 9

typedef struct TZC400Filter {
    /* the upstream port: an IOMMU region over downstream or checked */
    IOMMUMemoryRegion upstream;
    /* the slow path for every access that is not fully allowed */
    MemoryRegion checked;
    AddressSpace *checked_as;
    TZC400State *tzc;
    unsigned index;
} TZC400Filter;

struct TZC400State {
    /*< private >*/
    SysBusDevice parent_obj;

    /*< public >*/
    /* Properties */
    MemoryRegion *downstream;
    uint64_t base_address;
    uint32_t num_filters;
    uint32_t num_regions;
    uint32_t addr_width;

    /* Guest-visible state */
    uint32_t action;
    uint32_t gate_keeper;
    uint32_t speculation_ctrl;
    uint32_t int_status;
    uint64_t fail_address[TZC400_MAX_FILTERS];
    uint32_t fail_control[TZC400_MAX_FILTERS];
    uint32_t fail_id[TZC400_MAX_FILTERS];
    uint64_t region_base[TZC400_MAX_REGIONS];
    uint64_t region_top[TZC400_MAX_REGIONS];
    uint32_t region_attributes[TZC400_MAX_REGIONS];
    uint32_t region_id_access[TZC400_MAX_REGIONS];

    /* Set up by realize */
    uint64_t addr_mask;
    MemoryRegion regs;
    TZC400Filter filter[TZC400_MAX_FILTERS];
    AddressSpace *downstream_as;
    qemu_irq irq;
};

#endif /* HW_MISC_TZC400_H */
