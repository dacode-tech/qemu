# Task Template — implement one file

Use when the task is one production file plus its tests. Keep the diff
reviewable; if it grows past roughly 1000 lines, split the task.

```
You are implementing part of QEMU/pyqemu. Load the `qemu-codebase` skill
(and `pyqemu` when the task touches the bindings) before writing code.

QEMU policy: AGENTS.md, docs/devel/llm-usage.rst.
Subsystem docs: {path}
Binding docs: {docs section or "none"}
Repository: {QEMU | pxdgen fork | both}
Base: {commit}   Worktree: {absolute path}   Branch: {branch}
Build/scratch: {absolute path}   Target list: {targets}
For "both", give one Repository/Base/Worktree/Branch/Build-scratch block
per repository.

Task: {one sentence}

File ownership (write only these):
- {path}
- {path tests}

Context:
- Nearest precedent: {path:line or "none; follow the subsystem shape"}
- The subsystem's job and boundaries: {docs}
- Existing error/lifetime pattern to use: {path:line}

Acceptance criteria:
- {behaviour 1}
- {behaviour 2}
- {error/teardown path}

Verification:
- scripts/checkpatch.pl --no-signoff <patch>
- ninja -C {build} {targets}
- make -C {build} {narrowest test}
- {sanitizer or Python test, when applicable}

Constraints:
- No new dependency, public interface change or mutable global without
  flagging it in `summary`.
- Guest/device input is untrusted; return errors, never abort.
- Complete QOM/qdev realize, reset and unrealize paths.
- No Python exception across a C callback; GIL discipline explicit.
- No unrelated formatting or refactoring.

Leave changes staged but uncommitted. Report the YAML contract only.
```