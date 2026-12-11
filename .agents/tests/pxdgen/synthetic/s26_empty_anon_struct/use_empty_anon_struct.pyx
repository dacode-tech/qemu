# cython: language_level=3
# qemu:U146: the record with an empty anonymous field cythonizes and
# C-compiles against main.h; the marker field's address is taken without
# naming its synthetic type.
cimport main as m
cdef m.S26State s
s.before = 1
s.after = 2
cdef void *marker = &s.end_reset_fields
cdef int r = m.s26_reset(&s)
cdef size_t n = sizeof(m.S26State)
