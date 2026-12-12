
cdef extern from "main.h":
    struct S28Fld:
        pass
    struct S28Holder:
        S28Fld* f
        int n
    ctypedef S28Holder[] S28HolderArray
    # ctypedef S28Typed S28Typed
    ctypedef struct S28Typed:
        S28Holder holder
        S28Holder* next
    ctypedef struct S28After:
        S28Holder h
    # ctypedef S28After S28After
    S28Holder* s28_get(S28Holder*, S28Fld*, S28Typed*, S28After*)


