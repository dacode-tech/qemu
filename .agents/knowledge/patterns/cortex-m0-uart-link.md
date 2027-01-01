# Cortex-M0 instance on a UART link to the STM32MP1-DK2, with a Linux verifier

Store: `qemu:U488` · Epic: E8 · Wave: W73 · Related: `qemu:U410`/D91
(gdb endpoints), D1, D6, D21, D44, D55, D59, D64, D77, D79, D80, D82,
D83, D86, D92, D95 · Base: `2369e731cf` · Date: 2026-12-31.

Status: **signed 2027-01-01, user (qemu:D95): C1-C10 taken as
recommended** (section 9).  Implementation: work order W1-W5 (section
11) as wave qemu:W76, tasks qemu:U506-U510; no code exists yet.
Markers: **O** read in this tree (or in the pinned DK2 DTB of the user
input cache) at note time, with `path:line`; **I** an inference; **Q**
open or unverified; **P** a name or behaviour approved by D95 (renames
at implementation review, as for D91's follow-up).

Goal (user request 2026-12-31): an Arm Cortex-M0 machine running a
simple UART program, connected by a simple UART link to the
STM32MP157C-DK2, so the two instances can be seen interacting; DK2
Linux runs a userspace test program that verifies the exchange.

## When to use

Before implementing any part of the M0 board, its firmware, the UART
link between two pyqemu children, the DK2 second-UART option or the
Linux verifier; before the U410/D91 manual multi-instance gdb demo
(it uses this setup); and before extending D6 `PORT_UART` beyond the
Python stub peers.

## 1. Facts

### 1.1 Cortex-M0 in QEMU and pyqemu

| # | Fact | Where |
|---|---|---|
| O1 | `cortex-m0` is an M-profile CPU model in-tree | `target/arm/tcg/cpu-v7m.c:325` |
| O2 | The only in-tree M0 board is `microbit`: an `nrf51-soc` (armv7m container with `cortex-m0`, 32 NVIC IRQs) plus a TWI stub; `serial_hd(0)` is the SoC's `serial0` (alias of the UART's `chardev`); firmware via `armv7m_load_kernel` into the 256 KiB flash at 0 | `hw/arm/microbit.c:34-61`, `hw/arm/nrf51_soc.c:184-194` |
| O3 | The nRF51 SoC owns its clock: it sets its own 16 MHz `sysclk` and refuses a board-wired one; its peripherals live in the SoC `container`, with the board `memory` link as the background region | `hw/arm/nrf51_soc.c:70-79`, `:94-108`, `:186` |
| O4 | nRF51 UART (`nrf51_soc.uart`): UART at 0x40002000, IRQ 2 (`BASE_TO_IRQ`); registers STARTRX 0x000, STARTTX 0x008, RXDRDY 0x108, TXDRDY 0x11C, INTENSET 0x304, ENABLE 0x500 (4 = on), RXD 0x518, TXD 0x51C | `include/hw/char/nrf51_uart.h:25-54`, `include/hw/arm/nrf51.h:28`, `hw/arm/nrf51_soc.c:32`, `:105-108` |
| O5 | nRF51 UART semantics: a TXD write is **dropped** while a byte is pending or before STARTTX, so firmware must wait for TXDRDY; RX has a 6-byte FIFO and `can_receive` returns 0 until STARTRX, so the chardev back-pressures instead of losing bytes; a read of RXD with more bytes queued sets RXDRDY (and the IRQ) again at once | `hw/char/nrf51_uart.c:50-60`, `:122-127`, `:239-244`, `include/hw/char/nrf51_uart.h:19` |
| O6 | Existing tests: the qtest drives the UART over a socket (`tests/qtest/microbit-test.c:74-110`); the functional test boots a downloaded MicroPython hex (`tests/functional/arm/test_microbit.py:15-27`) | as cited |
| O7 | `armv7m` needs its `memory` link and a connected `cpuclk` at realize | `hw/arm/armv7m.c:288-295` |
| O8 | pyqemu cannot build an M-profile CPU today: a bare `add_cpu` of a Cortex-M fails realize ("This board cannot be used with Cortex-M CPUs"), tested as such | `target/arm/cpu.c:1880-1882`, `pyqemu/construct.py:297-301`, `tests/pyqemu/test_construct.py:2395-2399` |
| O9 | pyqemu IR already has the pieces an `armv7m` node needs: generic QOM nodes (`armv7m_nvic` appears in an IR test), typed link properties (D66 `LinkRef`), and clock inputs (D80/U443 `uart_k`, U454 `ClockRef`) | `tests/pyqemu/test_ir.py:147`, `.agents/decisions.md:1446`, `pyqemu/machines/stm32mp157.py:692-699` |
| O10 | Firmware assembled in the build without a cross gcc: the DK2 ROM stub is `llvm-mc` + `llvm-objcopy`, built only when both are found | `pyqemu/machines/meson.build:15-35` |

No Arm gcc is installed on this host; `clang` (with the `arm`/`thumb`
backends), `ld.lld`, `llvm-mc` and `llvm-objcopy` are (**O**, `which`
and `clang --print-targets`, 2026-12-31).

### 1.2 DK2 UARTs (pinned `stm32mp157c-dk2.dtb`, catalogue member at `pyqemu/machines/catalogue.toml:125-130`)

