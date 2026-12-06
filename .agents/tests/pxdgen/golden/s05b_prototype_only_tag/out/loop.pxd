
cdef extern from "loop.h":
    ctypedef struct MemReentrancyGuard:
        pass
    void loop_set_guard(MemReentrancyGuard*)
    int loop_poll()


