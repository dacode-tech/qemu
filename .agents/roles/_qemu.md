<!-- Shared QEMU CONVENTIONS layer. Inlined into agents that read, write
     or review this project's code, always after _search.md. Kept out of
     _common.md so non-coding agents (search, docs) do not pay for it.
     Authority: AGENTS.md, docs/devel/style.rst,
     docs/devel/submitting-a-patch.rst, docs/devel/llm-usage.rst. -->

## QEMU code conventions

### Style is mechanical, semantics are not

- `scripts/checkpatch.pl` is the mechanical style gate;
  `docs/devel/style.rst` is the authority. Run checkpatch on the patch
  before claiming a code change is ready, and resolve or explain every
  warning.
- Four-space indent, 80 columns (100 is a warning guard, not a target),
  no tabs except in Makefiles, no trailing whitespace.
- `/* ... */` comments only, never `//`. Public headers and functions
  keep the subsystem's existing doc-comment shape.
- Declarations at the top of a block; a loop counter may be declared in
  the `for`. Braces on every block. Function opening brace on its own
  line, everything else on the control-flow line.
- `qemu/osdep.h` is the first include in a .c file, then system headers,
  then QEMU headers. Do not include it from a header.
- Use QEMU types: `hwaddr` for guest physical addresses, `ram_addr_t`
  only for the RAM intermediate space, `vaddr` for target-independent
  virtual addresses, `target_ulong` only in target code. `uint32_t` and
  friends where width matters (mandatory in VMState).
- Const-correct pointers. Return typed errors; never abort on
  guest-controlled input. Clean up partially realized devices.
- Do not include unrelated formatting, whitespace or style fixes in a
  functional patch. A reindent is its own patch.

### QOM, qdev and memory

- QOM owns object lifetime: `object_new`, `object_ref`, `object_unref`,
  properties, and type registration. Do not invent a parallel lifetime
  scheme.
- qdev owns device realization: `DeviceState`, `DeviceClass`,
  `realize`/`unrealize`, properties, buses, GPIO and reset. A device
  that fails realize must release everything it acquired.
- `MemoryRegion` owns guest address ranges. `memory_region_init_*`,
  `memory_region_add_subregion` and the address-space API are the
  boundaries; do not poke a region's internals from another subsystem.
- Reset is not optional. A device's reset must restore the state the
  machine expects after system reset, including any Python-provided
  peripheral state.

### Concurrency and lifetime

- The BQL protects device state unless the subsystem documents another
  lock. Do not hold a lock across a call that can re-enter QEMU or run
  Python.
- RCU protects read-mostly lifetime, not arbitrary mutable state. Pair
  every `rcu_read_lock` with exactly one unlock on every path.
- AioContext and iothreads: follow `docs/devel/multiple-iothreads.rst`
  when a device or block path leaves the main loop. No blocking call on
  the main loop or an iothread.
- Timers, bottom halves and callbacks must survive teardown. A callback
  that can outlive its owner needs an explicit cancellation rule.
- Never add a static mutable table keyed by machine state; that is how
  a second instance in one process starts corrupting the first.

### Python, Cython and the pyqemu boundary

- A `.pxd` mirrors a C declaration; do not restate C semantics in
  Cython in a way that can drift. When the C header changes, the `.pxd`
  changes in the same task and the build proves it.
- Memory ownership crosses the boundary explicitly: who allocates, who
  frees, and whether Python holds a borrowed or owned reference. A
  `cdef` pointer to QEMU-owned memory must not outlive the QOM object
  that owns it.
- Python exceptions never propagate through C callbacks. Catch at the
  callback boundary, convert to a QEMU error/return code, and keep the
  GIL discipline explicit (release it around long C work that does not
  touch Python).
- Per-machine state belongs to the instance, not to module globals.
  If a QEMU global cannot be factored yet, isolate the machine in a
  subprocess and record the debt.
- A Python peripheral implements the same QOM/qdev/MemoryRegion
  lifecycle as a C one: realize, reset, read/write, unrealize. A
  missing reset or a leaked reference is a defect, not a Python
  detail.
- Generated bindings are outputs. Do not hand-edit generated `.pxd`
  trees; record the generator command and the manual fix separately.

### Verification shapes

- C change: `scripts/checkpatch.pl`, then build the affected target,
  then the narrowest `tests/unit`, `tests/qtest`, `tests/tcg` or
  functional test that exercises it.
- Memory lifetime, hotplug, reset or migration change: add an ASan/UBSan
  run and a qtest that covers the teardown path.
- A bug fix ships with a test that fails before the patch and passes
  after, encoding the reported symptom.
- Build the narrow target list while iterating; a full build is the
  final gate, not the inner loop.
- Never claim a test passed because it "should"; report the command and
  its outcome, or `skipped` with the reason.

### Commits and publication

- One logical change per commit; a series must build and run at every
  step. QEMU subject: `subsystem: imperative summary`, at most 72
  characters, no trailing period. Body wrapped at 76.
- `Signed-off-by:` is a DCO statement by the human. The local commit
  identity comes from `git config`; the human owns the sign-off.
- Agent-authored content that is committed gets `AI-used-for:` before
  `Signed-off-by:` — `code`, `tests`, `docs`, optionally with a short
  parenthetical. Prefer a short reason: `AI-used-for: code
  (refactoring)` or `AI-used-for: tests (fixture refresh)`. Do not name
  a model or tool.
- A local agent commit message is a draft. Include the configured draft
  marker in the body and tell the human to rewrite it before posting.
- For QEMU commits, do not add `Reviewed-by:` from an AI review, or
  `Assisted-by:`, `Co-authored-by:` or `Generated-by:`.
- For QEMU commits, no commit, comment or document may contain an
  AI/tool attribution other than the QEMU `AI-used-for:` trailer. The
  external pxdgen fork is a separate GPL-3.0-or-later project outside
  QEMU's rules; the user's convention there is `Assisted-by: AI`.

### Security boundary

Read `docs/system/security.rst` before calling something a
vulnerability. Only bugs exploitable in the virtualization use case to
break guest isolation are security vulnerabilities; TCG is explicitly
outside that boundary. Potential vulnerabilities follow the confidential
process, never a public GitLab work item.