| DT node | SoC name | alias | status | notes |
|---|---|---|---|---|
| `serial@40010000` | UART4 | serial0, `stdout-path` | okay | the console (ttySTM0); EXTI 30; DECPROT 32; no `dmas` |
| `serial@4000f000` | USART3 | serial1 | disabled | `uart-has-rtscts`, `dma-names` |
| `serial@40018000` | UART7 | serial2 | disabled | **no `dma-names`**; EXTI 32; clock `rcc` UART7_K; DECPROT 40 (`access-controllers <etzpc 40>`); pinctrl `uart7-2`: PE8 AF7 (TX), PE7 AF7 pull-up (RX) |
| `serial@4000e000` | USART2 | serial3 | okay | owns the `brcm,bcm43438-bt` serdev child (Bluetooth), not a tty |
| `serial@40011000`, `@40019000`, `@44003000`, `@5c000000` | UART5, UART8, USART6, USART1 | none | disabled | — |

(**O**: decoded from the cached DTB, sha256 `b46c35a8...` at
`$XDG_STATE_HOME`-default `~/.local/state/qemu/inputs/sha256/...`;
pinmux 0x4808 = PE8 AF7, 0x4708 = PE7 AF7.)  That UART7 is the DK2
Arduino D0/D1 connector is **I** (pins only; the board schematic was
not checked).

| # | Fact | Where |
|---|---|---|
| O11 | The SoC takes a `uarts` map (SVD name -> chardev id); every named U(S)ART becomes the C `stm32mp1-usart` in place of its SVD stub, the others stay stubs; the DK2 board names only `USART4` (= UART4) as the console | `pyqemu/machines/stm32mp157.py:131-146`, `:1114-1117`, `:1174`, `:1261`; `pyqemu/machines/stm32mp157c_dk2.py:182-187`, `:292` |
| O12 | DECPROT 40 is UART7, SVD block `USART7` | `pyqemu/machines/stm32mp15_etzpc.py:96`, `:113` |
| O13 | `stm32mp1-usart` RX: `can_receive` reports FIFO space, but bytes received while `UE`/`RE` are clear are **dropped** (traced); TX goes straight to the chardev | `hw/char/stm32l4x5_usart.c:812-833`, `:881` |
| O14 | The console is D80 option A: `add_chardev(name, kind)` with kind `file`, `pty` or `socket`; the socket kind is a server only, "socket clients ... are not supported"; output with no client attached is dropped | `pyqemu/board.py:4158-4200`, `.agents/knowledge/patterns/high-level-api.md:505-563`, `:548` |
| O15 | The Linux stage of the opt-in OpenSTLinux test boots from a typed U-Boot command (`load mmc 0:8` kernel and DTB, `bootm`), avoiding the resize-initrd hang (debt `qemu:U502`); it logs in on the UART4 socket console and types a checked-in shell snippet whose markers are split so the echo cannot match | `tests/pyqemu/stm32mp1_eth_mock.py:306-311`, `tests/pyqemu/test_stm32mp1_ostl_boot.py:63-80`, `tests/pyqemu/data/stm32mp1_eth_guest.sh:1-12`, `.agents/knowledge/patterns/stm32mp1-ethernet.md:861-912` |
| O16 | Observed Linux login on that stage: about 880-900 s host time under load (`-icount shift=4`, `sleep=off` and `sleep=on` both passed) | `.agents/knowledge/patterns/stm32mp1-ethernet.md:867-877` |

### 1.3 Link (D6)

| # | Fact | Where |
|---|---|---|
| O17 | `PORT_UART = 5` (capability `port.stream`) in the normative schema; a byte stream port, STREAM_DATA either way, no response | `pyqemu/link/link.proto:99`, `.agents/knowledge/patterns/interconnect-protocol.md:251` |
| O18 | `PeerLink.stream_send` splits a UART stream into `MAX_STREAM_CHUNK` events, all with one stamp; the Python peer API knows the `uart` kind | `pyqemu/link/peer.py:112`, `:679-706` |
| O19 | Section 8: a stock child "can map a serial chardev byte stream to a `uart` port"; a stock chardev has no virtual timestamp, so such a port is advisory only (that sentence is itself an I) | `.agents/knowledge/patterns/interconnect-protocol.md:376-380` |
| O20 | No QEMU-side UART endpoint exists: a Python peripheral's link ports are `mmio`/`irq`/`gpio` only (stream ports are a D44 follow-up); the C link endpoints are the E3 netdev and `can-host-pyqemu-link` | `pyqemu/peripheral.py:269`, `.agents/knowledge/patterns/interconnect-protocol.md:1896-1902`, `net/pyqemu-link.c`, `net/can/can_pyqemu_link.c:1-30` |
| O21 | Failure model: advisory link DOWN detaches the port and the run continues; lockstep DOWN is fatal; reconnect is a new session with no replay | `.agents/knowledge/patterns/interconnect-protocol.md:501-517` |
| O22 | `can-host-pyqemu-link` is a user-creatable QOM object (no QAPI union change) because a CAN host attaches to a bus; a UART frontend takes a `chardev`, so a C UART endpoint would have to be a new chardev backend, i.e. a QAPI `ChardevBackend` arm like the E3 netdev's D51 arm (I from the frontend shape) | `net/can/can_pyqemu_link.c:5-16`, `.agents/decisions.md:1033` |
| O23 | Coordinator relay limits: per target `max_relay=1024` requests and `max_queue_bytes=4 MiB`; past either a request gets `ERR_BUSY` and an **event is dropped** (`stats['dropped']` of the source, `stats['backpressure']` of the target); no flow control reaches the sender | `.agents/knowledge/patterns/interconnect-protocol.md:873-887` |
| O24 | Pinned SVD: `USART7` interrupt 82, `USART4` 52; `uart_node` takes the GIC SPI from the SVD interrupt of the block's own name | cached `STM32MP157x.svd` (catalogue `stm32mp157-svd`), `pyqemu/machines/stm32mp157.py:1593-1600` |
| O25 | `EXTI_HWCFGR3` is left at the SVD reset 0x0001FFFF (events 32-48 configurable); only bank 3 (`EXTI_HWCFGR4` 0x212) is overridden; bank 2 is debt `qemu:U503` because it changes the USB/IWDG probes; IWDG event 46 already fails `-EINVAL` | `pyqemu/machines/stm32mp157.py:1829-1852`, `.agents/knowledge/patterns/stm32mp1-ethernet.md:855-859` |

