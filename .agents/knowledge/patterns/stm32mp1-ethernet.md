# STM32MP1 Ethernet: DWMAC4 (st,stm32mp1-dwmac) + RTL8211F model and host-bridge verification

Store: qemu:U489 · Epic: E11 · Wave: W69 · Base: `1c0f0bf0ce` (branch
`pyqemu`) · Date: 2026-12-31 · Status: **signed 2026-12-31, user
(qemu:D92, "take as recommended")**. Section 6 lists the resolutions
for Q1-Q12. Work order:
- `qemu:U491` (A1, C model)
- `qemu:U492` (A2, pyqemu wiring and N3 API)
- `qemu:U493` (A3, Linux and U-Boot tests)
- `qemu:U494` (B, T2 via E3/EthSegment/U328)

A1 (`qemu:U491`) landed at `e47d41e3eb`; section 8 is its record.
A2 (`qemu:U492`) landed at `f5f33d05c4`; section 9 is its record.
A3 (`qemu:U493`) landed 2026-12-31; section 10 is its record (opt-in
mock network stage passing; EXTI event-70 fix; T1 tap manual).
B (`qemu:U494`) landed at `4b9ec7e15b`; section 11 is its record (E3 in
a pyqemu child, the T2 chain, the manual T1/T2 host commands). The
non-API U494 follow-ups (`qemu:U501`) are in section 11.6; the API
additions (client chardev, token secret, TLS, `build(eth=x-pyqemu-link)`)
are deferred for the user (11.5).
U492 follow-ups (`qemu:U499`) landed 2026-12-31; section 12 is their
record (qapi drift test, clock/gate and IRQ decisions, overrides
deferral, no-peer NIC).

Sections 2-5 are still written as the proposal. Where section 2 offers
options, section 6 says which one was chosen. Related
signed decisions: D47 (vSwitch and uplink), D49/D51-D56 (E3
`x-pyqemu-link` netdev), D50 (EthSegment export), D9/D62 (reference
reuse and licences). Related in-flight work: `qemu:U328` (vSwitch host
uplink, separate worktree; cited read-only, may still change).

Legend: **O** = observed here (file, DTB, SVD, log or host probe);
**I** = inference; **U** = unverified (needs RM0436, hardware or a run);
**P** = proposal.
Linux line references are to mainline **v6.18**, fetched to
`/tmp/opencode/u489-linux/` (not tracked). The pinned kernel is ST's
6.18.37 and may differ from mainline in places.

## When to Use

Read this before planning or implementing DK2 Ethernet: the C
DWMAC4/PHY model, its pyqemu SoC/board wiring, the netdev binding, the
host-bridge path (QEMU tap/bridge, or E3 + EthSegment + U328 uplink),
or the Linux `end0` ping/TCP test. For the vSwitch itself read
`pyqemu-vswitch.md`. For the boot chain read `stm32mp1-bringup.md`
section 4.5.

## 1. Facts

### 1.1 DK2 DTB wiring (O)

Pinned DTB: catalogue `stm32mp1-openstlinux` member `stm32mp157c-dk2.dtb`,
sha256 `b46c35a8...d7b27554`, 122737 bytes (also at
`/tmp/opencode/u459/stm32mp157c-dk2.dtb`). It was decoded with
`pyqemu.dts.read_fdt` (there is no `dtc` on this host). Offsets are
file offsets of the `FDT_BEGIN_NODE` token (`off_dt_struct` 0x38).

| Node / property | Value | Offset |
|---|---|---|
| `/soc/bus@5c007000/ethernet@5800a000` | `compatible = "st,stm32mp1-dwmac", "snps,dwmac-4.20a"`; `reg = <0x5800a000 0x2000>` (`stmmaceth`) | 0x12e68 |
| interrupts | `interrupts-extended = <&gic 0 61 4>, <&exti 70 4>`, names `macirq`, `eth_wake_irq` (GIC SPI 61, level high; EXTI line 70) | " |
| clocks | `<&rcc 105 ETHMAC>, <103 ETHTX>, <104 ETHRX>, <123 ETHCK_K>, <169 ETHPTP_K>, <112 ETHSTP>` with names `stmmaceth`, `mac-clk-tx`, `mac-clk-rx`, `eth-ck`, `ptp_ref`, `ethstp` (IDs from `include/dt-bindings/clock/stm32mp1-clks.h:116-180`) | " |
| syscon | `st,syscon = <&syscfg 0x4>` (SYSCFG_PMCSETR) | " |
| DMA/AXI | `snps,mixed-burst`, `snps,pbl = 2`, `snps,tso`, `snps,axi-config` (wr/rd_osr_lmt 7, blen 16/8/4) | 0x130e0 |
| PHY | `phy-mode = "rgmii-id"`, `max-speed = 1000`, `phy-handle` -> `mdio` (`snps,dwmac-mdio`) / `ethernet-phy@0` (`reg = 0`). It has no `compatible`, no IRQ and no reset GPIO, so Linux matches the PHY by its ID registers and polls it | 0x13154 / 0x1319c |
| absent | no `resets`, no `st,ext-phyclk`, no `st,eth-clk-sel`, no `st,eth-ref-clk-sel`, no `fixed-link`, no `mac-address` | — |
| firewall | `access-controllers = <&etzpc 94>` | " |
| MAC | `nvmem-cells = <&mac@e4>` (`mac-address`). `/soc/efuse@5c005000/mac@e4` has `reg = <0xe4 6>`, which is BSEC OTP words 57-58 | 0xbd18 |
| pins | `rgmii-0`/`rgmii-sleep-0` (AF11): PG5 CLK125, PG4 GTX_CLK, PG13/PG14/PC2/PE2 TXD0-3, PB11 TX_CTL, PC1 MDC, PA2 MDIO, PC4/PC5/PB0/PB1 RXD0-3, PA1 RX_CLK, PA7 RX_CTL | 0x2140 / 0x224c |
| other | `power-domains = <&pd_d1>`, `wakeup-source`, alias `ethernet0` | aliases 0x148e8 |

Board fact (from the task): CN8 is a 10/100/1000 RGMII port with a
Realtek RTL8211F-CG PHY at MDIO address 0. The PHY supplies the 125 MHz
clock (PG5 CLK125) because `st,eth-clk-sel` is absent (I).

### 1.2 SoC side: SVD, IRQ, RCC, SYSCFG, ETZPC, BSEC (O)

- SVD (pinned ST STM32MP157x.svd v1.7, sha256 `141e7a4f...ed14f`) has
  three blocks:
  - `ETH_MAC_MMC` at 0x5800A000+0xBD4: 95 registers.
  - `ETH_MTL` at 0x5800AC00+0x400: 25 registers, queues 0 and 1.
  - `ETH_DMA` at 0x5800B000+0x400: 36 registers. DMAC0 has TX and RX;
    DMAC1 has TX only.

  Interrupts: `ETH1` 61, `ETH1_WKUP` 62, `ETH1_LPI` 142.
- Reset values that Linux reads:
  - `ETH_MACVR` (0x110) 0x4042.
  - `MACHWF1R` (0x120) 0x11141945: TSOEN=1, ADDR64=32-bit,
    L3L4FNUM=2, AV=1, SPHEN=0.
  - `MACHWF2R` (0x124) 0x41040041: 2 TX queues, 2 RX queues, 2 TX DMA
    channels, 1 RX DMA channel.
  - `MACA0HR/LR` 0x8000FFFF/0xFFFFFFFF.
  - `MTLRxQnOMR` 0x00700000.
- **The SVD has no `ETH_MACHWF0R` (0x11C) and no HWF3 (0x128)** (O).
  RM0436 rev 5 p.3559 gives HWF0 0x0a0d73f5 and HWF3 0x20, from a
  third-party mirror (caveats and status in section 7); the model still
  advertises 0x000c0027 and HWF3 0 per D92 Q4.
  HWF0 controls what Linux enables: 1000 Mbps, TX/RX checksum offload,
  the MMC counters, the PTP timestamp, EEE, PMT
  (`dwmac4_dma.c:390-412`).
- Linux dwmac4 offsets match the SVD layout: MTL at +0xC00, DMA at
  +0x1000, channel n at +0x1100+0x80·n, TX/RX tail pointers at +0x20
  and +0x28, RX watchdog at +0x38, status at +0x60
  (`dwmac4.h:24-39,272,291`; `dwmac4_dma.h:18,96-134`).
- RCC (SVD):
  - The enables are in `RCC_MP_AHB6ENSETR`/`ENCLRR` (0x218/0x21C):
    ETHCKEN 7, ETHTXEN 8, ETHRXEN 9, ETHMACEN 10. ETHSTPEN is only in
    `RCC_MP_AHB6LPENSETR` (0x318) bit 11.
  - The reset is `RCC_AHB6RSTSETR` (0x198) ETHMACRST 10.
  - The kernel clock is `RCC_ETHCKSELR` (0x8FC): ETHSRC and ETHPTPDIV.

  The pyqemu `Rcc` treats SETR/CLRR as a generic pair, but it has no
  ETH clock output. Its `RCC_KERNEL_GATES` holds only
  sdmmc/tim15/lptim (`pyqemu/machines/stm32mp1.py:250-295`).
- SYSCFG: `SYSCFG_PMCSETR` (0x04) and `PMCCLRR` (0x44) carry
  ETH_CLK_SEL 16, ETH_REF_CLK_SEL 17, ETH_SELMII 20 and ETH_SEL 23:21.
  dwmac-stm32 writes ETH_SEL=RGMII (bit 21) (`dwmac-stm32.c:24-51,
  236-288`). The DK2 SYSCFG is an SVD stub with one preset
  (`stm32mp157.py:1630`).
- ETZPC: DECPROT 94 = `ETH` (`pyqemu/machines/stm32mp15_etzpc.py:106`).
  It is an SVD group of the three blocks (`:124-128`) behind one gate
  `eth-gate` (`stm32mp157.py:271`, `GATE_MEMBERS` `:728`). Its reset
  state is 0b11, open to both worlds (DECPROT5 reset all ones,
  `stm32mp15_etzpc.py` `_DECPROT_RESET`).
- BSEC: the DK2 OTP profile sets MAC words 57-58 to 0
  (`pyqemu/machines/stm32mp1_peripherals.py:109-117`). The profile can
  be overridden by the `otp` init string.
- EXTI is not modelled (`stm32mp157.py:184,222`), so the
  `eth_wake_irq` line is dead (I: harmless; it only matters for WoL).

### 1.3 What pyqemu has today, and the observed boot (O)

- The ETH blocks are SVD register stubs behind the ETH gate. There is
  no C model and no netdev binding.
- `pyqemu.ir.LinkRef` kinds are view/memory/device/can_bus
  (`pyqemu/ir.py:758-772`). `Machine.local` options have no netdev or
  extra args (`pyqemu/board.py:303`). The CAN precedent is
  `Machine.add_can_bus`/`add_can_host` (`board.py:3295,3323`) and
  `build(m, can=...)` (`pyqemu/machines/stm32mp157c_dk2.py:486`).
- U481 full-chain boot log `/tmp/opencode/u481-boot.log`:
  - U-Boot: `Error: ethernet@5800a000 No valid MAC address found.` /
    `No ethernet found.` (l.110-129).
  - Linux 6.18.37 (l.505-518) probes `stm32-dwmac` and reports `User
    ID: 0x40, Synopsys ID: 0x42`, `DWMAC4/5`, `TSO supported`, `Enable
    RX Mitigation via HW Watchdog Timer` and a random `device MAC
    address c2:bd:5f:e9:e6:08`. Then it fails: `Cannot register the MDIO
    bus` -EIO, so the probe fails with -5. The stub keeps
    MACMDIOAR.GB set, and Linux polls GB for at most 10 ms
    (`stmmac_mdio.c:52-53`).
- Pinned rootfs (`daac9bb0.../...splitted-rootfs.ext4`, read with
  `debugfs`):
  - `modules.builtin` has `stmmac`, `stmmac-platform`, `dwmac-stm32`,
    `libphy`, `phylink` and `realtek`, all built in.
  - Userland has busybox `ping`/`nc`, `ip`, `python3`, `ethtool` and
    `curl`.
  - systemd-networkd `80-wired.network` runs DHCP on every `ether` link
    unless the kernel cmdline has `ip=`/`nfsroot`. `99-default.link`
    keeps the kernel name, then `onboard`.
  - ST's sample `52-static.network.static` matches `Name=end0`. So the
    interface is **`end0`** after udev (I: from the `ethernet0` alias).
    Before the rename it is `eth0`.
- The only Linux login path today is the opt-in full chain. It reaches
  `login:` at ~319 s guest time, about 25 min of host time on a
  non-sanitizer build with `-icount shift=4,sleep=off`
  (`stm32mp1-bringup.md:995-1000`; `tests/pyqemu/test_stm32mp1_ostl_boot.py`).
  Direct boot stops at a rootfs panic and has no console
  (`stm32mp1-bringup.md:2143-2148`).

### 1.4 Linux driver path: what eth0 up + ping/TCP needs (O from v6.18 source, I for the minimum)

1. **Probe.** The glue reads the clocks, `st,syscon` and the PMCSETR
   ETH_SEL write. `eth-ck` is not rate-checked because `enable_eth_ck`
   is false without `st,ext-phyclk`/`st,eth-clk-sel`
   (`dwmac-stm32.c:201-232`). The glue sets no `set_clk_tx_rate`, so
   there is no 125 MHz requirement.

   The driver then reads MACVR, HWF0-3 and MDIO registration. The MDIO
   command layout is: GB bit 0, C45E bit 1, GOC 3:2 (read=3, write=1),
   CR, RDA 20:16, PA 25:21, data at 0x204 (`stmmac_mdio.c:31-35`). The
   PHY ID is read from registers 2 and 3.
2. **PHY.** RTL8211F ID `0x001cc916` binds `realtek` (built in;
   `realtek_main.c:1773`). Its `config_init` pokes pages through
   register 0x1f (`:42`):
   - 0xa43 regs 0x18/0x19 (PHYCR1/2), 0x1d (INSR)
   - 0xd08 regs 0x11/0x15 (TX/RX delay for `rgmii-id`)
   - 0xd04 (LED), 0xd8a (WoL; the probe writes it, `:257-283`)

   `read_status` is `genphy_read_status`, then page 0xa43 reg 0x12
   PHYSR for speed and duplex (`:1069-1087`). There is no PHY IRQ, so
   phylib polls once a second.
