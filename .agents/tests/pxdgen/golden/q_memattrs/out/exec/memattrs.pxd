from libc.stdint cimport uint8_t as uint8_t
from libc.stdint cimport uint16_t as uint16_t
from libc.stdint cimport uint32_t as uint32_t

cdef extern from "exec/memattrs.h":
    ctypedef struct MemTxAttrs:
        unsigned int secure
        unsigned int space
        unsigned int user
        unsigned int memory
        unsigned int debug
        unsigned int requester_id
        unsigned int pid
        unsigned int address_type
        bint unspecified
        uint8_t _reserved1
        uint16_t _reserved2
    # ctypedef MemTxAttrs MemTxAttrs
    ctypedef uint32_t MemTxResult


