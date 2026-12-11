# cython: language_level=3
# qemu:U147: sig_atomic_t behind the forwarded counter_p is cimported from
# libc, as in file mode, so the pointer typedef and its target type
# cythonize and C-compile against main.h.
cimport main as m
cdef m.sig_atomic_t v = 1
cdef m.counter_p p = &v
m.s25_set(p)
cdef size_t n = sizeof(m.counter_p)
