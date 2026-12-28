/*
 * Bosch M_CAN (release 3.2.1) CAN FD controller
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_NET_M_CAN_H
#define HW_NET_M_CAN_H

#include "hw/core/sysbus.h"
#include "net/can_emu.h"
#include "qom/object.h"

#define TYPE_M_CAN "m-can"
OBJECT_DECLARE_TYPE(MCanState, MCanClass, M_CAN)

/* Size of the register window: the M_CAN map plus integration space */
#define M_CAN_MMIO_SIZE 0x400
/* The M_CAN register map proper (reserved accesses set IR.ARA) */
#define M_CAN_CORE_SIZE 0x200
/* Registers 0x000..0x0fc of the M_CAN core */
#define M_CAN_NUM_REGS  (0x100 / 4)
/* Interrupt lines m_can_int0 and m_can_int1 (selected by ILS/ILE) */
#define M_CAN_NUM_IRQS  2
/*
 * Message RAM address space of the controller: start addresses have 16
 * bits, plus the largest list or FIFO behind them
 */
#define M_CAN_MRAM_SPACE 0x20000

/*
 * A register an integration adds to the window outside of the M_CAN
 * core (for example the TTCAN block of an integration that does not
 * model TTCAN): it reads as @reset, writes are logged as unimplemented.
 */
typedef struct MCanStubReg {
    hwaddr offset;
    uint32_t reset;
} MCanStubReg;

/**
 * MCanState:
 * @mram: link to the message RAM the controller masters
 * @mram_offset: offset in @mram of message RAM address 0, the address
 *               the start-address fields (SIDFC.FLSSA, RXF0C.F0SA, ...)
 *               count from
 * @canbus: link to the CAN bus; without one, transmissions complete
 *          with a virtual acknowledge and nothing is received
 */
struct MCanState {
    SysBusDevice parent_obj;

    MemoryRegion iomem;
    qemu_irq irq[M_CAN_NUM_IRQS];
    Clock *kclk;

    MemoryRegion *mram;
    uint64_t mram_offset;
    CanBusState *canbus;

    CanBusClientState bus_client;
    /*
     * The controller's view of the message RAM: an alias of @mram at
     * @mram_offset over a background that fails every access, in a
     * container that is the root of @mram_as.  The
     * regions are created by the first realize and live as long as the
     * device; @mram_as is created by realize and freed (RCU-deferred)
     * by unrealize.
     */
    MemoryRegion mram_root;
    MemoryRegion mram_alias;
    MemoryRegion mram_unmapped;
    MemoryRegion *mram_alias_of;
    uint64_t mram_alias_offset;
    AddressSpace *mram_as;

    uint32_t regs[M_CAN_NUM_REGS];
    /* Tx FIFO get and put buffer indices (FIFO mode) */
    uint32_t tx_fifo_gi;
    uint32_t tx_fifo_pi;
    /* QEMU_CLOCK_VIRTUAL time at which the timestamp counter was 0 */
    int64_t tsc_base_ns;
};

/**
 * MCanClass:
 * @find_stub_reg: return the stub register of @s at @offset, or NULL
 * @nbtp_reset: reset value of NBTP
 */
struct MCanClass {
    SysBusDeviceClass parent_class;

    const MCanStubReg *(*find_stub_reg)(MCanState *s, hwaddr offset);
    uint32_t nbtp_reset;
};

#endif /* HW_NET_M_CAN_H */
