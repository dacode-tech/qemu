# qemu-esp Wi-Fi, Bluetooth and host bridging

Store node: `qemu:U4`. Informs `qemu:D7` (Wi-Fi/BT model and host bridging) and `qemu:D9` (reuse and licence boundary).
Method: read-only. Nothing was built, installed or run except `git`, `rg`, `sed` and `ls`. Every behaviour claim below comes from **docs in the tree** unless it is marked *code*.

## Headline finding (read this first)

`/media/2TB/mouse/qemu/qemu-esp` is **not a QEMU fork and not a patch set**. It is the public **documentation, installer and tools mirror** for *esp-emu*, a separate closed-source emulator from Espressif. That emulator is written in Rust (module paths `esp_emu::host::net_user`, `periph/radio/ieee802154_sec.rs`) and ships as prebuilt binaries only. The tree has **no emulator source**: no Wi-Fi MAC model, no BLE controller, no QEMU `hw/`, no `meson.build`, no Kconfig.

So the U4 questions about how Wi-Fi and BT are modelled, and which build changes enable them, **cannot be answered from this tree's code**. They can only be answered from user-facing docs. The pyqemu skill's Espressif entry has been corrected to distinguish this docs mirror from the QEMU fork.

The real Espressif QEMU fork was added later at `/media/2TB/mouse/qemu/espressif-qemu` (GPL-2.0, based on QEMU 9.2.2) and is analyzed in the addendum below. The docs name it as a separate thing: `docs/guides/NETWORKING.md:101` says "the same virtual NIC used by the Espressif QEMU fork".

## Provenance

- Remote: `origin git@github.com:dacode-tech/qemu-esp.git`. The README badges and links point to `github.com/espressif/esp-emulator` (`README.md:11-13`), so this is a re-hosted mirror of that repo.
- History: 43 commits, single branch `main`, clean worktree.
  - Root commits: `15b06f8 Initial commit` and `4363715 Initial public mirror: installer, docs, tools`, both 2026-05-13.
  - HEAD: `6dd2ab1 README: link GitHub Discussions from Help`.
  - Authors: Mahavir Jain `<mahavir@espressif.com>` 39 commits, luo jiyin 3, Lingao Meng `<menglingao@xiaomi.com>` 1 (BSController docs).
- It is a one-way publish from a private repo. Most commits are "Publish X.Y.Z: refresh docs, tools, installers, test_apps, proto, esp-part, esp-emu-relay, examples" (e.g. `169e61f`, `36141ee`). `.github/workflows/release-smoke.yml:3-4` says: "Source of truth is the esp-emulator source repo (mirror/.github/workflows); scripts/publish-release.sh copies it here".
- No source was ever published. Across all history (`git log --all --name-only`), the only paths outside `test_apps/` and `examples/` are docs, tools, `proto/`, `esp-part/`, `esp-emu-relay/` and installers. The only `.c/.h/.rs` file outside the Rust crates is `tools/ws-net-proxy.rs`, which was later deleted.
- Binary delivery: `install.sh:20-22` ("The tarball contains only the binary"). It fetches from `$DL_BASE/$REPO/releases/download/$TAG/` (`install.sh:203-204`) and checks SHA256SUMS only if the file exists (`install.sh:234-242`).
- Layout: `docs/guides` (13 guides), `tools/` (Python helpers), `proto/` (co-simulation protobuf plus the WASM part ABI), `esp-part/` (Rust SDK for WASM parts), `examples/parts/*` (Rust WASM parts), `esp-emu-relay/` (Rust WebSocket relay), `test_apps/` (ESP-IDF firmware), `install.sh`, `install-relay.ps1`, `LICENSE` (Apache-2.0).

## Wi-Fi (docs only — unverifiable)

- **Model: in-emulator soft AP, not hostapd or wpa_supplicant.**
  - The AP sends beacons and probe responses, runs Open or SAE auth, associates with AID=1, does the full EAPOL 4-way handshake including IGTK/PMF, and runs a built-in DHCP server (`docs/guides/NETWORKING.md:7-15`).
  - It supports WPA2/WPA3 transition mode, SAE H2E and hunt-and-peck, and PMKSA caching (`:17`). Policy pinning: `--wifi-auth`, `--wifi-sae-pwe` (`:36`).
- **Enterprise.** The emulator acts as 802.1X authenticator and relays EAP to an external RADIUS server (`--wifi-radius HOST:PORT,SECRET`, `docs/guides/CLI.md:28`). hostapd is used only as an *external* RADIUS/EAP server (`NETWORKING.md:19-34`); it is not linked in.
- **Reverse direction.** When the firmware runs its own soft AP, the emulator joins it as a station and leases a DHCP address (`NETWORKING.md:199-220`).
- **Emulation layer.** The docs imply the stock proprietary Wi-Fi blob runs unmodified over an emulated MAC/DMA:
  - CSI: "honours the driver's CSI enable bit and places a CSI block in each received frame's buffer exactly where the driver looks" (`NETWORKING.md:42-51`). Synthetic data, or replay with `--csi-replay` (`:53-71`).
  - `--elf` is listed for BLE, Thread and panic interception, not Wi-Fi (`CLI.md:13`). That suggests Wi-Fi is modelled at register/DMA level without symbol interception, but the source is absent, so this is **unverified**.
  - Exception: on the ESP-Hosted slave, "symbol-based interception of the slave-side Wi-Fi/BLE blob entry points" (`docs/guides/HOSTED.md:122-123`).
