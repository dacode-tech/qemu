
cdef extern from "main.h":
    struct Ret:
        pass
    struct Fld:
        pass
    struct VUndef:
        pass
    Ret* get_ret()
    ctypedef struct Holder:
        Fld* f
    # ctypedef Holder Holder
    extern VUndef* gvar


