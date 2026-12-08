# cython: language_level=3
# Only forms that compile may be emitted (contract 6). Under D14 (U83)
# every object-like constant macro is a typed declaration without an
# initializer: the int, hex, float, string and expression defines are
# usable; the function-like and empty macros are dropped (absent checks).
cimport consts as m
cdef long i = m.MAC_INT + m.MAC_HEX + m.MAC_EXPR
cdef double d = m.MAC_FLOAT
cdef const char* s = m.MAC_STR
