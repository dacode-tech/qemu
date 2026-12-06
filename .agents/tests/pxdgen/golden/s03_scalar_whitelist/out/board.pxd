
cdef extern from "board.h":
    ctypedef unsigned long __uint64_t
    ctypedef struct MachineClass:
        ram_addr_t default_ram_size
        hwaddr base
    # ctypedef MachineClass MachineClass
    void machine_set_base(MachineClass*, hwaddr)


