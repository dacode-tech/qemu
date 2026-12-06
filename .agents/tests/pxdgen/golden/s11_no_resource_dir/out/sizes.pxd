
cdef extern from "sizes.h":
    int sizes_len(const char*)
    int sizes_ok()
    void sizes_vlog(const char*, int)


