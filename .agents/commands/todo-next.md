Find the next thing to do on QEMU/pyqemu, and stop for agreement
before doing it.

**Load the `todo-next` skill now** and follow its procedure. The store
and workspace state are injected below; do not re-run those commands.

## Store state (the tracker of record)

!`todo-mcp --root .agents/todo-mcp-root --repo qemu progress --json 2>&1 | head -c 6000`

## Handover (the live epic's — in the store)

The handover source is the store. Call `handover_show` with the live
epic's id for its latest recording (`handover_list` shows every scope).
The `.agents/handover/E<n>.md` files are frozen history, migrated once
(`qemu:H2`–`qemu:H7`, 2026-12-16; `qemu:H1` is an earlier E2 recording);
do not read them as current state.

## Workspace and harness state

!`printf '%-16s %s\n' "repo" "$(git rev-parse --show-toplevel 2>/dev/null)"; printf '%-16s %s\n' "branch" "$(git symbolic-ref --short HEAD 2>/dev/null || echo '<detached>')"; printf '%-16s %s\n' "git" "$(git status --short 2>/dev/null | wc -l | tr -d ' ') dirty file(s)"; printf '%-16s %s\n' "worktrees" "$(git worktree list --porcelain 2>/dev/null | awk '/^worktree /{n++} END{print n+0}')"; printf '%-16s %s\n' "builds" "$(find . -maxdepth 2 -type d -name meson-info -printf '%h ' 2>/dev/null | head -c 300)"; printf '%-16s %s\n' "harness" "$(.agents/tools/agents-sync.py --check 2>&1 | tail -1)"`

$ARGUMENTS

## What to produce

The skill's report format, and nothing else — seven or eight lines plus
whatever detail the proposed step needs:

```
Phase:            <bootstrap | analysis | bindings | machine-model | peripherals | interconnect | sync | ...>
Workspace:        <branch, dirty state, worktrees, configured build trees>
Gate:             <the store's open items, any decision waiting on the user, harness check>
Blocking now:     <open nodes needing the user or a decision, each with what it gates>
Ready to start:   <candidate next steps, dependency-ordered>
Proposed next:    <one step, with its verification method and whether it needs the heavy roster>
Deferred/blocked: <what you are deliberately not doing and why>
Tracker:          <the store's open nodes and the sweep result — what is unfinished, what lacks evidence>
```

Rules for this report specifically:

- **Prefer unfinished work over new work.** An open store node, a node
  closed on evidence that does not name a command, a handover whose
  "landed" claim has no commit behind it — all come before anything new.
- **Propose exactly one step**, with its verification method decided. If
  the method is not obvious, say so and ask rather than inventing one.
- **Do not start work.** Report, then wait — unless the user named the
  step in this session already, or passed it as an argument above.
- **pxdgen, qemu-old adoption analysis, pyqemu architecture, C/Python
  ownership, multi-instance isolation and security-boundary work use the
  heavy roster** (`qemu-implementer-heavy` / `qemu-explorer-heavy`).
  Say so in `Proposed next`.
- **Never propose a step that requires an unsigned design decision.**
  Name the decision and its alternatives instead.
- Cite the node ids and decision ids; do not restate their contents.