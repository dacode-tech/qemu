---
name: md-writer
description: "Local documentation management for the QEMU/pyqemu harness. Creates and maintains decision records, workflow and pattern notes under .agents/, and area AGENTS.md files where one is justified. Use when asked to write or update local documentation, not for QEMU upstream docs."
---

# md-writer — local documentation skill

## Purpose

Manage the local record homes. A subsystem, an epic, or a recurring
workflow can have its own note under `.agents/` so a cold session does
not rediscover it.

QEMU upstream documentation under `docs/` is Sphinx source and
maintainer-facing. An agent may draft an edit there only when the task
explicitly asks for it, and the result is a draft requiring human review
before publication.

## Where these files may live

- `.agents/handover/E<n>.md` — frozen per-epic handover history (the
  live handover is the store's latest `handover_show` recording)
- `.agents/decisions.md` — open and signed local design decisions
- `.agents/knowledge/workflows/` — build, test, tracking, worktree
  recipes
- `.agents/knowledge/patterns/` — reusable QEMU/pyqemu code shapes
- `.agents/knowledge/INDEX.md` — the area-doc index
- `.agents/pitfalls.md` / `.agents/pitfalls-live.md` — confirmed and
  in-flight lessons
- `.agents/skills/<name>/SKILL.md` — domain skills
- `.agents/roles/*.md` — prompt layers (edit with the orchestrator's
  agreement; they are generated into `.opencode/agent/`)
- `hw/<subsystem>/AGENTS.md`, `target/<arch>/AGENTS.md`,
  `python/AGENTS.md` — area notes, only when the area is real and the
  note adds implementation detail beyond the QEMU docs

They must **never** be placed inside `build/`, `.agents/tmp/`,
`.agents/todo-mcp-root/`, `.opencode/node_modules/`, or `subprojects/`.

## Discovery criteria

An area **should** have its own `AGENTS.md` when:

- it has a non-obvious relationship to QEMU's docs or a deliberate
  divergence
- it carries facts that were expensive to establish — a measured
  baseline, a lifetime rule, a build quirk
- it is a distinct subsystem someone could work on without touching the
  rest

An area should **NOT** have one when:

- the QEMU docs already cover it and the note would only duplicate them
- nothing has landed yet — a plan belongs in the store handover
  recording or the decision record, not in an area note
- it would be a single commit with no follow-on work

## Workflow

### Analyze → Plan → Ask → Execute

**Always ask for permission** before creating a new area `AGENTS.md`.

1. **What landed** — `git log --oneline <base>..HEAD -- <paths>`
2. **The QEMU docs and local decisions** the area implements, and where
   it deliberately diverges
3. **The established facts** — measurements, constraints, quirks — with
   `path:line` or the command that produced them
4. **Verification state** — which gates ran, which are `skipped` and
   why

Present before writing:

```
## Documentation plan for <path>

Commits landed:   <count>
Files touched:    <list>
Docs sections:    <list>
Unverified:       <what has never actually run>
Action:           CREATE / UPDATE / SKIP
Reason:           <why>

Shall I proceed?
```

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
Paths, docs sections, related articles.
```

## Cross-file consistency rules

1. Keep `.agents/knowledge/INDEX.md` consistent with the notes that
   exist.
2. If a note records a fact that belongs in a QEMU doc, propose the
   upstream edit to the user rather than silently changing `docs/`.
3. If a note records new debt or a follow-up, record it as a store node
   (`task_add` with `kind: debt` / `kind: finding`) — the store is the
   tracker of record.
4. Check every path and link you touch before claiming it works.

## Quality checklist

- [ ] Is the file in a local record home or a justified area path?
- [ ] Does it name the QEMU docs and local decisions it implements?
- [ ] Does every established fact cite `path:line` or the command that
      produced it?
- [ ] Are single-source facts marked unconfirmed?
- [ ] Is the verification state honest about what never ran?
- [ ] Are new follow-ups store nodes?
- [ ] No mention of an LLM, an AI assistant, a model, or generation?
- [ ] No secret, credential or unnecessary host-specific path?