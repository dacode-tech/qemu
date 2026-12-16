# QEMU/pyqemu agent harness

Local agent setup for this checkout. It is additive to QEMU's
`AGENTS.md`; QEMU policy remains authoritative.

## Layout

```
.agents/
├── config/agent-rules.yaml     # SINGLE SOURCE OF TRUTH: roles, models, providers, MCP, commands
├── roles/                      # prompt layers and role bodies
│   ├── _common.md              # shared preamble (cacheable prefix)
│   ├── _search.md              # map → grep → ast-grep policy
│   ├── _qemu.md                # QEMU/Cython conventions
│   ├── _workspace.md           # git worktrees, waves, reviewer read-only rules
│   ├── _delegation.opencode.md # agent names and roster rules
│   ├── orchestrator.md         # primary agent
│   ├── implementer.md          # default implementer
│   ├── implementer_heavy.md    # Opus implementer
│   ├── md_writer.md            # local documentation
│   ├── explorer.md             # default read-only search
│   ├── explorer_heavy.md       # Opus read-only analysis
│   └── reviewer.md             # reviewer checklist (default and heavy)
├── commands/todo-next.md       # slash-command body
├── skills/
│   ├── qemu-codebase/          # upstream QEMU navigation skill (leave as upstream)
│   ├── pyqemu/                 # Python bindings domain knowledge
│   ├── todo-next/              # cold-start next-step report and exit gate
│   └── md-writer/              # local documentation skill
├── knowledge/                  # workflows, patterns, INDEX
├── task-templates/             # implement-file, implement-module, write-tests, review-code
├── sgrules/                    # ast-grep project rules (empty at bootstrap)
├── pitfalls.md                 # confirmed lessons
├── pitfalls-live.md            # in-flight lessons
├── decisions.md                # open and signed local design decisions
├── handover/                   # frozen E<n>.md history (live handover: the store)
├── todo-mcp-root/              # gitignored todo-mcp store
├── tmp/                        # gitignored scratch
├── tools/agents-sync.py        # generates .opencode/ and .mcp.json
└── skill-base.md               # mandatory protocols every skill inherits
```

Generated, do not hand-edit:

```
.opencode/opencode.json
.opencode/agent/*.md
.opencode/commands/*.md
.mcp.json
```

## Agents

Default roster (DeepSeek, `alibaba-personal-plan`):

- `qemu` — orchestrator, primary agent
- `qemu-implementer` — code + tests in a worktree
- `qemu-reviewer-primary` — deep correctness/lifetime/concurrency/security
- `qemu-reviewer-secondary` — build/tests/style/scope/ABI/policy
- `qemu-explorer` — read-only search
- `qemu-md-writer` — local documentation

Opt-in heavy roster (Anthropic):

- `qemu-implementer-heavy` — Opus for pxdgen, C/Python ABI, QOM/RCU/BQL
  lifetime, multi-instance isolation, security-boundary work
- `qemu-reviewer-heavy-primary` — Opus review
- `qemu-explorer-heavy` — Opus deep analysis of qemu-old, pxdgen,
  Renode, qemu-esp

Selection rule: the orchestrator chooses the heavy roster for
high-risk work or when the user asks. If `qemu-implementer-heavy` wrote
the change, the review panel is `qemu-reviewer-heavy-primary` **and**
`qemu-reviewer-secondary` — one Opus, one DeepSeek. Never substitute one
family for the other silently. Work that can be done in parallel runs in
parallel: independent tasks go in one wave of up to four implementer
subagents, each in its own worktree, and dependent work waits for the
next wave.

To switch a role's family, edit its `alias:` in
`.agents/config/agent-rules.yaml` and re-sync. Provider mapping lives in
`harness.provider_for`; role-level `provider:` overrides it.

## MCP servers

- `todo-mcp` — the tracker of record, rooted at
  `.agents/todo-mcp-root`, repo `qemu`. It is a global server, so every
  agent sees the tool surface; the orchestrator has an explicit allow
  and its native todo tool is denied. The main session owns the store
  writes (including handover recordings: `handover_add`, `handover_show`,
  `handover_list`); subagents report findings through their YAML summary.
- `ast_grep` — structural search over C/Python/Cython. Wired for the
  coding and search roles, denied globally.

The MCP entries are generated into `.opencode/opencode.json` and
`.mcp.json`.

## First run in a new store

The store root is created on the first write. Register this checkout
once through the wired MCP tool:

```
repo_register { "slug": "qemu", "name": "qemu", "path": "<absolute repo root>" }
```

Then `todo-mcp --root .agents/todo-mcp-root --repo qemu progress`
answers instead of `unknown id: qemu`. Do this before adding epics.

## Regenerating the adapters

```bash
.agents/tools/agents-sync.py            # write
.agents/tools/agents-sync.py --check    # fail if stale
.agents/tools/agents-sync.py --show     # print role/model bindings
```

After editing `.agents/config/agent-rules.yaml`, the role files under
`.agents/roles/`, or a command body under `.agents/commands/`, run the
generator. Do not hand-edit `.opencode/` or `.mcp.json`.

## Slash commands

- `/todo-next` — read the store and the live handover recording, report
  what is blocked, propose one step, then stop. There is deliberately no
  `/todo-close`; the exit gate is part of the `todo-next` skill.

## Local records

- `.agents/decisions.md` — signed decisions and open alternatives
- `.agents/handover/E<n>.md` — frozen per-epic handover history; the
  live handover is the store's latest `handover_show` recording
- `.agents/knowledge/` — workflows, patterns, index
- `.agents/pitfalls*.md` — lessons

The todo-mcp store is the tracker of record (tasks, decisions, waves and
handover recordings) even though it lives inside the checkout. It is
gitignored; reproducible artifacts (decisions, fixtures, the frozen
handover history) stay in git.

## Policy reminder

QEMU's `AGENTS.md` and `docs/devel/llm-usage.rst` govern publication:

- no automated posting to mailing lists, GitLab issues, MRs or comments;
- cover letters, commit messages, review replies and issue text are
  human-written; local agent drafts must be marked for rewrite;
- `AI-used-for:` is the only AI disclosure; no model or tool names, no
  `Assisted-by`/`Co-authored-by`/`Generated-by`;
- AI reviews never produce `Reviewed-by:` trailers;
- potential vulnerabilities follow the confidential security process.