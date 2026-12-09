# Multi-instance isolation — D1 resolution

Store: `qemu:D1` · Epic: E7 · Signed: 2026-12-07 · Work order: U31/U32, then U33-U35

## Chosen shape

Subprocess isolation first: one machine per Python subprocess, with an IPC
link between instances. Share more target-independent libraries and state
incrementally toward the hybrid. Factoring QEMU's mutable globals into an
explicit per-instance object is a later, upstream-compatible refactor.

## Why

QOM's type table, the root object, module initialization and error state
are process-global. Upstream's `tests/unit/test-multi-target.c` says QOM
types can be initialized only once and does so in a subprocess. A single
extension module cannot host two independent machines by construction.

## Consequences

- The Machine API exposes a process handle and a link endpoint; machine
  lifetime is process lifetime.
- In-process instantiation remains available for single-machine tools and
  tests, but is not the multi-machine API.
- Object wrappers are per-process. No borrowed pointer crosses a process
  boundary; cross-instance references go through the link protocol (D6,
  E8).
- The two-machine test (`qemu:U35`) spawns subprocesses and asserts
  isolation, not just distinct object pointers.
- `qemu:U31` (global-state inventory) and `qemu:U33` (shared-library
  split) become the incremental path. `qemu:U75` records the staged
  sharing/factoring roadmap.

## Update (2026-12-09)

User direction: start with subprocess isolation + IPC (`qemu:U34`)
before the C shared-core split. U33's option-C core is code dedup, not
an in-process multi-machine path; in-process multi-machine remains
U75/upstream.

## Open

- IPC transport and wire protocol: D6 signed; concrete design in
  `qemu:U36`.
- Which target-independent libraries can be shared without state:
  `qemu:U31`/`qemu:U33`.
- The cost of the process boundary: measure with `qemu:U35`.

The qemu-old prototype's process-global blockers are listed in
`.agents/knowledge/patterns/pyqemu-prototype.md` ("Multi-instance
blockers").