
cdef extern from "monitor.h":
    ctypedef struct Monitor:
        pass
    # ctypedef Monitor Monitor
    int monitor_puts(Monitor*, const char*)
    Monitor* monitor_cur()