## 2. Shape of the demo

```
 pyqemu child "m0"                 parent (target script, D82)              pyqemu child "dk2"
 armv7m cortex-m0                  Coordinator  (D6 star, advisory)         2x A7, OpenSTLinux
 nRF51 UART 0x40002000 ── chardev ─ bridge m0-uart ═ uart ═ bridge dk2-uart7 ─ chardev ── UART7 0x40018000 (ttySTM2)
 firmware: line echo/transform      (counters, log, fault injection)         UART4 console ── test login + verifier
 gdb= (D91, optional)                                                         gdb= (D91, optional)
```

Two `Machine.spawn` children (D1, D82), both `arm`, one coordinator in
the target script.  The DK2 console stays on UART4 for login and the
test harness; the M0 link uses a second DK2 UART so console traffic and
link traffic never mix.

## 3. M0 machine/board (choice C1)

| Option | What | Pros | Cons |
|---|---|---|---|
| **M-A** stock `microbit` child | `qemu-system-arm -M microbit -kernel fw.bin -chardev socket,...,id=s0 -serial chardev:s0`, launched by the script like the U328 guest-less uplink child (`pyqemu/link/uplink.py:12`, `:165`) | zero new machine code; upstream-maintained board and UART | not a pyqemu machine: no `Machine.spawn`, no Python peripherals, no `add_chardev`/`chardevs()`, no vclock (never lockstep); gdb only via raw `-gdb` (D91 refuses raw pass-through in pyqemu, so the script would manage it itself) |
| **M-B** pyqemu board embedding the whole `nrf51-soc` | one QOM node `nrf51-soc` with `memory` -> system memory and `serial0` -> a pyqemu chardev | reuses SoC + UART + timers + GPIO as microbit does | the SoC's flash/peripherals are in its private `container` (O3), so `Machine.load` into the system view would miss the flash: needs a load target on the SoC container (Q); its CPU is created inside the SoC, so pyqemu's CPU wrappers do not see it (Q) |
| **M-C** minimal pyqemu M0 SoC/board (P) | Python IR: an `armv7m` node (`cpu-type cortex-m0-arm-cpu`, `num-irq 32`, `memory` -> system, `cpuclk` from a fixed 16 MHz source), flash (ROM, 256 KiB at 0) and SRAM (16 KiB at 0x20000000) in system memory, one `nrf51_soc.uart` at 0x40002000 with its IRQ on NVIC input 2, its `chardev` from `add_chardev` | a real pyqemu machine: spawn, link, `gdb=`, sync, Python peripherals; firmware loads through the existing `'system'` `MemoryTarget` (D68/D79); register-compatible with microbit, so the same binary also runs on M-A | needs pyqemu support for an `armv7m` node: the memory link and `cpuclk` (O7, O9), IRQ wiring into the NVIC inputs, M-profile reset reading the vector table from a reset-reloaded ROM blob (I: `arm_cpu_reset` uses `rom_ptr` for the M-profile vector fetch), and pyqemu's view of the CPU created inside `armv7m` (Q: CPU wrappers, `cpus=` validation, ready report, vclock) |

Recommendation: **M-C**, laid out per D79 as one small module
`pyqemu/machines/cortex_m0_demo.py` (P name; SoC and board in one file
because the SoC has one board) with `soc_ir`/`machine_ir`/`construct`/
`build` like the DK2.  It is the only option where both ends are
pyqemu machines, which is what "see how the two instances interact"
needs (spawn, link status, gdb, later lockstep).  M-A stays as a
zero-code cross-check that the firmware is correct (run the same
`fw.bin` on stock `microbit`).  No SVD is needed for the M0: the only
modelled peripheral is the C UART; unmapped accesses fault as on any
pyqemu board (a later nRF51 SVD would be a D22 catalogue entry).

Not chosen: the DK2's own Cortex-M4 (G9, D59) with IPCC/RPMsg.  It is a
different feature (the same SoC, shared memory M1/M2, D60) and is not a
"simple UART" link.

## 4. M0 UART peripheral and example firmware (choices C2, C3)

**UART (C2).**  Options: the in-tree nRF51 UART (**recommended**:
already flow-controlled (O5), interrupt line, qtest coverage,
microbit-compatible); PL011 (also in-tree, but then the firmware is not
portable to M-A); a Python peripheral UART with a `uart` link port
(needs the D44 stream-port follow-up, O20; attractive later because a
pyqemu child could stamp bytes with its virtual clock).

**Firmware (C3).**  P: `pyqemu/machines/cortex_m0_uart_demo.S`,
original code, GPL-2.0-or-later, Thumb-1 (ARMv6-M), assembled exactly
like the ROM stub (O10): `llvm-mc -triple=thumbv6m-none-eabi
-mcpu=cortex-m0 -filetype=obj`, then `llvm-objcopy -O binary`, a
`custom_target` built by default only when both tools are found, alias
`pyqemu-m0-uart-demo`, output `<build>/pyqemu/machines/
cortex_m0_uart_demo.bin`.  No new dependency.  Alternatives: freestanding
C with `clang --target=thumbv6m-none-eabi` + `ld.lld` and a linker
script (readable, but a first C-firmware build rule in the tree);
MicroPython (an external downloaded asset, O6; the protocol would live
in Python on a 16 KiB RAM part; not recommended).

