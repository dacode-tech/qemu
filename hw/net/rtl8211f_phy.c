/*
 * Realtek RTL8211F gigabit Ethernet PHY (Clause 22 register model)
 *
 * Model:
 * - the link partner is an ideal 10/100/1000BASE-T full/half duplex
 *   partner; auto-negotiation completes at once to the best common
 *   mode of the advertisement (ANAR, CTRL1000), 1000/full by default;
 *   without auto-negotiation the BMCR speed and duplex are used;
 * - there is a link when the netdev link is up, the PHY is not powered
 *   down or isolated and a common mode exists; BMSR.LINK_ST latches
 *   low until read;
 * - registers 0x10-0x1e are paged by the Realtek page select register
 *   0x1f.  Page 0 maps 0x10-0x17 to page 0xa42 and 0x18-0x1e to page
 *   0xa43.  Pages 0xa42, 0xa43, 0xd04, 0xd08, 0xd8a and 0xd8c hold a
 *   register file; other pages read as zero and ignore writes;
 * - page 0xa43 register 0x12 (and 0x1a) is PHYSR: link, duplex and
 *   speed of the resolved mode; page 0xa43 register 0x1d is INSR,
 *   cleared on read, with bit 4 latching link changes.  There is no
 *   interrupt line;
 * - MMD indirect access (registers 13/14) reads zero: no EEE.
 *
 * Reset values of the vendor registers are not documented here; they
 * are zero except PHYCR2 (CLKOUT enabled).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/log.h"
#include "hw/net/mii.h"
#include "hw/net/rtl8211f_phy.h"

#define RTL_PAGE_SELECT     0x1f
#define RTL_PAGE_FIRST_REG  0x10
#define RTL_PAGE_LAST_REG   0x1e

#define RTL_PAGE_A42        0xa42
#define RTL_PAGE_A43        0xa43
#define RTL_PHYSR           0x12
#define RTL_PHYSR_ALT       0x1a
#define RTL_PHYCR2          0x19
#define RTL_INSR            0x1d

#define RTL_PHYSR_LINK      (1 << 2)
#define RTL_PHYSR_DUPLEX    (1 << 3)
#define RTL_PHYSR_100       (1 << 4)
#define RTL_PHYSR_1000      (1 << 5)
#define RTL_INSR_LINK       (1 << 4)

#define RTL_BMCR_RESET      (MII_BMCR_AUTOEN | MII_BMCR_FD | \
                             MII_BMCR_SPEED1000)
#define RTL_BMCR_WMASK      (MII_BMCR_LOOPBACK | MII_BMCR_SPEED100 | \
                             MII_BMCR_AUTOEN | MII_BMCR_PDOWN | \
                             MII_BMCR_ISOLATE | MII_BMCR_FD | \
                             MII_BMCR_SPEED1000)
#define RTL_BMSR_CAPS       (MII_BMSR_100TX_FD | MII_BMSR_100TX_HD | \
                             MII_BMSR_10T_FD | MII_BMSR_10T_HD | \
                             MII_BMSR_EXTSTAT | MII_BMSR_MFPS | \
                             MII_BMSR_AUTONEG | MII_BMSR_EXTCAP)
#define RTL_ANAR_RESET      (MII_ANAR_TXFD | MII_ANAR_TX | MII_ANAR_10FD | \
                             MII_ANAR_10 | MII_ANAR_CSMACD)
#define RTL_ANAR_WMASK      0xbfe0
#define RTL_CTRL1000_WMASK  0x1f00
/* the ideal link partner: 10/100 full/half, symmetric pause, ACK */
#define RTL_ANLPAR_PARTNER  (MII_ANLPAR_ACK | MII_ANLPAR_PAUSE | \
                             MII_ANLPAR_TXFD | MII_ANLPAR_TX | \
                             MII_ANLPAR_10FD | MII_ANLPAR_10 | \
                             MII_ANLPAR_CSMACD)
#define RTL_STAT1000_PARTNER (MII_STAT1000_LOK | MII_STAT1000_ROK | \
                              MII_STAT1000_FULL | MII_STAT1000_HALF)

static const uint16_t rtl8211f_pages[RTL8211F_NUM_PAGES] = {
    0xa42, 0xa43, 0xd04, 0xd08, 0xd8a, 0xd8c,
};

/* The resolved mode: speed in Mb/s (0: none) and duplex */
static unsigned rtl8211f_resolve(Rtl8211fPhy *phy, bool *full)
{
    if (!(phy->bmcr & MII_BMCR_AUTOEN)) {
        *full = phy->bmcr & MII_BMCR_FD;
        if (phy->bmcr & MII_BMCR_SPEED1000) {
            return 1000;
        }
        return phy->bmcr & MII_BMCR_SPEED100 ? 100 : 10;
    }
    *full = true;
    if (phy->ctrl1000 & MII_CTRL1000_FULL) {
        return 1000;
    }
    if (phy->ctrl1000 & MII_CTRL1000_HALF) {
        *full = false;
        return 1000;
    }
    if (phy->anar & MII_ANAR_TXFD) {
        return 100;
    }
    if (phy->anar & MII_ANAR_TX) {
        *full = false;
        return 100;
    }
    if (phy->anar & MII_ANAR_10FD) {
        return 10;
    }
    if (phy->anar & MII_ANAR_10) {
        *full = false;
        return 10;
    }
    return 0;
}

