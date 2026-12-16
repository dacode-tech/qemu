# Task Template — write tests

Use when the task is test coverage for an existing change or a reported
bug.

```
You are writing tests for QEMU/pyqemu. Load the `qemu-codebase` skill
(and `pyqemu` when the test exercises the bindings).

QEMU policy: AGENTS.md, docs/devel/llm-usage.rst.
Test docs: docs/devel/testing/main.rst
Repository: {QEMU | pxdgen fork | both}
Base: {commit}   Worktree: {absolute path}   Branch: {branch}
Build/scratch: {absolute path}   Target list: {targets}
For "both", give one Repository/Base/Worktree/Branch/Build-scratch block
per repository.

Task: {what behaviour or bug the test must prove}

File ownership (write only these):
- {test paths}

Acceptance criteria:
- The test fails before the change and passes after, or it demonstrates
  the reported symptom directly.
- It uses the existing test framework for the subsystem (unit/qtest/
  tcg/functional/pytest), not a new ad-hoc harness.
- It exercises the error/teardown path where the bug lives.
- It is deterministic; no wall-clock sleeps without a paused clock.

Verification:
- ninja -C {build} {test binary}
- make -C {build} {suite}
- Show the failing-before / passing-after evidence in `summary`.

Do not change production code. If the test cannot be written without a
production change, report `status: blocked` with the reason.
Leave changes staged but uncommitted. Report the YAML contract only.
```