3. **Open.**
   - `DMAMR.SWR` must self-clear (`dwmac4_lib.c:16-25`).
   - Linux programs DMASBMR, DMAC0CR (DSL, PBLx8), TxCR/RxCR (ST, SR,
     RBSZ, PBL, TSE), the descriptor list address, ring length and tail
     registers, and DMAC0IER.
   - It programs MTL TxQ0/RxQ0 OMR and MAC_RXQ_CTRL0 (RXQ0EN), MACA0,
     MACPFR and MACCR (TE/RE, PS/FES/DM from phylink `link_up`).
4. **Descriptors** (`dwmac4_descs.h`):
   - TX normal: TDES2 bit31 IOC and B1L; TDES3 OWN 31, CTXT 30, FD 29,
     LD 28, TSE 18, CIC 17:16. A TX context descriptor carries
     MSS/VLAN.
   - RX read format: RDES3 OWN 31, IOC 30, BUF1V 24. Write-back: PL
     14:0, ES, LD/FD, and checksum status in RDES1.
5. **RX interrupts rely on the RX watchdog.** `use_riwt` is set for
   core >= 3.50 unless `riwt_off` (`stmmac_main.c:7243-7247`). The
   refill then clears RDES3.IOC (`:4826-4832`,
   `dwmac4_descs.c:193-201`). So without a DMACxRxIWTR timer the
   guest gets **no RX interrupt**.
6. **Offloads follow HWF0.** TSO is advertised from HWF1.TSOEN plus
   `snps,tso` (`stmmac_main.c:7512-7517`). The netdev core then drops
   TSO when there is no TX checksum offload (I: `netdev_fix_features`).
   TX/RX checksum offload comes from HWF0 TXCOESEL/RXCOESEL. PTP comes
   from HWF0 TSSEL.

The minimum for `end0` up plus ping/TCP (I) is:
- MDIO and the PHY
- SWR
- channel-0 TX/RX rings with tail-pointer kick, OWN write-back and
  multi-descriptor frames
- RBSZ
- TI/RI/NIS status with W1C and DMAISR/MAC summary, ORed into SPI 61
- the RX watchdog
- the MAC filter: broadcast, perfect MACA0, the multicast hash for IPv6
  ND, promiscuous and all-multicast
- TE/RE gating
- a link up/down follow-up to the PHY

PTP, EEE/LPI, PMT, MMC counter values, L3/L4 filters, multi-queue and
safety features are not needed.

### 1.5 Reusable code and licence boundary (O/I)

| Source | What it is | Reuse |
|---|---|---|
| QEMU `hw/net/` | **No DWMAC4/EQoS model**. `npcm_gmac.c` (GPL-2.0-or-later, 952 lines) is DWC **GMAC 3.x**: DMA at 0x1000 with the old descriptor format and no MDIO (its header says so) | patterns only (NIC plumbing, `net/checksum`) |
| `hw/net/ftgmac100.c` | inline RTL8211E PHY (PHYID, CTRL1000/STAT1000, page-select stubs; `:227-408`) | PHY pattern |
| `hw/net/lan9118_phy.c` + `include/hw/net/lan9118_phy.h` | separate QOM C22 PHY, 10/100 only (used by lan9118 and imx_fec) | no gigabit; pattern for a separate PHY object |
| `include/hw/net/mii.h` | C22 constants, including 1000BASE-T | reuse |
| `hw/net/net_tx_pkt.c`/`net_rx_pkt.c` | checksum and TSO helpers (e1000e/igb/vmxnet3) | reuse if COE/TSO are modelled |
| qemu-old, espressif-qemu | only `xgmac.c` (Calxeda, older DWC), `npcm_gmac.c`, `opencores_eth.c` | none |
| Renode `SynopsysDWCEthernetQualityOfService*.cs` (renode-infrastructure `59288fb2`, MIT, 4400 lines; used by `stm32h7.repl:567`) | a DWC EQoS 4.x/5.x model including RX watchdog, context descriptors and TSO | **behaviour reference only** (D9/D62: rewrite, do not copy without a user decision) |
| Linux `stmmac` (GPL-2.0-only) | driver | spec-by-observation only. Not copied: a GPL-2.0-only file cannot become a GPL-2.0-or-later QEMU file. Register facts come from the SVD/RM0436 |

A web search on 2026-12-31 found no upstream QEMU DWMAC4/EQoS model (U:
qemu-devel was not searched exhaustively).

### 1.6 Network layers and host probe (O)

- QEMU netdevs: `tap`, `bridge`, `stream`, `dgram`, `socket`,
  `hubport` and `user` (slirp).
- E3 `x-pyqemu-link` (`net/pyqemu-link.c`, `qapi/net.json:744`):
  - default-off `--enable-pyqemu-link` (D56)
  - advisory vtime only (D53/D55)
  - tested only from a stock `qemu-system-arm -M none`, not from a
    pyqemu child (`pyqemu-vswitch.md` section 13)
- EthSegment (D47/D50): P2 lockstep placement.
- U328 (in flight, `qemu-wt-u328/pyqemu/link/uplink.py`): an
  `EthUplink` started by `EthSegment.attach_uplink`. It is a guest-less
  child running `-netdev <tap|bridge|vmnet-*>` + hubport + `stream`
  fd. `user` is accepted only with `slirp=True`.
- Host probe on 2026-12-31 (kernel 7.0.0-48):
  - `/dev/net/tun` is 0666, so a persistent tap owned by the user opens
    without privilege. Creating it needs root.
  - No `qemu-bridge-helper` is installed.
  - `unshare -rn` fails: `write /proc/self/uid_map: Operation not
    permitted`, with `kernel.apparmor_restrict_unprivileged_userns=1`.
    So there is **no unprivileged network-namespace path** on this
    host.
  - No `passt` and no `slirp4netns`.
  - No ARM Linux cross compiler (`arm-linux-gnueabihf-gcc` absent), so
    the guest test uses rootfs tools, not a new static binary.

## 2. Proposal (P; resolved by D92, section 6)

### 2.1 MAC model placement: options

| Option | Description | For | Against |
|---|---|---|---|
| **M1 (recommended)** | New C core `hw/net/dwc_eqos.c` (Synopsys DWC Ethernet QoS 4.x MAC/MTL/DMA) plus an STM32MP1 subtype `stm32mp1-eth`, split the way `m_can.c` + `stm32mp1_fdcan.c` are (D77). The subtype fixes MACVR 0x4042, HWF0-3, 2 TX / 1 RX channels and a 0x2000 window. Kconfig `DWC_EQOS` / `STM32MP1_ETH` default y on ARM, like `STM32MP1_FDCAN` (`hw/net/Kconfig:172`) | hot path in C (`stm32mp1-bringup.md:1429` "ETH DWMAC4 … future C qdev"; G5 places C in `hw/`, upstreamable); reusable for other EQoS SoCs | ~1.5-2.5k lines of new C |
| M2 | Extend `npcm_gmac.c` | — | different register map and descriptors (GMAC 3.x); amounts to a rewrite |
| M3 | Python peripheral | no C | DMA rings and netdev on the hot path; the Python peripheral API has no NetClient |
| M4 | Port Renode's EQoS (MIT) | fastest start | D9/D62 make it behaviour-only; copying needs a user decision plus licence/attribution work |
| V0 (stop-gap) | Replace the DT node with `virtio-net-device` on a virtio-mmio slot through a DTB override | proves the host bridge early | not the DK2 NIC; the pinned DTB is edited |

### 2.2 Scope: options

- **S1 (recommended first).** The minimum of 1.4: channel 0 TX/RX, normal
  descriptors with chained FD/LD buffers, DSL skip, SWR, the RX watchdog
  (`QEMU_CLOCK_VIRTUAL` timer, RWT·256·(2^RWTU)-ish CSR cycles; I) and
  the MAC filter (perfect, hash, broadcast, promiscuous, all-multicast).
  - Interrupts: DMACxSR/IER/NIS/AIS, DMAISR, MACISR/IER, MTLISR, ORed
    on one line.
  - RX back-pressure: `can_receive` false while there is no descriptor
    or the DMA is stopped, plus RBU. `qemu_flush_queued_packets` on an
    RX tail write.
  - The DMAC1 TX registers are stored but do not transmit (Linux uses 1
    queue without `snps,mtl-tx-config`; I).
  - MMC counters read 0. PTP, EEE, PMT and FPE/EST are RAZ/WI and
    logged with `LOG_UNIMP`.
  - Advertisement: HWF0 has GMIISEL, MIISEL, ADDMACADRSEL and the hash
    filter, and **TXCOESEL=RXCOESEL=TSSEL=0**. Linux then checksums in
    software, the core drops TSO and PTP is not initialised (I).
- S2: TX/RX checksum offload and TSO/USO through `net_tx_pkt`/`net_rx_pkt`
  (context descriptors, MSS) with the silicon HWF0, once a hardware
  dump or a pinned manual confirms it (section 7).
- S3: PTP clock/timestamps, multi-queue/channel 1, EEE/LPI, PMT wake
  (needs EXTI), L3/L4 filters and safety features.

### 2.3 PHY: options

| Option | Description |
|---|---|
| **P1 (recommended)** | RTL8211F-faithful C22 PHY. Standard registers: BMCR/BMSR, ID `0x001c`/`0xc916`, ANAR/ANLPAR, CTRL1000/STAT1000, ESTATUS. Realtek page select 0x1f with a paged register file for 0xa43 (0x12 PHYSR from link state, 0x18, 0x19, 0x1d INSR), 0xd08 (0x11, 0x15), 0xd04, 0xd8a, 0xd8c; anything else RAZ/WI and logged. Autoneg completes at once to 1000/full. Link follows `nc->link_down` (`set_link`, QMP `set_link`). No IRQ line (the DT has none) |
| P2 | Generic gigabit C22 PHY with a neutral ID, so Linux binds `Generic PHY`. Fewer registers, but `realtek` does not bind as it does on the board |
| P3 | DTB `fixed-link` override with no PHY. Diverges from the pinned DTB and MDIO is still probed |
| P4 | `lan9118-phy`. 10/100 only, rejected |

P1 placement sub-choice:
- (a) **embedded** in `dwc_eqos` with a `phy-addr` property, defaulting
  to 0, as `ftgmac100`/`cadence_gem` do;
- (b) a separate QOM `rtl8211f-phy` linked by the MAC, as `imx_fec` +
  `lan9118-phy` are. QEMU has no MDIO bus.

(a) is simpler. (b) lets another board reuse the MAC with another PHY.
Recommendation: (b) only if a second PHY is expected soon, otherwise (a)
behind a small internal PHY interface.

### 2.4 DK2 / pyqemu wiring (P, mirrors FDCAN/SDMMC)

- `soc_ir`: an `eth_node(periph, gic, spis)` builds a `DeviceNode`
  (`impl='qom'`, `qom_type='stm32mp1-eth'`), modelled on `fdcan_node`
  (`stm32mp157.py:1332-1373`):
  - one MMIO 0x5800A000+0x2000
  - sysbus IRQ 0 -> GIC SPI 61 (SVD `ETH1`)
  - link `dma-memory` -> the `nonsecure` view (`SDMMC_DMA_VIEW`, `:663`)
  - clock input from a fixed source at first
  - optional (I): RCC `eth_k` gated by ETHMACEN, which needs an RCC
    output (`stm32mp1.py:250`)

  It replaces the three SVD blocks.
- The ETH gate: `GATE_MEMBERS['eth']` must become the one C node when
  the model is present. Today it is `eth_mac_mmc`/`eth_mtl`/`eth_dma`,
  and strict gates require each one to exist with a single MMIO mapping
  (`secure_overrides`, `:1708`). This is an IR change in the same task
  (I).
- MAC address: the board sets BSEC OTP 57-58 from the board's MAC (the
  `otp` override), so U-Boot and Linux (nvmem, possibly through OP-TEE
  for upper OTP words; U) see a stable MAC. The NIC `mac` property gets
  the same value. MACA0 keeps the SVD reset value. Alternative: preload
  MACA0 from `conf.macaddr` (the QEMU NIC habit, not silicon).
- SYSCFG PMCSETR/PMCCLRR stay a stub: the MAC model need not read
  ETH_SEL (I).
- The PHY is board-level: the DK2 board module says RTL8211F at address
  0 (P1).

### 2.5 Netdev binding and pyqemu API: options

- N1: a generic pyqemu netdev API. For example `Machine.add_netdev(name,
  kind, **opts)` plus an IR `NetdevSpec`, lowered in the hook through
  QEMU's netdev-add path. The NIC takes the `netdev` string property
  (DEFINE_NIC_PROPERTIES; it is not a QOM link, so `LinkRef` does not
  fit as is).

  Kinds:
  - `tap`, `bridge`, `stream`, `dgram`, `socket`, `hubport`,
    `x-pyqemu-link`;
  - `user` only when explicitly requested (D47 spirit).

  The board adds `build(m, eth=...)`, the analogue of `can=`.
- N2: E3 only. The DK2 always joins a Coordinator EthSegment, and the
  host is reached only through the U328 uplink. This needs a
  `--enable-pyqemu-link` build, and E3 has not been tested in a pyqemu
  child.
- **N3 (recommended):** N1 first (it unlocks the socketpair tests and a
  direct tap), with E3 as one more `kind` through the same API. The
  spelling is a public API change, so the user decides it (as with D77
  O12/D50).

### 2.6 Host-bridge topologies (P)

