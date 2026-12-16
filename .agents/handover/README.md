# Epic handovers

Handovers are recorded in the todo-mcp store as `H` nodes keyed to
exactly one scope — an epic (`qemu:E<n>`) or, for cross-epic work, a
wave (`qemu:W<n>`). One recording per session; `handover_show` returns
the latest recording for a scope and `handover_list` lists every scope.

```
handover_show { "epic": "qemu:E<n>" }     cold start: the live epic
handover_show { "wave": "qemu:W<n>" }     cross-epic work
handover_list { }                          every scope
handover_add  { "epic": "qemu:E<n>", ... } session end: exactly one scope
```

At cold start, call `handover_show` with the live epic's id (or the
wave's id): the latest recording per scope is current. At session end,
call `handover_add` against exactly one scope — the epic, or the wave for
cross-epic work — with `workspace`, `landed`, `next_step`, `blocked_on`
and `unverified`, and report the same five fields to the user:

```
Workspace:      branch, commit, worktrees, build trees, anything the
                next session must install or configure first
Landed:         what was delivered, with commit hashes — or plainly
                "nothing landed"
Next step:      the one thing to do next, why it and not the alternative,
                and what it needs that is not already true
Blocked on you: the open decisions, each with what it gates; cite the
                D-id in .agents/decisions.md, do not restate the option set
Unverified:     what is asserted but not proven — a gate that was
                skipped, a behaviour never run, a benchmark never
                reproduced
```

A handover is **state**, not a session narrative and not a ledger. It is
written for a cold session on another machine that knows the project but
not this conversation.

Rules:

- State what is unverified before what is finished.
- Name the next step and its alternative.
- Prefer a command to a description.
- New findings and debt belong in the store (`kind: finding` /
  `kind: debt`); reasoning belongs in `.agents/decisions.md` or the
  design note; the handover is state.
- No AI/tool attribution, no model names.

The `.agents/handover/E<n>.md` files are **frozen history**: they were
migrated once into the store (`qemu:H2`–`qemu:H7`, 2026-12-16; `qemu:H1`
is the earlier E2 recording) and are never appended to again. A cold
session reads its epic's latest recording with `handover_show`, not the
file.