- **Packet path.** Firmware 802.11 frames go to the soft AP (decrypt, then Ethernet), then to a backend:
  - `--net user` (`NETWORKING.md:135-183`): smoltcp NAT, host sockets, DNS forwarder from `/etc/resolv.conf`, an mDNS relay that binds `224.0.0.251:5353` with `SO_REUSEPORT`, IPv6 SLAAC, and spoofed ICMP replies.
  - `hostfwd` in QEMU syntax; an empty host address binds `0.0.0.0` (`:185-197`).
  - `mdns-nat=yes` rewrites A/AAAA records to loopback and **auto-binds hostfwd listeners for SRV ports the guest advertises** (`:232-257`).
  - `restrict=yes` blocks everything except DNS (`:259-266`).
  - Traffic to the gateway IP is redirected to host `127.0.0.1` (`:153-155`).
  - TAP (`:278-322`) or macOS vmnet (`:324-332`). OpenETH or a Synopsys GMAC bypass the 802.11 path (`:99-118`, `:122`).
- **Browser/WASM build.** NAT ends inside the tab; each TCP or UDP flow becomes one WebSocket to `esp-emu-relay`, and DNS goes to `/dns` (`docs/guides/BROWSER.md:66-75`).
  - *Code:* the relay is token-gated and refuses private, loopback, link-local and own-interface addresses unless `--allow-private` (`BROWSER.md:150-156`; `esp-emu-relay/src/policy.rs:1-60`, `V4_BLOCKED` at `:51`).
  - *Code:* `tools/ws-net-proxy.py` bridges WebSocket frames to `/dev/net/tun` TAP (`:48-55`), binding `localhost` by default (`:122`).

## Bluetooth (docs plus helper code)

- **Model: HCI interception (high-level emulation), not a controller or radio model.**
  - The firmware's controller VHCI entry points are found via `--elf` symbols and intercepted. HCI then goes to a built-in virtual controller or to `--ble-hci` (`docs/guides/BLE.md:5`, `CLI.md:31`).
  - For esp-hal / esp-radio firmware it intercepts one layer lower: `r_ble_hci_trans_cfg_hs` on C5/C6/H2, `API_vhci_host_*` on C3 (`BLE.md:100`).
  - The same EBREAK-patch-plus-WFI-trampoline pattern is documented for 802.15.4: "the same pattern used for BLE HCI. No MMIO model…" (`docs/guides/THREAD.md:15-18`).
  - A stripped ELF cannot be intercepted (`BLE.md:113`).
- **Transports (`--ble-hci`):**
  - `tcp:host:port`: H4 over TCP to Google Bumble (`BLE.md:11-25`) or BabbleSim BSController via `socat` to a Unix socket (`:27-74`).
  - `hci0`: a raw Linux HCI adapter. Requires `hciconfig hci0 down` and `setcap cap_net_admin+eip` on the esp-emu binary (`BLE.md:76-88`).
- **Helpers (*code*, Apache-2.0):**
  - `tools/vhci_bridge.py` builds two Bumble controllers on a `LocalLink`: one TCP server for esp-emu (`:234`, `tcp-server:_:` = all interfaces) and one on `/dev/vhci` so BlueZ sees a real `hciX` (`:180`). It needs root (`:20-21`), runs `hciconfig` as a subprocess (`:185`), and monkey-patches Bumble's advertising, scan-response and LL-privacy behaviour (`:78-164`, `:221-225`).
  - `tools/bumble_test.py:46` and `tools/bumble_classic_peer.py:335` also listen on `tcp-server:_:9544`.
- The browser build has an in-emulator "virtual phone" central that terminates the link layer and L2CAP and exposes ATT PDUs to JavaScript (`BROWSER.md:286`).
- **Determinism caveat:** "What a network or Bluetooth backend brings from the host still arrives in host time … not repeatable" (`proto/esp_cosim.proto:506-508`). This matters for D7's clock-synchronized mode.

## Host bridge and trust boundary

This section frames each path against `docs/system/security.rst`. It does not classify anything as a vulnerability.

- **Framing.** esp-emu is not QEMU. Its Xtensa/RISC-V MCU targets are pure emulation, the equivalent of QEMU TCG. Under QEMU policy, MCU boards are not listed virtualization machine types (`security.rst:49-62`), and TCG bugs are not security bugs (`:64-76`).
- **Consequence for E9.** Any Wi-Fi/BT model E9 builds into QEMU for these boards falls in the **non-virtualization use case**. None of these paths is accelerator-relevant.
- **But the host side still matters.** `security.rst` lists "Network protocols" and "User-supplied files" as untrusted (`:26-33`) and states least privilege (`:228-240`). A host bridge widens what a compromised emulator process can reach.

What crosses the boundary, per the docs:

