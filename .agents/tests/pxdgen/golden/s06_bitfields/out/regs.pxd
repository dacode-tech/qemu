from libc.stdint cimport uint32_t as uint32_t

cdef extern from "regs.h":
    ctypedef struct CtrlReg:
        unsigned int en
        unsigned int mode
        unsigned int rsvd
        uint32_t full
    # ctypedef CtrlReg CtrlReg
    void ctrl_write(CtrlReg*, uint32_t)


