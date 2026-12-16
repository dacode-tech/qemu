# Agent Knowledge Base

Cross-cutting procedural knowledge for the QEMU/pyqemu harness. Upstream
QEMU documentation lives under `docs/`; this directory is local
operational knowledge, not a replacement for it.

> **Read [`.agents/skill-base.md`](../skill-base.md) first** — it defines
> the mandatory pre-task knowledge search, canonical commands, review
> and policy protocols that every skill inherits.

The knowledge base starts small and grows as work happens — see
[`../pitfalls-live.md`](../pitfalls-live.md) for the adaptive record.

## Structure

```
knowledge/
├── INDEX.md                        # index of local docs and area AGENTS.md files
├── patterns/                       # reusable QEMU/pyqemu code shapes
└── workflows/
    ├── qemu-build-and-test.md      # build discovery, checkpatch, test entry points
    ├── parallel-worktrees.md       # up to four implementer worktrees per wave
    └── task-tracking.md            # store nodes, verify methods, handover recording, commit
```

## What goes where

| Knowledge type | Location | Example |
|---|---|---|
| QEMU policy and contribution rules | `AGENTS.md`, `docs/devel/llm-usage.rst` | what may reach maintainers |
| QEMU subsystem and API docs | `docs/devel/` | QOM, qdev, memory, RCU |
| pyqemu domain knowledge | `.agents/skills/pyqemu/SKILL.md` | bindings, SVD, multi-instance |
| Local design decisions | `.agents/decisions.md` | signed choices and open alternatives |
| Epic state | the store — `handover_show` (frozen history: `.agents/handover/E<n>.md`) | workspace, landed, next, blocked |
| Reusable code shapes | `.agents/knowledge/patterns/` | how a Python peripheral is hosted |
| Build/verification procedures | `.agents/knowledge/workflows/` | how to run a scoped qtest |
| Traps and workarounds | `.agents/pitfalls-live.md` | a QEMU global that breaks two instances |
| Confirmed recurring lessons | `.agents/pitfalls.md` | promoted from live at milestones |
| What is open and what is next | the todo-mcp store | epics, tasks, findings, debt |

## Article format

```markdown
# <Title>

## When to Use
Brief description of when this pattern/workflow applies.

## Pattern / Procedure
The actual content — commands and code, not prose about them.

## Pitfalls
Known gotchas specific to this pattern.

## References
Paths, doc sections, related articles.
```

## Adding new articles

1. Create the file in the right subdirectory (`patterns/` or `workflows/`).
2. Follow the article format above.
3. Link it from `INDEX.md` and update this README's structure block if
   the directory layout changed.
4. If it constrains a QEMU doc or a local decision, cite it — and if it
   *contradicts* one, stop and raise it with the user instead.
5. Commit with a `knowledge:` or `docs:` prefix where the repo style
   allows; the human still reviews before publication.