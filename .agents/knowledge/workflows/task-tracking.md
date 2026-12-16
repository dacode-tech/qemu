# Task tracking

## When to use

Always, once work has more than three steps. This article defines the
convention concretely, so nobody has to infer it from the tool surface.

## The record homes

The store is the tracker of record. This checkout's nodes live in
`.agents/todo-mcp-root` under the `qemu` slug, and session work is
tracked through the wired `todo-mcp_*` tools. The native todo tool stays
denied for the orchestrator — the MCP server is that role's wired todo
surface.

| | the store | `.agents/decisions.md` + design notes |
|---|---|---|
| Lives at | `.agents/todo-mcp-root`, per-repo | this repo, committed |
| Scope | epics, work units, findings, debt — and the epic's handover recordings | signed decisions, the normative local design |
| Updated by | `task_add` / `task_update` / `handover_add` | the decision's work order |
| Answers | "what is open, what is verified, what is next" — and "where did this epic stand" | "what was decided, and why" |

The handover recording is the narrative surface: `handover_add` against
the epic or wave scope, the latest per scope is current. The pre-D33
`.agents/handover/E<n>.md` files were migrated once (`qemu:H2`–`qemu:H7`,
2026-12-16; `qemu:H1` is an earlier E2 recording) and are frozen history —
never write to them.

Reasoning never goes in the store or the handover recording — it goes in
`.agents/decisions.md` or the relevant design note. The store and its
handover recordings are state.

## The node mapping

| Work shape | Store shape |
|---|---|
| an arc (a phase's work-stream, e.g. "pxdgen analysis") | an epic — `epic_add` at arc start, closed when its tasks close |
| a task | a task — `task_add`, **one reviewable commit** |
| a gate | a task with `kind: gate` |
| a finding | a task with `kind: finding` |
| debt | a task with `kind: debt` |

The id vocabulary is the store's own numbering, prefixed `qemu:` (e.g.
`qemu:T7`). External references (a QEMU doc section, a handover
recording, a benchmark run) go in the node's `references`.

## The session-tracking convention

- **`task_add` with `verify` decided up front.** The domain does not
  enforce verify-at-creation — the sweep catches a close whose verify
  was never set, and the convention is to decide the method when the
  node is created, not when it is closed. If the method is not
  obvious, ask; do not write a placeholder and move on.
- **`task_update` → `status: closed` with `evidence`** — the domain
  refuses the close without it. Evidence names the command that was
  run and what it printed, never a restatement of the title.
- **`task_update` → `status: blocked` with `note`** — the domain
  requires the note. An unexplained block is indistinguishable from an
  abandoned node.
- Findings and debt are recorded **as they appear**, mid-session: a
  shortcut written down is a decision; one that is not is a defect
  waiting to be rediscovered.

## The sweep

At session end, run `status_summary` and `next_task` over the repo and
read the open nodes **against what this session actually delivered**.
The store cannot see `git log` — the session's delivery knowledge is the
cross-check. Disposition every open node you touched:

- work finished → closed with evidence
- work stopped → blocked with a note naming what it is blocked on
- work still owed → left open, with the consumer named
- a record gone stale (the work landed in git but the node never
  moved) → closed with the evidence, or marked `wontfix` with a note

**Never report work complete over an undispositioned node.**

## Every node needs a `verify` when it is created

Acceptable verification methods on this project:

| Method | Example |
|---|---|
| A unit test | `make -C build check-unit` |
| A qtest | `make -C build-qtest check-qtest-arm` |
| A TCG test | `make -C build check-tcg-arm` |
| A functional test | `make -C build check-functional-arm` |
| A build gate | `ninja -C build` clean |
| A style gate | `scripts/checkpatch.pl --no-signoff <patch>` clean |
| A Python test | `python3 -m pytest <path>` |
| A sanitizer run | the exact ASan/UBSan command and result |
| A harness check | `.agents/tools/agents-sync.py --check` |
| A store query | `todo-mcp --root .agents/todo-mcp-root --repo qemu progress --json` shows the node closed |
| A doc assertion | "the pyqemu skill's reference table cites the new path" |
| `manual:` | `manual: a human reads the binding diff against the C header` |

## How a session flows

```
user asks something
  → epic_add (if a new arc) / task_add with verify
  → work happens; findings and debt recorded as they appear
  → task_update → closed with evidence
  → the sweep: status_summary + next_task read against the deliveries
  → handover_add records the session entry against the epic's (or wave's) scope
  → a hard-won fact goes into the design record
  → a signed decision executes its work order
  → local commit with AI-used-for and the draft marker
```

`/todo-next` reads the store and the handover, and proposes one step.

## Commit policy

The orchestrator commits locally after dual AI review. The commit
message is a draft for the human:

- QEMU subject: `subsystem: imperative summary`, at most 72 characters,
  no trailing period; body wrapped at 76.
- `Signed-off-by:` from the configured human identity (DCO).
- `AI-used-for: code|tests|docs` before `Signed-off-by:` when agent
  content is included. No model or tool name anywhere.
- Include the configured draft marker in the body. The human rewrites
  the message before posting upstream.
- Never add `Reviewed-by:` from an AI review, `Assisted-by:`,
  `Co-authored-by:` or `Generated-by:`.

## Pitfalls

- **Closing a node with its own title as evidence proves nothing.**
  "Implemented the binding" is a restatement. "`make -C build
  check-unit`: 42 passed; `python3 test.py`: the machine boots to the
  expected PC" is evidence.
- **One task per git worktree; separate tasks may touch the same file.**
  Each task works in its own worktree and branch per repository it
  touches, and the orchestrator integrates overlapping files serially in
  a declared order. Two tasks sharing a worktree, build tree or scratch
  directory is the decomposition mistake; the wave is recorded in the
  store.
- **The store is inside the checkout but not in git.** Its durability
  is the directory's, not git's. Anything that must be reproducible
  from a fresh clone (fixtures, design notes, the frozen handover
  history) stays in git; the store holds the tracking state (handover
  recordings included) and is gitignored.
- **A render is not a record.** `progress --json` is a rendering of the
  store, never a source of it. If a rendering disagrees with the store,
  the store wins.
- **Read-your-writes.** After a mutation, answer from the same
  session's tools, not from a second process spawned before the write
  landed.

## References

- `.agents/skills/todo-next/SKILL.md` — the procedure and the exit gate
- `.agents/roles/orchestrator.md` — when to open a node, how to size work
- `.agents/decisions.md` — the decision record