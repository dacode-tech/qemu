
cdef extern from "fx.h":
    cdef union pxdgen_anon_FxS_0:
        int ai
        float af
    ctypedef struct pxdgen_anon_FxS_1:
        int x
        int y
    ctypedef struct FxS:
        int kind
        int ai
        float af
        int x
        int y
    # ctypedef FxS FxS
    void fx_set(FxS*, int)