| Path | Guest-controlled input reaching host | Privilege / exposure | Evidence |
|---|---|---|---|
| `--net user` NAT | arbitrary TCP/UDP destinations via host sockets; DNS via host resolvers | user; `restrict=yes` optional | `NETWORKING.md:169-183,259-266` |
| gateway → `127.0.0.1` redirect | guest reaches host loopback services | user | `NETWORKING.md:153-155` |
| mDNS relay / `mdns-nat` | guest multicast on host `224.0.0.251:5353`; **guest-advertised SRV ports cause host listeners to bind** | user | `NETWORKING.md:177-178,246-252` |
| `hostfwd` | inbound host→guest; empty addr binds `0.0.0.0` | user | `NETWORKING.md:195-197` |
| TAP / bridge | raw guest Ethernet frames on a host L2 segment; `setup-tap.sh` sets `ip_forward=1`, iptables MASQUERADE, IPv6 forwarding/proxy_ndp | root for setup | `tools/setup-tap.sh:142,153,161-163,211-216`; `NETWORKING.md:302-318` |
| vmnet (macOS) | raw frames | `sudo` or entitlement | `NETWORKING.md:327-328` |
| `--ble-hci hci0` | guest HCI commands to a physical controller (over-the-air) | `cap_net_admin` file capability on the binary | `BLE.md:80-88` |
| `vhci_bridge.py` | guest HCI → Bumble → `/dev/vhci` → host BlueZ stack | root; TCP on all interfaces | `tools/vhci_bridge.py:20,180,234` |
| RADIUS relay | guest EAP relayed to a host RADIUS server | user | `NETWORKING.md:19` |
| `--thread-sim` | raw 802.15.4 frames over UDP, "Localhost bind only" | user | `THREAD.md:232-240` |
| `--hosted` | SDIO bridge over a Unix socket between two emulator processes | user | `CLI.md:66`; `HOSTED.md:110-130` |
| `--control-tcp` | host commands, including `write-region FILE` and `read-region … FILE` (host-file read/write by path), `sd insert FILE`, `part … add MODULE`; **unauthenticated** | user | `HOST-INTERFACES.md:44-77,139-141` |
| `--uart-tcp`, `--cosim-tcp` | unauthenticated sockets; frames up to 256 KiB | user | `HOST-INTERFACES.md:127-141` |
| browser relay | per-flow WebSocket egress; token; private-range deny by default | user | `BROWSER.md:111-156`; `esp-emu-relay/src/policy.rs` |

No process spawning by the emulator itself is documented. The only subprocess call seen is in a helper (`vhci_bridge.py:185`, `hciconfig`).

Open questions for D7 (record only, no judgement):

1. Should a QEMU-side BT/Wi-Fi backend be a chardev/netdev, so `-netdev user/tap/socket/stream/dgram/passt/vhost-user` and `-chardev socket` carry the bytes and no new privileged path exists? Or does it need its own host API?
2. Should HCI-to-physical-adapter passthrough exist at all? Its least-privilege cost is `cap_net_admin` on the emulator.
3. Is an mDNS-driven auto-bind of host listeners acceptable? Guest data would then create host listening sockets.
4. How does host-time arrival of bridged packets interact with the synchronized mode?
5. Does symbol interception (patching the guest image from host-supplied ELF symbols) fit QEMU at all? QEMU has semihosting and plugins, but no firmware-symbol HLE device pattern. Reviewers would need to accept it.
6. Should QEMU types for this be marked non-secure, and how does `-compat insecure-input` (`security.rst:174-187`) apply?

## Build changes

- **None visible.** The tree has no emulator build at all: no `meson.build`, no Kconfig, no configure flags, no QEMU source.
- Present build files cover side projects only:
  - `esp-emu-relay/Cargo.toml`: its own workspace; deps rustls/ring, sha1, if-addrs (`:3-20`).
  - `esp-part/Cargo.toml` with `build.rs`.
  - `examples/parts/*/Cargo.toml`.
  - `test_apps/*` (ESP-IDF CMake firmware).
- For comparison, current QEMU (`/media/2TB/mouse/qemu/qemu`):
  - Has no Bluetooth subsystem. `hw/bt` was removed by `1d4ffe8dc7 Remove the core bluetooth code` (2019-11-20); `34959c24b0` removed its empty Kconfig.
  - Has no 802.11 device.
  - Does have `CONFIG_OPENCORES_ETH` (`hw/net/meson.build:24`), the NIC esp-emu mirrors.
  - Has net backends in `net/*.c` (slirp, tap, socket, stream, dgram, passt, vhost-user, af-xdp, l2tpv3).

## Licence

| Path | Licence | Origin | QEMU GPL-2.0-or-later compatibility |
|---|---|---|---|
| repo `LICENSE` | Apache-2.0 | Espressif | Apache-2.0 → GPLv3 is one-way compatible; **Apache-2.0 is incompatible with GPL-2.0-only**. Code under it can join a GPL-2.0-or-later combination only if the result is distributed under GPLv3+. Needs a maintainer and legal decision; treat as **not directly reusable** in QEMU C files. |
| `tools/*.py`, `tools/cosim_tcp/**`, `tools/setup-tap.sh`, `tools/renode/*`, `proto/esp_cosim.proto`, `install.sh`, `install-relay.ps1`, `test_apps/*/main/*.c` | `SPDX-License-Identifier: Apache-2.0`, © 2026 Espressif (all checked files carry the header; `rg -L` found none missing in `tools/`, `proto/`, `install.sh`) | Espressif | same as above |
| `esp-emu-relay/` | `license = "Apache-2.0"` (`Cargo.toml:11`); source files have no per-file SPDX | Espressif | same; separate program, not for QEMU anyway |
| `esp-part/`, `examples/parts/*` | no per-file SPDX; repo `LICENSE` applies | Espressif | same |
| `test_apps/coremark/components/coremark/coremark/` | EEMBC CoreMark licence plus Acceptable Use Agreement with trademark limits (`LICENSE.md:1-12`) | EEMBC | do not import |
| esp-emu binary (not in tree) | closed source, no licence in tree | Espressif | **unusable as source**: nothing to inspect or port |
| Bumble (runtime dependency of helpers) | Apache-2.0 (upstream; not vendored here) | Google | external tool only |
| BSController / BabbleSim | external, not vendored | Xiaomi / BabbleSim | external tool only |