Behaviour (P, the wire protocol the verifier checks):

- Vector table at 0: initial SP = top of SRAM, reset handler, the UART
  IRQ handler at vector 16+2; other vectors to a fault loop that prints
  `M0 FAULT` once.
- Reset: ENABLE = 4, STARTTX = 1, STARTRX = 1, INTENSET = RXDRDY,
  NVIC enable IRQ 2; print `M0 READY v1\n` (lost if DK2 UART7 is not
  yet enabled, O13; harmless: the verifier asks again).
- Main loop: sleep while the RX ring is empty (keeps the M0 child off
  a host core during the ~15 min DK2 boot, O16), without a lost wakeup:
  `cpsid i`; if the ring is still empty, `wfi` (a pending IRQ wakes
  `wfi` even with PRIMASK set); `cpsie i` (the IRQ is taken here); then
  re-check.  A plain "check, then `wfi`" can sleep through an IRQ that
  arrived between the two.
- IRQ handler: loop { write 0 to RXDRDY; read RXD into the ring } while
  RXDRDY reads 1.  Clear first, then read: the model sets RXDRDY again
  on an RXD read that leaves bytes queued (O5), so "read, then clear"
  would clear that new event and strand the rest of the FIFO until the
  next byte arrives.  On a full ring the handler stops reading (the
  FIFO, then the chardev, back-pressure) and the main loop re-runs it
  after it drains the ring.
- Line protocol, `\n`-terminated, at most 64 bytes, CR ignored:
  - `HELLO` -> `M0 READY v1\n`
  - `PING <token>` -> `PONG <TOKEN> <n>\n`: the token upper-cased and
    the M0's decimal count of PINGs since reset, so the reply proves it
    was computed on the M0 (not a local echo or a loopback);
  - `SUM <len>` followed by `<len>` raw bytes -> `SUM <len> <sum16>\n`
    (16-bit byte sum): a bulk transfer that overruns both the 6-byte
    nRF51 FIFO and the 16-byte DK2 FIFO and therefore exercises the
    per-hop UART FIFO paths (each UART's `can_receive` against its
    chardev); it does not prove relay-level flow control, which L-B
    does not have (section 5);
  - `STAT` -> `STAT rx=<bytes> lines=<n> err=<n>\n`;
  - anything else -> `ERR\n`.
- TX is polled: clear TXDRDY, write TXD, wait for TXDRDY (O5).
- Size (I): well under 1 KiB of Thumb-1; ARMv6-M has no divide, so the
  decimal count uses a subtract loop, no library call.

## 5. Link transport (choice C4)

| Option | Data path | Time semantics | Code and interface cost |
|---|---|---|---|
| **L-A** direct chardev | M0 chardev <-> DK2 chardev over one host socket, no coordinator | none (host order) | `add_chardev` has servers only (O14): either a socket **client** kind (a public `add_chardev` change, P) or a ~30-line socket pump in the test script between two servers (no public change) |
| **L-B** coordinator UART bridge (1Q adapter, section 8) | each child keeps an existing socket-server chardev; in the parent, one bridge peer per child connects to it and speaks D6 with one `uart` port; `Coordinator.connect('m0-uart', 'uart', 'dk2-uart7', 'uart')` relays STREAM_DATA.  The bridge peer ids (P) differ from the children's own peer ids (`m0`, `dk2` when they also attach with `link=`, `pyqemu-gdb.md:210-213`), else the second HELLO is REFUSE `ERR_BUSY` | advisory only, like E3 (D55): no `time.lockstep`, a stock chardev has no virtual clock (O19); stamps are the bridge's clock, so lateness counters are meaningless and not reported | new Python adapter (P: `pyqemu.link.serial.ChardevUartBridge`, provisional and not exported, like `SimBridge`), no C, no QAPI, no schema change |
| **L-C** C chardev backend on the link | a fork chardev `x-pyqemu-link` speaking D6 over an inner fd/socket chardev, one `uart` port, `QEMU_CLOCK_VIRTUAL` stamps, behind `CONFIG_PYQEMU_LINK` | real guest stamps; could later take part in lockstep (UART bytes applied at grant boundaries) | a QAPI `ChardevBackend` arm (O22), a public interface change like D51; reuses the E3/CAN session engine and codec (D52) |
| L-D Python peripheral UART on the M0 | M0 UART is a Python peripheral with a `uart` link port | M0 side vclock-stamped | D44 stream-port extension (public API); the DK2 side still needs L-B or L-C |

Common semantics for every option:

- A byte stream, no framing.  Back-pressure works **hop by hop
  only**.  Each UART model back-pressures its own chardev through
  `can_receive` (O5, O13), and a socket carries that to whoever writes
  into it.  Exception: the DK2 UART7 drops bytes while Linux has it
  closed (UE/RE clear, O13).  With L-A that is the whole path (one
  socket between the two chardevs), so it loses nothing beyond the
  UE/RE drop.
