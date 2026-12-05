# ast-grep rules

This directory is intentionally empty at bootstrap. ast-grep is used as
the **structural search** layer: shape queries over C and Python that a
regex would get wrong silently. It is not a replacement for checkpatch,
the compiler or review.

## When to add a rule

Add one only when:

- the shape is stable and appears in many places,
- the query cannot be expressed reliably as text,
- a false positive is cheap to triage,
- the rule has a test fixture here.

General C lint belongs in checkpatch and compiler warnings. Anything
that needs dataflow ("is this lock held across a call that can re-enter
QEMU") cannot be expressed structurally at all.

## Rule shape

```yaml
id: qemu-example
language: C
severity: warning
message: <what is wrong and what to do>
rule:
  pattern: <ast-grep pattern>
```

## Useful starting queries

These are examples to run ad hoc, not committed rules:

- every unchecked `Error *` assignment,
- every `object_new` caller (then inspect ref/unref pairs),
- every MemoryRegion with a `read`/`write` callback (then inspect
  teardown),
- every `g_malloc`/`g_new` in a realize path (then inspect the failure
  path),
- every Python `cdef` pointer held beyond a callback.

Check the parse before believing a low hit count: macros, generated
headers and Cython syntax can silently under-match.

## References

- `.agents/roles/_search.md` — the three-layer search policy
- `sgconfig.yml` — the project config passed to the MCP server