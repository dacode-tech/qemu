
cdef extern from "board.h":
    ctypedef unsigned long __uint64_t
    ctypedef __uint64_t uint64_t
    ctypedef uint64_t ram_addr_t
    ctypedef uint64_t hwaddr
    ctypedef struct MachineClass:
        ram_addr_t default_ram_size
        hwaddr base
    # ctypedef MachineClass MachineClass
    void machine_set_base(MachineClass*, hwaddr)


