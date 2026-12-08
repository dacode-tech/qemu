
cdef extern from "main.h":
    ctypedef struct Ret:
        pass
    ctypedef struct Fld:
        pass
    ctypedef struct VUndef:
        pass
    Ret* get_ret()
    ctypedef struct Holder:
        Fld* f
    # ctypedef Holder Holder
    extern VUndef* gvar


