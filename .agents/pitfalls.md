# Confirmed pitfalls

Lessons promoted from `pitfalls-live.md` after they have been confirmed
more than once or cost real time. Keep each entry short: symptom,
cause, rule.

## QEMU policy

- **Symptom:** an agent drafts a commit message or review reply as if it
  were final.
  **Cause:** treating the local harness as a publication channel.
  **Rule:** cover letters, commit messages, review replies and issue
  text are human-authored. A local agent commit message is a draft with
  the configured marker and must be rewritten before publication.

- **Symptom:** an agent adds `Reviewed-by:` after two AI reviews.
  **Cause:** copying the lupus-ntrip harness convention.
  **Rule:** QEMU's `Reviewed-by:` is a human attestation. AI reviews
  never produce one. QEMU's only AI disclosure is `AI-used-for:`.

## QEMU build and test

- **Symptom:** tests fail with missing Python modules or stale paths.
  **Cause:** invoking `pytest`/`meson test` outside the configured build
  tree's environment.
  **Rule:** use `<build>/run meson test ...` or `make -C <build>
  check-*`; find the tree by its `meson-info/` directory.

- **Symptom:** two worktrees corrupt each other's build.
  **Cause:** sharing one build directory.
  **Rule:** one build directory per live worktree; never share.

- **Symptom:** a "clean" patch still draws checkpatch warnings.
  **Cause:** checkpatch was never run, or was run on the wrong diff.
  **Rule:** run `scripts/checkpatch.pl --no-signoff` on the exact patch;
  resolve or explain every warning.

## QEMU code

- **Symptom:** a device works at startup but leaks or crashes on
  hot-unplug/reset.
  **Cause:** an incomplete unrealize/reset path, often added after the
  happy path.
  **Rule:** write the failure and teardown paths with the realize path;
  a lifetime change needs an ASan/UBSan run and a qtest.

- **Symptom:** a second machine instance corrupts the first.
  **Cause:** new mutable global state, or an existing QEMU global that
  the binding did not account for.
  **Rule:** no new mutable globals. Name the global and the isolation
  options before promising multi-instance support.

## pyqemu

- **Symptom:** generated `.pxd` compiles today and breaks after a QEMU
  header change.
  **Cause:** the binding tree is a hand-edited output with no
  regeneration path.
  **Rule:** the generator command is part of the change; a manual fix
  is encoded or recorded as a separate deviation.

- **Symptom:** a Python exception unwinds through a C callback and
  crashes the process.
  **Cause:** no exception boundary at the callback.
  **Rule:** catch at the boundary, convert to a QEMU error/return code,
  and pair GIL release/re-acquire on every path.

- **Symptom:** a borrowed QEMU pointer outlives its QOM owner.
  **Cause:** Python holds a raw pointer without an ownership rule.
  **Rule:** state owned vs borrowed at the type/API, and keep the owner
  alive for the binding's lifetime.