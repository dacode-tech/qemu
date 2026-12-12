# cython: language_level=3
# qemu:U102: the main header's own sig_atomic_t is a local ctypedef that
# cythonizes and C-compiles against main.h.  qemu:U92: the bare tag tm
# is declared `struct tm`, which Cython spells `struct tm` in C, so a
# pointer to it and the prototype naming it compile too.
cimport main as m
cdef m.sig_atomic_t s = m.s23_get_sig()
cdef size_t n = sizeof(m.sig_atomic_t)
cdef m.tm *t = NULL
cdef int r = m.s23_use_tm(t)
