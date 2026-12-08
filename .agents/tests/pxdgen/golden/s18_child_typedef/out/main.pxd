
cdef extern from "main.h":
    ctypedef Foo Bar
    ctypedef struct Foo:
        int x
    # ctypedef Foo Foo
    void use(Bar*)