- With L-B the path has three hops: child chardev -> bridge (socket),
  bridge -> coordinator -> bridge (D6), bridge -> child chardev
  (socket).  D6 STREAM_DATA is a fire-and-forget event with no credit
  or window scheme, and the coordinator drops an event once the
  target's queue exceeds `max_queue_bytes` (default 4 MiB), counting
  it in the source's `stats['dropped']` and the target's
  `stats['backpressure']` (O23).  The sending bridge cannot see whether
  the far bridge's socket is accepting writes.  Rule (P): the receiving
  bridge keeps a bounded write buffer toward its chardev (64 KiB per
  direction) and writes no faster than the socket accepts.  On
  overflow it **drops and counts** (`dropped_overflow`), never blocks
  its reader thread, and does not go DOWN.  A UART is a lossy wire to
  the guests, and DOWN would also cut the other direction.  The
  verifier's byte totals (section 7) make any drop visible.  At the
  demo's rates (a few KiB per run against 4 MiB and 64 KiB bounds) no
  drop is expected (I); T4 forces one.  End-to-end flow control would
  need a D6 credit scheme: a wire change, out of scope.
- Ordering is per direction only; the two directions are independent.
- Failure and teardown follow section 10 of the protocol note (O21): a
  child exit or chardev EOF takes that bridge session DOWN; in advisory
  mode the partner port is detached and gets the D57 partner RESET; the
  run continues and the verifier times out and fails.  A reconnect is a
  new session with no replay.  `Machine.close`/script exit closes the
  bridges before the children (no orphan socket, no orphan child).
- Security: the socket chardevs are unauthenticated (O14).  Use Unix
  sockets in a 0700 run directory (the D91 GD5 rule) and TCP only on
  loopback, so each L-B bridge runs **on the host of the child it
  serves**.  Only the bridge-to-coordinator hop may cross hosts, over
  the U38 transports (TCP/mutual TLS, tokens).  For L-A and L-B, which
  run TCG children and add no code to QEMU, nothing here is in the
  `docs/system/security.rst` boundary.  L-C adds a C chardev backend
  to the QEMU binary: like E3 (D56) it needs a default-off build gate,
  and its security framing is part of its own decision (no
  vulnerability is classified here).

Recommendation: **L-B first**, because it is what the user's D6
`PORT_UART` was designed for, it needs no C or QAPI change, the
coordinator becomes the observation point (byte counters per direction,
an optional byte log, `pyqemu.link.faults` for drop/delay tests).  A
remote child also works if its bridge runs on the child's host and only
the D6 hop crosses the network (U38 TCP/TLS); the raw chardev socket
never leaves its host.
Keep **L-A's pump** (test-local, no public API) as the debugging
fallback that removes the coordinator from the path.  **L-C** is the
stage for timestamped/lockstep UART and needs its own decision (QAPI
arm, D51-D56 analogues); it should not block the demo.

## 6. DK2 UART (choice C5) and how Linux reaches it

| Option | Linux device | Pros | Cons |
|---|---|---|---|
| **UART7** (serial2) | `/dev/ttySTM2` | free, PIO only (no `dma-names`), same `st,stm32h7-uart` path and D83 FIFO/interrupt model as the working console; Arduino D0/D1 on the real board (I) | disabled in the pinned DTB: must be enabled at boot (C6) |
| UART4 console | `/dev/ttySTM0` | already wired (D80) | shared with kernel log, getty and the test's login: the M0 would see and answer console traffic; rejected |
| USART2 (serial3) | none | enabled | bound to the Bluetooth serdev; needs DT surgery; rejected |
| USART3 (serial1) | `/dev/ttySTM1` | aliased | disabled, RTS/CTS and DMA requested; no DMA model (high-level-api.md:560), probe path differs |

Recommendation: **UART7**.  pyqemu side (P): the DK2 board gains a
second UART option beside `console=`, e.g. `construct(m, uarts={'UART7':
{'kind': 'socket', 'path': ...}})` (a mapping of firmware UART name to
an `add_chardev` mapping, the same shape as `console=`); it maps to the
SoC's existing `uarts` (O11) with `USART7`, a UARTx instance
(`usart=False`, D83).  `build(uarts=...)` carries it over spawn JSON and
`SpawnedMachine.chardevs()` reports it.

Enabling the node (choice C6):

- **U-a (recommended):** in the typed U-Boot boot command (O15), after
  `load ... ${fdt_addr_r}` and before `bootm`: `fdt addr
  ${fdt_addr_r}; fdt resize; fdt set /soc/bus@5c007000/serial@40018000
  status okay`.  No image is modified.  Q: the pinned U-Boot's `fdt`
  command is assumed present (first check in W2).
- U-b: direct boot (D69/D78) with a DTB patched by `pyqemu.dts`: fast,
  but the pinned DTB uses SCMI clocks from OP-TEE (`/firmware/scmi`),
  which a direct boot does not run (Q: not tried).
- U-c: rewrite the DTB inside the card's bootfs: needs an ext4 writer;
  D86's image API is block level.  Rejected.

Open model checks (Q, first steps of W2, each visible in the boot log):
OP-TEE must leave DECPROT 40 non-secure or the ETZPC gate refuses
Linux's UART7 accesses (O12); Linux's RCC driver must report a
non-zero `uart7_k` rate (it does for UART4, same RCC stub path, I).
The model side of the interrupt is fixed: the pinned SVD gives
`USART7` interrupt 82 (`USART4` 52) and `uart_node` wires that GIC SPI
directly (O24).  The open part is Linux's: whether its EXTI irq domain
treats event 32 as a direct event (section 6.1, choice C10).  Expected
dmesg at probe: `40018000.serial: ttySTM2 at MMIO 0x40018000 (irq =
..., base_baud = ...) is a stm32-usart`.  The probe line is **not**
enough: the interrupt is requested when the port is opened, so the
check is a successful `open` by the verifier (or `stty -F
/dev/ttySTM2`) with no `-EINVAL` and the IRQ listed in
`/proc/interrupts`.

