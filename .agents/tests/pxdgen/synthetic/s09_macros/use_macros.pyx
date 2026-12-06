# cython: language_level=3
# Only forms that compile may be emitted (contract 6): a string macro is
# used as a string, a function-like macro is not an int constant.
cimport consts as m
cdef int i = m.MAC_INT + m.MAC_HEX
cdef double d = m.MAC_FLOAT
cdef const char *s = m.MAC_STR
