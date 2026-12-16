# Parallel worktrees — up to four implementers per wave

## When to use

When the orchestrator has two to four tasks that can be verified
separately, they run concurrently in one wave: a wave is one set of at
most four implementers running in parallel. One task gets one git
worktree and branch per repository it touches. A wave may contain tasks
that touch the same file: each works in its own worktree and the
orchestrator integrates them serially in a declared order. Dependent
tasks wait for the next wave.

## Why a worktree per task

A git worktree isolates the working tree, index and build/scratch state
for one task. It does **not** merge conflicts: the orchestrator still
owns integration. Two tasks must never share a worktree, a live build
tree or a scratch directory; separate worktrees may touch the same file,
with serial integration.

## Worktree naming and bases

### QEMU checkout

From the main checkout (`<repo>` is the absolute path to the QEMU
checkout):

```bash
# One task per worktree, branch name from the store id.
git -C <repo> worktree add <repo>-wt-<task-id> -b qemu/<task-id> <base>
```

Each QEMU worktree gets its own out-of-tree build directory (QEMU builds
out of tree and build trees are large):

```bash
mkdir -p <repo>-wt-<task-id>/build
cd <repo>-wt-<task-id>/build
../configure --target-list=<targets-the-task-needs>
ninja
```

### External fork (pxdgen)

The pxdgen fork is its own repository at `/media/2TB/mouse/qemu/pxdgen`
(branch `fixes`). Create its worktree outside the canonical fork, for
example:

```bash
git -C /media/2TB/mouse/qemu/pxdgen worktree add \
    /media/2TB/mouse/qemu/pxdgen-wt-u<id> -b u<id>-<slug> <pinned-base>
```

Keep canonical `fixes` at the pinned base until integration. Run the
fork suite inside the worktree (it has its own `tests/output/`). Run the
U7 harness with `PXDGEN_FORK=<worktree>` and a worktree-specific
`PXDGEN_SCRATCH`; the canonical fork path and scratch are for the
pinned integration gate only. Do not update QEMU pins (`manifest.json`,
`golden/PINS.json`, README recorded run) from a worktree task; the
orchestrator updates them after integration.

Never point two live worktrees at one build/scratch directory. Never
reuse another task's build directory "just for a quick check". Never
edit the canonical checkout or the canonical fork branch during a task.

## Implementer contract

The implementer prompt names:

- the repository(ies) and worktree path(s),
- the branch(es) and base commit(s),
- the build/scratch directory per repository,
- the exact file set it owns,
- the subsystem docs and tests that bind the task,
- the verification commands.

The implementer:

- works only in the assigned worktree(s),
- writes only the assigned files,
- runs the narrow build and test from that worktree's own build/scratch
  tree,
- leaves changes **staged but uncommitted** (`git add` is fine; `git
  commit` is not) unless the prompt says otherwise,
- reports the worktree path(s), branch(es), file set and verification
  results in the YAML contract.

## Reviewer contract

The reviewer is read-only:

- reviews the worktree, branch and diff the prompt assigns (QEMU, the
  pxdgen fork, or both),
- runs checks from that worktree's own build/scratch tree — build/test
  output there is fine; it must not edit source files, the index or the
  working tree, and must never use another task's tree.
- reports the reviewed worktree, branch and diff, and records any unrun
  check as `skipped` in `verify`; `blocked_on` only when `status: blocked`.

## Integration

The orchestrator:

1. Fixes the wave's integration order before spawning (tasks that touch
   the same file are ordered serially), then reads each implementer
   report.
2. Extracts the staged diff or cherry-picks the task branch:
   ```bash
   git -C <worktree> diff --cached --binary > /tmp/<task-id>.patch
   ```
3. Applies it to the integration checkout in the declared order:
   ```bash
   git apply --index /tmp/<task-id>.patch
   ```
   For a next task that overlaps an earlier task's files, apply its
   staged diff onto the integrated head (or rebase/cherry-pick its task
   branch if the prompt asked it to commit) before verification. A
   trivial conflict may be resolved by the orchestrator; otherwise
   return the task to its implementer. Never force a broken merge.
4. Builds and tests the integrated tree.
5. Runs the review panel (default or heavy, per policy) read-only in the
   assigned worktree/branch.
6. Commits one logical change per task.
7. Removes the worktree and branch only after the integrated commit
   exists and verification passes.

## Cleanup

```bash
git -C <repo> worktree remove <repo>-wt-<task-id>
git -C <repo> branch -d qemu/<task-id>
```

For a pxdgen worktree, run the same commands against
`/media/2TB/mouse/qemu/pxdgen` and the `u<id>-<slug>` branch.

`git worktree remove` is cleanup, not delivery. Do not remove a worktree
whose diff has not been integrated and verified.

## Pitfalls

- Two tasks sharing a worktree, a live build tree or a scratch
  directory.
- Running the U7 harness or fork tests from the canonical fork/scratch
  while a worktree task is in flight.
- Forgetting to configure the target list the task needs.
- Treating a worktree commit as reviewed; only the orchestrator's
  integrated commit is the reviewed one.
- Leaving stale worktrees behind until disk pressure forces a cleanup
  that loses unintegrated work. Report the worktree list in the
  handover recording (`handover_add`).

## References

- `.agents/roles/_workspace.md`
- `.agents/roles/orchestrator.md`
- `.agents/roles/implementer.md`
- `.agents/roles/reviewer.md`
- `.agents/knowledge/workflows/qemu-build-and-test.md`
- `.agents/knowledge/workflows/task-tracking.md`
- `.agents/tests/pxdgen/README.md` — pxdgen fork harness and pin rules