| Topology | Path | Privilege | Notes |
|---|---|---|---|
| **T1 direct tap** | DK2 NIC <-> `-netdev tap,ifname=tap-dk2,script=no,downscript=no` <-> host `tap-dk2` 192.0.2.1/24 | one-time root setup `ip tuntap add dev tap-dk2 mode tap user $USER` (or a bridge with a NIC), **manual/skipped in automation**. QEMU then runs unprivileged (`/dev/net/tun` 0666) | simplest; one board; host exposure is the tap only |
| **T2 vSwitch (D47)** | DK2 NIC <-> E3 `x-pyqemu-link` (chardev) <-> Coordinator `EthSegment` <-> U328 `EthUplink` child (`tap`/`bridge` + hubport + `stream`) <-> host | the same tap/bridge privilege, kept in the uplink child; the switch needs none | several boards and Python peers; a run with an uplink is non-repeatable; E3 is advisory under lockstep (D55) |
| T3 slirp | `-netdev user` directly, or an uplink with `slirp=True` | none | **only on explicit request** (D47). It is the only unprivileged real-host path on this host (1.6) |
| Mock (CI default) | NIC <-> `-netdev stream`/`socket` fd socketpair, or an EthSegment Python peer, <-> a Python responder | none | ARP reply, ICMP echo and UDP echo in about 100 test lines with no new dependency. TCP needs a host stack, so TCP runs in T1/T2 |

Security framing (`docs/system/security.rst:67-75,263-270`): the DK2 is
a TCG-only, non-virtualization board, so a `dwc_eqos` bug is not
classified as a security bug (`security.rst:74`). Host exposure equals
that of the tap/bridge backend. Per `security.rst:263-270`, QEMU is not
run as root: the tap is pre-created, or an fd is passed. A build with
E3 is not TCG-only (D56). No vulnerability is classified here.

### 2.7 Linux-side static test (P)

The test is a checked-in shell snippet typed over the UART4 console
after `login:` by the pyqemu boot test. It uses rootfs tools only and
prints markers:

```sh
IF=end0; [ -e /sys/class/net/$IF ] || IF=eth0
ip link set $IF up; ip addr flush dev $IF; ip addr add 192.0.2.2/24 dev $IF
for i in $(seq 30); do [ "$(cat /sys/class/net/$IF/carrier)" = 1 ] && break; sleep 1; done
echo ETH-LINK=$(cat /sys/class/net/$IF/carrier)
ping -c 3 -W 2 192.0.2.1 && echo ETH-PING-OK
python3 -c "import socket;s=socket.create_connection(('192.0.2.1',5555),5);s.sendall(b'dk2');print('ETH-TCP',s.recv(16))"
```

The host side:
- a TCP echo listener on 192.0.2.1:5555, owned by the test;
- a host-to-guest `ping -c3 192.0.2.2` (T1/T2).

networkd's `80-wired` DHCP runs alongside, which is harmless. The
alternative is a kernel `ip=192.0.2.2::192.0.2.1:255.255.255.0::eth0:off`
on the cmdline, which disables `80-wired` (needs `CONFIG_IP_PNP`, U). In
the mock topology the TCP line is replaced by a UDP echo (`nc -u` or
python).

An optional earlier milestone is U-Boot's `dwc_eth_qos` (polled, no
IRQ): stop autoboot, `setenv ipaddr 192.0.2.2; ping 192.0.2.1`. It
needs a valid MAC (OTP 57-58 or `ethaddr`) and is reached much sooner
than Linux login (I).

### 2.8 Time base risk (I, needs measurement)

The boot test runs with `-icount shift=4,sleep=off`. While idle, guest
time warps forward without waiting for host time. So ARP retries, ping
`-W` and TCP SYN retransmit timers can expire before a host or tap
reply is polled. Two mitigations, to be measured:
- run the network stage with `sleep=on`;
- run the network stage without icount.

Also keep RX-watchdog time on `QEMU_CLOCK_VIRTUAL` so it scales with
the guest.

## 3. Test plan (P)

| Level | Test | Covers | Privilege |
|---|---|---|---|
| unit/qtest | `hw/arm/stm32mp1-eth-test.c` test machine (the `stm32mp1-fdcan-test.c` pattern, Kconfig `STM32MP1_ETH_TEST`) + `tests/qtest/stm32-eth-test.c`, with `-nic socket,fd=` socketpair (`npcm7xx_emc-test.c:225`) | reset values (MACVR, HWF1/2, MACA0), SWR self-clear, MDIO read/write and GB timing, PHY ID/paging/PHYSR, link down via QMP `set_link`, TX ring -> socket frame plus write-back, RX socket -> ring, RBSZ split FD/LD, RIWT interrupt without IOC, filter (unicast drop, broadcast, hash, promiscuous), RBU back-pressure and flush on tail write, W1C status, IRQ level, reset mid-DMA, migration vmstate round-trip | none |
| pyqemu machine | `tests/pyqemu/test_stm32mp157c_dk2.py` (+ synthetic SVD) | `eth` node and gate membership, SPI 61, DMA view, OTP MAC, netdev spec/API validation and refusal (slirp without request, unknown kind) | none |
| pyqemu link | `tests/pyqemu/test_link_netdev.py`-style: DK2 NIC (or the qtest machine) on E3 -> EthSegment + Python stub peer | E3 in a pyqemu child (gap today) | needs `--enable-pyqemu-link` |
| Linux boot (opt-in) | extend `test_stm32mp1_ostl_boot.py` behind `PYQEMU_OSTL_TEST=1` + a new `PYQEMU_ETH_TEST=mock|tap` | `stm32-dwmac` probe without -EIO, `RTL8211F Gigabit Ethernet` bound, `Link is Up - 1Gbps/Full`, markers of 2.7 against the mock responder | mock: none; ~25-30 min host time |
| host bridge | the same with `PYQEMU_ETH_TEST=tap` (T1), later T2 via U328 | ping both ways + TCP echo | **manual/skipped**: tap creation needs root |
| sanitizer | qtest under the ASan/UBSan build (DMA bounds, descriptor loops, reset/unrealize) | memory and lifetime | none |

Gates:
- `scripts/checkpatch.pl` on every C patch;
- the `qemu-system-arm` build;
- `meson test` of the qtest;
- the pyqemu unit tests;
- the vSwitch tests, unchanged.

The full Linux boot is not run under a sanitizer (too slow;
`stm32mp1-bringup.md`).

Robustness cases for the qtest:
- a descriptor ring of length 0 or 1;
- tail == current;
- a descriptor address outside RAM: the DMA error goes to FBE/AIS,
  never an abort;
- a frame larger than the ring;
- an endless OWN loop: bounded per kick.

## 4. Docs to update (P)

- This note, plus `INDEX.md` (done).
- `stm32mp1-bringup.md`: section 6.2 inventory row ETH (C model and
  wiring) and the section 1.3/4.5 Linux milestones.
- `pyqemu-vswitch.md`: first guest NIC on E3/EthSegment and a T2 record.
- `MAINTAINERS`: the `STM32MP1 pyqemu machine` entry gets
  `hw/net/dwc_eqos.c`, `stm32mp1_eth.c` and the tests.
- `docs/system/devices/net.rst` only if a user-visible netdev rule
  changes (none expected).
- The pyqemu API docstrings for N1/N3.
- `.agents/decisions.md`: record D92 (signed; a separate docs
  worktree, not this task).

## 5. Staging and cost (P, I)

1. A1 (`qemu:U491`): `dwc_eqos` core + `stm32mp1-eth` + P1a PHY +
   qtest (S1). About 2k lines of C and 600 lines of test.
2. A2 (`qemu:U492`): the pyqemu IR/board wiring + N3 API
   (`Machine.add_netdev`, `NetdevSpec`, `build(eth=)`) + OTP MAC +
   machine tests. About 300 + 300 lines.
3. A3 (`qemu:U493`): the U-Boot ping milestone and the opt-in Linux
   mock test, then the manual T1 tap run. Measure the time base (Q10)
   here.
4. B (`qemu:U494`): T2 via E3 + EthSegment + U328 uplink, and the
   E3-in-pyqemu-child test. Starts after U328 lands.
5. Later: S2 offloads once the silicon HWF0/HWF3 are confirmed
   (section 7); S3.

A1 and A2 can run in parallel worktrees. A2 depends on A1's QOM type
name, so fix that name first.

## 6. Resolved choices (qemu:D92, signed 2026-12-31, user: "take as recommended")

| # | Choice | Resolution | Work order |
|---|---|---|---|
| Q1 | MAC model placement | **M1**: new core `hw/net/dwc_eqos.c` + STM32MP1 subtype `stm32mp1-eth` in `hw/net` | U491 |
| Q2 | Renode EQoS reuse | **Behaviour-only reference**, no copy (D9/D62) | U491 |
| Q3 | Feature scope | **S1 first** (channel-0 MAC/DMA, RX watchdog, filter, interrupts). S2 offloads and S3 later | U491 |
| Q4 | HWF0 advertisement | **Model value TXCOESEL=RXCOESEL=TSSEL=0** (the D92 option text). RM0436 rev 5 p.3559 (third-party mirror) gives silicon HWF0 0x0a0d73f5 / HWF3 0x20; S2 and any change to the advertised value wait for a hardware dump or a pinned manual (section 7). Note: the D92 resolution sentence reads "advertises TX/RX COE and TSSEL=0"; its option text and S1 both mean all three bits are 0 | U491 |
| Q5 | PHY | **P1a**: an RTL8211F PHY embedded in the MAC model (`phy-addr`, default 0) | U491 |
| Q6 | MAC address source | **BSEC OTP 57-58** from the board MAC, plus the same value in the NIC `mac` | U492 |
| Q7 | Netdev binding and API | **N3**, with the public spelling approved: `Machine.add_netdev(name, kind, **opts)`, IR `NetdevSpec`, board `build(eth=...)`; E3 `x-pyqemu-link` is one `kind`. `user` (slirp) is allowed only on explicit request | U492 |
| Q8 | Host verification topology | **Socketpair mock in CI**; T1 tap run by hand with privilege (manual/skipped in automation); T2 (vSwitch + U328 uplink) after U328 lands. T3 slirp only on request | U493, U494 |
| Q9 | Guest IP setup | **Static `ip addr` script** (2.7) using rootfs busybox and python3 | U493 |
| Q10 | Network-stage time base | **Measure it.** Likely `sleep=on` or no icount for the network stage | U493 |
| Q11 | RCC ETH clock | **Fixed clock first** (FDCAN/UART precedent); an RCC `eth_k` gate later if needed | U492 |
| Q12 | U-Boot milestone | **Include** the U-Boot `dwc_eth_qos` ping before the Linux test | U493 |

## 7. Uncertainty and risks

- **U** (silicon; RM0436 rev 5 p.3559, a third-party mirror): reset
  values MACHWF0R 0x0a0d73f5 (bits 0, 2, 4-9, 12-14, 16, 18, 19, 25,
  27: TXCOE, RXCOE, TSSEL, MMC, EEE, PMT, VLAN hash, ARP offload,
  ADDMACADRSEL = 3) and MACHWF3R 0x20 (DVLAN).  Recorded 2026-12-31
  from the U491 review (`qemu:U496`); the model is
  `hw/net/stm32mp1_eth.c:35,39` at `e47d41e3eb`.  Caveats: GMIISEL
  (bit 1) reads 0 there although the DK2 links at 1 Gb/s (likely a
  reset/doc artefact), and the source PDF was a third-party mirror
  (`/tmp/opencode/u491/rm0436.pdf`), not pinned in the catalogue.  The
  silicon value stays unconfirmed until a hardware dump or a pinned
  manual confirms it.  The model values are unchanged (D92 Q4: HWF0
  0x000c0027, HWF3 0), and S2 offloads are deferred until that
  confirmation (user decision 2026-12-31).
- U: whether the ST 6.18.37 stmmac differs from mainline v6.18 on the
  cited paths.
- U: whether OP-TEE's BSEC PTA serves OTP 57-58 to Linux under the
  Python BSEC.
- U: `CONFIG_IP_PNP`.
- U: whether a busybox `ping` reply under icount is timely (2.8).
- U: the exact RIWT units (RM0436).
- I: TSO is dropped without TX checksum offload.
- I: Linux uses only DMA channel 0.
- I: `end0` naming.
- Risk: E3 has not been built or tested in a pyqemu child (U329 debt).
  U328 is still in flight, and its `EthSegment.attach_uplink` spelling
  may change.
- Risk: there is no unprivileged host network namespace here (AppArmor),
  so any real host-bridge evidence is a manual privileged run.

## 8. A1 record (`qemu:U491`, staged on `qemu/u491`, 2026-12-31)

Status: both reviews approved, with comments folded in.  Staged,
uncommitted, not yet integrated into `pyqemu`.  The D92 choices are
unchanged.

### 8.1 What landed

- `hw/net/dwc_eqos.c`, `include/hw/net/dwc_eqos.h`: abstract
  `dwc-eqos` core (M1).  It has:
  - channel 0 TX/RX rings, buffers 1 and 2, chained FD..LD, DSL in
    bus-width units, ring length and tail pointer;
  - the MAC filter, FCS append unless ACS/CST, giant/FEP;
  - the RX watchdog: RWT x (256 << RWTU) hclk cycles on
    `QEMU_CLOCK_VIRTUAL`;
  - FBE with TEB/REB and halt, SWR, back-pressure through
    `can_receive`, purge on reset, VMState.

  PTP, EEE, PMT, TSO, COE, VLAN, L3/L4 and multi-queue are stubs
  (S1).  DMA channel 1 stores its registers but does not transmit.
- `hw/net/stm32mp1_eth.c`: QOM type `stm32mp1-eth` with MACVR 0x4042,
  HWF1 0x11141945, HWF2 0x41040041, model HWF0 0x000c0027
  (TXCOESEL = RXCOESEL = TSSEL = 0, D92 Q4) and HWF3 0, 2 TX / 1 RX
  channels, 2 MTL queues and a 64-bit bus.
- `hw/net/rtl8211f_phy.c`: embedded PHY (P1a).  It has:
  - ID 0x001cc916, Realtek pages 0xa42, 0xa43, 0xd04, 0xd08, 0xd8a and
    0xd8c;
  - PHYSR at 0xa43/0x12, INSR read-clear;
  - auto-negotiation resolved at once, 1000/full by default;
  - link from the netdev `link_down`, BMSR latched low, no IRQ.
- Device interface:
  - `hclk` clock input;
  - `dma-memory` link (system memory if unset);
  - sysbus MMIO 0 (0x2000) and IRQ 0;
  - NIC properties (`mac`, `netdev`);
  - `phy-addr`.
- Kconfig `DWC_EQOS` and `STM32MP1_ETH` (default y on ARM), and
  `STM32MP1_ETH_TEST`.

### 8.2 Model semantics decided in A1 (I)

