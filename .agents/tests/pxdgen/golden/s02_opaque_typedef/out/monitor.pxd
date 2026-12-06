
cdef extern from "monitor.h":
    # ctypedef Monitor Monitor
    int monitor_puts(Monitor*, const char*)
    Monitor* monitor_cur()


