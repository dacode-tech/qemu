# cython: language_level=3
# Only forms that compile may be emitted (contract 6). Under b2 (U70)
# the int, hex and float defines are typed constants; the string,
# function-like and expression macros are dropped (absent checks).
cimport consts as m
cdef long i = m.MAC_INT + m.MAC_HEX
cdef double d = m.MAC_FLOAT
