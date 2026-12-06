# cython: language_level=3
# Field access through the generated module: fails while the opaque
# forward declaration shadows the definition (libclang >= 22, U52 F1).
# Typed pointer access forces a compile-time member lookup.
cimport obj as m

cdef void probe(m.Obj *o):
    cdef int *pr = &o.refcount
    cdef m.Obj **pp = &o.parent
