# Epic handovers

One file per epic: `E<n>.md`, where `<n>` is the store's epic number
(e.g. `qemu:E1` → `E1.md`). The most recently modified file is the live
arc.

A handover is **state**, not a session narrative and not a ledger. It is
written for a cold session on another machine that knows the project but
not this conversation.

```markdown
# E<n> — <epic title>

Store: <qemu:E<n>>    Branch: <branch>    Updated: <date>

## Workspace
Branch, dirty state, worktrees, configured build trees, anything the
next session must install or configure.

## Landed
What was delivered, with commit hashes. "Nothing landed" is a valid
entry.

## Next step
The one thing to do next, why it beats the alternative, and what it
needs that is not already true.

## Blocked on the user
Open decisions, each with what it gates. Cite the D-id in
`.agents/decisions.md`; do not restate the whole option set.

## Unverified
What is asserted but not proven — a gate that was skipped, a behaviour
never run, a benchmark never reproduced.

## Notes
Only the durable facts a cold session cannot reconstruct quickly. New
findings and debt belong in the store, not here.
```

Rules:

- State what is unverified before what is finished.
- Name the next step and its alternative.
- Prefer a command to a description.
- No AI/tool attribution, no model names.