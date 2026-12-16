# Skill Base — Mandatory Pre-Task Protocols
# Template version: 0.1
#
# This file is the **base instruction set** every domain SKILL.md inherits.
# Domain skills (`.agents/skills/<name>/SKILL.md`) MUST link this file at the
# top of their orchestration section and MUST follow these protocols before
# doing any non-trivial work — orchestrator and workers alike.
#
# Do not duplicate its content into individual skills; reference it instead.

---

## ⚠️ MANDATORY: Pre-Task Knowledge Search

**Applies to: orchestrator and workers, before every task — not only when
spawning workers.** Workers receive these files in their prompts; the
orchestrator must consult them itself before making plan-level decisions.

### Order of consultation

1. **QEMU policy** — `AGENTS.md` and `docs/devel/llm-usage.rst`. These
   govern what may reach maintainers. If a task would violate them,
   stop and surface it.

2. **The subsystem map and docs** — `docs/devel/codebase.rst`,
   `MAINTAINERS`, the `qemu-codebase` skill, and the focused doc for the
   abstraction the task touches (`qom.rst`, `qdev-api.rst`,
   `memory.rst`, `reset.rst`, `rcu.rst`, `atomics.rst`,
   `multiple-iothreads.rst`).

3. **The design record** — `.agents/decisions.md` and the live epic's
   handover recording (the store's latest, read with `handover_show`;
   the `.agents/handover/E<n>.md` files are frozen history). If a
   decision is unsigned, stop and name it; do not implement past it.

4. **The nearest precedent** — find the existing QEMU code that already
   does this kind of thing and imitate it. A shape the codebase already
   accepts beats one you designed.

5. **Area documentation** — if an `AGENTS.md` covers the area, read it
   first; look it up in `.agents/knowledge/INDEX.md`, do not guess
   whether one exists.

6. **Workflow knowledge** — for any recurring procedure (build gates,
   worktrees and waves, tracking, pyqemu analysis), read the matching
   article in `.agents/knowledge/workflows/`.

7. **Pitfalls** — read the relevant sections of `.agents/pitfalls.md` and
   **ALL** entries in `.agents/pitfalls-live.md` matching the area.

### Failure mode this prevents

Re-inventing a shape the project already has — a second memory-region
helper, a hand-rolled QOM lifetime, an ad-hoc build script beside the
Meson tree, or a second binding generator beside pxdgen.

**Always read the subsystem docs and the local design record first.**

---

## ⚠️ MANDATORY: Canonical Commands — Do Not Reinvent

| Need | Canonical command | Forbidden alternative |
|------|-------------------|------------------------|
| Style gate | `scripts/checkpatch.pl --no-signoff <patch>` | eyeballing whitespace |
| Build (iterating) | `ninja -C <build> <target>` | full rebuild in the inner loop |
| Build (final) | `ninja -C <build>` | — |
| Unit tests | `make -C <build> check-unit` | ad-hoc test binaries |
| qtest | `make -C <build> check-qtest-<target>` | running the emulator manually |
| Functional tests | `make -C <build> check-functional-<target>` | ad-hoc shell scripts |
| TCG tests | `make -C <build> check-tcg-<target>` | — |
| Meson suite | `<build>/run meson test <suite>` | invoking pytest without the build env |
| Python tests | `python3 -m pytest <path>` | ad-hoc asserts |
| Rust checks | `make -C <build> clippy && make -C <build> rustfmt` | hand-linting |
| Maintainer | `scripts/get_maintainer.pl --nogit -f <path>` | guessing from memory |
| Code search | the three-layer policy in `.agents/roles/_search.md` | an unscoped repo-wide grep |
| Task tracking | the wired `todo-mcp_*` tools (convention: `.agents/knowledge/workflows/task-tracking.md`) | ad-hoc markdown checklists |
| "What do I do next?" | `/todo-next` | guessing from the handover alone |
| Harness adapters | `.agents/tools/agents-sync.py` | hand-editing `.opencode/` |
| Worktrees and waves | independent tasks run concurrently as a wave of up to four implementer subagents, one worktree/branch per task per repository (`.agents/roles/_workspace.md`, `.agents/knowledge/workflows/parallel-worktrees.md`) | serializing independent tasks or sharing a live build tree/scratch |

Find the configured build tree by looking for a directory containing
`meson-info/`; do not assume `build/` exists or is current. Pipe long
output: `2>&1 | tail -c 5000`.

A gate you did not run is **`skipped`**, never `pass`. Anything that
needs a particular target, hardware, emulator or sanitizer is honestly
`skipped` when absent, with the reason.

If a task seems to require a non-canonical tool, **first** grep
`.agents/knowledge/workflows/` and `.agents/pitfalls-live.md` for the
canonical recipe. If it truly is missing, propose adding a knowledge
article — do not silently invent an ad-hoc alternative.

---

## ⚠️ MANDATORY: Review Before Every Code Commit

When `review.dual_review: true` in `.agents/config/agent-rules.yaml`,
every code commit requires sign-off from BOTH reviewers.

Default panel:

- `qemu-reviewer-primary` (DeepSeek)
- `qemu-reviewer-secondary` (DeepSeek)

