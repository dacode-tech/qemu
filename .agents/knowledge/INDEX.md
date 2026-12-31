<!-- Local index — update by hand when adding or renaming a doc. Upstream
     QEMU docs are indexed by docs/ and Sphinx; this file covers the
     local harness, design record and area notes only. -->

# Local documentation index

## Repository-wide

| Doc | Covers |
|---|---|
| [`AGENTS.md`](../../AGENTS.md) | QEMU participation policy, human review rules, AI disclosure, security boundary |
| [`docs/devel/llm-usage.rst`](../../docs/devel/llm-usage.rst) | AI-assisted contribution policy and the `AI-used-for:` trailer |
| [`docs/devel/codebase.rst`](../../docs/devel/codebase.rst) | QEMU source tree map and execution modes |
| [`docs/devel/style.rst`](../../docs/devel/style.rst) | QEMU coding style |
| [`docs/devel/testing/main.rst`](../../docs/devel/testing/main.rst) | Build tree, `make check-*`, meson test, test suites |
| [`docs/system/security.rst`](../../docs/system/security.rst) | Whether a bug is in QEMU's security boundary |

## Harness

| Doc | Covers |
|---|---|
| [`.agents/config/agent-rules.yaml`](../config/agent-rules.yaml) | Roles, models, providers, commands, MCP, review and escalation policy |
| [`.agents/skill-base.md`](../skill-base.md) | Mandatory pre-task, canonical-command, review and policy protocols |
| [`.agents/roles/_common.md`](../roles/_common.md) | Shared preamble: canary, reporting, QEMU policy, verification |
| [`.agents/roles/_search.md`](../roles/_search.md) | Map → grep → ast-grep search policy |
| [`.agents/roles/_qemu.md`](../roles/_qemu.md) | QEMU/Cython conventions, QOM/qdev/memory, concurrency, tests, commits |
| [`.agents/roles/_workspace.md`](../roles/_workspace.md) | Git worktrees, waves, per-repository build/scratch, reviewer read-only discipline |
| [`.agents/roles/orchestrator.md`](../roles/orchestrator.md) | Routing, waves, worktrees, review merge, escalation |
| [`.agents/roles/implementer.md`](../roles/implementer.md) | Default implementer standards |
| [`.agents/roles/implementer_heavy.md`](../roles/implementer_heavy.md) | Heavy implementer standards (pxdgen, ABI, lifetime) |
| [`.agents/roles/reviewer.md`](../roles/reviewer.md) | Review checklist, severity, verdict |
| [`.agents/roles/md_writer.md`](../roles/md_writer.md) | Local documentation role |
| [`.agents/roles/explorer.md`](../roles/explorer.md) | Default read-only search |
| [`.agents/roles/explorer_heavy.md`](../roles/explorer_heavy.md) | Deep read-only analysis of reference trees |

## Skills

| Skill | Covers |
|---|---|
| [`qemu-codebase`](../skills/qemu-codebase/SKILL.md) | QEMU subsystem routing and focused docs (upstream skill) |
| [`pyqemu`](../skills/pyqemu/SKILL.md) | Python/Cython bindings, pxdgen, machine models, SVD, isolation, interconnect, sync |
| [`todo-next`](../skills/todo-next/SKILL.md) | Cold-start next-step report, exit gate and handover recording |
| [`md-writer`](../skills/md-writer/SKILL.md) | Local documentation creation and maintenance |

## Patterns

