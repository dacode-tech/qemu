from libc.signal cimport sig_atomic_t as sig_atomic_t

cdef extern from "main.h":
    ctypedef sig_atomic_t counter_t
    ctypedef struct S24Holder:
        sig_atomic_t x
    # ctypedef S24Holder S24Holder
    extern sig_atomic_t s24_flag
    counter_t s24_get(S24Holder*)
    void s24_set(sig_atomic_t)


