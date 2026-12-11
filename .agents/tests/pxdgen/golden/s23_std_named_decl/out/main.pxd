
cdef extern from "main.h":
    ctypedef struct tm:
        pass
    ctypedef int sig_atomic_t
    int s23_use_tm(tm*)
    sig_atomic_t s23_get_sig()


