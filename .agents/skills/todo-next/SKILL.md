---
name: todo-next
description: "Resume QEMU/pyqemu work from a cold start. Reads the todo-mcp store and the live epic's handover recording, reports what is blocked on what, proposes the single next actionable step, and names the verification method. Use at the start of a session or any time you need to know what to work on next. There is no separate close command; delivery rules are in the exit gate below."
---

# todo-next — find and start the next step

## Purpose

This skill answers two questions:

1. **What is the next thing to do, and is anything blocking it?**
2. **What must be true before that work counts as delivered?**

It is a **read-and-report** skill first. Do not start implementing until
step 5 has produced an agreed next step.

## How it is invoked

`/todo-next` loads this skill and injects the live state (the store, the
workspace and the harness check). Read the live epic's handover with
`handover_show`; when invoked directly rather than through the command,
run steps 1–3 yourself.

**Prefer unfinished work over new work.** An open store node, a node
closed on evidence that does not name a command, a handover whose
"landed" claim has no commit behind it — all of those come before
anything new. A half-finished unit of work is the most expensive thing
in the repository.

## Procedure

Run these in order. Steps 1–3 are reads and can be batched.

### 1. Read the store (the tracker of record)

This repo's nodes live in `.agents/todo-mcp-root` under the `qemu` slug.
Query it; do not parse anything:

```
todo-mcp --root .agents/todo-mcp-root --repo qemu progress --json
```

If the store answers `unknown id: qemu`, the checkout is not registered
yet. Register it once through the MCP tool before querying:

```
repo_register { "slug": "qemu", "name": "qemu", "path": "<absolute repo root>" }
```

Then re-run the query. Do not create epics or tasks before the repo is
registered.

For live detail, use the wired `todo-mcp_*` MCP tools:

- `status_summary` — the open/closed roll-up per epic
- `next_task` — the dependency-correct answer to "what now"
- `task_list` / `task_show` — the open nodes, their `verify` and their
  evidence

Also run `.agents/tools/agents-sync.py --check` and look at `git status`.

### 2. Read the live epic's handover

`handover_show` with the live epic's id — the store's latest recording
for that scope. Sessions are epic-scoped (the work-stream rule), so the
recording a cold session reads first is its own epic's; `handover_list`
shows every scope. It carries the handover shape — workspace, landed,
next step, blocked on the user, unverified. The
`.agents/handover/E<n>.md` files are frozen history, migrated once
(`qemu:H2`–`qemu:H7`, 2026-12-16; `qemu:H1` is an earlier E2 recording);
never read them as current state.

### 3. Check the working tree

```bash
git status --short | head
git worktree list
```

A clean tree with open nodes means recorded work not yet committed, or
committed work the nodes do not know about — say which. A dirty worktree
that is not named in the store is either unrecorded work or debris; say
which before proposing anything.

### 4. Determine the phase

Look at the repo and the store, not at a doc:

- **bootstrap** — the harness is being created; no pyqemu code in this
  checkout yet.
- **analysis** — qemu-old/pxdgen/Renode/qemu-esp are being mapped into a
  plan; this uses the heavy roster.
- **bindings** — `.pxd`/`.pyx` generation and the low-level module.
- **machine-model** — Python machine definitions, SVD ingestion.
- **peripherals** — Python device hosting.
- **interconnect** — local/remote instance links.
- **sync** — performance vs clock-synchronized modes.

The phase is descriptive, not a permission slip. Never write past an
unsigned design decision.

### 5. Propose the next step, then stop and agree

Emit the report below and **wait for confirmation** before doing the
work. The exception is a step the user has already asked for in this
session.

## Report format

```
Phase:            <bootstrap | analysis | bindings | machine-model | peripherals | interconnect | sync>
Workspace:        <branch, dirty state, worktrees, configured build trees>
Gate:             <the store's open items, any decision waiting on the user, harness check>
Blocking now:     <open nodes needing the user or a decision, each with what it gates>
Ready to start:   <candidate next steps, dependency-ordered>
Proposed next:    <one step, with its verification method and roster (default/heavy)>
Deferred/blocked: <what you are deliberately not doing and why>
Tracker:          <the store's open nodes and the sweep result — what is unfinished, what lacks evidence>
```

Seven or eight lines plus whatever detail the proposed step needs. Cite
the node ids and decision ids; do not restate their contents.

## The exit gate — work is not delivered until this passes

There is no `/todo-close` command. This checklist is the close.

Before reporting any unit of work as done, in this order:

1. **Close the store nodes with real evidence.** Every unit of work
   this session finished is `task_update` → `status: closed` with
   `evidence` naming the command that was run and what it printed.
   The domain refuses a close without evidence, so the discipline is
   enforced at the write. A node whose `verify` was never set cannot
   close honestly — decide the verification when the node is *created*
   (`task_add` carries `verify`).
2. **Run the sweep.** `status_summary` + `next_task` over the repo, read
   against what this session actually delivered. The store cannot see
   `git log` — your delivery knowledge is the cross-check. Disposition
   every open node you touched: closed with evidence, blocked with a
   note, or left open with its consumer named. Never report success over
   an undispositioned node.
3. **The epic's handover moved.** The store's latest recording for the
   epic (or wave) is this session's state in the handover shape, written
   with `handover_add`; the `.agents/handover/E<n>.md` files are frozen
   history. New findings and debt become store nodes (`kind: finding` /
   `kind: debt`), not prose — the handover is state, not a ledger.
4. **If a decision was signed off:** record it in
   `.agents/decisions.md`, execute its work order, and move the design
   note it gates in the same change.
