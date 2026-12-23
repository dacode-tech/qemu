# Upstream todo (local record)

## When to Use

Consult this note when considering whether a fork change should be
submitted upstream. It records upstream candidates from fork work; it is
not a commitment to submit them.

Upstreaming changes is **not currently a priority** (user, 2026-12-23).
Local patches stay in the fork, and this is only a record to revisit
later.

## Policy reminder

Read `AGENTS.md` and `docs/devel/llm-usage.rst` before preparing any
upstream-bound text. The upstream repository's `AGENTS.md` and
`docs/devel/llm-usage.rst` govern anything submitted upstream
(`AGENTS.md:8-10`, `docs/devel/llm-usage.rst:9-11`).

- Upstream-bound submission text — commit messages, cover letters,
  issue replies — is human-written. An agent-produced draft carries the
  draft marker until a human rewrites it for publication
  (`.agents/roles/_common.md:31-33`).
- Upstream commits use `AI-used-for:` before `Signed-off-by:`
  (`.agents/roles/_common.md:34-38`). Do not use `Assisted-by:`,
  `Co-authored-by:` or `Generated-by:` there, and never name a model or
  tool.
- Agents never post to QEMU mailing lists, GitLab issues, merge requests
  or commit comments (`.agents/roles/_common.md:38-40`).
- The security boundary is `docs/system/security.rst`; do not classify
  a bug as a vulnerability before reading it.

## Candidates

### U337 — QAPI conditional enum-member features fix

- Local commit: `7d6bb764d4` ("qapi: guard conditional enum member
  features in generated code").
- Files: `scripts/qapi/types.py`,
  `tests/qapi-schema/qapi-schema-test.json`,
  `tests/qapi-schema/qapi-schema-test.out`; new schema test enum types
  `FeatureEnum2` and `FeatureEnum3`
  (`tests/qapi-schema/qapi-schema-test.json:344,351`).
- Nature: generic QAPI generator fix, an upstream candidate.
- Status: local patch kept in the fork; no submission now.

### U335 — QMP event before the greeting (`-qmp ...,server=on`)

- Task: `qemu:U335` (store); local fix landed.
- Local commit: `3b2e692f1b` ("monitor/qmp: prevent events before the
  QMP greeting").
- Cause: `MonitorQMP.commands` was NULL until the first
  `CHR_EVENT_OPENED`, so `monitor_qmp_emit_event` let events through.
  With `-qmp unix:...,server=on,wait=off`, a startup `RESUME` event
  could reach a client accepted before the monitor finished setting up
  its handlers, arriving ahead of the QMP greeting (the U329 endpoint
  test saw it as a stray message).
- Fix: start the monitor in capabilities-negotiation mode in
  `monitor_qmp_init` (`monitor/qmp.c:163`), suppressing events until the
  greeting has been sent. The new `qmp/greeting-first` qtest
  (`tests/qtest/qmp-test.c:542`) connects early and checks the first
  message is the greeting; the `tests/pyqemu/test_link_netdev.py:123`
  docstring is corrected to describe this cause.
- Open debt: `qemu:U340` — the reconnect path is still unguarded;
  `CHR_EVENT_CLOSED` does not reset `commands`, so a reconnecting client
  can still receive an event before its greeting, and the event
  check/write is not atomic under `mon_lock`.
- Nature: pre-existing QEMU race; local fix, an upstream candidate.
- Status: local patch kept in the fork; no upstream report or
  submission now.

## Status

Revisiting these entries is deferred until the user prioritizes
upstreaming. Until then, the local patches remain in the fork.

## References

- `AGENTS.md` — fork/upstream AI policy split
- `docs/devel/llm-usage.rst` — AI-generated content policy pointer
- `.agents/roles/_common.md` — shared AI policy layer
- `.agents/decisions.md` — local decision record
