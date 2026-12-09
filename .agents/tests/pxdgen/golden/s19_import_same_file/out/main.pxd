
cdef extern from "main.h":
    ctypedef int sig_atomic_t
    ctypedef sig_atomic_t counter_t
    void bump(counter_t)


