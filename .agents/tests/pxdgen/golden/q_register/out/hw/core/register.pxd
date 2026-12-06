from libc.stdint cimport uint64_t as uint64_t
from libc.stdint cimport uint8_t as uint8_t
from libc.stdint cimport uint32_t as uint32_t

cdef extern from "hw/core/register.h":
    ctypedef unsigned long __uint64_t
    ctypedef __uint64_t uint64_t
    ctypedef uint64_t hwaddr
    ctypedef struct _GList:
        pass
    ctypedef _GList GList
    ctypedef struct _GSList:
        pass
    ctypedef _GSList GSList
    ctypedef struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    ctypedef struct Object:
        pass
    # ctypedef Object Object
    ctypedef struct MemoryRegion:
        pass
    # ctypedef MemoryRegion MemoryRegion
    ctypedef struct DeviceState:
        pass
    # ctypedef DeviceState DeviceState
    ctypedef struct MemoryRegionOps:
        pass
    # ctypedef MemoryRegionOps MemoryRegionOps
    # ctypedef RegisterInfo RegisterInfo
    # ctypedef RegisterAccessInfo RegisterAccessInfo
    # ctypedef RegisterInfoArray RegisterInfoArray
    ctypedef struct RegisterAccessInfo:
        const char* name
        uint64_t ro
        uint64_t w1c
        uint64_t reset
        uint64_t cor
        uint64_t rsvd
        uint64_t unimp
        uint64_t (*pre_write)(RegisterInfo*, uint64_t)
        void (*post_write)(RegisterInfo*, uint64_t)
        uint64_t (*post_read)(RegisterInfo*, uint64_t)
        hwaddr addr
    ctypedef struct RegisterInfo:
        void* data
        int data_size
        RegisterAccessInfo* access
        void* opaque
    # ctypedef RegisterInfoArray RegisterInfoArray
    ctypedef RegisterInfoArray* RegisterInfoArray_autoptr
    ctypedef GList* RegisterInfoArray_listautoptr
    ctypedef GSList* RegisterInfoArray_slistautoptr
    ctypedef GQueue* RegisterInfoArray_queueautoptr
    void glib_autoptr_clear_RegisterInfoArray(RegisterInfoArray*)
    void glib_autoptr_cleanup_RegisterInfoArray(RegisterInfoArray**)
    void glib_autoptr_destroy_RegisterInfoArray(void*)
    void glib_listautoptr_cleanup_RegisterInfoArray(GList**)
    void glib_slistautoptr_cleanup_RegisterInfoArray(GSList**)
    void glib_queueautoptr_cleanup_RegisterInfoArray(GQueue**)
    RegisterInfoArray* REGISTER_ARRAY(const void*)
    ctypedef struct RegisterInfoArray:
        Object parent_obj
        MemoryRegion mem
        int num_elements
        RegisterInfo** r
        bint debug
        const char* prefix
    void register_write(RegisterInfo*, uint64_t, uint64_t, const char*, bint)
    uint64_t register_read(RegisterInfo*, uint64_t, const char*, bint)
    void register_reset(RegisterInfo*)
    void register_init(RegisterInfo*)
    void register_write_memory(void*, hwaddr, uint64_t, unsigned int)
    uint64_t register_read_memory(void*, hwaddr, unsigned int)
    RegisterInfoArray* register_init_block8(DeviceState*, RegisterAccessInfo*, int, RegisterInfo*, uint8_t*, MemoryRegionOps*, bint, uint64_t)
    RegisterInfoArray* register_init_block32(DeviceState*, RegisterAccessInfo*, int, RegisterInfo*, uint32_t*, MemoryRegionOps*, bint, uint64_t)
    RegisterInfoArray* register_init_block64(DeviceState*, RegisterAccessInfo*, int, RegisterInfo*, uint64_t*, MemoryRegionOps*, bint, uint64_t)
    DeviceState* register_array_get_owner(RegisterInfoArray*)


