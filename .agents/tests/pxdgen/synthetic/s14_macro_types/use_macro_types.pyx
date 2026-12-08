# cython: language_level=3
# D14 (U83): object-like constant macros are typed declarations without
# an initializer; the C compiler evaluates each body where it is used.
cimport macro_types as m
cdef int i = m.MT_INT + m.MT_OR
cdef unsigned int u = m.MT_U | m.MT_BIT | m.MT_ALIAS
cdef long l = m.MT_L
cdef unsigned long long ull = m.MT_ULL + m.MT_ALL_ONES
cdef unsigned long c = m.MT_CAST + m.MT_SIZEOF
cdef double d = m.MT_FLOAT
cdef const char* s = m.MT_STR
