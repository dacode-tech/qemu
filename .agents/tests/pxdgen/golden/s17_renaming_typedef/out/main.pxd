
cdef extern from "main.h":
    ctypedef struct Foo:
        pass
    ctypedef struct PT:
        pass
    ctypedef struct FR:
        pass
    ctypedef struct FP:
        pass
    ctypedef Foo Bar
    ctypedef PT* PTp
    ctypedef FR* (*FnRet)(FP*)
    void use(Bar*, PTp, FnRet)


