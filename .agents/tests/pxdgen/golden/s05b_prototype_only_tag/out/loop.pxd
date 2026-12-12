
cdef extern from "loop.h":
    struct MemReentrancyGuard:
        pass
    void loop_set_guard(MemReentrancyGuard*)
    int loop_poll()