D9 flag: nothing in this tree is a candidate for code reuse into QEMU C. The Apache-2.0 vs GPL-2.0 question and the absence of the emulator source both rule it out. Separately, `docs/devel/llm-usage.rst` forbids clean-room reimplementation of incompatible code. Whether behaviour-from-documentation counts as that is a **user/maintainer decision**; it is not settled here.

## Reuse vs re-derive

- **Reusable as-is in QEMU:** nothing.
- **Reusable as external test tooling** (run by a human or CI, not shipped in QEMU, licence permitting):
  - Bumble as an H4-over-TCP virtual controller.
  - BSController for a shared PHY with pcap/btsnoop capture.
  - hostapd as an external RADIUS/EAP server.
  - These are interop targets, not code to import.
- **Behaviours to re-derive from public specs** (802.11, BT Core HCI, RFC 3927/2131) and QEMU's own APIs, per D9's outcome:
  - A soft AP that terminates WPA2/WPA3 and bridges to a netdev.
  - HCI transport over a chardev (H4).
  - A CSI-replay record format.
  - `hostfwd`-style forwarding, which QEMU slirp/passt already provide.
  - A `restrict` egress mode, which `-netdev user,restrict=on` already provides.
  - A text control channel. QEMU's QMP is the fitting equivalent.
  - The browser relay's address policy.
