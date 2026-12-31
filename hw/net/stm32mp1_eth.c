/*
 * STM32MP15 Ethernet MAC (ETH1, a Synopsys DWC EQoS 4.20a core)
 *
 * Identity and capabilities of the STM32MP15 integration:
 * - MACVR, MACHWF1R and MACHWF2R: reset values of the pinned
 *   STM32MP157x SVD (0x4042, 0x11141945, 0x41040041): 2 TX DMA
 *   channels, 1 RX DMA channel and 2 MTL queues;
 * - MACHWF0R and MACHWF3R are not in the SVD.  RM0436 rev 5 gives
 *   reset values 0x0a0d73f5 and 0x00000020, which advertise checksum
 *   offload, timestamps, MMC, EEE, PMT and more that this model does
 *   not implement.  The model advertises what it implements
 *   (decision D92 Q4): 10/100 and 1000 Mb/s, half duplex, the MDIO
 *   interface and three additional MAC addresses; no checksum offload
 *   (TXCOESEL = RXCOESEL = 0), no IEEE 1588 timestamps (TSSEL = 0),
 *   no MMC, EEE, PMT or VLAN hash.  MACHWF3R reads 0;
 * - a 64-bit data bus (descriptor skip and RX buffer size granule of
 *   8 bytes);
 * - the RTL8211F PHY of the STM32MP157C-DK2 at MDIO address 0 by
 *   default ("phy-addr").
 *
 * The DMA reset values of the SVD (0x8000 in DMAMR, DMASBMR, DMAISR,
 * DMAC0RxCR, DMAC0RxDLAR, DMAC0RxRLR and DMACxIER) set reserved or
 * read-only bits and are not used.  The values of RM0436 rev 5 are
 * used instead: 0 for these, except DMASBMR, which resets to 0x01010000.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/module.h"
#include "hw/net/dwc_eqos.h"
#include "hw/net/stm32mp1_eth.h"

#define STM32MP1_ETH_MACVR  0x00004042u
#define STM32MP1_ETH_HWF0   0x000c0027u /* MIISEL GMIISEL HDSEL SMASEL, */
                                        /* ADDMACADRSEL = 3 */
#define STM32MP1_ETH_HWF1   0x11141945u
#define STM32MP1_ETH_HWF2   0x41040041u
#define STM32MP1_ETH_HWF3   0x00000000u

static void stm32mp1_eth_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    DwcEqosClass *ec = DWC_EQOS_CLASS(oc);

    dc->desc = "STM32MP15 Ethernet MAC (DWC EQoS 4.20a)";
    ec->macvr = STM32MP1_ETH_MACVR;
    ec->hwf[0] = STM32MP1_ETH_HWF0;
    ec->hwf[1] = STM32MP1_ETH_HWF1;
    ec->hwf[2] = STM32MP1_ETH_HWF2;
    ec->hwf[3] = STM32MP1_ETH_HWF3;
    ec->num_tx_channels = 2;
    ec->num_rx_channels = 1;
    ec->num_queues = 2;
    ec->bus_width = 8;
}

static const TypeInfo stm32mp1_eth_types[] = {
    {
        .name = TYPE_STM32MP1_ETH,
        .parent = TYPE_DWC_EQOS,
        .instance_size = sizeof(DwcEqosState),
        .class_init = stm32mp1_eth_class_init,
    },
};

DEFINE_TYPES(stm32mp1_eth_types)