5. **If a fact was established the hard way** — a measured number, a
   protocol quirk, a QEMU global that blocks isolation — it goes into
   the relevant local note or the design record, not only into a commit
   message.
6. **A performance unit cites its run.** The exact command, hardware,
   build configuration, topology and raw output. A number without a run
   is a hypothesis.
7. **Code gates, if and only if code was written:** `scripts/checkpatch.pl`
   → build the affected targets → the narrowest unit/qtest/tcg/
   functional/Python test → the broader suite justified by the change →
   sanitizers for lifetime work. Report each as pass / fail /
   **skipped**.
8. **Dual AI review before a code commit.** Default panel
   `qemu-reviewer-primary` + `qemu-reviewer-secondary`. If the heavy
   implementer wrote the change, the panel is
   `qemu-reviewer-heavy-primary` + `qemu-reviewer-secondary` — one
   Opus, one DeepSeek.
9. **Commit locally.** Inspect `git status` and `git diff`, stage only
   intended files, one logical change per commit, QEMU-style subject,
   `Signed-off-by:` from the configured human identity, `AI-used-for:`
   when agent content is included, and the draft marker in the body.
   Report the hash. The human rewrites the message before publication.
10. **Hand over** — write the next session's starting point in the shape
    below, both in chat and into the store with `handover_add` against
    the epic (or wave) scope. This is the last step, not an optional
    courtesy.

If a step could not be run, report it as `skipped` and say why. Never
imply a check passed that you did not run.

## Handover — the last thing a session produces

Every session ends with a handover, in chat *and* recorded in the store
with `handover_add` against the epic (or wave) scope. The two are the
same content; the chat copy is for the user, the store copy is for
whoever opens this repository next — possibly on another machine.

```
Workspace:    branch, clean or dirty, worktrees, build trees, anything
              the next session must install or configure first
Landed:       what was delivered, with the commit hash — or plainly
              "nothing landed"
Next step:    the one thing to do next, why it and not the alternative,
              and what it needs that is not already true
Blocked on you: the open decisions, each with what it gates
Unverified:   what is asserted but not proven — a gate that was skipped,
              a behaviour never run, a benchmark never reproduced
```

Three rules that make it worth reading:

- **State what is unverified before what is finished.**
- **Name the next step and its alternative.**
- **Prefer a command to a description.**

## Hard rules

1. **Never write code past an unsigned design decision.** Name the
   decision and the alternatives instead.
2. **The store is the tracker of record — tracking is mandatory.**
   Open a node (`task_add` with `verify`) whenever the work has more
   than three steps, spans more than one file, spawns a subagent,
   records a finding, or takes on debt. Arcs are epics (`epic_add`);
   work units, findings and debt are tasks with the right `kind`.
3. **The handover is an exit gate on every delivery.**
4. **Evidence over inference.** A build, test, benchmark or "it works"
   claim is backed by a command that was run and cited, or marked as
   inference.
5. **The design moves only by user decision.**
6. **No forged trailers and no AI-written maintainer text.** QEMU's
   `AI-used-for:` is the only AI disclosure; `Reviewed-by:` is human.
7. **Adding an external dependency, changing a public interface, or
   changing a settled design shape requires asking first.**
8. **pxdgen, qemu-old analysis, pyqemu architecture, C/Python
   ownership, multi-instance isolation and security-boundary work use
   the heavy roster.** If the Anthropic provider is unavailable, say so
   and fall back explicitly; do not silently substitute.

## The record homes — do not conflate them

| | the store | `.agents/decisions.md` + design notes |
|---|---|---|
| Lives at | `.agents/todo-mcp-root`, per-repo | this repo, committed |
| Scope | epics, work units, findings, debt — and the epic's handover recordings | signed decisions, the normative local design |
| Updated by | `task_add` / `task_update` / `handover_add` through the wired tools | whoever delivers the decision's work order |
| Answers | "what is open, what is verified, what is next" — and "where did this epic stand" | "what was decided, and why" |

The handover recording is the narrative surface — state, not reasoning.
An instruction to "record it" is ambiguous between the store and the
decision record: if context does not settle it, **ask**.

## Where things live

| Need | Path |
|---|---|
| QEMU participation and AI policy | `AGENTS.md`, `docs/devel/llm-usage.rst` |
| QEMU subsystem map and docs | `docs/devel/codebase.rst`, `docs/devel/style.rst`, `docs/devel/testing/main.rst` |
| The tracker of record | `.agents/todo-mcp-root` via `todo-mcp --root .agents/todo-mcp-root --repo qemu` or the wired `todo-mcp_*` tools |
| The live epic's handover | the store — `handover_show` (frozen history: `.agents/handover/E<n>.md`) |
| Open decisions | `.agents/decisions.md` |
| Domain knowledge | `.agents/skills/pyqemu/SKILL.md` |
| Search policy | `.agents/roles/_search.md` |
| Coding conventions | `.agents/roles/_qemu.md` |
| Build and test recipe | `.agents/knowledge/workflows/qemu-build-and-test.md` |
| Parallel worktrees | `.agents/knowledge/workflows/parallel-worktrees.md` |
| Tracking convention | `.agents/knowledge/workflows/task-tracking.md` |

## Before writing code

Load the `qemu-codebase` skill for navigation and the `pyqemu` skill for
the bindings domain. Read the QEMU subsystem docs the task names and
`.agents/roles/_qemu.md` for conventions. Then read the design record
the task implements. Never guess at a decision the user has not signed.