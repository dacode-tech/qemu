# cython: language_level=3
# qemu:U102: the main header's own sig_atomic_t is a local ctypedef that
# cythonizes and C-compiles against main.h.  tm itself is not named: a
# bare tag renders as `ctypedef struct tm`, which C code naming tm
# rejects (qemu:U92).
cimport main as m
cdef m.sig_atomic_t s = m.s23_get_sig()
cdef size_t n = sizeof(m.sig_atomic_t)
