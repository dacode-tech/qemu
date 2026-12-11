
cdef extern from "main.h":
    ctypedef struct pxdgen_anon_S26State_0:
        pass
    ctypedef struct S26State:
        int before
        pxdgen_anon_S26State_0 end_reset_fields
        int after
    # ctypedef S26State S26State
    int s26_reset(S26State*)