Heavy panel — whenever `qemu-implementer-heavy` wrote the change, or the
user asks for an Opus review:

- `qemu-reviewer-heavy-primary` (Opus)
- `qemu-reviewer-secondary` (DeepSeek)

One Opus, one DeepSeek. Never substitute one family for the other
silently. If the Anthropic provider is unavailable, say so and fall back
explicitly.

**AI reviews never produce `Reviewed-by:` trailers.** QEMU's
`Reviewed-by:` is a human attestation. The orchestrator records the
review outcome in the store/handover, not in a forged trailer.

Exempt from the AI panel — not from verification, and not from human
review before publication:

- Documentation-only changes (`.agents/`, local markdown)
- Task tracker updates
- Knowledge-base updates
- Generated adapters (`.opencode/*`, `.mcp.json`)

---

## ⚠️ MANDATORY: What never appears in anything we write

No commit message, code comment, markdown file or TODO entry may contain
`Assisted-by:`, `Co-authored-by:`, `Generated-by:`, a model name, or a
tool attribution. QEMU's `AI-used-for:` trailer is the only permitted AI
disclosure, and it names an area (`code`, `tests`, `docs`), never a model
or tool.

No secret, credential, session token or private key appears in a log, a
test fixture, a document or a commit.

Maintainer-facing text (cover letter, commit message, review reply, issue
text) is human-written. Agent drafts must be marked as requiring human
rewrite before publication.

Potential vulnerabilities are not reported publicly. Read
`docs/system/security.rst` and follow
https://www.qemu.org/contribute/security-process/.

---

## Post-Task: Knowledge Evolution

After each successful commit, assess whether the task surfaced:

1. **A reusable code shape** (how a qdev device is added, how a Python
   peripheral is hosted, how a `.pxd` is cut) → an article in
   `.agents/knowledge/patterns/`.
2. **A new procedure** (how to regenerate bindings, how to build a
   target subset, how to run a sanitizer) → an article in
   `.agents/knowledge/workflows/`.
3. **A trap you fell into** → an entry in `.agents/pitfalls-live.md`, in
   the format that file's header defines.
4. **A fact established the hard way** — a QEMU global that blocks
   multi-instance use, a measured build cost, a pyqemu ownership bug →
   into the design record or the relevant local note, not only into the
   commit.
5. **A plan-level discovery** → propose an update to the live epic's
   handover recording (`handover_add`) or `.agents/decisions.md` to the
   user. The design does not move silently.
6. **A canonical-tool rediscovery** → `pitfalls-live.md`, and if the
   recipe is short, into the relevant workflow article.
7. **A recurring convention that reviewers keep enforcing by hand** →
   propose promoting it into `.agents/roles/_qemu.md` or
   `.agents/pitfalls.md`.

Commit knowledge and doc updates with a `docs:` or `knowledge:` prefix
where the repo style allows; they are exempt from the AI panel but still
need human review before publication.

Skip this step only when the task was purely mechanical with no new
learnings.

---

## Reference files (loaded into worker prompts)

| File | Contents |
|------|----------|
| `.agents/skill-base.md` | THIS FILE — base instructions every skill inherits |
| `.agents/roles/orchestrator.md` | Routing, waves, worktrees, escalation, verdict merge |
| `.agents/roles/implementer.md` | Default worker standards, output format |
| `.agents/roles/implementer_heavy.md` | Heavy worker standards |
| `.agents/roles/reviewer.md` | Review checklist, verdict format, severity guide |
| `.agents/roles/_qemu.md` | QEMU/Cython conventions, architecture, security |
| `.agents/roles/_workspace.md` | Git worktrees and waves: one worktree per task per repository, up to four parallel implementer subagents, build/scratch isolation, reviewer read-only |
| `.agents/knowledge/` | Workflows and patterns; index in `INDEX.md` |
| `.agents/pitfalls.md` | Fixed lessons |
| `.agents/pitfalls-live.md` | Adaptive, in-flight lessons |
| `.agents/config/agent-rules.yaml` | Roles, models, commands, review config, escalation, gates |
| `.agents/commands/*.md` | Slash-command prompt bodies (rendered into `.opencode/commands/`) |
| `AGENTS.md` | QEMU participation policy — authoritative |
| `docs/devel/llm-usage.rst` | QEMU AI disclosure policy — authoritative |

---

## How a domain skill inherits this

A domain `SKILL.md` MUST contain, near the top of its orchestration
section:

```markdown
## Inherited base instructions

This skill inherits the mandatory protocols in
[`.agents/skill-base.md`](../../skill-base.md):

- **Pre-task knowledge search** — policy, subsystem docs, design record, pitfalls
- **Canonical commands** — QEMU build/test gates and harness tools
- **Mandatory review** — dual AI review; heavy panel for heavy work
- **QEMU policy** — no AI-written maintainer text, `AI-used-for:` only
- **Post-task knowledge evolution** — capture patterns, workflows, pitfalls

**Read `.agents/skill-base.md` in full before resuming work in this skill.**
```

The skill itself adds only domain-specific content on top of this base.