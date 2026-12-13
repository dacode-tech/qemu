
cdef extern from "system/address-spaces.h":
    ctypedef struct MemoryRegion:
        pass
    # ctypedef MemoryRegion MemoryRegion
    ctypedef struct AddressSpace:
        pass
    # ctypedef AddressSpace AddressSpace
    MemoryRegion* get_system_memory()
    MemoryRegion* get_system_io()
    extern AddressSpace address_space_memory
    extern AddressSpace address_space_io


