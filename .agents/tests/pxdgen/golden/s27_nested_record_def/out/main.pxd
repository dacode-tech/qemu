
cdef extern from "main.h":
    # ctypedef S27ISARegs S27ISARegs
    ctypedef struct S27ISARegs:
        unsigned int mvfr0
        unsigned long long idregs[4]
    ctypedef struct S27Inner:
        int x
    ctypedef struct S27CPU:
        int core_count
        S27ISARegs isar
        S27Inner inner
        unsigned int reset_fpsid
    # ctypedef S27CPU S27CPU
    # ctypedef S27Inner S27Inner
    int s27_get(S27CPU*, const S27ISARegs*, S27Inner*)


