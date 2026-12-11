from libc.signal cimport sig_atomic_t as sig_atomic_t

cdef extern from "main.h":
    ctypedef sig_atomic_t* counter_p
    void s25_set(counter_p)