### 6.1 EXTI event 32 (choice C10)

UART7's DT interrupt is `<&exti 32 IRQ_TYPE_LEVEL_HIGH>` (section 1.2).
Linux's `irq-stm32mp-exti` picks the direct or the configurable chip of
an event from the bank's TRG bits (`EXTI_HWCFGR3` for events 32-63).
The model leaves `EXTI_HWCFGR3` at the SVD reset 0x0001FFFF (O25), so
events 32-48 read as configurable.  For a configurable event a
level-high `set_type` fails `-EINVAL`.  That is the observed IWDG
failure (`request_irq(49)` -EINVAL, event 46) and the E3 event-70
failure fixed for bank 3 by D92/U493.  Expected effect (I): UART7
probes and prints `ttySTM2`, then the first `open` fails (`-EINVAL`
from `request_irq`).  Tracked as debt `qemu:U503` (with the silicon
value, unknown).

| Option | What | Side effects |
|---|---|---|
| **X-a** bit 0 only | `EXTI_HWCFGR3` reset with bit 0 clear (0x0001FFFE): event 32 direct, the rest unchanged | UART7 works; IWDG/USB keep today's behaviour; a one-event override with no silicon value |
| X-b full v5.10 table | bank 2 as Linux v5.10 `stm32mp1_desc_irq` implies (no configurable event in 32-63) | also fixes IWDG event 46 and USB events 43/44: IWDG then probes and **starts its watchdog** (needs an IWDG model or a stub that never fires) and the USB probes change: a wider change that belongs to `qemu:U503` |
| X-c accept | no override; T6 stops at `open` | UART7 unusable under Linux; only T5 (bare-metal, polled) can pass |

Recommendation: **X-a** inside W2, recorded against `qemu:U503` with
the same provenance style as the bank-3 override (`_exti_overrides`).
X-b stays U503's decision.

## 7. Linux verifier (choice C7) and pass condition

P: `tests/pyqemu/data/m0uart_check.c`, original, GPL-2.0-or-later, a
static ARM EABI ELF with **no libc**: its own raw-syscall stubs
(`openat`, `ioctl` TCGETS/TCSETS for raw 115200 8N1 without echo,
`ioctl` TCFLSH, `write`, `read`, `poll`, `clock_gettime`,
`exit_group`), built with `clang --target=armv7a-linux-gnueabihf
-mcpu=cortex-a7 -static -nostdlib -ffreestanding -fno-builtin` and
`ld.lld` into a few KiB, as an optional build target like the ROM stub.
`-mcpu=cortex-a7` gives the hardware `udiv`/`sdiv` the decimal printing
needs. Without it (plain ARMv7-A) clang emits `__aeabi_uidiv`, which
`-nostdlib` leaves unresolved; the alternative is a divide routine in the
program.  The program also defines `memcpy` and `memset`, which clang
may emit for struct copies and zeroing even with `-fno-builtin`.  No
kernel `nolibc` headers are copied (an external tree; not needed).

Alternatives: a `python3` script (the OpenSTLinux rootfs has python3,
O15; zero build, but not a static program and slower to start); a
static binary from a cross gcc + libc (a new toolchain dependency).

Delivery into the guest: **base64 over the UART4 console** after login
(`base64 -d > /tmp/m0uart-check <<'EOF'` ... `EOF`, then `sha256sum`
checked against the host value, `chmod +x`); fallback `python3 -c`
decoding if `base64` is missing (Q).  Writing it into the card image is
not possible without an ext4 writer (C6 U-c).

Program (`m0uart-check [-d /dev/ttySTM2] [-n 32] [-b 1024] [-t ms]`):

1. open the tty (this is where the IRQ is requested, section 6.1), set
   raw mode, flush both queues, print `M0UART-OPEN` (the host's counter
   snapshot point, below);
2. send `HELLO` until `M0 READY v1` arrives (up to 5 tries; this also
   absorbs the boot-time banner loss of section 4);
3. `n` times: `PING <random token>` and expect exactly `PONG
   <TOKEN> <k>` with `k` incrementing by one per PING;
4. `SUM b` plus `b` pseudo-random bytes; expect the matching sum;
5. `STAT`, print it;
6. print `M0UART-PASS pings=<n> bulk=<b> tx=<bytes> rx=<bytes>
   ms=<elapsed>` (`tx`/`rx`: every byte written to and read from the tty
   after step 1, HELLO retries included) and exit 0, or
   `M0UART-FAIL <step> <detail>` and exit 1 on the first mismatch or
   timeout.

Markers are assembled at run time from parts so the console echo of the
typed command can never match (the eth snippet rule, O15).

**Pass condition:** `M0UART-PASS` on the DK2 console, exit status 0,
no bridge `dropped_overflow`/coordinator `dropped`, and the byte totals
agree over the window **after the tty is open**: the host snapshots the
bridge counters when the verifier prints its start marker (after step
1), and at the end checks DK2 -> M0 bridge bytes since then equal the
verifier's `tx=`, and M0 -> DK2 bytes since then equal its `rx=`.
Bytes before the open (the boot banner, which UART7 drops while UE/RE
are clear, O13) are outside the window and invisible to the verifier,
so they are not compared.  Timeouts: per reply
2 s guest time by default.  Under `-icount shift=4,sleep=off` an idle
guest's time can run ahead of host-delivered bytes (the Q10 risk,
`stm32mp1-ethernet.md:417-427`), so the Linux stage runs with
`sleep=on` (it passed the eth stage, O16) or a larger `-t`; this is
part of C8.

