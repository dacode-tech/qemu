
cdef extern from "log.h":
    void log_printf(const char*, ...)
    void* obj_new_props(const char*, ...)
    void plain_variadic(int, ...)


