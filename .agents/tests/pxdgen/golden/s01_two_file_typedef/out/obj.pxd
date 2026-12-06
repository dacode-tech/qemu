
cdef extern from "obj.h":
    ctypedef struct Obj:
        pass
    # ctypedef Obj Obj
    ctypedef struct Obj:
        int refcount
        Obj* parent
    Obj* obj_new()
    void obj_unref(Obj*)


