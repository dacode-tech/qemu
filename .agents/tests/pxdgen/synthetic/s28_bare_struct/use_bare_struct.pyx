# cython: language_level=3
# qemu:U92: the bare struct and the bare forward are named by type, as
# fields, as a pointer and through the prototype; the generated C must
# spell them `struct S28Holder` and `struct S28Fld`.
cimport main as m
cdef m.S28Holder h
cdef m.S28Typed t
cdef m.S28After a
cdef m.S28Fld *f = NULL
h.f = f
h.n = 1
t.holder = h
t.next = &h
a.h = t.holder
cdef m.S28Holder *r = m.s28_get(&h, f, &t, &a)
cdef size_t n = sizeof(m.S28Holder) + sizeof(m.S28Typed) + sizeof(m.S28After)
