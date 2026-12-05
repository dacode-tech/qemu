opencode's task tool takes `subagent_type` and **has no `model`
parameter** — a model cannot be chosen per call. Models are bound to
named agents in `.agents/config/agent-rules.yaml` and propagated by
`.agents/tools/agents-sync.py`. Spawn by name only:

Default (DeepSeek) roster:

- `qemu-implementer` — code + tests for one scoped task in its own worktree
- `qemu-reviewer-primary` — deep correctness, lifecycle, concurrency and security review
- `qemu-reviewer-secondary` — build, tests, style, scope, ABI and policy review
- `qemu-explorer` — read-only search across QEMU and local knowledge
- `qemu-md-writer` — local documentation, knowledge notes, handovers, drafts

Opt-in heavy (Anthropic) roster:

- `qemu-implementer-heavy` — Opus implementer for pxdgen, C/Python ABI,
  QOM/lifetime, concurrency, multi-instance and security-boundary work
- `qemu-reviewer-heavy-primary` — Opus review, paired with the DeepSeek
  secondary whenever the heavy implementer wrote the change
- `qemu-explorer-heavy` — Opus read-only analysis of qemu-old, pxdgen,
  Renode, qemu-esp and the current tree

Selection rules:

- The orchestrator chooses the heavy roster for a task when the risk or
  ambiguity warrants it; the user may name it explicitly.
- pxdgen work, the first qemu-old/pxdgen/Renode analysis, the pyqemu
  adoption design, and any change to C/Python ownership or per-machine
  isolation go to the heavy roster by default.
- If `qemu-implementer-heavy` wrote the change, the review panel is
  `qemu-reviewer-heavy-primary` **and** `qemu-reviewer-secondary` — one
  Opus, one DeepSeek. Never replace one family with the other silently.
- Spawn both reviewers in one message so they run in parallel.
- If an Anthropic model is unavailable, say so and fall back to the
  default roster explicitly; do not silently substitute a different
  model and call it the heavy review.