- **Must be designed fresh for E9 (open forks for D7, not chosen here):**
  1. Model level: a register/DMA-level MAC model under the stock blob (high fidelity, needs undocumented register knowledge), vs symbol-interception HLE (esp-emu's BLE and Thread approach; needs ELF symbols and is fragile across IDF versions), vs a paravirtual transport with a modified driver (not "unchanged firmware").
  2. Backend: a fully virtual AP/controller inside QEMU, vs host bridge (netdev/TAP; HCI to a chardev, Bumble or an adapter), vs both, selectable. D7's current recommendation is "both".
  3. Where the AP or controller lives: in the QEMU process (C or Rust), in a separate process over a chardev or vhost-user-like socket (smaller trusted base, process boundary), or as a Python peripheral via pyqemu (ties into E-pyqemu hosting).
  4. Determinism: how bridged traffic is timestamped in clock-synchronized mode (`esp_cosim.proto:506-508` documents the problem).
  5. Whether QEMU accepts guest-image symbol patching at all.

## Commands run

All run in `/media/2TB/mouse/qemu/qemu-esp` unless noted.

- `ls -la; git remote -v; git log --oneline -15; git status --short; git branch -a` → listed the top level; remote `dacode-tech/qemu-esp`; clean; `main` only.
- `git log --oneline | wc -l` → 43. `git log --format='%h %an %ad %s' --date=short | tail -5` → root commits 2026-05-13 by Mahavir Jain.
- `head -30 LICENSE; cat README.md; cat .gitignore` → Apache-2.0; esp-emu README; binaries on the releases page.
- `find . -path ./.git -prune -o -type f -print | sed … | uniq -c` → only docs, tools, proto, Rust crates, test_apps, examples.
- `find … -name '*.c' -o -name '*.h' -o -name meson.build -o -name 'Kconfig*' -o -name '*.rs' -o -name '*.py' -o -name '*.proto'` (excluding test_apps) → no meson or Kconfig; Rust only in the relay, esp-part and example parts.
- `rg -n -i qemu` → only comparative mentions (`NETWORKING.md:101,137,183,196,257`, `CLI.md:15,33,36,38,39`, `FLASHING.md:3-19`).
- `rg -n -i 'spdx|license|copyright'` and `rg -L -l SPDX-License-Identifier tools esp-emu-relay/src esp-part/src proto install.sh` → Apache-2.0 headers. Relay, esp-part and examples sources have no per-file SPDX.
- `git log --all --name-only --format='' | sort -u …` → no emulator source ever committed. Only stray file: `tools/ws-net-proxy.rs` (deleted).
- `git log --all --format='%an <%ae>' | sort | uniq -c` → 39 Espressif, 3 luojiyin, 1 Xiaomi.
- Read: `docs/guides/NETWORKING.md` (full), `BLE.md` (full), `HOST-INTERFACES.md:40-149`, `FEATURES.md:74-90`, `HOSTED.md:100-140`, `THREAD.md:13-18,232-240`, `tools/vhci_bridge.py` (full), `install.sh:1-80`, `tools/ws-net-proxy.py:1-60`, `esp-emu-relay/{README.md,Cargo.toml,src/policy.rs:1-60}`, `.github/workflows/release-smoke.yml:1-30`.
- `rg -n 'iptables|sysctl|tuntap|…' tools/setup-tap.sh` → `:142,153,161-163,211-216`.
- `rg -n 'tcp-server|open_transport' tools/*.py` → `tcp-server:_:9544` in three helpers.
- `rg -n -i 'wifi|ble|hci|radio' proto/esp_cosim.proto` → no radio messages; host-time caveat at `:506-508`.
- In `/media/2TB/mouse/qemu/qemu`:
  - Read `docs/system/security.rst:20-79,160-240`.
  - `ls hw/bt` → absent. `git log --oneline --diff-filter=D -- 'hw/bt/*'` → `1d4ffe8dc7` (2019-11-20).
  - `rg opencores_eth hw/net/meson.build` → `:24`. `ls net/*.c` → backend list.
  - `ls /media/2TB/mouse/qemu` → no Espressif QEMU fork checkout.
- Read the todo-mcp nodes `qemu:U4`, `qemu:D7` and `qemu:D9` (read-only).

## Blocked

- **The original U4 code-level block is resolved.** The GPL-2.0 fork is present at `/media/2TB/mouse/qemu/espressif-qemu` and analyzed in the addendum below. It has **no Wi-Fi or Bluetooth device**; networking is upstream OpenEth (wired Ethernet). The docs-level features (soft AP, BLE HCI, CSI, relay) remain esp-emu-only.
- **Remaining unknowns:** the provenance and licence of the ten `pc-bios/esp32*-rom.bin` mask-ROM images, and whether esp-emu shares code or blobs with the fork.
- The Apache-2.0 vs GPL-2.0-or-later question and the "behaviour from docs" reading of `docs/devel/llm-usage.rst` still need a human decision under D9 before any re-derivation starts.

---

## espressif-qemu (real QEMU fork) analysis

**Scope:** this section covers the real QEMU fork at `/media/2TB/mouse/qemu/espressif-qemu`. It is separate from `/media/2TB/mouse/qemu/qemu-esp`, which the sections above show is a docs and installer mirror of the closed-source esp-emu, written in Rust. Below, paths are relative to the espressif-qemu tree unless marked `qemu:` (meaning this checkout). Everything here comes from reading the code and running `git` and `rg`. Nothing was built or run.

**Headline:** the fork has **no Wi-Fi device and no Bluetooth device**. Networking is the upstream `open_eth` NIC (OpenCores Ethernet, `opencores_eth.c`), which the guest sees as wired Ethernet. ESP-IDF reaches it through its `CONFIG_ETH_USE_OPENETH` driver. The radio blocks exist only as interrupt-source numbers, power and isolation bits, and clock stubs that always read "on". Every docs-level radio feature belongs to esp-emu alone.

### Provenance
- **Fork point:** the fork is based exactly on upstream `v9.2.2`. `git merge-base HEAD v9.2.2` gives `ea35a5082a` "Update version for 9.2.2 release", and `git describe` gives `esp-develop-9.2.2-20261109-6-g093b0c343e`.
- **Size:** 232 commits on top of `v9.2.2`, changing 498 files (+124680/−146): 444 added, 53 modified, 1 deleted (`.github/workflows/lockdown.yml`).
- **Where the lines went:**
  - `target`: +72723. Most of this is generated or configuration data:
    - `target/xtensa/translate_tie_esp32s3.c` (+6197)
    - `target/xtensa/core-esp32*/xtensa-modules.inc.c`
  - `hw`: +37018 across 212 files.
  - `include`: +12270.
  - `crypto`: +946.
  - `tests`: +691.
- **Machines added** (all `mc->desc`):
  - Xtensa: `esp32` (`hw/xtensa/esp32.c:714,943`) and `esp32s3` (`hw/xtensa/esp32s3.c:426,1111`).
  - RISC-V 32: `esp32c3` (`hw/riscv/esp32c3.c:104`), `esp32c5`, `esp32c6`, `esp32c61`, `esp32h2`, `esp32h4` and `esp32p4` (`hw/riscv/esp32p4.c:125`).
- **Device families added:**
  - UARTs (`hw/char/esp32*_uart.c`), GPIO, SPI/SSI, GDMA (`hw/dma`), I2C, timers (`hw/timer/esp*_timg.c`, `*_systimer.c`), eFuse (`hw/nvram`).
  - About 90 `hw/misc` files: SHA/AES/RSA/HMAC/DS/ECC/ECDSA/XTS-AES crypto accelerators, cache, RTC_CNTL, LP, PCR, intpri, `*_modem.c`, `*_jtag.c`, PSRAM.
  - TWAI/CAN (`hw/net/can/esp32*_twai.c`), the RGB framebuffer (`hw/display/esp_rgb.c`) and SD/MMC (`hw/sd/dwc_sdmmc.c`).
  - A RISC-V CPU subclass (`target/riscv/esp_cpu.c`).
- **Core files patched:**
  - TCG: `tcg/tcg.c`, `include/tcg/tcg.h` (adds `tcg_gen_call8`) and the `include/exec/helper-*.inc` files.
  - `system/physmem.c`: commit `1bfac25add` defers the IOMMU `tlb_flush` to the owning vCPU.
  - `hw/net/opencores_eth.c`: commit `fa4675662e`. It picks up the MAC address from the CLI, adds the DP83848C PHYSTS register (0x10) and bounds-checks `mii_read_host`.
  - Win32 and build fixes in `meson.build`, `subprojects/slirp.wrap` and `util/oslib-win32.c`.
- **Submodules:** `.gitmodules` is unchanged from upstream; there is no Espressif submodule. The working tree has dirty `roms/edk2` and `roms/ipxe` (`git status`). That is local state, not fork content.
- **Binary blobs:** 10 Espressif mask-ROM images under `pc-bios/`, installed by `pc-bios/meson.build`:
  - `esp32-v3-rom.bin` and `esp32-v3-rom-app.bin` (455722 B each)
  - `esp32c3-rom.bin`, `esp32c5-rom.bin`, `esp32c6-rom.bin`, `esp32c61-rom.bin`
  - `esp32h2-rom.bin`, `esp32h4-rom.bin`, `esp32p4-rom.bin`
  - `esp32s3_rev0_rom.bin`

  Each was added with its machine commit, from `c592afedea` (2019) to `08d04cc633` (2026). `pc-bios/README` says nothing about where they came from or their licence (`rg esp pc-bios/README` returns no hits).
- **No docs:** the fork adds nothing under `docs/`. The run recipe is in `test_qemu.sh` and the CI scripts.

### Wi-Fi
- **There is no ESP Wi-Fi device.** I searched `hw`, `net`, `include`, `target`, `docs`, `tests` and `chardev` for wifi, wlan, 802.11, mac80211, net80211, esp_hosted and ieee80211. Every hit in fork-added code is one of four things:
  - **Interrupt-source enums:**
    - `include/hw/misc/esp32_reg.h:66-68`
    - `include/hw/riscv/esp32c3_intmatrix.h:97-100`
    - `include/hw/xtensa/esp32s3_intc.h:28-31`
  - **RTC power and isolation fields:** `include/hw/misc/esp32c3_rtc_cntl.h:288-313`.
  - **The MODEM_LPCON stubs:** for example `hw/misc/esp32c6_modem.c:22-31`. It forces `clk_wifipwr_en`, `clk_coex_en` and related bits to read as 1 "so firmware clock assertions … pass". It has 112 lines, no MAC, no DMA and no netdev. `hw/misc/esp32h4_modem.c` (25 lines) is just a subtype of the C5 version.
  - **Comments:** `hw/riscv/esp32c6.c:176` ("WIFI_MAC / ETH_MAC").
- **The fork says so itself:** `include/hw/riscv/esp32c3_intmatrix.h:166-168` reads "wifi is not supported on ESP32-C3 target emulation, reuse its interrupt source for ethernet". `include/hw/xtensa/esp32s3_intc.h:159` makes the same alias.
- **What it does for networking instead:** every machine calls `qemu_create_nic_device("open_eth", true, NULL)`. It is mapped at `DR_REG_EMAC_BASE` and `+0x400`, wired to the Wi-Fi-MAC interrupt line, and skipped when no `-nic` is given:
  - `hw/xtensa/esp32.c:772-791`
  - `hw/riscv/esp32c3.c:244-262`
  - `hw/riscv/esp32c5.c:338`, `esp32c6.c` (IRQ at `:176`), `esp32c61.c:319`, `esp32h2.c:164`, `esp32h4.c:552`, `esp32p4.c:328-341`
  - Kconfig: every ESP machine does `select OPENCORES_ETH` (`hw/riscv/Kconfig`, `hw/xtensa/Kconfig` diffs).
- **Model level:** a register-and-descriptor (DMA) model of the upstream OpenCores MAC. It is Ethernet framing, not 802.11. The guest needs ESP-IDF's openeth driver. There is no Wi-Fi firmware blob.
- **Packet path:** guest → `open_eth` → QEMU `NetClientState` → any stock `-nic`/`-netdev` backend.

### Bluetooth
- **Nothing.** There is no `hw/bt`, no HCI transport, no BT chardev and no VHCI path.
- Every hit is a register or constant:
  - `DR_REG_BT_BASE` and `ETS_BT_*`/`ETS_RWBT_*` interrupt sources: `include/hw/misc/esp32_reg.h` and the per-SoC `*_reg.h` files.
  - RTC fields `BT_PD_EN` and `BT_FORCE_*`.
  - The `SYSTEM_BT_LPCK_DIV_INT/FRAC` clock dividers, which only store a value and read it back: `hw/riscv/esp32c3_clk.c` and `hw/xtensa/esp32s3_clk.c`.
- No 802.15.4 model either: the ESP32-H2 and H4 machines only have the MODEM_LPCON stubs (`hw/misc/esp32h2_modem.c:16-38`).

### Host bridging
- **Backends:** only stock QEMU ones. I found no Espressif-specific host interface.
  - **Net:** `-nic`/`-netdev` into `open_eth`. CI configures with `--enable-slirp` (`.github/workflows/scripts/configure-native.sh:17-30`), and `subprojects/slirp.wrap` is pinned to `dd76415fce` with a static `libslirp_libdep`.
  - **Serial:** `serial_hd(i)` → UART `chardev` (`hw/xtensa/esp32.c:610-612,827-829`, `hw/riscv/esp32c3.c:406-407`).
  - **USB-Serial-JTAG:** the C6 version is a TX-only chardev on `serial_hd(UART_COUNT)` (`hw/riscv/esp32c6.c:353`, `hw/misc/esp32c6_jtag.c:46-49,76,91`). The C3 version is a stub that reads 0 (`hw/misc/esp32c3_jtag.c`).
  - **Flash:** `-drive if=mtd` (`hw/xtensa/esp32.c:812-815`, `hw/riscv/esp32c3.c:332-336`).
  - **SD card:** `-drive if=sd` (`hw/xtensa/esp32.c:795-800`).
  - **Display:** `graphic_console_init` (`hw/display/esp_rgb.c:294`).
  - **CAN:** QEMU's CAN bus (`hw/net/can/esp32*_twai.c`).
- **Paths the guest controls:**
  - `open_eth` descriptors and the MII registers.
  - The RGB framebuffer, which is also mapped as an overlap subregion (`hw/xtensa/esp32.c:523-526`).
  - Crypto accelerator DMA, GDMA, SPI, SD/MMC and TWAI frames.
- **Trust framing:** all ESP machines are TCG-only. None is listed among `qemu:docs/system/security.rst:49-62`, so they fall under the non-virtualization use case (`:64-70`). The host-facing exposure is the same as any QEMU NIC, chardev or drive backend the user configures. Nothing in the fork widens it: no raw sockets, no capabilities, no relay, no proxy. I make no vulnerability classification here.
- **Note for the human:** `qemu:hw/net/opencores_eth.c:131-135` reads `regs[idx]` without the bounds check the fork added. The index is the 5-bit RGAD field (`:196,634,645`) and `MII_REG_MAX = 16` (`:64`). This may be worth reviewing against `security.rst` and the security process before anyone discusses it publicly.

### Build and runtime
- **Kconfig:**
  - `RISCV_ESP32C3/C5/C6/C61/H2/H4/P4` default to y and depend on `RISCV32` (`hw/riscv/Kconfig` +111-163).
  - `XTENSA_ESP32/ESP32S3` default to y (`hw/xtensa/Kconfig` +22-48). They select `SSI_M25P80`, `OPENCORES_ETH`, `DWC_SDMMC`, `TMP105` and `ESP_RGB`.
  - Opt-out lines are commented out in `configs/devices/{riscv32,xtensa}-softmmu/default.mak`.
- **Crypto build:** the ESP crypto devices are built only `when: [gcrypt, CONFIG_…]` (`crypto/meson.build` diff). `util_ss` gains `crypto/sha*-internal.c`, `hmac256-internal.c` and `xts.c`.
- **CI configure:** `--target-list=${TARGET} --enable-gcrypt --enable-sdl --enable-pixman --enable-slirp --without-default-features` (`configure-native.sh`).
- **Run command:**

  ```
  qemu-system-riscv32 -nographic -icount 3 -machine esp32c6 -drive file=IMG,if=mtd,format=raw
  ```

  This is from `test_qemu.sh:36-37`. The flash image is made with `esptool merge_bin` from an ESP-IDF build (`:23-30`), so esptool and ESP-IDF are external tools.
- **Runtime blobs:** the only runtime blobs are the mask-ROM images. Without `-bios`, the ESP32 machine loads `esp32-v3-rom.bin` and `esp32-v3-rom-app.bin` through `qemu_find_file(QEMU_FILE_TYPE_BIOS, …)` (`hw/xtensa/esp32.c:895-909`). There is no radio firmware and no PHY calibration blob.
- **qtests:**
  - `tests/qtest/esp/` contains machine, intmatrix, gdma, spi and timg tests, linked into one `esp-qtest` runner.
  - That runner is registered per target as `qtest-<arch>/esp-qtest` in the `esp-qtest` suite (`tests/qtest/esp/meson.build:1-51`) and hooked in through `tests/qtest/meson.build` (`subdir('esp')`).
  - Commit `7ca512d1f1` checks that the machines initialise under `-accel qtest`.
  - None of these tests was run.

### vs esp-emu
| esp-emu docs feature | espressif-qemu |
|---|---|
| In-emulator soft AP, WPA/802.1X, RADIUS relay | absent |
| Station joins the firmware's soft AP, DHCP | absent |
| CSI synthesis/replay | absent |
| BLE HCI interception, virtual controller, `--ble-hci`, VHCI bridge | absent |
| 802.15.4/Thread | absent (MODEM_LPCON clock stub only) |
| user-mode NAT/mDNS/ICMP spoofing (smoltcp) | absent. Stock slirp via `open_eth` (Ethernet, not Wi-Fi) is the nearest equivalent |
| Browser/WASM build, `esp-emu-relay` WebSocket egress | absent |
| WASM "parts", co-sim protobuf | absent. CAN/TWAI, UART chardev and SD exist as stock-QEMU-style devices |

- **Where the "runtime" comes from:** in espressif-qemu, the only runtime pieces are the ROM blobs plus ESP-IDF and esptool on the user's side. The radio and HCI runtime described in the qemu-esp docs belongs to the closed esp-emu (Rust) and has no code in this fork.
- I found nothing in this fork that refers to esp-emu (not checked exhaustively). Whether esp-emu shares anything with it, such as the ROM blobs or the peripheral register maps, is unknown.
- **Stale skill entry:** the "Espressif reference" row in the pyqemu skill (`.agents/skills/pyqemu/SKILL.md`) points at `qemu-esp`. For QEMU code it should point at `espressif-qemu`.

### Reuse vs re-derive
- **E9 (Wi-Fi/BT bridging):** nothing to lift; this fork has no radio code. A Wi-Fi or BT design still has to be re-derived from public specs and QEMU APIs: a netdev, a chardev H4 transport, and possibly a soft AP. The design options in D7/D9 stand as written above.
- **GPL-2.0 pieces that might be upstreamable** (to be confirmed per file):
  - The `opencores_eth.c` changes: MAC address from the CLI, PHYSTS register, read bounds check (`fa4675662e`).
  - The `physmem.c` IOMMU TLB-flush threading fix (`1bfac25add`).
  - `tcg_gen_call8`.
  - The `slirp` static-link and Windows changes.
  - The `strchrnul` probe fix.
- **Espressif-specific SoC models (not candidates as-is):** SoC peripherals (about 360 GPL-2.0-or-later files © Espressif), the Xtensa TIE translator for the ESP32-S3, and the RISC-V `esp_cpu`. Upstreaming them is a separate, large effort.
- **pyqemu relevance:**
  - **Machine-definition reference:** register maps are hand-written `REG32`/`FIELD` C. There is no SVD ingestion. They are useful as a reference for how a MemoryRegion-per-peripheral machine is put together, and the eFuse, flash and ROM boot flow is useful for E-machine definitions.
  - **Multi-instance blocker:**
    - `target/riscv/esp_cpu.c:734-891` calls `riscv_set_csr_ops` on the process-global `csr_ops[]` (`target/riscv/csr.c:39,4992`) from `esp_cpu_realize` and `esp_cpu_init`.
    - `esp_cpu.c:761` patches a static, shared `TCGCPUOps tcg_ops`.

    An ESP RISC-V CPU therefore changes CSR behaviour for every RISC-V CPU in the same process.
  - **Clock-synchronized mode:** the run recipe depends on `-icount 3`, which matters for the later synchronization epic.

### Licence
- **Fork-added C:**
  - 357 files say "GNU General Public License version 2 or (at your option) any later version" (© Espressif). Example: `hw/misc/esp32c6_modem.c:1-9`.
  - About 45 headers and sources carry no licence header at all, including `hw/misc/esp32_aes.c`, `hw/i2c/esp32_i2c.c`, `hw/misc/esp32_ledc.c`, many `include/hw/*/esp32*.h`, `target/xtensa/translate.h` and `translate_tie_esp32s3.c`. Under QEMU's `LICENSE` they default to GPL-2.0-or-later, but the missing header would be a review issue upstream.
- **Third-party code:**
  - `crypto/sha{1,224,256,384,512}-internal.c` and their `*_i.h`: BSD, © Jouni Malinen (wpa_supplicant) (`crypto/sha256-internal.c:1-7`).
  - `crypto/sha512_{224,256}*`: `SPDX-License-Identifier: Unlicense` (LibTomCrypt).
  - `crypto/hmac256-internal.c`: BSD-style, © Olivier Gay (`:1-15`).
  - `target/xtensa/core-esp32*/{core-isa.h,xtensa-modules.inc.c}`: MIT-style, © Tensilica (`core-isa.h:8-14`). This matches upstream's other Xtensa core files.
- **Not found:** no Apache-2.0 files and no proprietary headers in the source.
- **ROM blobs:** Espressif mask-ROM images with no stated licence or source anywhere in the tree. Their redistribution terms are unknown.

### Commands run
- `git -C … log --oneline -5`, `status -sb`, `tag --list`, `remote -v`, `cat VERSION`
- `git merge-base HEAD v9.2.2`, `git describe --tags`, `git rev-list --count v9.2.2..HEAD`
- `git diff --stat|--name-status|--shortstat v9.2.2 HEAD [-- dir]`, and `git diff v9.2.2 HEAD -- <Kconfig, meson, opencores_eth.c, physmem.c, tcg, crypto, slirp.wrap, .gitlab-ci.yml>`
- `git log -1 -- <rom blobs, physmem.c, opencores_eth.c>` and `git log --format=%an` (author counts)
- `rg -il` / `rg -n` for the Wi-Fi and BT terms over `hw net include target docs tests chardev` and over `+` lines of the diff
- `rg` for `open_eth`, `serial_hd`, `chardev`, `drive_get`, `qemu_find_file`, `riscv_set_csr_ops`, `graphic_console_init`
- A header licence scan of the added files (`head -30 | rg`)
- `ls -la pc-bios/esp32*`, `sed -n` reads of the cited ranges, and `cat tests/qtest/esp/meson.build`, `test_qemu.sh`, `configure-native.sh`
- In `qemu:`: `rg` on `hw/net/opencores_eth.c` and `docs/system/security.rst`

No builds, installs or test runs.

### Blocked
- Nothing blocked the analysis.
- **Not run:** no build, `esp-qtest` run or guest boot was attempted, so every behavioural statement above comes from reading the code.
- **Unknown:** where the ROM images came from and their licence, and whether esp-emu shares code or blobs with this fork.