| Doc | Covers |
|---|---|
| [`pyqemu-prototype`](patterns/pyqemu-prototype.md) | qemu-old prototype build, generated trees, manual fixes |
| [`binding-boundary`](patterns/binding-boundary.md) | U11 module boundary, U51 link set, process model, U33 shared split |
| [`pyqemu-adoption-plan`](patterns/pyqemu-adoption-plan.md) | U5 DTS/SVD/Python IR layering, components, simulation setup, risk register |
| [`high-level-api`](patterns/high-level-api.md) | U16 high-level object model, lifetime/error rules, M1 hook phases |
| [`python-peripheral-api`](patterns/python-peripheral-api.md) | U26 Python peripheral API and execution model: qdev binding, MemoryRegion, lifecycle, GIL/errors, open questions |
| [`machine-definition-schema`](patterns/machine-definition-schema.md) | U21 normalized machine IR, SVD/DTS import mapping and caches, alias table, override precedence, resolved schema choices (OC1-OC11) and STM32F405/Python-peripheral examples |
| [`pxdgen-analysis`](patterns/pxdgen-analysis.md) | fork pipeline, defects, output shape, toolchain install |
| [`pxdgen-contract`](patterns/pxdgen-contract.md) | U6 output contract, open choices, U7 fixture implications |
| [`pxdgen-refactor-plan`](patterns/pxdgen-refactor-plan.md) | U52 recovered invocation, hand edits, re-run matrix, recursion/refactor plan |
| [`pxdgen-meson-flags`](patterns/pxdgen-meson-flags.md) | U53 flag source, compile classes, derived set, U9 options |
| [`pxdgen-meson-integration`](patterns/pxdgen-meson-integration.md) | U9 existing Meson collections, gap, gated integration options |
| [`pxdgen-cross-target`](patterns/pxdgen-cross-target.md) | U62 per-target tree comparison, byte identity, duplicate cost, a1 result, D30 |
| [`pxdgen-external-libraries`](patterns/pxdgen-external-libraries.md) | U63 external-library set, Meson flag delivery, glib tree recipe, layout, link set |
| [`pxdgen-performance`](patterns/pxdgen-performance.md) | U135 wall/phase/CPU/RSS measurements, duplicate parses and walks, pool/thread/PCH results, ranked follow-ups |
| [`renode-model`](patterns/renode-model.md) | machine definitions, SVD and Python peripheral reference |
| [`qemu-esp-wifi-bt`](patterns/qemu-esp-wifi-bt.md) | Espressif Wi-Fi/Bluetooth and host bridging reference |
| [`qemu-global-state`](patterns/qemu-global-state.md) | U31 mutable globals on the machine path, TI/PT split, isolation |
| [`interconnect-protocol`](patterns/interconnect-protocol.md) | U36 D6 R2 link protocol: layers, frame and protobuf schema sketch, handshake, ports, time-sync mechanism, topology, failure, security |
| [`pyqemu-vswitch`](patterns/pyqemu-vswitch.md) | U78 user-space L2 vSwitch evaluation: placement over E8 `eth` ports, learning/flooding/VLAN options, lockstep ordering, comparison with QEMU hubport/socket/stream/dgram and host bridges, macOS; signed D47: build now in E8 (P2 + P1, V0, D-strict, QEMU-way uplink); U328 P2 host uplink via a guest-less QEMU child (section 15); U494 first guest NIC on E3 + EthSegment and the T2 record (section 16) |
| [`synchronization-design`](patterns/synchronization-design.md) | U45 D5 sync modes, quantization, CPU-frequency pacing, RTC semantics, failure/lifecycle, U49 measurement plan |
| [`virtual-clock-hook`](patterns/virtual-clock-hook.md) | U222 design of the U216/U47 C virtual-clock hook: grant horizon, main-loop park, core guard, icount rules and the `-icount` validation finding, invocation options, U47 tests, open choices |
| [`synchronization-measurements`](patterns/synchronization-measurements.md) | U49 synchronization accuracy/overhead measurements: environment, quantization/pacing sweep, RTC, invariants, default recommendation; raw data in `measurements/u49-raw.json` |
| [`stm32mp1-bringup`](patterns/stm32mp1-bringup.md) | U342/U344 STM32MP1 bring-up: layering rule, 2×A7 multi-CPU, TrustZone NS/S views, shared memory M1/M2, boot schema, DTS importer/cached DTB, peripheral inventory, waves W1-W5, DX1-DX12 signed (D65-D76), W4/W5 review outcomes |
| [`pyqemu-can`](patterns/pyqemu-can.md) | U418 CAN design proposal for U409/D77: M_CAN/FDCAN C core, cross-process CanSegment + can-host-pyqemu-link, SocketCAN bridge, API, tests, open O1-O12 |
| [`pyqemu-gdb`](patterns/pyqemu-gdb.md) | U410 gdb endpoints, signed D91, implemented by U490 (section 11): QEMU gdbstub facts, one endpoint per instance, CPU/cluster → thread/inferior mapping, signed GD1-GD8 incl. single-instance CPU clusters, lifetime/U407 and security, DK2 + M4/M0 example, RSP-client test plan, U490 work order |
| [`stm32mp1-ethernet`](patterns/stm32mp1-ethernet.md) | U489 DK2 Ethernet design, D92 signed 2026-12-31: DTB/SVD/RCC/ETZPC/BSEC wiring, Linux stmmac/RTL8211F needs, `dwc_eqos` + `stm32mp1-eth` C model with an embedded RTL8211F, the `Machine.add_netdev` API, host-bridge topologies (mock, tap, E3+EthSegment+U328 uplink), test plan, Q1-Q12 resolutions, work order U491-U494; A1 (U491), A2 (U492: DK2 `eth` node, OTP MAC, `Machine.add_netdev`/`NetdevSpec`/`build(eth=)`), A3 (U493: opt-in `PYQEMU_ETH_TEST=mock|tap` network stage, mock peer, guest snippet, EXTI event-70 fix, Q10 time base, resize-hang debt, manual T1 tap) and B (U494: E3 in a pyqemu child, guest NIC on an EthSegment, T2 with a mock-host uplink, manual T1/T2 tap commands) records |
| [`cortex-m0-uart-link`](patterns/cortex-m0-uart-link.md) | U488 design proposal (unsigned, choices C1-C10): Cortex-M0 pyqemu board (armv7m + nRF51 UART) vs stock microbit, Thumb-1 llvm-mc firmware and line protocol, UART link transports (coordinator `PORT_UART` bridge, direct chardev, C `x-pyqemu-link` chardev), DK2 UART7/ttySTM2 enabled by U-Boot `fdt set` plus the EXTI event-32 fix (`qemu:U503`), hop-by-hop back-pressure and overflow rule, no-libc static Linux verifier and pass condition, T1-T7 test plan, U410/D91 relation |

