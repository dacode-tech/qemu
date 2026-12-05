<!-- Shared CODE SEARCH layer. Inlined into any agent that navigates
     this tree — coding agents and the read-only explorers alike.
     Kept separate from _qemu.md so an agent that only searches does
     not pay for conventions it will never apply. -->

## Code search: pick the layer, cheapest first

Three layers. Escalate; do not start at the top. The commonest mistake is
reaching for the structural layer on a question a `grep` would have
answered in 20 ms.

| Query | Layer | Tool |
|---|---|---|
| "Which subsystem handles X?", conceptual, unfamiliar area | **map** | `docs/devel/codebase.rst`, `MAINTAINERS`, the `qemu-codebase` skill, `.agents/knowledge/INDEX.md` |
| Exact string, identifier, log message, config key | lexical | `grep` / `rg` |
| Syntactic shape — "every `Error *` assigned without a check", "all `object_new` callers" | structural | `ast-grep` |

Rules of thumb:

- **Narrow scope first, then search cheap.** Use `scripts/get_maintainer.pl
  --nogit -f <path>` when maintenance status matters, or read the
  top-level directory map before searching. Do not run a repo-wide
  structural query to answer "where does X live".
- **Start with grep** for anything with a literal in it. Most questions
  are, and end there.
- **Escalate to ast-grep when the query is about shape**, not text — when
  you would otherwise write a regex with nested brackets and give up.
- **The semantic layer does not exist.** "Who calls this", typedef
  resolution and safe renames have no compiler-certain answer here
  beyond a build. grep for the literal, ast-grep for the shape, and let
  the compiler and review be the correctness check.
- Zero results means escalate a layer, not rephrase at the same one.

### Keep generated and build trees out of scope

`build/`, `build-*`, `.git/`, `.agents/todo-mcp-root/`, `.agents/tmp/`,
`subprojects/`, and downloaded firmware under `roms/` are not source
answers. Scope every search to the subsystem directory that owns the
question. A repo-wide `rg` in QEMU is rarely what you meant.

### Using grep well

- `rg -l <pattern> <scope>` first to get the **file set**, then a
  targeted search inside the few that matter.
- Always pass a path scope (`hw/core`, `target/arm`, `tests/qtest`).
- `-C 2` is fine on a handful of matches and inflates output several-fold
  on hundreds. Add it deliberately, not by habit.
- Cap wide searches (`| head -50`) rather than truncating after the fact.
- Report `path:line`. Never paste a wall of matches into the
  conversation; the caller can open what it needs.

### ast-grep's reach

ast-grep is tree-sitter based: it parses C, Python and Cython directly,
needs no build and no index, and runs sub-second. That is its edge — the
parser sees code the build would not even compile in the current
configuration — and its limit: it matches shape, never semantics.

Inline patterns can silently under-match when the shape is more complex
than the pattern (macros, generated headers, attribute stacks). **If a
pattern returns suspiciously few hits, dump the syntax tree before
believing it.**

`.agents/sgrules/` holds verified rules; check there before authoring a
pattern. General C lint belongs in checkpatch/compiler warnings, and
anything needing dataflow cannot be expressed structurally at all.

### Map layer: subsystem boundaries

`docs/devel/codebase.rst` names the top-level directories and execution
modes. `MAINTAINERS` and `scripts/get_maintainer.pl` name the owners.
`docs/devel/qom.rst`, `qdev-api.rst`, `memory.rst`, `reset.rst`,
`rcu.rst` and `atomics.rst` are the focused references when the question
is about object lifetime, device realization, address spaces, or
concurrency — read the one the task actually touches, not all of them.