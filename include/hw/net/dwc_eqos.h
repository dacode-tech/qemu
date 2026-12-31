/*
 * Synopsys DesignWare Ethernet Quality-of-Service (DWC EQoS 4.x) MAC
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_NET_DWC_EQOS_H
#define HW_NET_DWC_EQOS_H

#include "hw/core/sysbus.h"
#include "hw/net/rtl8211f_phy.h"
#include "net/net.h"
#include "qom/object.h"

#define TYPE_DWC_EQOS "dwc-eqos"
OBJECT_DECLARE_TYPE(DwcEqosState, DwcEqosClass, DWC_EQOS)

/* MAC at 0x0000, MTL at 0x0c00, DMA at 0x1000 */
#define DWC_EQOS_MMIO_SIZE      0x2000
#define DWC_EQOS_NUM_REGS       (DWC_EQOS_MMIO_SIZE / 4)
/* DMA channels and MTL queues the model has registers for */
#define DWC_EQOS_MAX_CHANNELS   2
#define DWC_EQOS_MAX_QUEUES     2
/* Largest frame the MAC handles (WD/JD set), plus the FCS */
#define DWC_EQOS_MAX_FRAME      16384

/**
 * DwcEqosState:
 * @hclk: application clock; the RX interrupt watchdog counts
 *        256 << DMACxRxIWTR.RWTU of its cycles per RWT unit
 * @dma_mr: optional DMA view (link "dma-memory"); the system address
 *          space when unset
 * @phy_addr: MDIO address of the embedded RTL8211F PHY
 * @regs: register file, indexed by offset / 4
 * @rx_suspended: the RX DMA found no free descriptor (RBU) and waits
 *                for a tail pointer write
 * @rx_at_tail: the RX DMA advanced onto the tail pointer; the next
 *              packet suspends it unless the tail is written first
 * @tx_halted, @rx_halted: a DMA bus error (FBE) stopped the channel
 *                         until it is started again
 */
struct DwcEqosState {
    SysBusDevice parent_obj;

    MemoryRegion iomem;
    qemu_irq irq;
    Clock *hclk;
    NICState *nic;
    NICConf conf;
    MemoryRegion *dma_mr;
    AddressSpace dma_as;
    QEMUTimer *rx_wdt;
    uint8_t phy_addr;

    uint32_t regs[DWC_EQOS_NUM_REGS];
    bool rx_suspended;
    bool rx_at_tail;
    bool tx_halted;
    bool rx_halted;
    Rtl8211fPhy phy;

    /* transient frame buffers, not migrated */
    bool in_tx;
    uint8_t tx_frame[DWC_EQOS_MAX_FRAME];
    uint8_t rx_frame[DWC_EQOS_MAX_FRAME];
};

/**
 * DwcEqosClass:
 * @macvr: MAC_Version register (USERVER, SNPSVER)
 * @hwf: MAC_HW_Feature0..3 registers
 * @num_tx_channels: TX DMA channels (at most DWC_EQOS_MAX_CHANNELS);
 *                   only channel 0 transmits
 * @num_rx_channels: RX DMA channels; only channel 0 receives
 * @num_queues: MTL queues with registers
 * @bus_width: data bus width in bytes: the DSL unit and the RBSZ
 *             granule
 */
struct DwcEqosClass {
    SysBusDeviceClass parent_class;

    uint32_t macvr;
    uint32_t hwf[4];
    unsigned num_tx_channels;
    unsigned num_rx_channels;
    unsigned num_queues;
    unsigned bus_width;
};

#endif /* HW_NET_DWC_EQOS_H */