- RX suspends only when the DMA *advances* onto the tail.  An RX tail
  write always resumes, even when it equals the current descriptor.
  The reason: Linux `stmmac_rx_refill` writes tail == current after a
  full refill (v6.18 `stmmac_main.c:4837`); the replay is the qtest
  `rx-linux-refill`.  TX suspends whenever current == tail, as RM0436
  rev 5 p.3440 says.  The U493 U-Boot+Linux mock boot (section 10.2,
  runs 8 and 9) used this model; Linux received ping requests and UDP
  data (`end0` RX 5) and sent the replies (TX) with no mismatch, so
  the rule is confirmed
  compatible with real Linux behaviour; it stays **I** for silicon,
  and a guest writing tail == current to mean "nothing available"
  would still get its owned descriptors used (Linux and U-Boot do not
  write that).
- MAC (MACISR) and MTL queue interrupt sources are not modelled: their
  status stays 0, so only the DMA channels drive the line.
- MTL_RxQ_DMA_Map0/1 (0xc30/0xc34) are in neither RM0436 rev 5 nor the
  SVD.  They read as zero and ignore writes silently.  Linux accesses
  Map0 on every open.
- The DMA reset values follow RM0436 rev 5, not the SVD: 0, except
  DMASBMR 0x01010000.
- RM0436 rev 5 p.3559 gives HWF0 0x0a0d73f5 and HWF3 0x20; the
  evidence and its caveats are recorded in section 7 (`qemu:U496`).
  D92 Q4 still applies; the model value is unchanged and S2 is
  deferred until a hardware dump or a pinned manual confirms the
  values.

### 8.3 Tests and verification

The qtest has 24 subtests:

- reset values, SWR, MDIO/PHY, link down;
- TX, TX partial, RX, RX watchdog (RWTU, RWT=0, SR stop), filter;
- RBU back-pressure, reset/SWR mid-DMA (watchdog armed, queue purged);
- the Linux RX refill replay (tail == current);
- DSL, two buffers, channel 1 no-transmit, ring length 1 and
  tail == current;
- DMA error (FBE/TEB/REB), RX bus error stopping the watchdog;
- oversized and giant packets, the TX kick bound;
- migration, and migration with the link down.

Ring length 0 cannot be programmed (RLR holds the length minus one).

Commands, all in the ASan/UBSan debug tree `qemu-wt-u491-build`
(`--target-list=arm-softmmu --enable-debug --enable-asan --enable-ubsan`):

```bash
ninja -C ../qemu-wt-u491-build qemu-system-arm tests/qtest/stm32-eth-test
../qemu-wt-u491-build/run meson test --no-rebuild \
    qtest-arm/stm32-eth-test qtest-arm/stm32-fdcan-test
scripts/checkpatch.pl --no-signoff <staged patch>
```

Results on 2026-12-31:

- stm32-eth-test: OK, 24 subtests, 5.6 s;
- stm32-fdcan-test: OK, 20 subtests;
- 0 sanitizer reports;
- checkpatch: 0 errors, 0 warnings.

Not run: the Linux and U-Boot guests (A3, `qemu:U493`) and the DK2
wiring (A2, `qemu:U492`).

## 9. A2 record (`qemu:U492`, staged on `qemu/u492`, 2026-12-31)

Base `e47d41e3eb` (A1 landed).  The D92 Q6/Q7/Q11 choices are
unchanged.  D92 Q7 approved the spelling `Machine.add_netdev`,
`NetdevSpec` and `build(eth=...)` only; the other new public names
were **approved by the D92 follow-up of 2026-12-31** (user):
`Netdev`, `Machine.netdevs`, `Construction.netdevs`,
`MachineIR.netdevs`,
`NETDEV_KINDS`/`NETDEV_OPTIONS`/`NETDEV_REQUIRED`/`NETDEV_SLIRP`,
`netdev_problem`, `netdev_json`, the overrides section `netdevs`,
`soc_ir(eth_mac=, eth_netdev=)`, `eth_node`, `mac_otp`, the `ETH_*`
constants, DK2 `ETH_MAC`, `ETH_NETDEV`, `ETH_FD_OPTIONS`,
`eth_netdev()`, `eth_fd_options()`, `machine_ir(mac=, eth=)`, the `mac`
key of `eth=`, the `slirp=True` keyword of `add_netdev` and `eth=` and
the field `NetdevSpec.slirp`, the board's `construct(eth=...)` (beside
the approved `build(eth=...)`), and the approved behaviours default
no-peer NIC (warning kept; the link-down alternative is documented) and
fixed 266.5 MHz `hclk` (no RCC gate; `vmnet-*` left to the U328
uplink).

### 9.1 What landed

- SoC (`pyqemu/machines/stm32mp157.py`): `eth_node` lowers
  `ETH_MAC_MMC` as `stm32mp1-eth`, id `eth`, replacing all three
  `ETH_SVD` blocks (`ETH_MTL`/`ETH_DMA` must lie in the window):
  - MMIO 0 at `0x5800A000`, size `0x2000`; the ETH gate (DECPROT 94)
    keeps its window, `GATE_MEMBERS['eth'] == ('eth',)`;
  - sysbus IRQ 0 -> GIC SPI 61 (`ETH1`); `ETH1_WKUP` 62 and
    `ETH1_LPI` 142 stay unwired (no EXTI, no EEE);
  - `dma-memory` -> the `nonsecure` view (the SDMMC precedent);
  - `hclk` from the fixed source `eth_hclk` at **266.5 MHz** (Q11).
    This is **I**: the rate observed is the DK2 *AXI* clock; that the
    ETHMAC/`stmmaceth` clock equals it (the MAC on the AXI/AHB6 bus
    clock) is inferred, not observed - U-Boot prints AXI, not ETHMAC.
    A3 (`qemu:U493`) measured Linux's `ethmac` rate at 266.5 MHz
    (`ETH-CLK=266500000`, section 10.2; still **I** for silicon,
    section 12).  The AXI rate itself:
    **O, from a run log only** - the
    pinned U-Boot (catalogue `stm32mp1-openstlinux`, full chain of
    `tests/pyqemu/test_stm32mp1_ostl_boot.py`) printed
    `AXI : 266.500 MHz` in the U481 boot log (`/tmp/opencode/
    u481-boot.log` l.92, a scratch file that is not kept).  The value
    was **not** derived from the pinned TF-A/U-Boot device tree
    (PLL2/AXIDIV) here: a scan of the pinned BL2 ELF and FIP for an
    FDT with the RCC `st,pll`/`st,clkdiv` properties found none (U).
    Re-observe it with the opt-in OSTL boot (U-Boot prints the clock
    summary before autoboot).  stmmac times the RX watchdog by the
    `stmmaceth` (AXI) clock rate (I), so this keeps RIWT in step with
    what Linux programs.  No RCC `eth_k`/ETHMACEN gate yet;
  - `soc_ir(eth_mac=, eth_netdev=)`; strict SVDs refuse either without
    `ETH_MAC_MMC`.
- MAC (Q6): `mac_otp(mac)` fuses the board MAC into BSEC OTP 57-58
  (bytes 0-3 little-endian in word 57, 4-5 in word 58, the DTB nvmem
  cell `mac@e4`), passed as the `Bsec` `otp` profile (`DK2_OTP` plus
  the two words); the NIC `mac` property gets the same value.  The DK2
  default is `ETH_MAC = 52:54:00:d2:00:01` (QEMU's locally administered
  52:54:00 range); give each board on one segment its own.
- N3 (Q7): `Machine.add_netdev(name, kind, **opts)` (QMP `netdev_add`
  path, new C helper `pyqemu_board_netdev_add()` and Cython
  `_netdev_add`), `pyqemu.board.Netdev`, `Machine.netdevs`;
  IR `NetdevSpec`, `MachineIR.netdevs`, `netdev_problem`,
  `NETDEV_KINDS`/`NETDEV_OPTIONS`/`NETDEV_REQUIRED`/`NETDEV_SLIRP`,
  `netdev_json`; overrides section `netdevs`; validation pass
  `check_netdevs`; lowering before the devices
  (`Construction.netdevs`).  Kinds: tap, bridge, stream, dgram, socket,
  hubport, x-pyqemu-link, and user only with `slirp=True`.
- DK2 board: `build(m, eth=...)`/`construct(m, eth=...)`, the analogue
  of `can=`: `add_netdev` kwargs with `kind`, optional `mac`
  (`eth_netdev()`), netdev id `ETH_NETDEV = 'eth0'`;
  `machine_ir(mac=ETH_MAC, eth=None)`.
- `build` (the spawn hook) refuses a descriptor in `eth=`
  (`ETH_FD_OPTIONS` `fd`/`fds`/`vhostfd`/`vhostfds`, or an `fd` socket
  address; `eth_fd_options()`): a spawned child inherits none of the
  caller's descriptors, and the number could name the child's own
  control socket.  Descriptors go through `construct` in the owning
  process.
- `Machine.add_netdev` descriptor contract: the caller keeps a
  descriptor after a Python-side refusal; once QEMU is called it is
  QEMU's, and after a QEMUError the caller must not touch the number
  (backend-dependent close).  A `tap` without `script=`/`downscript=`
  runs QEMU's default `qemu-ifup`/`qemu-ifdown`.
- `NETDEV_OPTIONS`/`NETDEV_REQUIRED` hand-mirror the QAPI
  `Netdev*Options` of `qapi/net.json` (matching on 2026-12-31); debt:
  derive them from, or test them against, the schema.
- Kinds: the D92 Q7 list only.  The macOS `vmnet-host`/`-shared`/
  `-bridged` backends (D47/D93) stay with the U328 uplink; adding them
  to `NETDEV_KINDS` is a one-line change for the user to decide.
- SYSCFG PMCSETR stays a stub.  Without `eth=` the NIC has no peer:
  QEMU warns `nic stm32mp1-eth.0 has no peer` once per build, sent
  frames are dropped, and the PHY still reports the link up (QEMU's NIC
  link state is up without a peer; no cable model).  Alternative for
  the user: start an unconnected NIC with its link down (the PHY then
  reports no link, as an unplugged CN8 would).

### 9.2 Tests

- `tests/pyqemu/test_stm32mp157c_dk2.py`: `check_plan` (both SVDs)
  checks the node, window and gate, SPI 61 only, the DMA view, the
  fixed clock, the OTP words; `test_eth_netdev_spec` (spec/API
  validation and refusal, MAC checks, IR netdevs, validation-pass
  refusal); `test_machine_eth[_synthetic]` build the DK2 with the NIC
  on a `socket` netdev over a socketpair (no host network, no
  privilege) and read MACVR through the gate, the OTP shadows and the
  NIC `netdev`/`mac` properties, plus `add_netdev` refusals in the hook.
  `test_build_eth_spawn` spawns `stm32mp157c_dk2:build` with
  `eth={'kind': 'hubport', 'hubid': 3, 'mac': ...}` and checks HMP
  `info network` (hub 3, port `eth0` peered with `stm32mp1-eth.0`
  and the MAC).  `test_add_netdev_failures` covers a refusal before
  QEMU (descriptor still the caller's, construction intact) and the
  QEMU-side failures (a non-socket descriptor; `x-pyqemu-link` in a
  build without it) as QEMUError plus ConstructionError;
  `test_build_eth_refuses_fd` covers the `build` descriptor refusal,
  directly and through `Machine.spawn`.
- The synthetic SVD gained the three ETH blocks (its gate count pin is
  14 now); `test_stm32mp157c_secure.py`, `test_can.py`, `test_ir.py`
  and the `test_board_firmware.py` digests were updated (an IR diff
  against the base showed only the ETH node, its IRQ link, the
  `eth_hclk` clock and the BSEC `otp` change).
- `tests/pyqemu/meson.build`: the machine-class counts are arm 102
  and aarch64 116 (the `stm32mp1-eth-test` machine from A1; both
  failed at the base).  aarch64 was verified in its own tree
  `qemu-wt-u492-build-a64` (`pyqemu-qom-init-aarch64-softmmu`: 116
  before the pin change, OK after).

### 9.3 Verification (2026-12-31)

Trees: `qemu-wt-u492-build` (arm-softmmu, python bindings, pxdgen,
`CYTHON=<pxdgen-venv>/bin/cython`), `qemu-wt-u492-build-asan` (the
same plus `--enable-asan --enable-ubsan`) and `qemu-wt-u492-build-a64`
(the plain options with `--target-list=aarch64-softmmu`, for the
aarch64 machine-class pin).

```bash
ninja -C ../qemu-wt-u492-build pyqemu-arm-softmmu pyqemu-stm32mp1-rom-stub
../qemu-wt-u492-build/run meson test --no-rebuild --suite pyqemu
../qemu-wt-u492-build-asan/run meson test --no-rebuild \
    pyqemu-stm32mp157c-dk2-arm-softmmu pyqemu-can-arm-softmmu \
    pyqemu-stm32mp157c-secure-arm-softmmu pyqemu-board-firmware-arm-softmmu
scripts/checkpatch.pl --no-signoff <pyqemu-board.[ch] patch>
git diff --cached --check
```

Results after the review round: suite 52 OK, 0 fail, 12 skipped (no
protobuf runtime in the venv for the link tests; the opt-in OSTL boot
and HSEM sync); `test_stm32mp157c_dk2.py` 22 PASS; ASan/UBSan 4/4 OK
with the six ETH tests run, 0 sanitizer reports; aarch64
`pyqemu-qom-init-aarch64-softmmu` OK (116); checkpatch on the whole
staged patch 0 errors, 0 warnings (2282 lines, with the final doc
fixes); diff check clean.
Not run: a guest (U-Boot/Linux ping, A3 `qemu:U493`), a tap/bridge
host run (manual, privileged), a working `x-pyqemu-link` netdev (needs
`--enable-pyqemu-link`, B `qemu:U494`; only its refusal is tested), the
rest of the aarch64 pyqemu suite.

## 10. A3 record (`qemu:U493`, staged on `qemu/u493`, 2026-12-31)

Base `f5f33d05c4` (A1 and A2 landed).  The D92 Q8/Q9/Q10/Q12 choices
are unchanged.

### 10.1 What landed

- `tests/pyqemu/stm32mp1_eth_mock.py` (stdlib only): the stage
  selection `PYQEMU_ETH_TEST=mock|tap` (unset or empty: no stage; any
  other value is an error, not a silent skip), the T1 tap check
  (`PYQEMU_ETH_TAP`, default `tap-dk2`: exists, is a tun/tap of this
  user or of nobody, `/dev/net/tun` usable, 192.0.2.1 bindable) with
  the one-time root commands, the snippet loader and marker matcher,
  and the mock peer: `Responder` (ARP for 192.0.2.1, ICMP echo, UDP
  echo on port 5555; MAC `52:54:00:d2:00:fe`) behind `StreamPeer`, a
  Unix stream server for QEMU's `-netdev stream` (4-byte big-endian
  length framing; `close()` also handles a client accepted while it
  closes); `HostEcho` is the T1 host's TCP+UDP echo on 192.0.2.1:5555
  (unprivileged ports on both sides; `close()` ends both threads
  cleanly - review fix: after `shutdown` `recvfrom` returns `(b'',
  None)`, which made `sendto` raise in the thread).  Also `Login`, the
  console login state machine (below), and `parse_extlinux`/
  `uboot_boot_cmd` (the resize-free boot command, 10.2).
