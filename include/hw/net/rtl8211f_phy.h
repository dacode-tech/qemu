/*
 * Realtek RTL8211F gigabit Ethernet PHY (Clause 22 register model)
 *
 * This is not a QOM device: a MAC model embeds an Rtl8211fPhy, routes
 * its MDIO accesses to it and reports the link state of its netdev.
 * The PHY has no interrupt line.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_NET_RTL8211F_PHY_H
#define HW_NET_RTL8211F_PHY_H

#include "migration/vmstate.h"

#define RTL8211F_PHYID1     0x001c
#define RTL8211F_PHYID2     0xc916

/* Vendor pages with a register file (registers 0x10-0x1e of each) */
#define RTL8211F_NUM_PAGES  6
#define RTL8211F_PAGE_REGS  16

/**
 * Rtl8211fPhy:
 * @link: the medium has a link partner (the netdev link is up)
 * @bmcr: basic mode control
 * @anar: auto-negotiation advertisement
 * @annp: auto-negotiation next page transmit
 * @ctrl1000: 1000BASE-T control
 * @mmd_ctrl: MMD access control (register 13)
 * @page: page select (register 0x1f); 0 is the default mapping
 * @paged: register file of the vendor pages
 * @bmsr_latched_down: BMSR.LINK_ST latched low since the last BMSR read
 */
typedef struct Rtl8211fPhy {
    bool link;
    uint16_t bmcr;
    uint16_t anar;
    uint16_t annp;
    uint16_t ctrl1000;
    uint16_t mmd_ctrl;
    uint16_t page;
    uint16_t paged[RTL8211F_NUM_PAGES][RTL8211F_PAGE_REGS];
    bool bmsr_latched_down;
} Rtl8211fPhy;

extern const VMStateDescription vmstate_rtl8211f_phy;

#define VMSTATE_RTL8211F_PHY(_field, _state) \
    VMSTATE_STRUCT(_field, _state, 1, vmstate_rtl8211f_phy, Rtl8211fPhy)

/* Power-on/pin reset: every register to its reset value */
void rtl8211f_phy_reset(Rtl8211fPhy *phy);
/* The netdev link changed */
void rtl8211f_phy_set_link(Rtl8211fPhy *phy, bool link);
/* The PHY passes frames: link up, powered and auto-negotiation resolved */
bool rtl8211f_phy_link_ok(Rtl8211fPhy *phy);
uint16_t rtl8211f_phy_read(Rtl8211fPhy *phy, unsigned reg);
void rtl8211f_phy_write(Rtl8211fPhy *phy, unsigned reg, uint16_t val);

#endif /* HW_NET_RTL8211F_PHY_H */
