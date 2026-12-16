from libc.stdint cimport uint64_t as uint64_t
from libc.stdint cimport uint32_t as uint32_t

cdef extern from "hw/core/sysbus.h":
    ctypedef struct BusState:
        pass
    # ctypedef BusState BusState
    struct _GList:
        pass
    ctypedef _GList GList
    struct _GSList:
        pass
    ctypedef _GSList GSList
    struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    ctypedef struct DeviceClass:
        pass
    # ctypedef DeviceClass DeviceClass
    ctypedef struct DeviceState:
        pass
    # ctypedef DeviceState DeviceState
    ctypedef uint64_t hwaddr
    ctypedef struct MemoryRegion:
        pass
    # ctypedef MemoryRegion MemoryRegion
    struct IRQState:
        pass
    ctypedef IRQState* qemu_irq
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    BusState* SYSTEM_BUS(const void*)
    # ctypedef SysBusDevice SysBusDevice
    # ctypedef SysBusDeviceClass SysBusDeviceClass
    ctypedef SysBusDevice* SysBusDevice_autoptr
    ctypedef GList* SysBusDevice_listautoptr
    ctypedef GSList* SysBusDevice_slistautoptr
    ctypedef GQueue* SysBusDevice_queueautoptr
    void glib_autoptr_clear_SysBusDevice(SysBusDevice*)
    void glib_autoptr_cleanup_SysBusDevice(SysBusDevice**)
    void glib_autoptr_destroy_SysBusDevice(void*)
    void glib_listautoptr_cleanup_SysBusDevice(GList**)
    void glib_slistautoptr_cleanup_SysBusDevice(GSList**)
    void glib_queueautoptr_cleanup_SysBusDevice(GQueue**)
    SysBusDevice* SYS_BUS_DEVICE(const void*)
    SysBusDeviceClass* SYS_BUS_DEVICE_GET_CLASS(const void*)
    SysBusDeviceClass* SYS_BUS_DEVICE_CLASS(const void*)
    ctypedef struct SysBusDeviceClass:
        DeviceClass parent_class
        char* (*explicit_ofw_unit_address)(const SysBusDevice*)
    ctypedef struct pxdgen_anon_SysBusDevice_0 "__typeof__(((SysBusDevice *)0)->mmio[0])":
        hwaddr addr
        MemoryRegion* memory
    ctypedef struct SysBusDevice:
        DeviceState parent_obj
        int num_mmio
        pxdgen_anon_SysBusDevice_0 mmio[32]
        int num_pio
        uint32_t pio[32]
    ctypedef void FindSysbusDeviceFunc(SysBusDevice*, void*)
    void sysbus_init_mmio(SysBusDevice*, MemoryRegion*)
    MemoryRegion* sysbus_mmio_get_region(const SysBusDevice*, int)
    void sysbus_init_irq(SysBusDevice*, qemu_irq*)
    void sysbus_pass_irq(SysBusDevice*, SysBusDevice*)
    void sysbus_init_ioports(SysBusDevice*, uint32_t, uint32_t)
    bint sysbus_has_irq(const SysBusDevice*, int)
    bint sysbus_has_mmio(const SysBusDevice*, unsigned int)
    void sysbus_connect_irq(SysBusDevice*, int, qemu_irq)
    bint sysbus_is_irq_connected(const SysBusDevice*, int)
    qemu_irq sysbus_get_connected_irq(const SysBusDevice*, int)
    void sysbus_mmio_map(SysBusDevice*, int, hwaddr)
    int sysbus_mmio_map_name(SysBusDevice*, const char*, hwaddr)
    void sysbus_mmio_map_overlap(SysBusDevice*, int, hwaddr, int)
    bint sysbus_realize(SysBusDevice*, Error**)
    bint sysbus_realize_and_unref(SysBusDevice*, Error**)
    void foreach_dynamic_sysbus_device(FindSysbusDeviceFunc*, void*)
    DeviceState* sysbus_create_varargs(const char*, hwaddr, ...)
    DeviceState* sysbus_create_simple(const char*, hwaddr, qemu_irq)


