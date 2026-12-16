# Parallel worktrees — up to four implementers per wave

## When to use

When the orchestrator has two to four independent tasks that do not touch
the same file and can be verified separately. One task per worktree; a
wave is one set of maximum four tasks.

## Why a worktree per task

A git worktree isolates the index and the build. It does **not** merge
conflicts: the orchestrator still owns integration. Two tasks that write
the same file must not run in one wave.

## Recipe

From the main checkout (`<repo>` is the absolute path to this QEMU
checkout):

```bash
# One task per worktree, branch name from the store id.
git -C <repo> worktree add <repo>-wt-<task-id> -b qemu/<task-id> HEAD
```

Each worktree gets its own build directory (QEMU builds out of tree and
build trees are large):

```bash
mkdir -p <repo>-wt-<task-id>/build
cd <repo>-wt-<task-id>/build
../configure --target-list=<targets-the-task-needs>
ninja
```

Never point two live worktrees at one build directory. Never reuse
another task's build directory "just for a quick check".

## Implementer contract

The implementer prompt names:

- the worktree path,
- the branch,
- the build directory,
- the exact file set it owns,
- the subsystem docs and tests that bind the task,
- the verification commands.

The implementer:

- works only in that worktree,
- writes only the assigned files,
- runs the narrow build and test,
- leaves changes **staged but uncommitted** (`git add` is fine; `git
  commit` is not),
- reports the worktree, branch, file set and verification results in the
  YAML contract.

## Integration

The orchestrator:

1. Reads each implementer report.
2. Extracts the staged diff:
   ```bash
   git -C <worktree> diff --cached --binary > /tmp/<task-id>.patch
   ```
3. Applies it to the integration checkout in a controlled order:
   ```bash
   git apply --index /tmp/<task-id>.patch
   ```
   A conflict means the wave's file ownership was wrong. Stop, re-scope,
   and re-run the affected task; never force the patch.
4. Builds and tests the integrated tree.
5. Runs the review panel (default or heavy, per policy).
6. Commits one logical change per task.
7. Removes the worktree and branch only after the integrated commit
   exists and verification passes.

## Cleanup

```bash
git -C <repo> worktree remove <repo>-wt-<task-id>
git -C <repo> branch -d qemu/<task-id>
```

`git worktree remove` is cleanup, not delivery. Do not remove a worktree
whose diff has not been integrated and verified.

## Pitfalls

- Two tasks writing one file in the same wave.
- Sharing a build tree; Meson/Ninja state and timestamps thrash.
- Forgetting to configure the target list the task needs.
- Treating a worktree commit as reviewed; only the orchestrator's
  integrated commit is the reviewed one.
- Leaving stale worktrees behind until disk pressure forces a cleanup
  that loses unintegrated work. Report the worktree list in the
  handover recording (`handover_add`).

## References

- `.agents/roles/orchestrator.md`
- `.agents/roles/implementer.md`
- `.agents/knowledge/workflows/qemu-build-and-test.md`
- `.agents/knowledge/workflows/task-tracking.md`