- `tests/pyqemu/data/stm32mp1_eth_guest.sh`: the 2.7 snippet, typed
  line by line after `ETH_MODE=mock|tap`: stop systemd-networkd (its
  `80-wired` DHCP would reconfigure the link), `end0` (else `eth0`)
  up with 192.0.2.2/24, wait for carrier, then `ETH-LINK=1`,
  `ETH-PING-OK` (busybox `ping -c 3 -W 2`), `ETH-UDP-OK` (python3), and
  `ETH-TCP-OK` (tap only).  Informational lines: `ETH-IF`, `ETH-CLK`
  (debugfs `ethmac` rate), `ETH-UP0`/`ETH-UP1` (guest uptime), `ip -s
  link`.  No marker is ever typed literally, so the console echo never
  matches one; the matcher also wants the marker alone on its line.
  Long lines continue with a trailing backslash (joined before typing;
  the joined text is byte-identical to what runs 8 and 9 typed).
- `tests/pyqemu/test_stm32mp1_ostl_boot.py`: `eth_boot`/
  `test_eth_network`.  The console is a `socket` chardev with
  `logfile` (output logged even while no client is attached; a drain
  thread keeps the UART from blocking), the NIC `eth=` a `stream`
  netdev to the in-process `StreamPeer` (mock) or `tap,ifname=...,
  script=no,downscript=no` (tap; plus `HostEcho` and a host `ping -c3
  192.0.2.2` after the link line).  Steps: U-Boot `Hit any key` ->
  space -> `STM32MP> ` -> `setenv ipaddr 192.0.2.2; ...; ping
  192.0.2.1` (Q12) -> boot on -> `login:` -> a root shell
  (`eth.Login`: the image auto-logs in root on ttySTM0; in runs 8 and 9
  the first automatic login hit `Login timed out after 60 seconds.` and
  the restarted getty logged in again, so the harness waits through
  that and types `root` only at a bare prompt that stayed bare for
  10 s, once per prompt; runs 8/9 typed `root` unconditionally, the
  replay of both logs through `Login` reaches the shell typing nothing)
  -> `PS1='ETHSH> '` -> the snippet, one prompt per line.  Each wait is bounded (whole run `ETH_WAIT` 3000 s,
  line 300 s) and stops when the log has not grown for 600 s; on a stop
  it records `info registers -a`.  CLI: `--eth-stage` (only this test;
  meson), `--log X --eth mock|tap [--icount ...] [--no-uboot]
  [--resize-initrd]` (a manual run).  Env: `PYQEMU_ETH_ICOUNT`
  (`none` = no icount), `PYQEMU_ETH_LOG` (keep the console log).
- `tests/pyqemu/test_stm32mp1_eth_mock.py` + meson
  `pyqemu-stm32mp1-eth-mock` (pure Python, 19 cases): mode selection,
  tap check against a fake sysfs, snippet lines/markers/continuations
  and `sh -n`, ARP/ICMP/UDP replies with checksums, the stream peer
  over a real Unix socket with split framing and its close paths (no
  client; a client accepted after close began), `HostEcho` TCP+UDP
  echo and close on 127.0.0.1 (no thread exception), the `Login`
  steps (autologin, login timeout + getty restart, bare prompt typed
  once), and the extlinux parse against the pinned file's text.
- meson `pyqemu-stm32mp1-ostl-eth-arm-softmmu` (`--eth-stage`,
  timeout 3600): skips (77) unless `PYQEMU_OSTL_TEST=1` and
  `PYQEMU_ETH_TEST` are set.  The existing
  `pyqemu-stm32mp1-ostl-boot-*` entry is unchanged (it does not run
  the network stage).
- **Model/wiring fix** (`pyqemu/machines/stm32mp157.py`,
  `_exti_overrides`): EXTI is an SVD stub, and Linux's
  `irq-stm32mp-exti` chooses the direct or configurable chip of an
  event from its TRG bit.  Bank 3 (events 64-95) is `EXTI_HWCFGR4`
  (0x3E4), SVD reset 0x0001FFFF, so event 70 (ETH1 wakeup) was
  "configurable" and the DT's `<&exti 70 IRQ_TYPE_LEVEL_HIGH>` failed
  `set_type`: `genirq: Setting trigger mode 4 for irq 55 failed`,
  `stmmac_request_irq_single: ERROR: allocating the WoL IRQ 55 (-22)`,
  and `ip link set end0 up` -> `RTNETLINK answers: Invalid argument`
  (O, first run).  The override sets 0x212 (65/68/73 configurable, the
  rest direct) from Linux v5.10 `irq-stm32-exti.c` `stm32mp1_desc_irq`
  (70 is `stm32_exti_h_chip_direct`) - **I**: the silicon value is not
  observed (RM0436 not checked; `qemu:U503`).  Applied only when the
  SVD has `EXTI`/`EXTI_HWCFGR4` (the synthetic SVD has no EXTI: its IR
  and digests are unchanged); the override's provenance names
  `_exti_overrides` (the IR digests exclude provenance).  Bank 2
  (`EXTI_HWCFGR3`, SVD 0x0001FFFF; the v5.10 table has no configurable event in 32-63) is left alone: the
  same failure hits IWDG (`request_irq(49)` -EINVAL, event 46) and
  probably the USB events 43/44, which is debt (fixing it would change
  those probes, e.g. start the IWDG).

### 10.2 Runs (non-sanitizer `qemu-wt-u493-build`, 2026-12-31)

Host: 16 threads, load average 23-41 from other work during all runs.

| # | -icount | EXTI | boot | result | log |
|---|---|---|---|---|---|
| 1 | shift=4,sleep=on | SVD | vendor `boot` | U-Boot ping **alive** (18 s host); login 752 s; `end0` open failed (WoL IRQ, above) | `/tmp/opencode/u493-mock-sleepon.log` |
| 2 | sleep=on | 0x212 | vendor | **hang** in the rootfs online resize (~153 s guest) | `u493-mock-sleepon2.log` |
| 3 | sleep=on | 0x212 | vendor | hang, same place | `u493-mock-sleepon3.log` |
| 4 | sleep=off | 0x212 | vendor | hang, same place | `u493-mock-sleepoff.log` |
| 5 | sleep=off | 0x1FFBF (bit 6 only) | vendor | hang, same place | `u493-mock-b6off.log` |
| 6 | sleep=off | SVD | vendor | hang, same place | `u493-mock-base.log` |
| 7 | sleep=off | 0x212, **no NIC** (plain `--until`) | vendor, no U-Boot input | hang, same place | `u493-noeth.log` |
| 8 | sleep=off | 0x212 | no resize (`UBOOT_BOOT_NO_RESIZE`) | **PASS**: alive; login 880 s host; `ETH-LINK=1`, `ETH-PING-OK` (3/3, rtt 1.2-3.9 ms), `ETH-UDP-OK` | `u493-mock-off-noresize.log` |
| 9 | sleep=on | 0x212 | no resize, `--eth-stage` (`PYQEMU_ETH_TEST=mock PYQEMU_ETH_ICOUNT=shift=4,sleep=on`) | **PASS** `test_eth_network`: alive; login 899 s host; all three markers (rtt 2.0-12.4 ms) | `u493-stage-sleepon.log` |

Run 8 details: `RTL8211F Gigabit Ethernet` bound (irq=POLL), `Link is
Up - 1Gbps/Full` at 237 s guest (networkd), `ETH-CLK=266500000` (the
U492 inferred `eth_hclk` 266.5 MHz is what Linux reads for `ethmac`:
**O** for the Linux clock value, still I that silicon ETHMAC = AXI),
U-Boot `AXI : 266.500 MHz` re-observed (**O**), snippet 340.9-355.3 s
guest (14.5 s guest, ~23 s host); end0 RX 5 / TX 51 packets; mock peer
counts arp 2, icmp 4 (U-Boot 1 + Linux 3), udp 1, other 46 (IPv6/ND,
DHCP, mDNS from the guest), replies 7.

The resize hang (runs 2-7) is **not shown to be pre-existing**.  It
happened with every EXTI value (runs 4-6) and with the netdev removed
(run 7), but the U491/U492 `stm32mp1-eth` device (and its stmmac probe
at ~25-30 s guest) was present in all seven runs, and the tree before
U491 was not rerun here; U481 (bring-up 4.5) passed the same point on
the pre-U491 tree once, and run 1 here passed it once.  So a relation
to U491/U492, to the EXTI override or to the resize path itself is
open (U).  `info registers -a` (run 3): CPU1 secure, PC `0x2ffc4efe` =
OP-TEE `stm32_cpu_standby` (`read_isr` loop) under `psci_cpu_suspend`;
CPU0 non-secure SVC with IRQs masked at `0xc0be9ea8` (run 7:
`0xc0be92d4`).  Hypothesis (I): CPU0 spins with IRQs off - possibly
the mmci PIO path during the heavy resize writes - while CPU1 waits in
PSCI standby for a broadcast tick or IPI that CPU0 cannot send; the
RCU stalls of 10.3 (a CPU0 timer wakeup that did not happen) point at
the same idle/timer area.  Needed: a baseline rerun of the vendor
chain on the pre-U491 tree (`d1d790a1e5`-era, U481) and on this tree
without the `eth` node, several runs each, to tell a pre-existing
intermittent defect from a regression (store debt `qemu:U502`).  The network stage therefore boots from the
U-Boot prompt it already has, without the resize initrd
(`no_resize_boot_cmd`: `load mmc 0:8` the extlinux KERNEL and the
FDTDIR's `stm32mp157c-dk2.dtb`, `setenv bootargs` its APPEND, `bootm`,
derived with `debugfs` from the cached pinned bootfs member's
`/mmc0_extlinux/stm32mp157c-dk2_extlinux.conf`, label OpenSTLinux;
the checked-in copy `UBOOT_BOOT_NO_RESIZE` is the fallback without
debugfs, and a unit case checks the two agree; the derived command
equals the copy and is what runs 8 and 9 typed); `--resize-initrd`
keeps the vendor `boot`.

### 10.3 Time base (Q10)

- **O**: under `shift=4,sleep=off` (the boot's own icount) the U-Boot
  ping and the Linux ARP, ICMP and UDP echo against the in-process
  mock peer all work, rtt 1-4 ms guest time (run 8).  The feared
  warp-ahead (2.8) did not show for this peer: the peer answers within
  the stream socket's host latency, before the next guest timer.  This
  is the default (`ETH_ICOUNT = ICOUNT`).
- **O**: under `sleep=on` U-Boot's ping works (runs 1, 9) and so does
  the Linux side (run 9: rtt 2.0-12.4 ms guest, the first one the
  slowest; snippet 352.4-367.6 s guest, ~20 s host; login at 899 s host
  vs 880 s under sleep=off).  Both reached the markers, **but** run 9's
  boot logged a full RCU stall at 93.1 s guest (`rcu_preempt
  self-detected stall on CPU` on CPU1, `rcu_preempt kthread timer
  wakeup didn't happen for 4959 jiffies`, `Possible timer handling
  issue on cpu=0`, `kthread starved`, NMI backtrace of CPU0 in
  `pm_runtime_work`; `/tmp/opencode/u493-stage-sleepon.log` l.520 on),
  after which the boot continued; run 8 (sleep=off) has none.  The
  stall is not sleep=on-only: run 6 (sleep=off, vendor chain) logged
  `rcu_preempt detected stalls on CPUs/tasks` / `kthread starved` at
  98.6 s (`u493-mock-base.log` l.526).  Count over the kept U493 logs:
  1 of 4 sleep=on boots, 1 of 5 sleep=off boots (none in run 8).  It
  is the U481 class (a CPU0 timer wakeup lost around the idle state)
  and bears on the resize-hang hypothesis (10.2).  Choice: sleep=off
  stays the default - it is the boot's own icount, its passing run had
  no stall, it was as fast, and the mock peer needs no real-time
  pacing; sleep=on is no fix for the stalls.  Neither run proves the
  stage stall-free: a stall before login delays it but the markers
  still decide pass/fail.
- U: no-icount (`PYQEMU_ETH_ICOUNT=none`) was not run: BL2's SDMMC
  timeout under the host clock (bring-up 4.5) makes it a separate
  question, and sleep=off already works.
- U: a tap/bridge peer (T1/T2) answers through the host stack; TCP SYN
  retransmits under sleep=off are not measured (T1 not run).

### 10.4 T1 tap (manual, not run)

This host has no `tap-dk2` (`/sys/class/net`: eno1, docker0, cni0,
flannel.1, veths), and creating one needs root, so the tap stage
**skips** here: `SKIP test_eth_network: the T1 tap is not usable (no
interface tap-dk2); manual, once as root: ...` (O).  Manual procedure:

```bash
sudo ip tuntap add dev tap-dk2 mode tap user $USER
sudo ip addr add 192.0.2.1/24 dev tap-dk2
sudo ip link set tap-dk2 up
PYQEMU_OSTL_TEST=1 PYQEMU_ETH_TEST=tap [PYQEMU_ETH_TAP=tap-dk2] \
    PYQEMU_ETH_LOG=/tmp/opencode/u493-tap.log \
    timeout --kill-after=10s 3000 <build>/pyvenv/bin/python3 \
    tests/pyqemu/test_stm32mp1_ostl_boot.py --pkgdir <build>/pyqemu \
    --module qemu._qemu_arm --eth-stage
sudo ip link del tap-dk2        # afterwards
```

QEMU itself runs unprivileged (`/dev/net/tun` is 0666 here); the host
side is `HostEcho` on 192.0.2.1:5555 (TCP+UDP) and `ping -c3 -W2
192.0.2.2`; the guest additionally prints `ETH-TCP-OK`.  Host exposure
equals the tap's (`docs/system/security.rst`; TCG-only board, no
vulnerability classified).

