# Local design decisions — sign-off record

The todo-mcp store holds the authoritative decision dossiers (options,
recommendation, confidence, blocking edges). This file is the human
sign-off record: when a decision is signed, its resolution and work
order are written here.

Open decisions as of 2026-12-05:

| Store id | Decision | Gates | Recommendation (draft) |
|---|---|---|---|
| `qemu:D1` | Multi-instance isolation strategy | binding boundary, shared-library split, subprocess isolation, two-machine test | Start with subprocess isolation for correctness; deliver the hybrid incrementally |


| `qemu:D4` | Python peripheral execution model | peripheral API, MemoryRegion bridge, lifecycle, error/GIL handling | Main-loop callbacks first; measure before an iothread |
| `qemu:D5` | RTC and synchronization semantics | sync design, performance mode, clock-synchronized mode, RTC policy, measurement | Clock-synchronized with configurable quantization; emulated-timeline RTC by default, host-clock mode optional |
| `qemu:D6` | Remote interconnect transport and protocol | link abstraction, local/remote link, external bridge, fault tests | Dedicated link protocol on QEMU transport primitives, with per-simulator adapters |
| `qemu:D7` | Wi-Fi/Bluetooth model and host bridging | Wi-Fi/BT model, virtual device, host bridge, security note | Both, selectable backend, starting with the virtual model |
| `qemu:D8` | High-level Python API shape | high-level object model and wrappers | Hybrid: expose QOM objects with Pythonic helpers on top |
| `qemu:D9` | Reference-tree reuse and licence boundary | external bridge, Wi-Fi/BT reuse | Behavioural reference for Renode/Simics; qemu-esp only after a licence/provenance review |

Sign a decision through the todo-mcp tool (`decision_update` with
`status: signed` and a `resolution`), then record it below with its work
order.

---

## Signed decisions

## D2 — Bindings generator ownership
Store: qemu:D2
Signed: 2026-12-05, user
Resolution: Refactor the modified pxdgen fork in place as a separate
external GPL-3.0-or-later tool, kept outside the QEMU tree. Establish
the output contract (U6) and the regression fixture set (U7) before
behaviour changes (U8). Do not vendor pxdgen code into QEMU; generated
.pxd files are build artifacts.
On sign-off: U6 then U7 then U8 in E2, after the zero-step library
build (U51, E3) lands. The fork analysis and LLVM 23 toolchain are in
`.agents/knowledge/patterns/pxdgen-analysis.md`.

## D3 — Machine definition language boundary
Store: qemu:D3
Signed: 2026-12-05, user
Resolution: SVD-first register maps plus a declarative machine schema
with Python overrides and escape hatches. SVD is a preprocessing source
for register maps, default values and POR/reset values; registers not
covered by the device model warn rather than fault. Fallback
statefulness, warning policy, precedence and build-time-vs-runtime
generation are fixed in U21/U22.
On sign-off: U21 defines the schema and override precedence, then U22
implements SVD parsing and register-map generation. The design input is
already recorded in `.agents/knowledge/patterns/renode-model.md`
("User intent for SVD") and in the `qemu:U22` body. U21 remains gated
by U3 (user review) and U5 (synthesis) in the store.

Format for a signed decision:

```
## D<n> — <title>
Store: qemu:D<n>
Signed: <date, by whom>
Resolution: <what was chosen>
On sign-off: <the literal work order, including the design-note/spec edit>
```