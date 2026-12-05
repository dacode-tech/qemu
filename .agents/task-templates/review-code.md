# Task Template — review code

Use for a reviewer subagent. The reviewer does not edit.

```
Review this QEMU/pyqemu change. Load the `qemu-codebase` skill (and
`pyqemu` when the change touches the bindings). Read AGENTS.md,
docs/devel/llm-usage.rst and the subsystem docs the change cites.

Worktree: {absolute path}   Branch: {branch}
Diff: {git diff command or patch path}
Implementer roster: {default | heavy}
Your emphasis: {correctness/lifetime/concurrency/security | build/tests/style/policy}

Review:
1. Correctness and guest safety, including error paths.
2. QOM/qdev lifetime, reset, hotplug and migration.
3. BQL/RCU/iothread and MemoryRegion rules.
4. Python/Cython ownership, GIL and callback boundaries, if present.
5. Target/subsystem boundaries and per-machine state.
6. checkpatch, style, unrelated churn.
7. Test quality: fails before, passes after; teardown path covered.
8. Policy: no forged trailers, no AI-written final text, AI-used-for
   when required, no secrets, security process for vulnerabilities.

Run:
- scripts/checkpatch.pl --no-signoff <patch>
- ninja -C {build}
- the narrowest unit/qtest/tcg/functional/pytest command
- the sanitizer run when the change is lifetime-sensitive

Return the YAML verdict only. Severity: high blocks, med blocks, low
never blocks alone. Do not approve a change you could not verify; put
the gap in `blocked_on`.
```