### 10.5 Verification

```bash
../qemu-wt-u493-build/run meson test --no-rebuild --suite pyqemu
timeout 60 python3 tests/pyqemu/test_stm32mp1_eth_mock.py -v
PYQEMU_OSTL_TEST=1 timeout --kill-after=10s 3000 \
    ../qemu-wt-u493-build/pyvenv/bin/python3 \
    tests/pyqemu/test_stm32mp1_ostl_boot.py \
    --pkgdir ../qemu-wt-u493-build/pyqemu --module qemu._qemu_arm \
    --log /tmp/opencode/u493-mock-off-noresize.log --eth mock \
    --icount shift=4,sleep=off --wait 2900          # run 8, rc 0
```

Results (first round): the pyqemu suite 55 OK, 0 fail, 13 skipped
(the link tests without a protobuf runtime, lockstep/performance, the
opt-in OSTL boot, the new opt-in OSTL network stage and the HSEM sync);
`test_board_firmware.py`'s pinned digests recomputed for the EXTI
reset only (with the override monkeypatched away the old U461/U455
pinned digests match exactly; `/tmp/opencode/u493-digest.py`); the
gate: no env, only `PYQEMU_OSTL_TEST=1`, or only
`PYQEMU_ETH_TEST=mock` -> 77; an invalid `PYQEMU_ETH_TEST` -> FAIL (1);
tap without `tap-dk2` -> 77 with the root commands; runs 8 and 9 rc 0.

Review round (2026-12-31; harness and helper changes, no full boot
rerun - runs 8 and 9 stand for the markers, see below): `Login` (no
blind `root`), the extlinux-derived boot command (equal to the copy
runs 8/9 typed, checked against the cached bootfs with debugfs),
`HostEcho`/`StreamPeer` close fixes, `tap_problem` now requires
192.0.2.1 on the tap itself (`ip -o -4 addr show dev`), `icount_arg`
(`--icount none` works for `boot()` too: a no-icount S1 run reached
BL2's Model line, `/tmp/opencode/u493-icount-none.log`; an empty
`--icount` is an argparse error), the EXTI override's provenance
(`_exti_overrides`) and its reason (inferred, unconfirmed, U503).
`pyqemu-stm32mp1-eth-mock` OK (21 cases, stable over 20 repeats);
`pyqemu-stm32mp157c-dk2[-arm-softmmu]` and
`pyqemu-board-firmware[-arm-softmmu]` OK (digests unchanged: the IR
digest excludes provenance and override reasons); checkpatch and
`git diff --cached --check` clean.  The full boot was not rerun after
the login/boot-command changes: the replay of the run 8 and run 9
console logs through `Login` reaches the shell typing nothing, and the
derived boot command is byte-identical to the one those runs typed;
the next opt-in run is the live check.

The change is not test-only: it includes the SoC model override (the
EXTI stub's `EXTI_HWCFGR4` reset in `pyqemu/machines/stm32mp157.py`),
besides Python test helpers, docs and meson entries; no C.  Not run:
the ASan/UBSan pyqemu suite (no sanitizer tree for this worktree; the
override changes only a reset value read by the guest, and the new
boot entry skips there as here); the T1 tap (manual, privileged:
10.4); a no-icount *network-stage* run (manual/unverified: only the S1
milestone was booted without icount).

### 10.6 Debt

- `qemu:U502`: the first-boot online resize hang (10.2; the `eth`
  device was present in every run, not shown pre-existing; needs
  baseline reruns on the pre-U491 tree and without the `eth` node) and
  the early `rcu_preempt` stalls (10.3; both time bases, U481 class).
  Until resolved, the network stage skips the resize initrd.
- `qemu:U503`: the EXTI `EXTI_HWCFGR4` value 0x212 is inferred from
  Linux v5.10, not confirmed on silicon (RM0436 / a hardware dump), and
  bank 2 `EXTI_HWCFGR3` (IWDG event 46, USB 43/44 fail `set_type` as
  ETH did).
- Manual/unverified: the T1 tap run (privileged) and T2 (`qemu:U494`);
  a no-icount network-stage run.

## 11. B record (`qemu:U494`, landed at `4b9ec7e15b`, 2026-12-31)

Base `f5f33d05c4` (A1, A2, U328 landed on `pyqemu`). D92 Q7/Q8
unchanged. **No C change, no new public name, no new dependency, no
wire change.** Files: `tests/pyqemu/link_eth_build.py`,
`tests/pyqemu/test_link_netdev_child.py` (new),
`tests/pyqemu/meson.build`; docstrings of `Machine.add_netdev`
(`pyqemu/board.py`) and the DK2 module (`pyqemu/machines/
stm32mp157c_dk2.py`); this note, `pyqemu-vswitch.md` section 16,
`interconnect-protocol.md` (U329 record), `high-level-api.md`,
`machine-definition-schema.md`.

### 11.1 E3 in a pyqemu child: how the chardev gets there (O)

- The netdev is in `system_ss`, so a `--enable-pyqemu-link` build
  carries it in the pyqemu extension (`libpyqemu-core`); nothing in the
  N3 API was missing: `NETDEV_OPTIONS['x-pyqemu-link']` already equals
  the QAPI members (`chardev`, `peer-id`, `port`, `auth`,
  `token-secret`, `heartbeat-ms`) and `NETDEV_REQUIRED` the three
  required ones. QEMU checks the values (D51).
- The chardev: `Machine.add_chardev(kind='socket')` makes only a
  **server** that does not wait (`server: true, wait: false`). So the
  child listens and the coordinator's process connects:
  1. the build hook: `chr = m.add_chardev('ethlink', 'socket',
     path=<0700 dir>/eth.sock)`, then `m.add_netdev('n0',
     'x-pyqemu-link', chardev=chr.name, auth='none',
     **{'peer-id': 'nic'})`;
  2. once `Machine.spawn` returns (the VM runs), the parent connects,
     checks the server's uid (`SO_PEERCRED`) and calls
     `coord.attach(link.SocketTransport(sock, private=True))`; the
     netdev's session starts on the chardev's OPENED. `auth=none` is
     accepted because the transport is private (the 0700 directory).
  No descriptor crosses the spawn (only the path, in `build_args`);
  `Machine.spawn(link=...)`'s own socketpair is the child's
  `PeerLink`, a different peer (E3 has its own peer id, D55).
- Not available in a pyqemu child today: a *client* chardev (QEMU
  connecting to a `UnixListener`, as `test_link_netdev.py` does with
  `-chardev socket,...` on a stock binary), `auth=token` (needs a QOM
  `secret` object; there is no `Machine.add_object`), `auth=tls`
  (`add_chardev` has no `tls-creds`). All three are follow-up API
  choices for the user (11.5; deferred by the user on 2026-12-31,
  `qemu:U501`).
- DK2: `build(eth=...)` cannot use `x-pyqemu-link` (it makes no
  chardev; QEMU fails the construction with `chardev "..." not found`).
  A hook does it: `m.add_chardev(...)` then `stm32mp157c_dk2.construct(
  m, eth={'kind': 'x-pyqemu-link', 'chardev': 'ethlink', 'peer-id':
  'dk2', 'auth': 'none'})` (`link_eth_build.dk2`).
- Finding (O, C behaviour; settled by D94, implemented in `qemu:U500`,
  section 14): the netdev starts with `nc->link_down = true` until
  WELCOME, but originally a NIC realized **after** it (always, in a
  hook: netdev first, then the device) did not see that:
  `net_client_set_link` propagated only on a later change, and
  `dwc_eqos` reads its own queue's `link_down` at realize. So the
  RTL8211F reported the link **up** while the session was idle, and
  frames sent then were dropped by the netdev (`tx_drop`); QEMU's
  `stream` and `passt` netdevs behaved the same. Linux/U-Boot retry
  (ARP, DHCP), so it was a fidelity gap, not a blocker. Options (user):
  (a) the NIC mirrors its peer's `link_down` at realize (`dwc_eqos`,
  one line, NIC-specific); (b) a net-core rule that a NIC peered with a
  link-down backend starts down (all NICs, upstream semantics); (c)
  leave it (documented). User decision 2026-12-31: option (b) (D94).
  U500 implements it: a NIC peered with a link-down backend starts
  link-down in net core, stream/socket/passt/pyqemu-link propagate
  later link changes through `net_client_set_link()`, and the RTL8211F
  therefore reports the link down while the session is idle. The
  guest driver already polls BMSR for the link and now stays in that
  poll until WELCOME; the tests assert it.

### 11.2 Tests (`pyqemu-link-netdev-child-<target>`)

`tests/pyqemu/test_link_netdev_child.py`, registered only with
`--enable-pyqemu-link` (inside the `pyqemu_protoc` block) for
`arm-softmmu` (U494) and `aarch64-softmmu` (U501); `--binary` is the
target's `qemu-system-*` for the slirp case. Exit 77 only when no
scenario ran; no SO_PEERCRED on the host is a skip.
`test_dk2_segment` takes the SVD from the user cache or
`PYQEMU_STM32MP157_SVD` (passed to the child hook as `svd_local`).
The DK2 board IR is target `arm`, so `test_dk2_segment` skips on
`aarch64-softmmu`; the NIC and mock-host T2 scenarios run on both
targets.
With D94 (section 14) the tests check the link state directly: the
netdev starts link-down, the NIC realizes link-down, and the guest
stays in the PHY link poll (step `LINK_STEP`) until the coordinator
attaches; it sends only after a first received frame, which needs the
session.

| Test | Chain | What it checks |
|---|---|---|
| `test_nic_segment_stub` | guest -> `stm32mp1-eth` -> E3 (pyqemu child) -> `EthSegment` -> stub `PeerLink` | the netdev idle and nothing sent before the coordinator connects; the guest stays in the PHY link poll until the coordinator attaches (D94); PEER_QEMU, `port.stream` only, an inout PORT_ETH; GO from the stub through RX DMA; the guest's broadcast at the stub byte for byte with a non-zero vtime; the stub's unicast reply through RX DMA byte for byte; `info network` counters (tx 1, rx 2, no drops), the NIC peered with `n0` and its MAC; both segment ports up, the NIC MAC learnt on its port; BYE at child exit |
| `test_t2_mock_host` | the same NIC -> E3 -> `EthSegment` -> U328 `EthUplink` (`tap,ifname=tap-dk2,script=no,downscript=no`) whose child is a `launcher=` mock: QMP handshake + an ARP/ICMP echo responder on the uplink's stream socket | the uplink argv carries the tap backend; the guest's ARP request for 192.0.2.1 and its ping reach the host side byte for byte; the ARP reply and the echo reply (checksums recomputed) come back into RX DMA; `repeatable` False; the uplink port counted the host frames; `Coordinator.close` takes the uplink down |
| `test_t2_slirp` | the same with a real uplink child `user,restrict=on,ipv6=off`, `slirp=True` (explicit, D47) | slirp's ARP reply for 10.0.2.2 (52:55:0a:00:02:02) in RX DMA. **Skipped here**: this host has no libslirp (configure `slirp support: NO`) |
| `test_dk2_segment` | the DK2 board (pinned ST SVD from the user cache or `PYQEMU_STM32MP157_SVD`) built by `construct(eth=x-pyqemu-link)` in a hook -> `EthSegment` + stub | the session up, `eth0` of type `x-pyqemu-link` peered with `stm32mp1-eth.0` and the board MAC, a stub broadcast reaching the netdev (no driver; `rx + rx_drop == 1`), session down at exit. Skips without the SVD |

The guest (`link_eth_build.NIC_DRIVER`, 30 A32 words, llvm-mc +
ld.lld, listing in the file) is a table interpreter (write, wait for
bits clear, MDIO poll); the build hook writes the frames, the
descriptors and the table into RAM. No interrupt (polled), no host
network, no privilege.

### 11.3 Verification (2026-12-31)

Tree `qemu-wt-u494-build`: `CYTHON=<pxdgen-venv>/bin/cython configure
--target-list=arm-softmmu --enable-python-bindings --enable-pxdgen
--disable-docs --enable-pyqemu-link` (+ the pxdgen libclang/program
options of 9.3); protobuf 7.37.0 installed into its `pyvenv` (`pip
install protobuf==7.37.0`, the `[pyqemu]` group pin); `ninja
pyqemu-arm-softmmu qemu-system-arm pyqemu-link-schema`.

```bash
B=../qemu-wt-u494-build
$B/pyvenv/bin/python3 tests/pyqemu/test_link_netdev_child.py \
    --pkgdir $B/pyqemu --gendir $B --binary $B/qemu-system-arm
$B/run meson test --no-rebuild pyqemu-link-netdev-child-arm-softmmu \
    pyqemu-link-netdev-arm
$B/run meson test --no-rebuild --suite pyqemu
```

Results: the child test 3 PASS (`test_nic_segment_stub`,
`test_t2_mock_host`, `test_dk2_segment`), 1 SKIP (`test_t2_slirp`: no
slirp); both meson tests OK; the pyqemu suite 68 OK, 0 fail, 1 skipped
(the opt-in OSTL boot); without the link build (`qemu-wt-u492-build`)
the child test exits 77. checkpatch on the staged patch: 0 errors, 0
warnings (the new test files are in the MAINTAINERS entry `STM32MP1
pyqemu machine`).