bool rtl8211f_phy_link_ok(Rtl8211fPhy *phy)
{
    bool full;

    if (!phy->link || (phy->bmcr & (MII_BMCR_PDOWN | MII_BMCR_ISOLATE))) {
        return false;
    }
    return rtl8211f_resolve(phy, &full) != 0;
}

static uint16_t *rtl8211f_page_reg(Rtl8211fPhy *phy, unsigned reg)
{
    uint16_t page = phy->page;
    unsigned i;

    if (page == 0) {
        page = reg < 0x18 ? RTL_PAGE_A42 : RTL_PAGE_A43;
    }
    for (i = 0; i < RTL8211F_NUM_PAGES; i++) {
        if (rtl8211f_pages[i] == page) {
            return &phy->paged[i][reg - RTL_PAGE_FIRST_REG];
        }
    }
    return NULL;
}

static uint16_t rtl8211f_effective_page(Rtl8211fPhy *phy, unsigned reg)
{
    if (phy->page == 0) {
        return reg < 0x18 ? RTL_PAGE_A42 : RTL_PAGE_A43;
    }
    return phy->page;
}

static uint16_t rtl8211f_physr(Rtl8211fPhy *phy)
{
    uint16_t val;
    unsigned speed;
    bool full;

    if (!rtl8211f_phy_link_ok(phy)) {
        return 0;
    }
    speed = rtl8211f_resolve(phy, &full);
    val = RTL_PHYSR_LINK;
    if (full) {
        val |= RTL_PHYSR_DUPLEX;
    }
    if (speed == 1000) {
        val |= RTL_PHYSR_1000;
    } else if (speed == 100) {
        val |= RTL_PHYSR_100;
    }
    return val;
}

/* Record a possible link change: latch BMSR low and INSR */
static void rtl8211f_link_changed(Rtl8211fPhy *phy, bool before)
{
    bool now = rtl8211f_phy_link_ok(phy);
    uint16_t *insr;

    if (!now) {
        phy->bmsr_latched_down = true;
    }
    if (now != before) {
        insr = &phy->paged[1][RTL_INSR - RTL_PAGE_FIRST_REG];
        *insr |= RTL_INSR_LINK;
    }
}

static void rtl8211f_soft_reset(Rtl8211fPhy *phy)
{
    phy->bmcr = RTL_BMCR_RESET;
    phy->anar = RTL_ANAR_RESET;
    phy->annp = 0x2001;
    phy->ctrl1000 = MII_CTRL1000_FULL;
    phy->mmd_ctrl = 0;
}

void rtl8211f_phy_reset(Rtl8211fPhy *phy)
{
    rtl8211f_soft_reset(phy);
    phy->page = 0;
    memset(phy->paged, 0, sizeof(phy->paged));
    phy->paged[1][RTL_PHYCR2 - RTL_PAGE_FIRST_REG] = 0x0001;
    phy->bmsr_latched_down = !rtl8211f_phy_link_ok(phy);
}

void rtl8211f_phy_set_link(Rtl8211fPhy *phy, bool link)
{
    bool before = rtl8211f_phy_link_ok(phy);

    phy->link = link;
    rtl8211f_link_changed(phy, before);
}

