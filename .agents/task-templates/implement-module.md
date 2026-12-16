# Task Template — implement a module or subsystem slice

Use when the task spans several files in one subsystem but remains one
reviewable commit.

```
You are implementing part of QEMU/pyqemu. Load the `qemu-codebase` skill
(and `pyqemu` when the task touches the bindings).

QEMU policy: AGENTS.md, docs/devel/llm-usage.rst.
Subsystem docs: {docs}
Design decision: {.agents/decisions.md#... or "none open"}
Repository: {QEMU | pxdgen fork | both}
Base: {commit}   Worktree: {absolute path}   Branch: {branch}
Build/scratch: {absolute path}   Target list: {targets}
For "both", give one Repository/Base/Worktree/Branch/Build-scratch block
per repository.

Task: {one paragraph}

File ownership (write only these):
- {paths}
- {test paths}

Design constraints:
- {QOM/qdev lifetime}
- {BQL/RCU/iothread rule}
- {Python/Cython ownership/GIL rule, if applicable}
- {reset/migration requirements}

Acceptance criteria:
- {behaviour 1}
- {behaviour 2}
- {teardown/error path}
- {test coverage}

Verification:
- scripts/checkpatch.pl --no-signoff <patch>
- ninja -C {build}
- make -C {build} check-unit
- make -C {build} check-qtest-{target}
- {sanitizer/Python test when applicable}

Do not write past an unsigned design decision. If the module boundary is
wrong, report `status: blocked` with the evidence and the alternatives.
Leave changes staged but uncommitted. Report the YAML contract only.
```