## Workflows

| Doc | Covers |
|---|---|
| [`qemu-build-and-test`](workflows/qemu-build-and-test.md) | Find the build tree, checkpatch, scoped tests, sanitizers |
| [`high-level-api`](workflows/high-level-api.md) | Build, inspect and close a machine with `pyqemu.board`; runnable example and recorded output |
| [`pyqemu-gdb`](workflows/pyqemu-gdb.md) | U490 gdb endpoints: `gdb=` spellings, launcher `--gdb`, `wait=True`, clusters as inferiors, gdb-multiarch recipe, `tests/pyqemu/gdb_rsp.py` client |
| [`pxdgen`](workflows/pxdgen.md) | Configure and run `ninja pxdgen`, generated trees, manifests, deviation policy, verification |
| [`parallel-worktrees`](workflows/parallel-worktrees.md) | Per-task git worktrees for QEMU and fork waves, integration, cleanup |
| [`task-tracking`](workflows/task-tracking.md) | Store nodes, verify/evidence, sweep, handover recording, local commit |

## Examples

| Example | Covers |
|---|---|
| [`highlevel_example.py`](../../tests/pyqemu/highlevel_example.py) | U20 runnable high-level API example: machine, devices, reset, inspect, close; output recorded in [`high-level-api`](workflows/high-level-api.md) |

## Records

| Doc | Covers |
|---|---|
| [`.agents/decisions.md`](../decisions.md) | Open and signed local design decisions |
| [`upstream-todo.md`](upstream-todo.md) | Upstream candidates from fork work (deferred; upstreaming not currently a priority): U335, U337 and policy reminder |
| [`.agents/handover/`](../handover/) | Frozen per-epic handover history (the store holds the live recording) |
| [`.agents/pitfalls.md`](../pitfalls.md) | Confirmed lessons |
| [`.agents/pitfalls-live.md`](../pitfalls-live.md) | In-flight lessons |
| [`.agents/task-templates/`](../task-templates/) | Reusable task prompts |

## Area AGENTS.md files

None yet. Add a row when a real area note is created:

| Doc | Covers |
|---|---|
| `<path>/AGENTS.md` | `<what it adds beyond the QEMU docs>` |