Secondary-review round (same day): `test_dk2_segment` passed with the
SVD from the cache and with only `PYQEMU_STM32MP157_SVD` set (an empty
`XDG_STATE_HOME`), and skipped (exit 77) with neither. Option (a) of
11.1 simulated by a temporary `dwc_eqos_realize` change (the NIC
mirrors its peer's `link_down`; rebuilt, then reverted and rebuilt):
the guest stays in the MDIO link poll (step 14) until the coordinator
attaches, and `test_nic_segment_stub` and `test_t2_mock_host` pass.
The D94 net-core rule (section 14) gives the same result without the
NIC-specific change; the test now asserts the guest stays at step 14
(`LINK_STEP`).

Not run: the ASan/UBSan tree (no C change), a real tap or
bridge (manual, below), slirp (not in this build), a Linux/U-Boot
guest on E3 (U493 owns the boot tests).

### 11.4 Manual host runs (privileged; never in automation)

The one-time root step creates a tap owned by the user; QEMU then
opens it unprivileged (`/dev/net/tun` 0666 here, 1.6). Remove it with
`sudo ip link del tap-dk2`.

```bash
sudo ip tuntap add dev tap-dk2 mode tap user "$USER"
sudo ip addr add 192.0.2.1/24 dev tap-dk2
sudo ip link set tap-dk2 up
python3 -c 'import socket;s=socket.socket();s.setsockopt(1,2,1);s.bind(("192.0.2.1",5555));s.listen();c,_=s.accept();c.sendall(c.recv(16))' &
```

**T1 (direct tap):** the DK2 boot of `test_stm32mp1_ostl_boot.py`
(U493's opt-in, `PYQEMU_OSTL_TEST=1`) with `build_args['eth'] =
{'kind': 'tap', 'ifname': 'tap-dk2', 'script': 'no', 'downscript':
'no'}`; at the console run the 2.7 script, and from the host `ping -c3
192.0.2.2`.

**T2 (E3 + EthSegment + U328 uplink):** the same boot, but the
board's hook makes the chardev and names it (11.1), and the coordinator
owns the tap through the uplink child:

```python
import os, socket, tempfile
import pyqemu.board as board, pyqemu.link as link
from pyqemu.sync import SyncPolicy

link.load_schema(BUILD)                       # <build>, for link_pb2
coord = link.Coordinator(sync=SyncPolicy('performance'))
seg = coord.add_segment('lan')
seg.attach('dk2', 'eth')
seg.attach_uplink('tap,ifname=tap-dk2,script=no,downscript=no',
                  binary=f'{BUILD}/qemu-system-arm')
d = tempfile.mkdtemp(); os.chmod(d, 0o700)
path = os.path.join(d, 'eth.sock')
# a hook module of yours: chardev 'ethlink' at path, then
# stm32mp157c_dk2.construct(m, eth={'kind': 'x-pyqemu-link',
#   'chardev': 'ethlink', 'peer-id': 'dk2', 'auth': 'none'},
#   console=..., sdcard=..., firmware=...)
p = board.Machine.spawn('arm', 'myhooks:dk2_t2', cpus=2,
                        pythonpath=[f'{BUILD}/pyqemu', SRC, MYHOOKS],
                        build_args={'path': path})
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(path)
coord.attach(link.SocketTransport(s, private=True))
coord.wait_peer('dk2', 10)
# console: the 2.7 script (192.0.2.2/24, ping 192.0.2.1, TCP 5555);
# host: ping -c3 192.0.2.2; seg.status() shows both ports
```

Status: **manual/skipped** (needs the root tap step; not run; U494
and U501 did not run it). **Real tap/bridge T2 is manual/skipped** on
this host: creating `tap-dk2` needs root, and a bridge uplink
(`bridge,br=br0`) needs the setuid `qemu-bridge-helper`, which this
host lacks. **Slirp T2 is manual/skipped** too: this host has no
libslirp (configure summary `slirp support: NO`), so `test_t2_slirp`
skips (not run here; no libslirp run was made on this host). On a
libslirp build (`--enable-slirp` with libslirp found) the probe
`qemu-system-<target> -M none -netdev help` lists `user`, and it is
the unprivileged command, no tap, for either target (`<target>` =
`arm` or `aarch64`):

```bash
timeout --kill-after=5s 300 <build>/pyvenv/bin/python3 \
    tests/pyqemu/test_link_netdev_child.py \
    --pkgdir <build>/pyqemu --gendir <build> \
    --module qemu._qemu_<target> \
    --binary <build>/qemu-system-<target> -k test_t2_slirp
```

The test builds the uplink child with
`user,restrict=on,ipv6=off,id=uplink` (`slirp=True`, explicit D47),
so the slirp namespace is confined to the guest (no host sockets).
The 2.8 time-base caveat applies to T2 as to T1 (E3 is advisory, D55;
run performance mode).

### 11.5 Debt and choices left for the user

- The NIC-starts-link-up finding (11.1) is settled by D94 (signed
  2026-12-31): option (b), the net-core rule that a NIC peered with a
  link-down backend starts down, implemented by `qemu:U500` (section
  14); no longer debt.
- Auth and API limits of E3 in a pyqemu child: only `auth=none` over
  the private server chardev works. Missing: a client chardev
  (`add_chardev` makes servers only), a `secret` object for
  `auth=token` (no `Machine.add_object`), chardev TLS for `auth=tls`
  (no `tls-creds` in `add_chardev`). Each is new public API, not
  added. **User decision 2026-12-31: deferred for now; kept as the
  follow-up in `qemu:U501`** (no API was added in the U501 round).
- `build(eth=x-pyqemu-link)` for `Machine.spawn` (e.g. an
  `eth_chardev=` argument that makes the chardev): new public API, not
  added; deferred with the above (`qemu:U501`), the hook recipe stands
  in.
- The T2 run with a real tap and a booted Linux (11.4) and slirp
  (`test_t2_slirp`) on a host that has libslirp: manual/skipped (11.4,
  11.6).
- A pyqemu-child E3 test under ASan/UBSan: see 11.6 (no C changed in
  U494/U501).
- `pyqemu-link-netdev-child-*` on aarch64: registered and run in U501
  (11.6); `test_dk2_segment` skips there (the DK2 board IR is target
  `arm`).

### 11.6 U501 follow-up record (2026-12-31)

Non-API part of `qemu:U501` only. **No C, no production/API change**;
the API additions in 11.5 (client chardev, `secret`/`auth=token`,
`tls-creds`/`auth=tls`, `build(eth=x-pyqemu-link)`) stay deferred by
the user decision of 2026-12-31, recorded as the follow-up in
`qemu:U501`. Files: `tests/pyqemu/meson.build` (register the child
test for `aarch64-softmmu` and pass the target's `qemu-system-*` as
`--binary`), `tests/pyqemu/test_link_netdev_child.py` (skip
`test_dk2_segment` outside the `arm` target; `-M none` in the slirp
probe `-netdev help`; docstring section/env nits),
`tests/pyqemu/link_eth_build.py` (hanging indent of the DK2
`eth` mapping), this note, `pyqemu-vswitch.md` section 16,
`interconnect-protocol.md` (U329 record), `high-level-api.md`,
`machine-definition-schema.md` (re-wrap). `MAINTAINERS` already listed
`link_eth_build.py` and `test_link_netdev_child.py` from U494; no
change.

Trees (all configured with `CYTHON=<pxdgen-venv>/bin/cython`,
`--disable-docs --enable-python-bindings --enable-pxdgen
--enable-pyqemu-link`, the pxdgen options of 11.3, and protobuf
7.37.0 in `pyvenv`):

- `<build-arm>` (`--target-list=arm-softmmu`):
  `ninja pyqemu-arm-softmmu qemu-system-arm pyqemu-link-schema`;
  direct child test 3 PASS (`test_dk2_segment`,
  `test_nic_segment_stub`, `test_t2_mock_host`) + 1 SKIP
  (`test_t2_slirp`: no slirp); probe `qemu-system-arm -M none -netdev
  help` exits 0 and lists no `user` (no libslirp); meson
  `pyqemu-link-netdev-child-arm-softmmu` OK.
- `<build-a64>` (`--target-list=aarch64-softmmu`):
  `ninja pyqemu-aarch64-softmmu qemu-system-aarch64
  pyqemu-link-schema`; direct child test 2 PASS
  (`test_nic_segment_stub`, `test_t2_mock_host`) + 2 SKIP
  (`test_dk2_segment`: the DK2 board IR is for the `arm` target;
  `test_t2_slirp`: no slirp in `qemu-system-aarch64`), exit 0; meson
  `pyqemu-link-netdev-child-aarch64-softmmu` OK.
- `<build-asan>` (`--target-list=arm-softmmu
  --enable-asan --enable-ubsan`): `ninja pyqemu-arm-softmmu
  qemu-system-arm pyqemu-link-schema`; meson
  `pyqemu-link-netdev-child-arm-softmmu` OK with the test
  env's `LD_PRELOAD=libasan.so`,
  `ASAN_OPTIONS=detect_leaks=0:abort_on_error=1`,
  `UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1`; stdout 3 PASS +
  1 SKIP (no slirp), no sanitizer report in any child.

Real tap/bridge T2 and slirp T2 remain **manual/skipped** on this host
(no root tap, no `qemu-bridge-helper`, no libslirp; commands in 11.4);
no privileged run was made. The low doc nits of the U494 reviews are
fixed (SVD cache-or-env wording in 11.2 and the test docstring, DK2
mapping indent, the stale `10.x` section references in
`high-level-api.md`/11.1, the 80-column re-wrap in
`machine-definition-schema.md`).

## 12. U492 follow-up record (`qemu:U499`, 2026-12-31)

Base `2369e731cf` (A3 landed). No signed decision is reopened and no
new public name or C change is added; the D92 follow-up of 2026-12-31
and D94 are applied as recorded.

### 12.1 qapi drift test (item 1; D92 Q7)

`NETDEV_OPTIONS`/`NETDEV_REQUIRED` (`pyqemu/ir.py:842`, `:863`) stay
hand-written: `pyqemu.ir` must import without the QAPI generator or
build tree.  `tests/pyqemu/test_ir.py:557` (`TestNetdevQapi`,
`test_options_match_qapi`) now ties them to the in-tree schema:
it parses `qapi/net.json` with QEMU's own `QAPISchemaParser`
(`scripts/qapi/parser.py`) and checks every `NETDEV_KINDS` member:
the kind is in the `Netdev` union, `NETDEV_OPTIONS[kind]` equals the
members of its `Netdev*Options` struct (the union's `id`/`type` base
fields are not options), and `NETDEV_REQUIRED[kind]` equals its
non-`'*'` (required) members.  A QAPI rename, added required member or
removed optional member that `pyqemu.ir` does not mirror fails
`pyqemu-ir`.  The test also pins `NETDEV_KINDS` to the signed D92 Q7
selection (tap, bridge, stream, dgram, socket, hubport, x-pyqemu-link,
user), checks `tuple(NETDEV_OPTIONS) == NETDEV_KINDS`, required is a
subset of options and every key of `NETDEV_REQUIRED` is a known kind,
so an extra kind with matching QAPI members fails too.  Other union
variants (`vmnet-*`, `passt`, `vde`, ...) are not offered by design
(D92 follow-up: `vmnet-*` is the U328 uplink's).

### 12.2 Fixed `eth_hclk`, no RCC gate, SYSCFG ETH_SEL (item 2; D92 Q11)

- Decision kept: `eth_hclk` is a fixed source at `ETH_CLOCK_HZ`
  (266.5 MHz, `pyqemu/machines/stm32mp157.py:682`, used at `:1276`);
  there is no RCC `eth_k` output or ETHMACEN gate.  Verified in the
  code: `RCC_KERNEL_GATES` (`pyqemu/machines/stm32mp1.py:250`) has
  only sdmmc1/2, and the SVD's ETHCKEN/ETHTXEN/ETHRXEN/ETHMACEN belong
  to `RCC_MP_AHB6ENSETR`/`ENCLRR` with `ETHMACRST` in
  `RCC_AHB6RSTSETR`, none of which the `Rcc` model gates a clock
  output on.
- **U493 evidence**: run 8 (mock, section 10.2) read
  `ETH-CLK=266500000` from Linux's `/sys/kernel/debug/clk/ethmac/
  clk_rate`, i.e. the fixed source reaches Linux's `ethmac` at the
  intended 266.5 MHz (**O** for the QEMU clock tree's value), and
  U-Boot re-printed `AXI : 266.500 MHz` (**O**).  That the silicon's
  ETHMAC/`stmmaceth` clock *equals* the AXI clock remains **I**:
  there is no RM0436/hardware measurement, only the DK2's bus
  topology and U-Boot's AXI line.  The decision stands with that
  status; no gate is added.
- SYSCFG `ETH_SEL`/`ETH_CLK_SEL`/`ETH_REF_CLK_SEL`/`ETH_SELMII` stay
  unmodelled: SYSCFG is an SVD stub whose only override is CMPCR's
  ready preset (`pyqemu/machines/stm32mp157.py:1817`), so
  `SYSCFG_PMCSETR` reads and writes as plain stub bits, and the C
  model (`hw/net/dwc_eqos.c`,
  `hw/net/stm32mp1_eth.c`) has one `hclk` input, never reads SYSCFG
  and does not implement the RGMII clock mux.  The DK2 DTB has no
  `st,ext-phyclk`/`st,eth-clk-sel`, so Linux's `dwmac-stm32` does not
  rate-check `eth-ck` (section 1.4); Linux's `ETH_SEL` write lands in
  the stub and has no effect on the model.  **I**: harmless for the
  current model.
- What an RCC gate would need (not done): an RCC `eth_k` clock output
  gated by `ETHMACEN` (and the TX/RX enables), added to
  `RCC_KERNEL_GATES` and wired from `eth_node`'s `hclk` like
  `sdmmc1_k`.

### 12.3 `ETH1_WKUP` and `ETH1_LPI` (item 3; D92 Q3)

Both stay unmodelled and unwired; no signed decision covers S3, so no
IRQ is invented.  The SVD lists ETH1 61, ETH1_WKUP 62 and ETH1_LPI
142; `eth_node` (`pyqemu/machines/stm32mp157.py:1518`) wires sysbus
IRQ 0 to GIC SPI 61 only and `tests/pyqemu/test_stm32mp157c_dk2.py:984`
asserts SPIs 62 and 142 are not linked.

- `ETH1_WKUP` (SPI 62, DTB `eth_wake_irq` via EXTI event 70): the
  MAC model has no PMT/wakeup block and no wake IRQ output (D92 Q3
  puts PMT wake in S3), and EXTI is not modelled (an SVD stub with no
  IRQ output; `stm32mp157.py:208,246`).  U493's `_exti_overrides`
  (`:1837`) only makes the DTB's `<&exti 70 ...>` trigger type
  accepted by Linux's `irq-stm32mp-exti`; it does not deliver an
  interrupt.  Wiring needs S3 PMT wake in `dwc_eqos`, a wake IRQ
  output on `stm32mp1-eth`, an EXTI model (event 70 -> GIC SPI 62)
  and the `eth_node` link; the EXTI HWCFGR4 value is still inferred
  (`qemu:U503`).
- `ETH1_LPI` (SPI 142): needs EEE/LPI support in `dwc_eqos` (D92 Q3,
  S3: LPI entry/exit and TX/RX LPI interrupts) and an LPI IRQ output
  wired to SPI 142.  Today LPI-related registers are RAZ/WI stubs and
  no interrupt is generated.

### 12.4 `netdev_overrides` deferred (item 4; D92 follow-up)

No generic `netdev_overrides` helper like `can_overrides`
(`pyqemu/overrides.py:1818`) is added; deferred until a second NIC
board appears.  `can_overrides` exists because a CAN controller joins
a bus through a QOM link (`LinkRef(can_bus=...)`) and the spawn `can=`
option maps controllers to buses.  A NIC's `netdev` is a qdev `str`
property (not a QOM link), and its backend is a `NetdevSpec` in
`MachineIR.netdevs`; the DK2 wires its one NIC directly in `eth_node`
from `soc_ir`'s `eth_netdev` (`eth=`), with `netdev_problem`
validation and the `build` descriptor refusal (`ETH_FD_OPTIONS`).
A generic helper would be a new public name (D92 follow-up) and a
second board/NIC is the case that would settle its shape (device id
target, netdev id or add_netdev kwargs, descriptor policy); not
invented here.

### 12.5 Default no-peer NIC (item 5; D92 follow-up, D94)

- D92 follow-up (2026-12-31) kept the default: without `eth=` the NIC
  has no peer, QEMU warns `nic stm32mp1-eth.0 has no peer` once per
  build, sent frames are dropped, and the PHY still reports link up
  (QEMU's NIC link state is up without a peer; there is no cable
  model).  The alternative - start an unconnected NIC with its link
  down so the PHY reports no link, as an unplugged CN8 would - is
  documented and was not chosen.
- The separate case of a NIC peered with a backend that starts
  link-down (an idle `x-pyqemu-link` or `stream` at realize, finding
  11.1) is D94 (signed 2026-12-31): a net-core rule that a NIC peered
  with a link-down backend starts down.  Implemented by `qemu:U500`
  (W74, section 14).  The NIC follows the peer's `link_down` on a
  later change through `net_client_set_link()`, and the default
  no-peer NIC is unaffected (no peer, so it still starts up).

### 12.6 Verification (2026-12-31)

```bash
python3 tests/pyqemu/test_ir.py
../qemu-wt-u499-build/run meson test --no-rebuild \
    pyqemu-ir pyqemu-construct pyqemu-overrides
```

Results: `test_ir.py` 28 tests OK, including `TestNetdevQapi`; meson
3/3 OK (`pyqemu-ir`, `pyqemu-construct`, `pyqemu-overrides`).  The
test was checked to fail when `stream`'s `reconnect-ms` option or its
required `addr` is dropped from `NETDEV_OPTIONS`/`NETDEV_REQUIRED`
(monkeypatched in-process).  This is a Python/docs change only: no C
build and no guest run are needed; no ASan/UBSan tree is relevant, and
the extension-dependent pyqemu tests need `pyqemu-arm-softmmu`
(not built; the change adds no C and the full suite is left to the
orchestrator's integration gate).

## 13. U491 follow-up record (`qemu:U497`, 2027-01-01)

Revisit of the two low findings of the U491 heavy re-review; no model
behaviour or public interface changes.

- **RX advance-only tail rule** (section 8.2; `dwc_eqos.c`).  Recorded
  evidence only (the ~25-30 min mock boot was not rerun): the U493
  runs 8 (`/tmp/opencode/u493-mock-off-noresize.log`: `ETH-LINK=1`,
  `ETH-PING-OK` 3/3, `ETH-UDP-OK`, `ip -s link` RX 5 / TX 51, 0
  errors) and 9 (`/tmp/opencode/u493-stage-sleepon.log`: the stage
  markers and the same RX 5 / TX 48, 0 errors; U493, commit
  2369e731cf) booted U-Boot and Linux on the U491 model with this
  rule.  The logs have no register trace,
  so this confirms the rule is compatible with both firmware drivers,
  not silicon semantics.  No discrepancy: the rule stays; the source
  comment and 8.2 record the confirmation and that it remains **I**,
  and that a guest using tail == current as "nothing available" would
  have its owned descriptors used (Linux/U-Boot do not).
- **Migration link-down test** (`tests/qtest/stm32-eth-test.c`,
  `test_migration_link_down`).  `NetClientState.link_down` is not
  migrated and no QMP/QOM query exposes it (`x-query-network` exposes
  only type, name, queue-index, `info-str`, peer and filters), so the
  test now calls QMP
  `announce-self` with `rounds` 1 on the destination: the RARP leaves
  through `qemu_send_packet_raw()` only if the netdev link is up, and
  synchronously.  Migration's own announce (first round at completion,
  later rounds on a timer) is still exercised; its RARPs are skipped
  after `set_link` up.  Removing the `link_down` assignment in
  `dwc_eqos_post_load` makes the subtest fail at
  `test_migration_link_down: 'host_pending(&dst)' should be FALSE`
  (temporary check, reverted).

Verification in `qemu-wt-u497-build`:

```bash
ninja -C ../qemu-wt-u497-build qemu-system-arm \
    tests/qtest/stm32-eth-test
../qemu-wt-u497-build/run meson test --no-rebuild -v qtest-arm/stm32-eth-test
git diff --cached | scripts/checkpatch.pl --no-signoff -
```

Results: build OK; stm32-eth-test OK, 24 subtests, 5.21 s; checkpatch
0 errors, 0 warnings.  Not run: ASan/UBSan (no sanitizer tree; the C
change is a comment only) and the opt-in Linux/U-Boot mock boot
(evidence from U493, as above).

## 14. U500 record (`qemu:U500`, wave W74, 2027-01-01)

D94 option (b) implemented: a NIC peered with a link-down backend
starts link-down in net core, for every NIC.

- `net/net.c` `qemu_new_nic()`: for each queue, if `peers[i]` is
  link-down then `nic->ncs[i].link_down` starts true (the backend is
  always created before the NIC realizes; `net_client_set_link()`
  propagated only later changes).  The net-core packet paths already
  drop TX and RX on `link_down`, so the net-core link state applies to
  every NIC; NICs that read their queue's `link_down` at realize or
  reset (`dwc_eqos` realize; `e1000`, `e1000e`, `rtl8139`, `igb`
  reset) follow it.  `hw/net/virtio-net.c` now clears
  `VIRTIO_NET_S_LINK_UP` from `qemu_get_queue(n->nic)->link_down` at
  realize as well.
- Backend link changes now reach the NIC through
  `net_client_set_link()` instead of direct assignment:
  `net/stream_data.c` (`net_stream_data_set_link()`, used for EOC
  link-down, server accept link-up and client connect link-up, and by
  `net/stream.c`'s server-init (now link-down from the start, not only
  in the async listen callback), client-init and listening paths and
  `net/passt.c` start); `net/socket.c` (`net_socket_set_link()`, used
  for accept up, EOC down and listen init down).  `x-pyqemu-link`
  already used `net_client_set_link()` on WELCOME/down.
- Tests: `tests/qtest/virtio-net-link-test.c` (arm/virt,
  `virtio-net-device`; stream client with `reconnect-ms`, stream server
  and socket listen: config `VIRTIO_NET_S_LINK_UP` clear at realize,
  set on connect, clear on close; gated `host_os != 'windows'` like
  `stm32-eth-test`, so no POSIX-only build on Windows; `SO_RCVTIMEO`
  not used, accept/connect retry with a bounded `g_get_monotonic_time`
  loop); `tests/qtest/stm32-eth-test.c` new
  `/arm/stm32-eth/link-down-stream` (same with `stm32mp1-eth` and the
  RTL8211F: BMSR/PHYSR down at realize, up on stream connect, down on
  close); `tests/pyqemu/link_eth_build.py` adds `LINK_STEP` (14) and
  `test_link_netdev_child.py` asserts the guest stays in the PHY link
  poll before the coordinator attaches (D94), then follows WELCOME up.
  The tests remove their sockets/directories once connected and before
  the later asserts; `stm32-eth-stream-*`/`virtio-net-link-*` leftovers
  from failed runs were removed.
- Upstream impact (checked, not submitted): the change is net-core and
  affects all NICs; no machine-type compat or migration impact
  (`link_down` is runtime and not migrated; NIC `post_load` derives it
  from device state).  Existing tests reviewed: `netdev-socket` uses
  `-M none` (no NICs); `virtio-net-test`, `e1000e-test`, `igb-test`
  and the fuzz test use `-netdev socket,fd=` on an already connected
  socketpair (no initial link-down); `stm32-eth-test` likewise; no
  test or `docs/` text relies on a NIC starting up with a link-down
  backend.  Upstream QEMU's own `qemu_new_nic()` has no such rule, so
  this is a local fork change that would need upstream review if ever
  proposed.
- Finding/debt: NIC models that keep a private PHY link state updated
  only from `link_status_changed()` and never read `nc->link_down` in
  reset/realize (e.g. `lan9118`) still report their own link up to the
  guest while net core already drops their frames; they would each
  need the sync `virtio-net` got.  Not changed here (no test covers
  them).  `test_t2_slirp` skipped (no libslirp in this build); the
  opt-in Linux/U-Boot boot and manual tap runs were not run; no
  ASan/UBSan tree was built (skipped; the change is net state, not
  allocation/ownership).

Verification in `qemu-wt-u500-build` (arm-softmmu, `--enable-debug
--enable-python-bindings --enable-pxdgen --enable-pyqemu-link`):

```bash
ninja qemu-system-arm tests/qtest/stm32-eth-test \
    tests/qtest/virtio-net-link-test tests/qtest/netdev-socket \
    pyqemu-arm-softmmu pyqemu-link-schema pyvenv/pyqemu.group
./run meson test --no-rebuild -v qtest-arm/stm32-eth-test \
    qtest-arm/virtio-net-link-test qtest-arm/netdev-socket
./run meson test --no-rebuild -v \
    pyqemu-link-netdev-child-arm-softmmu pyqemu-link-netdev-arm \
    pyqemu-vswitch-uplink
git diff --cached | scripts/checkpatch.pl --no-signoff -
git diff --cached --check
```

Results: build OK; `stm32-eth-test` 25 subtests OK (including
`link-down-stream`), `virtio-net-link-test` 3 subtests OK
(`link-down-stream`, `link-down-stream-server`, `link-down-socket`),
`netdev-socket` 10 subtests OK; child test 3 PASS
(`test_nic_segment_stub`, `test_t2_mock_host`, `test_dk2_segment`)
and 1 SKIP (`test_t2_slirp`: no slirp), `pyqemu-link-netdev-arm` 11
tests OK, `pyqemu-vswitch-uplink` OK; checkpatch 0 errors, 0
warnings; `git diff --cached --check` clean.  Negative check: with
only the `net/net.c` rule reverted (then restored), `link-down-stream`
failed at the initial BMSR assertion (link was up),
`virtio-net-link-test` at `VIRTIO_NET_S_LINK_UP == 0`, and
`test_nic_segment_stub` timed out waiting for the guest to reach the
PHY link poll.  `qos-test` basic and announce-self for virtio-net on
arm/virt also passed.  Passt has no binary on this host and stays
untested; its link path shares `net_stream_data_set_link()` with
stream.

## Commands run (2026-12-31, read-only)

- `python3` + `pyqemu.dts.read_fdt` (stub package import) over the
  pinned DTB; the node dump and the `FDT_BEGIN_NODE` offsets.
- `python3` ElementTree over the pinned SVD (ETH, RCC and SYSCFG
  registers).
- `debugfs -R` over the pinned rootfs (`modules.builtin`, tools,
  networkd files).
- `grep` over `/tmp/opencode/u481-boot.log`.
- `curl` of Linux v6.18 `stmmac`/`realtek`/`stm32mp1-clks.h` into
  `/tmp/opencode/u489-linux/`.
- Host probes: `ls -l /dev/net/tun`, `unshare -rn ...` (failed as
  above), `which` (passt, slirp4netns, cross compilers).
- No build and no test: this is a docs-only task.

## References

- `.agents/knowledge/patterns/pyqemu-vswitch.md` (sections 2.6, 9, 13),
  `interconnect-protocol.md`, `stm32mp1-bringup.md` (sections 4.5, 6.2,
  6.6), `machine-definition-schema.md` (`LinkRef`), `pyqemu-can.md` (the
  layout precedent).
- `pyqemu/machines/stm32mp157.py`, `stm32mp15_etzpc.py`, `stm32mp1.py`,
  `stm32mp1_peripherals.py`, `stm32mp157c_dk2.py`; `pyqemu/ir.py`;
  `pyqemu/board.py`.
- `net/pyqemu-link.c`, `qapi/net.json`, `hw/net/npcm_gmac.c`,
  `hw/net/ftgmac100.c`, `hw/net/lan9118_phy.c`, `include/hw/net/mii.h`,
  `hw/arm/stm32mp1-fdcan-test.c`, `tests/qtest/npcm7xx_emc-test.c`.
- `docs/system/security.rst`, `docs/system/devices/net.rst`.
- Linux v6.18:
  - `drivers/net/ethernet/stmicro/stmmac/{dwmac-stm32.c, stmmac_mdio.c, stmmac_main.c, dwmac4.h, dwmac4_dma.[ch], dwmac4_descs.[ch], dwmac4_lib.c}`
  - `drivers/net/phy/realtek/realtek_main.c`
- Renode `src/Infrastructure/src/Emulator/Peripherals/Peripherals/Network/SynopsysDWCEthernetQualityOfService/`
  (MIT, behaviour only).