uint16_t rtl8211f_phy_read(Rtl8211fPhy *phy, unsigned reg)
{
    bool an_done = (phy->bmcr & MII_BMCR_AUTOEN) && rtl8211f_phy_link_ok(phy);
    uint16_t val, page, *p;

    switch (reg) {
    case MII_BMCR:
        return phy->bmcr;
    case MII_BMSR:
        val = RTL_BMSR_CAPS;
        if (an_done) {
            val |= MII_BMSR_AN_COMP;
        }
        if (rtl8211f_phy_link_ok(phy) && !phy->bmsr_latched_down) {
            val |= MII_BMSR_LINK_ST;
        }
        phy->bmsr_latched_down = !rtl8211f_phy_link_ok(phy);
        return val;
    case MII_PHYID1:
        return RTL8211F_PHYID1;
    case MII_PHYID2:
        return RTL8211F_PHYID2;
    case MII_ANAR:
        return phy->anar;
    case MII_ANLPAR:
        return an_done ? RTL_ANLPAR_PARTNER : 0;
    case MII_ANER:
        return an_done ? MII_ANER_NWAY : 0;
    case MII_ANNP:
        return phy->annp;
    case MII_ANLPRNP:
        return 0;
    case MII_CTRL1000:
        return phy->ctrl1000;
    case MII_STAT1000:
        return an_done ? RTL_STAT1000_PARTNER : 0;
    case MII_MDDACR:
        return phy->mmd_ctrl;
    case MII_MDDAADR:
        return 0;
    case MII_EXTSTAT:
        return MII_EXTSTAT_1000T_FD | MII_EXTSTAT_1000T_HD;
    case RTL_PAGE_SELECT:
        return phy->page;
    default:
        break;
    }
    if (reg < RTL_PAGE_FIRST_REG || reg > RTL_PAGE_LAST_REG) {
        qemu_log_mask(LOG_GUEST_ERROR, "rtl8211f: read of reserved "
                      "register %u\n", reg);
        return 0;
    }
    page = rtl8211f_effective_page(phy, reg);
    if (page == RTL_PAGE_A43 && (reg == RTL_PHYSR || reg == RTL_PHYSR_ALT)) {
        return rtl8211f_physr(phy);
    }
    p = rtl8211f_page_reg(phy, reg);
    if (!p) {
        qemu_log_mask(LOG_UNIMP, "rtl8211f: read of page 0x%x register "
                      "0x%x\n", page, reg);
        return 0;
    }
    val = *p;
    if (page == RTL_PAGE_A43 && reg == RTL_INSR) {
        *p = 0;
    }
    return val;
}

void rtl8211f_phy_write(Rtl8211fPhy *phy, unsigned reg, uint16_t val)
{
    bool before = rtl8211f_phy_link_ok(phy);
    uint16_t page, *p;

    switch (reg) {
    case MII_BMCR:
        if (val & MII_BMCR_RESET) {
            rtl8211f_soft_reset(phy);
        } else {
            if (val & MII_BMCR_LOOPBACK) {
                qemu_log_mask(LOG_UNIMP, "rtl8211f: loopback\n");
            }
            /* ANRESTART: auto-negotiation completes at once */
            phy->bmcr = val & RTL_BMCR_WMASK;
        }
        break;
    case MII_ANAR:
        phy->anar = (val & RTL_ANAR_WMASK) | MII_ANAR_CSMACD;
        break;
    case MII_ANNP:
        phy->annp = val;
        break;
    case MII_CTRL1000:
        phy->ctrl1000 = val & RTL_CTRL1000_WMASK;
        break;
    case MII_MDDACR:
        phy->mmd_ctrl = val & 0xc01f;
        break;
    case MII_MDDAADR:
        break;
    case RTL_PAGE_SELECT:
        phy->page = val;
        return;
    case MII_BMSR:
    case MII_PHYID1:
    case MII_PHYID2:
    case MII_ANLPAR:
    case MII_ANER:
    case MII_ANLPRNP:
    case MII_STAT1000:
    case MII_EXTSTAT:
        qemu_log_mask(LOG_GUEST_ERROR, "rtl8211f: write to read-only "
                      "register %u\n", reg);
        return;
    default:
        if (reg < RTL_PAGE_FIRST_REG || reg > RTL_PAGE_LAST_REG) {
            qemu_log_mask(LOG_GUEST_ERROR, "rtl8211f: write to reserved "
                          "register %u\n", reg);
            return;
        }
        page = rtl8211f_effective_page(phy, reg);
        if (page == RTL_PAGE_A43 &&
            (reg == RTL_PHYSR || reg == RTL_PHYSR_ALT || reg == RTL_INSR)) {
            return;
        }
        p = rtl8211f_page_reg(phy, reg);
        if (!p) {
            qemu_log_mask(LOG_UNIMP, "rtl8211f: write of page 0x%x register "
                          "0x%x\n", page, reg);
            return;
        }
        *p = val;
        return;
    }
    rtl8211f_link_changed(phy, before);
}

const VMStateDescription vmstate_rtl8211f_phy = {
    .name = "rtl8211f-phy",
    .version_id = 1,
    .minimum_version_id = 1,
    .fields = (const VMStateField[]) {
        VMSTATE_BOOL(link, Rtl8211fPhy),
        VMSTATE_UINT16(bmcr, Rtl8211fPhy),
        VMSTATE_UINT16(anar, Rtl8211fPhy),
        VMSTATE_UINT16(annp, Rtl8211fPhy),
        VMSTATE_UINT16(ctrl1000, Rtl8211fPhy),
        VMSTATE_UINT16(mmd_ctrl, Rtl8211fPhy),
        VMSTATE_UINT16(page, Rtl8211fPhy),
        VMSTATE_UINT16_2DARRAY(paged, Rtl8211fPhy, RTL8211F_NUM_PAGES,
                               RTL8211F_PAGE_REGS),
        VMSTATE_BOOL(bmsr_latched_down, Rtl8211fPhy),
        VMSTATE_END_OF_LIST()
    },
};
