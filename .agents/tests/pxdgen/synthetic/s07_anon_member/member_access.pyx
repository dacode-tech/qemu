# cython: language_level=3
# C11 anonymous members must be reachable through the parent (contract 4).
# Address-of through a typed pointer forces a compile-time member lookup;
# plain attribute access on a struct value silently falls back to a
# runtime Python conversion.
cimport fx as m

cdef void probe(m.FxS *s):
    cdef int *pk = &s.kind
    cdef int *pai = &s.ai
    cdef float *paf = &s.af
    cdef int *px = &s.x