## 8. Test and verification plan (choice C8)

Every run has an explicit bound and stops at the first marker or error
(`_common.md` rules).  The full Linux boot is never run under a
sanitizer (`stm32mp1-bringup.md`).

| Id | Test | Proves | Bound | Needs |
|---|---|---|---|---|
| T1 | firmware build check: llvm-mc/objcopy target, size, vector table words | the image is well formed | seconds | llvm tools (skip 77 otherwise) |
| T2 | `tests/pyqemu/test_m0_uart.py`: spawn the M0 board, connect to its socket chardev, run the protocol from Python (HELLO, PINGs, SUM 1024, STAT, an unknown line) | board, NVIC IRQ, firmware, back-pressure | < 30 s | built extension |
| T3 | same firmware on stock `-M microbit` (manual or a functional test) | firmware is board-independent (C1 cross-check) | < 30 s | `qemu-system-arm` |
| T4 | bridge unit test (no QEMU): two fake socket servers, two bridges, coordinator; chunking; a stalled receiving socket fills the bridge buffer, then `dropped_overflow` counts, the session stays up and the reverse direction still flows; a small `max_queue_bytes` shows the coordinator's drop counters; DOWN on EOF, partner RESET, distinct bridge peer ids beside children with `link=`; fault injection (drop -> verifier-visible byte mismatch) | L-B semantics, overflow rule and teardown | < 10 s | protobuf runtime (skip 77, as `pyqemu-link`) |
| T5 | M0 child <-> DK2 child **without Linux**: DK2 direct boot of a tiny A7 blob that polls UART7 (FIFOEN=0) and runs the protocol, printing `T5-PASS` on UART4 | the whole two-instance path in CI time | < 90 s | pinned or synthetic STM32MP157 SVD (skip 77 otherwise) |
| T6 | opt-in Linux stage: `PYQEMU_OSTL_TEST=1 PYQEMU_M0UART_TEST=1`, `test_stm32mp1_ostl_boot.py --m0uart-stage` (P): U-a boot command, login, `ttySTM2` probe line, verifier upload, run, `M0UART-PASS` | the user's acceptance: M0 firmware and DK2 Linux exchange bytes over the link | `--wait` about 1500 s host, stop on login failure or on no console progress for 300 s | pinned OpenSTLinux members, ROM stub |
| T7 | manual: `python -m pyqemu` target script (D82) with `--gdb unix` (D91): break in the M0 TX loop, step, continue; the verifier waits and then passes | U410/D91 cross-board demo | interactive | `gdb-multiarch` |

Evidence for the store: the commands, `meson test` names and the T6
console log path (`/tmp/opencode/u488-*.log`) with the `M0UART-PASS`
line and the bridge counters.

## 9. Choices for user sign-off

| Id | Question | Options | Recommendation |
|---|---|---|---|
| C1 | M0 machine/board | M-A stock microbit; M-B pyqemu board with `nrf51-soc`; M-C minimal pyqemu M0 SoC | **M-C**, M-A as firmware cross-check |
| C2 | M0 UART | nRF51 UART; PL011; Python peripheral UART with `uart` port | **nRF51 UART** |
| C3 | M0 firmware | Thumb-1 `.S` via llvm-mc; freestanding C via clang/ld.lld; MicroPython | **`.S` via llvm-mc**, protocol of section 4 |
| C4 | Link transport | L-A direct (client chardev kind or test pump); L-B coordinator UART bridge; L-C C chardev `x-pyqemu-link` (QAPI); L-D Python UART port | **L-B now**, L-A pump as fallback, L-C as a later separate decision |
| C5 | DK2 UART | UART7; UART4 console; USART2; USART3 | **UART7** (`/dev/ttySTM2`) |
| C6 | Enabling UART7 | U-a U-Boot `fdt set`; U-b direct-boot DTB patch; U-c bootfs rewrite | **U-a** (needs C10) |
| C7 | Linux program and delivery | no-libc static C via clang/ld.lld; python3 script; cross gcc+libc | **no-libc static C**, base64 over the console |
| C8 | Tests and timebase | T1-T7 as above; the Linux stage at `sleep=on` or larger timeouts | **T1, T2, T4, T5 in the pyqemu suite; T6 opt-in at `sleep=on`; T3/T7 manual** |
| C9 | New public names (P) | `pyqemu.machines.cortex_m0_demo` (`build`/`construct`), DK2 `uarts=` on `construct`/`build`, IR support for an `armv7m` node, `pyqemu.link.serial.ChardevUartBridge` (provisional, not exported), `--m0uart-stage`/`PYQEMU_M0UART_TEST` | approve or rename at implementation review, as for D91's follow-up |
| C10 | EXTI event 32 for UART7 (section 6.1, `qemu:U503`) | X-a `EXTI_HWCFGR3` bit 0 only; X-b full v5.10 bank-2 table (IWDG starts, USB probes change); X-c accept the failure | **X-a** |

**Signed 2027-01-01 (qemu:D95, user): C1-C10 taken as recommended
above.**  The work order is section 11: W1 (U506), W2 (U507), W3
(U508), W4 (U509), W5 (U510), wave qemu:W76.  The approved public
names (C9) are `pyqemu.machines.cortex_m0_demo` (`build`/`construct`),
the DK2 `uarts=` option on `construct`/`build`, the `armv7m` IR
support, `pyqemu.link.serial.ChardevUartBridge` (provisional, not
exported), and `--m0uart-stage`/`PYQEMU_M0UART_TEST`; renames at
implementation review as for D91's follow-up.  C10 is X-a
(`EXTI_HWCFGR3` bit 0 cleared, reset 0x0001FFFE), recorded against
`qemu:U503`; X-b stays U503's decision.

