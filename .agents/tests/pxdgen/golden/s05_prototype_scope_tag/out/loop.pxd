
cdef extern from "loop.h":
    void loop_set_guard(int, MemReentrancyGuard*)
    int loop_poll()


