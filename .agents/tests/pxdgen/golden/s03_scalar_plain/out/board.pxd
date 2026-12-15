from libc.stdint cimport uint64_t as uint64_t

cdef extern from "board.h":
    ctypedef uint64_t ram_addr_t
    ctypedef uint64_t hwaddr
    ctypedef struct MachineClass:
        ram_addr_t default_ram_size
        hwaddr base
    # ctypedef MachineClass MachineClass
    void machine_set_base(MachineClass*, hwaddr)