## 10. Relation to other work (no signed decision is reopened)

- **D1/D82:** two `Machine.spawn` children and a coordinator in a
  target script run by `python -m pyqemu`; no new process semantics.
- **D6/D21/D44:** uses the reserved `PORT_UART` as signed; L-B is the
  section 8 stock-chardev adapter; L-C/L-D are new decisions if chosen.
- **D55/D47 item 2:** the UART link is advisory, like E3; lockstep with
  a UART is not promised here.
- **D80/D83:** the second UART reuses the console primitive (same
  `add_chardev` kinds, same `stm32mp1-usart` subtype); a terminal UI
  for it is the same open D80 follow-up.
- **D59/D60:** the DK2's own M4 (G9) and the cross-instance memory model
  are unrelated; this M0 is a separate board.
- **U410/D91:** each child gets its own `gdb=` endpoint; GD7 (no
  cross-instance stop) holds, so stopping the M0 only delays the
  verifier, which T7 shows; the worked example in
  `pyqemu-gdb.md:207-240` names this demo as its end-to-end target.
- **D86/D92:** the Linux stage reuses the U493 typed-boot path and its
  login helper; the resize hang (`qemu:U502`) is avoided the same way.

## 11. Work order after sign-off (P)

1. **W1 M0 board** (C1-C3): IR `armv7m` support (memory link, `cpuclk`,
   NVIC inputs, CPU bookkeeping Q), `cortex_m0_demo.py`, firmware `.S` +
   meson target; T1, T2, T3.  Checkpatch for any C, one ASan run of T2.
2. **W2 DK2 UART7** (C5, C6, C10): `uarts=` board option, the U-Boot
   `fdt set` line, the chosen EXTI bank-2 fix (X-a: the `EXTI_HWCFGR3`
   bit-0 override, linked to `qemu:U503`), the model checks of section 6
   including an open of `/dev/ttySTM2`; T5.
3. **W3 bridge** (C4): `ChardevUartBridge`, coordinator wiring, counters;
   T4, then T5 through the coordinator.
4. **W4 Linux verifier** (C7, C8): `m0uart_check.c`, build target,
   upload, `--m0uart-stage`; T6 with a log as the U488 evidence.
5. **W5 docs:** this note's records, `high-level-api.md` (DK2 `uarts=`,
   M0 board), `interconnect-protocol.md` (the first QEMU-side `uart`
   adapter), `pyqemu-gdb.md` T7 evidence, `INDEX.md`.

## 12. Uncertainty and risks

- pyqemu's handling of a CPU created inside `armv7m` (CPU wrappers,
  `cpus=`, vclock, ready report) is unverified; it may need a small
  pyqemu-board change (W1).
- M-profile reset with a reset-reloaded ROM blob at 0 is I; T2 proves
  it.
- UART7 under Linux depends on DK2 model details: DECPROT 40 and the
  RCC rate are unchecked, and EXTI event 32 is expected to fail at open
  without C10 (section 6.1, `qemu:U503`); C6's `fdt set` alone gets
  only as far as the probe line.
- U-Boot's `fdt` command in the pinned build is assumed.
- The DK2 Linux stage is slow (~15 min to login, O16) and shares the
  open resize/idle hang debt (`qemu:U502`).
- Guest-time timeouts under icount (section 7).
- The EXTI TRG values (bank 2 and 3) are inferred from Linux v5.10,
  not observed on silicon or checked in RM0436 (`qemu:U503`).

## References

- `.agents/decisions.md`: D1 (:152), D6 (:219), D21 (:408), D44 (:773),
  D51-D56 (:1033-1102), D59 (:1128), D64 (:1289), D77 (:1923), D79,
  D80 (:2079), D82 (:2108), D83 (:2119), D86 (:2158), D91 (:2345),
  D92 (:2377), D93 (:2430), D94 (:2444, U500: a NIC peered with a
  link-down backend starts link-down in net core; it concerns NIC link
  state with the E3 netdev and does not change the UART link), D95
  (signed 2027-01-01: C1-C10 as recommended).
- [`interconnect-protocol.md`](interconnect-protocol.md) sections 5, 8,
  10 and the open choices
- [`stm32mp1-bringup.md`](stm32mp1-bringup.md) (console, W5 loading),
  [`stm32mp1-ethernet.md`](stm32mp1-ethernet.md) sections 2.7, 10
  (typed boot, guest snippet, timebase)
- [`pyqemu-gdb.md`](pyqemu-gdb.md) sections 3, 6, 7
- [`high-level-api.md`](high-level-api.md) (Chardev, launcher)
- [`machine-definition-schema.md`](machine-definition-schema.md) (IR
  nodes, links, clocks)
- [`pyqemu-vswitch.md`](pyqemu-vswitch.md) (advisory C endpoint
  precedent, guest-less child)
- `hw/arm/microbit.c`, `hw/arm/nrf51_soc.c`, `hw/char/nrf51_uart.c`,
  `hw/arm/armv7m.c`, `hw/char/stm32l4x5_usart.c`,
  `pyqemu/machines/stm32mp157.py`, `pyqemu/machines/stm32mp157c_dk2.py`,
  `pyqemu/link/peer.py`, `pyqemu/link/bridge.py`,
  `net/can/can_pyqemu_link.c`
