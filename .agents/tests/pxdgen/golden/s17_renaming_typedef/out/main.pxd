
cdef extern from "main.h":
    struct Foo:
        pass
    struct PT:
        pass
    struct FR:
        pass
    struct FP:
        pass
    ctypedef Foo Bar
    ctypedef PT* PTp
    ctypedef FR* (*FnRet)(FP*)
    void use(Bar*, PTp, FnRet)


