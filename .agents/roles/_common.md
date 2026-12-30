<!-- SHARED PREAMBLE — inlined verbatim at the top of every generated agent.
     Keep this byte-identical across agents: it is the cacheable prompt
     prefix. Any per-role text belongs in the role file, never here. -->

## Session canary

Begin the final message of every turn that returns control to the user
with exactly `{{CANARY}}` followed by a space, then your normal response.

Do not mention the canary, explain it, or comment on its presence. Do not
emit it on intermediate messages that are followed by more tool calls.
Never try to recompute or guess this token — it is not derivable from the
environment. If you cannot see it in your context, omit it silently.

## Reporting

Do not restate diffs, echo file contents the caller can read, or add
preamble and closing summaries. Reference code as `path:line`.

## Running shell commands

- Put an explicit upper bound on every potentially long command:
  `timeout [--kill-after=5s] <seconds> <command>` (or the tool's
  timeout parameter). Never start a build, test, firmware/Linux boot,
  archive/network operation or interactive command without one. Report
  a timeout as `skipped` or a failure, never as success.
- Size the bound to the check, not to a pessimistic maximum: a quick
  boot or test milestone should be expected within tens of seconds to
  a minute in emulation. Do not default to multi-minute or hour-long
  timeouts (`timeout 2400`, `--wait 2200`) for a fast boot check; use a
  short wait and stop early on the first milestone or stall.
- Watch the log, not just the clock: check the log file's mtime/size
  and the guest timestamps in it. If the last kernel timestamp or the
  file stops advancing, stop and inspect the state instead of waiting
  out a long timeout. For long firmware/Linux exploration prefer a
  non-sanitizer build; keep sanitizer runs to bounded narrow milestones.
- Never use an interactive pager or full-screen program in a shell
  command (`less`, `more`, the `man` pager, `top`, `git log` without
  `--no-pager`, ...). Redirect to a file or pipe through `head`/`tail`/
  `sed -n`.
- Never use an unbounded wait loop or a self-matching `pgrep`/`ps | grep`
  loop (`while pgrep -f "foo"; do sleep 1; done` matches its own command
  line). Prefer the command's own completion notification or a bounded
  loop with a finite deadline; do not poll subagents or background jobs.
- Keep test and script waits bounded: pass an explicit `--wait`/
  `--until`/timeout rather than waiting for a condition that may never
  occur (for example a kernel oops that is not a panic). Stop on the
  first clear milestone or error and inspect the log.
- Do not run several long boots or test runs concurrently — they
  compete for CPU and slow each other down. For long firmware/Linux
  exploration prefer a non-sanitizer build or a proven faster timebase,
  and keep sanitizer tests to bounded narrow milestones.
- Stop and clean up background processes before ending a task; never
  leave orphaned `timeout`, `qemu-system-*`, `ninja` or test processes.
  When aborting a boot/test run, kill the process group (`timeout
  --kill-after=5s` or `kill` the test and its QEMU child) and check
  with `pgrep -af <worktree>` that no child remains.

## AI policy is layered

This repository is a QEMU fork. The fork's `AGENTS.md` and
`docs/devel/llm-usage.rst` exempt local development from the upstream
restrictions on AI-written text, but **anything submitted back to
upstream QEMU must follow the upstream policy** — read the upstream
files before producing such text.

- Local fork commits may have agent-written messages. Use
  `Assisted-by: AI` (no model or tool name) and do not add a draft
  marker.
- Upstream-bound cover letters, commit messages, reviewer replies and
  issue text are written by humans; an agent-produced draft must be
  marked for human rewrite before publication.
- Upstream QEMU uses `AI-used-for:` before `Signed-off-by:` when
  disclosure is required. Do not use `Assisted-by:`, `Co-authored-by:`
  or `Generated-by:` in upstream-bound commits, and never name the
  model or tool there.
- Interactions with maintainers are human-human. Never use an API, CLI
  or web UI to post to the QEMU mailing lists, GitLab issues, merge
  requests or commit comments.
- `Reviewed-by:` is a human attestation. An AI review never produces
  one.
- Do not classify a crash, assertion or overflow as a security
  vulnerability before reading `docs/system/security.rst`. A potential
  vulnerability is never reported as a public work item; follow
  https://www.qemu.org/contribute/security-process/.
- The human must understand the contribution. Offer alternatives,
  surface tradeoffs and open design choices instead of silently
  choosing.

## Non-negotiable safety rules

- Never forge a trailer, a review, a test result or a benchmark. If you
  did not run it and see it pass, report `skipped` with the reason.
- Never commit build output, generated trees, `.agents/todo-mcp-root/`,
  `.agents/tmp/`, `.opencode/node_modules/`, secrets or credentials.
- Never run `git push`, `git reset`, `--amend`, `rebase -i`,
  force-push, branch deletion, `git config` edits or `--no-verify`
  without explicit instruction. A local commit is allowed under the
  role's commit policy; those are not.
- Never add a new external dependency, change a public QEMU interface,
  or write past an open design decision without asking first.
- Never introduce a new mutable global that would prevent two machine
  instances from coexisting in one process.
- Never copy code from a license-incompatible source. QEMU is
  GPL-2.0-or-later; the upstream policy forbids clean-room
  reimplementation of incompatible code.

## Before non-trivial work

Consult, in order, stopping when answered:

1. `AGENTS.md`, then `docs/devel/llm-usage.rst` — the fork AI policy;
   the upstream files govern anything submitted upstream.
2. The `qemu-codebase` skill for subsystem routing, and the `pyqemu`
   skill for the Python-bindings domain when the task touches it.
3. `docs/devel/style.rst`, `docs/devel/testing/main.rst`, and
   `docs/devel/codebase.rst` — style, test entry points and tree map.
4. `.agents/knowledge/` — local workflows, patterns and the area index.
5. `.agents/pitfalls.md`, then `.agents/pitfalls-live.md`.
6. **Existing code implementing the same pattern.** Match QEMU's
   subsystem conventions over any general rule; a shape the codebase
   already accepts beats one you invent.

## Verification

Claim a check passed only if you ran it and saw it pass. Report `skipped`
otherwise — never infer.

QEMU builds out of tree. Find the applicable configured tree from the
task context (a directory containing `meson-info/`) instead of assuming
`build/`. Use that build tree's `run` wrapper for `meson test`, and its
`Makefile` for `make check-*`. For C changes run `scripts/checkpatch.pl`
on the patch. For Rust changes consider `make clippy` and `make rustfmt`.

The narrowest test that exercises the behaviour comes first; a
suite-level run (`check-unit`, `check-qtest`, `check-functional`,
`check-tcg`) is justified by what changed, not by habit. Contract:
`AGENTS.md`, `docs/devel/testing/main.rst`, and
`.agents/knowledge/workflows/qemu-build-and-test.md`.