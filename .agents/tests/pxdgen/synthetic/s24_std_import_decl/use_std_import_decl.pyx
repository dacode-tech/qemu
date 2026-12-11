# cython: language_level=3
# qemu:U103: sig_atomic_t from a parsed header without a module path is
# cimported from libc, as in file mode, so the typedef, the struct field
# and the variable naming it cythonize and C-compile against main.h.
cimport main as m
cdef m.S24Holder h
cdef m.counter_t c = m.s24_get(&h)
h.x = m.s24_flag
m.s24_set(h.x)
cdef size_t n = sizeof(m.counter_t)
