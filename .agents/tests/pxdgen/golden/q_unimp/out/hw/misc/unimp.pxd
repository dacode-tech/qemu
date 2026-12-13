from libc.stdint cimport uint64_t as uint64_t

cdef extern from "hw/misc/unimp.h":
    struct _GList:
        pass
    ctypedef _GList GList
    struct _GSList:
        pass
    ctypedef _GSList GSList
    struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    ctypedef struct SysBusDevice:
        pass
    # ctypedef SysBusDevice SysBusDevice
    ctypedef struct MemoryRegion:
        pass
    # ctypedef MemoryRegion MemoryRegion
    ctypedef struct Object:
        pass
    # ctypedef Object Object
    ctypedef unsigned long __uint64_t
    ctypedef __uint64_t uint64_t
    ctypedef uint64_t hwaddr
    const char* TYPE_UNIMPLEMENTED_DEVICE
    # ctypedef UnimplementedDeviceState UnimplementedDeviceState
    ctypedef UnimplementedDeviceState* UnimplementedDeviceState_autoptr
    ctypedef GList* UnimplementedDeviceState_listautoptr
    ctypedef GSList* UnimplementedDeviceState_slistautoptr
    ctypedef GQueue* UnimplementedDeviceState_queueautoptr
    void glib_autoptr_clear_UnimplementedDeviceState(UnimplementedDeviceState*)
    void glib_autoptr_cleanup_UnimplementedDeviceState(UnimplementedDeviceState**)
    void glib_autoptr_destroy_UnimplementedDeviceState(void*)
    void glib_listautoptr_cleanup_UnimplementedDeviceState(GList**)
    void glib_slistautoptr_cleanup_UnimplementedDeviceState(GSList**)
    void glib_queueautoptr_cleanup_UnimplementedDeviceState(GQueue**)
    UnimplementedDeviceState* UNIMPLEMENTED_DEVICE(const void*)
    ctypedef struct UnimplementedDeviceState:
        SysBusDevice parent_obj
        MemoryRegion iomem
        unsigned int offset_fmt_width
        char* name
        uint64_t size
    ctypedef struct UnimplementedDeviceConfig:
        const char* qom_name
        const char* region_name
        uint64_t offset
        uint64_t size
        int priority
    # ctypedef UnimplementedDeviceConfig UnimplementedDeviceConfig
    void create_unimplemented_devices(Object*, MemoryRegion*, UnimplementedDeviceConfig*)
    void create_unimplemented_device(const char*, hwaddr, hwaddr)


