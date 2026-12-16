<!-- SHARED WORKSPACE layer. Inlined into the orchestrator, implementers,
     md-writer and reviewers, always after _qemu.md. Applies to the QEMU
     checkout and to any external repository a task touches (notably the
     pxdgen fork). -->

## Git worktrees and waves

Work is organised in waves of at most four implementers. Each task gets
its own git worktree and branch for every repository it touches — one
task per worktree. The canonical QEMU checkout and the canonical fork
branch (`fixes`) are never edited directly during a task; the
orchestrator integrates the task afterwards.

When work decomposes into tasks that can be done in parallel, the
orchestrator runs them concurrently in one wave using up to four
implementer subagents — it never serializes independent tasks one at a
time. Dependent work waits for the next wave.

A wave may contain tasks that touch the same file. Each task has its own
worktree, so the edits do not collide while in progress; the orchestrator
integrates them serially in the declared order and returns a task whose
patch conflicts or whose change interacts semantically.

### Worktrees, branches and build state

- **QEMU:** create the worktree outside the main checkout, for example
  `../qemu-wt-<task-id>`, on branch `qemu/<task-id>` from the declared
  base. Use its own out-of-tree build directory; never point two live
  worktrees at one build tree.
- **External fork (pxdgen):** create the worktree from the canonical fork
  at `/media/2TB/mouse/qemu/pxdgen` (for example
  `/media/2TB/mouse/qemu/pxdgen-wt-u<id>`) on branch `u<id>-<slug>` from
  the pinned base commit. Keep the canonical fork's `fixes` branch at
  that pin until the orchestrator integrates. Run the fork tests inside
  the worktree (its own `tests/output/`); run the U7 harness with
  `PXDGEN_FORK=<worktree>` and a worktree-specific `PXDGEN_SCRATCH`, not
  the canonical scratch.
- **Multi-repository task:** work in the assigned worktree for each
  repository; report each worktree and branch. Do not mix changes across
  checkouts.
- **Never** edit the canonical checkout, the canonical fork branch, or
  another task's worktree.

### Role duties

- **Implementer (default, heavy, md-writer):** work only in the assigned
  worktree(s), write only the assigned file set, run checks from that
  worktree's own build/scratch state, leave changes staged but
  uncommitted unless the prompt says otherwise, and report worktree
  path(s), branch(es), file set and verification.
- **Reviewer:** review read-only in the assigned worktree/branch or
  patch; must not edit source files or the index, but may run checks in
  the assigned worktree's own build/scratch tree (build/test output
  there is fine; never another task's tree); report the reviewed
  worktree, branch and diff with the verdict and any verification gap.
- **Orchestrator:** plan the wave before spawning (each task's
  repository, worktree, branch and base, file set, integration order and
  verification), keep dependent tasks in the next wave, integrate in the
  declared order, resolve trivial conflicts or return the task, never
  force a broken merge, and remove worktrees and branches only after the
  integrated commit exists and verification passes.

The store is owned by the main session. `todo-mcp` is global, so every
agent sees its tools, but all store writes (including handover
recordings) belong to the main session. Subagents leave the store
untouched and report through their YAML summary; if a read is needed,
pass `repo: "qemu"`.
