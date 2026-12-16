from libc.stdint cimport uint64_t as uint64_t
from libc.stdint cimport int64_t as int64_t
from libc.stddef cimport size_t as size_t

cdef extern from "hw/core/boards.h":
    struct _GList:
        pass
    ctypedef _GList GList
    struct _GSList:
        pass
    ctypedef _GSList GSList
    struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    ctypedef struct HotpluggableCPUList:
        pass
    # ctypedef HotpluggableCPUList HotpluggableCPUList
    ctypedef struct CpuInstanceProperties:
        pass
    # ctypedef CpuInstanceProperties CpuInstanceProperties
    ctypedef struct SMPConfiguration:
        pass
    # ctypedef SMPConfiguration SMPConfiguration
    ctypedef struct SmpCachePropertiesList:
        pass
    # ctypedef SmpCachePropertiesList SmpCachePropertiesList
    cdef enum CpuTopologyLevel:
        pass
    # ctypedef CpuTopologyLevel CpuTopologyLevel
    cdef enum CacheLevelAndType:
        pass
    # ctypedef CacheLevelAndType CacheLevelAndType
    ctypedef uint64_t hwaddr
    ctypedef struct DeviceState:
        pass
    # ctypedef DeviceState DeviceState
    ctypedef struct MemoryRegion:
        pass
    # ctypedef MemoryRegion MemoryRegion
    ctypedef struct HostMemoryBackend:
        pass
    # ctypedef HostMemoryBackend HostMemoryBackend
    ctypedef struct CPUState:
        pass
    # ctypedef CPUState CPUState
    ctypedef struct ObjectClass:
        pass
    # ctypedef ObjectClass ObjectClass
    cdef enum ResetType:
        pass
    # ctypedef ResetType ResetType
    ctypedef enum BlockInterfaceType:
        pass
    # ctypedef BlockInterfaceType BlockInterfaceType
    struct _GPtrArray:
        pass
    ctypedef _GPtrArray GPtrArray
    ctypedef uint64_t ram_addr_t
    ctypedef struct strList:
        pass
    # ctypedef strList strList
    ctypedef struct HotplugHandler:
        pass
    # ctypedef HotplugHandler HotplugHandler
    ctypedef struct AddressSpace:
        pass
    # ctypedef AddressSpace AddressSpace
    ctypedef struct MemoryListener:
        pass
    # ctypedef MemoryListener MemoryListener
    ctypedef struct SmpCacheProperties:
        pass
    # ctypedef SmpCacheProperties SmpCacheProperties
    ctypedef struct Object:
        pass
    # ctypedef Object Object
    ctypedef struct ConfidentialGuestSupport:
        pass
    # ctypedef ConfidentialGuestSupport ConfidentialGuestSupport
    ctypedef struct BootConfiguration:
        pass
    # ctypedef BootConfiguration BootConfiguration
    ctypedef struct AccelState:
        pass
    # ctypedef AccelState AccelState
    struct NVDIMMState:
        pass
    ctypedef struct NumaState:
        pass
    ctypedef struct GlobalProperty:
        pass
    # ctypedef GlobalProperty GlobalProperty
    # ctypedef MachineState MachineState
    # ctypedef MachineClass MachineClass
    ctypedef MachineState* MachineState_autoptr
    ctypedef GList* MachineState_listautoptr
    ctypedef GSList* MachineState_slistautoptr
    ctypedef GQueue* MachineState_queueautoptr
    void glib_autoptr_clear_MachineState(MachineState*)
    void glib_autoptr_cleanup_MachineState(MachineState**)
    void glib_autoptr_destroy_MachineState(void*)
    void glib_listautoptr_cleanup_MachineState(GList**)
    void glib_slistautoptr_cleanup_MachineState(GSList**)
    void glib_queueautoptr_cleanup_MachineState(GQueue**)
    MachineState* MACHINE(const void*)
    MachineClass* MACHINE_GET_CLASS(const void*)
    MachineClass* MACHINE_CLASS(const void*)
    extern MachineState* current_machine
    const char* machine_default_cpu_type(const MachineState*)
    const char* machine_class_default_cpu_type(MachineClass*)
    void machine_add_audiodev_property(MachineClass*)
    void machine_run_board_init(MachineState*, const char*, Error**)
    bint machine_usb(MachineState*)
    int machine_phandle_start(MachineState*)
    bint machine_dump_guest_core(MachineState*)
    bint machine_mem_merge(MachineState*)
    bint machine_require_guest_memfd_private(MachineState*)
    HotpluggableCPUList* machine_query_hotpluggable_cpus(MachineState*)
    void machine_set_cpu_numa_node(MachineState*, const CpuInstanceProperties*, Error**)
    void machine_parse_smp_config(MachineState*, const SMPConfiguration*, Error**)
    bint machine_parse_smp_cache(MachineState*, const SmpCachePropertiesList*, Error**)
    unsigned int machine_topo_get_cores_per_socket(const MachineState*)
    unsigned int machine_topo_get_threads_per_socket(const MachineState*)
    CpuTopologyLevel machine_get_cache_topo_level(const MachineState*, CacheLevelAndType)
    void machine_set_cache_topo_level(MachineState*, CacheLevelAndType, CpuTopologyLevel)
    bint machine_check_smp_cache(const MachineState*, Error**)
    void machine_memory_devices_init(MachineState*, hwaddr, uint64_t)
    bint machine_defines_cache_at_topo_level(const MachineState*, CpuTopologyLevel)
    bint machine_find_lowest_level_cache_at_topo_level(const MachineState*, int*, CpuTopologyLevel)
    void machine_class_allow_dynamic_sysbus_dev(MachineClass*, const char*)
    bint device_type_is_dynamic_sysbus(MachineClass*, const char*)
    bint device_is_dynamic_sysbus(MachineClass*, DeviceState*)
    MemoryRegion* machine_consume_memdev(MachineState*, HostMemoryBackend*)
    ctypedef struct CPUArchId:
        uint64_t arch_id
        int64_t vcpus_count
        CpuInstanceProperties props
        CPUState* cpu
        const char* _type "type"
    # ctypedef CPUArchId CPUArchId
    ctypedef struct CPUArchIdList:
        int len
        CPUArchId cpus[]
    # ctypedef CPUArchIdList CPUArchIdList
    ctypedef struct SMPCompatProps:
        bint prefer_sockets
        bint dies_supported
        bint clusters_supported
        bint has_clusters
        bint books_supported
        bint drawers_supported
        bint modules_supported
        bint cache_supported[4]
        bint has_caches
    # ctypedef SMPCompatProps SMPCompatProps
    ctypedef struct MachineClass:
        ObjectClass parent_class
        const char* family
        char* name
        const char* alias
        const char* desc
        const char* deprecation_reason
        void (*init)(MachineState*)
        void (*reset)(MachineState*, ResetType)
        void (*wakeup)(MachineState*)
        int (*kvm_type)(MachineState*, const char*)
        int (*get_physical_address_range)(MachineState*, int, int)
        bint (*get_kernel_irqchip_default)(const MachineState*)
        BlockInterfaceType block_default_type
        int units_per_default_bus
        int max_cpus
        int min_cpus
        int default_cpus
        unsigned int no_serial
        unsigned int no_parallel
        unsigned int no_floppy
        unsigned int no_cdrom
        unsigned int pci_allow_0_address
        bint auto_create_sdcard
        bint is_default
        const char* default_machine_opts
        const char* default_boot_order
        const char* default_display
        const char* default_nic
        GPtrArray* compat_props
        ram_addr_t default_ram_size
        const char* default_cpu_type
        bint default_kernel_irqchip_split
        bint option_rom_has_mr
        bint rom_file_has_mr
        int minimum_page_bits
        bint has_hotpluggable_cpus
        bint ignore_memory_transaction_failures
        int numa_mem_align_shift
        const char* const* valid_cpu_types
        GPtrArray* (*get_valid_cpu_types)(const MachineState*)
        const char* (*get_default_cpu_type)(const MachineState*)
        strList* allowed_dynamic_sysbus_devices
        bint auto_enable_numa_with_memhp
        bint auto_enable_numa_with_memdev
        bint ignore_boot_device_suffixes
        bint nvdimm_supported
        bint numa_mem_supported
        bint auto_enable_numa
        bint cpu_cluster_has_numa_boundary
        SMPCompatProps smp_props
        const char* default_ram_id
        const HotplugHandler* (*get_hotplug_handler)(MachineState*, DeviceState*)
        bint (*hotplug_allowed)(MachineState*, DeviceState*, Error**)
        CpuInstanceProperties (*cpu_index_to_instance_props)(MachineState*, unsigned int)
        const CPUArchIdList* (*possible_cpu_arch_ids)(MachineState*)
        int64_t (*get_default_cpu_node_id)(const MachineState*, int)
        uint64_t smbios_memory_device_size
        bint (*create_default_memdev)(MachineState*, const char*, Error**)
    ctypedef struct DeviceMemoryState:
        hwaddr base
        MemoryRegion mr
        AddressSpace _as "as"
        MemoryListener listener
        uint64_t dimm_size
        uint64_t used_region_size
        unsigned int required_memslots
        unsigned int used_memslots
        unsigned int memslot_auto_decision_active
    # ctypedef DeviceMemoryState DeviceMemoryState
    ctypedef struct CpuTopology:
        unsigned int cpus
        unsigned int drawers
        unsigned int books
        unsigned int sockets
        unsigned int dies
        unsigned int clusters
        unsigned int modules
        unsigned int cores
        unsigned int threads
        unsigned int max_cpus
    # ctypedef CpuTopology CpuTopology
    ctypedef struct SmpCache:
        SmpCacheProperties props[4]
    # ctypedef SmpCache SmpCache
    ctypedef struct MachineState:
        Object parent_obj
        void* fdt
        char* dtb
        char* dumpdtb
        int phandle_start
        char* dt_compatible
        bint dump_guest_core
        bint mem_merge
        bint usb
        bint usb_disabled
        char* firmware
        bint iommu
        bint suppress_vmdesc
        bint enable_graphics
        ConfidentialGuestSupport* cgs
        HostMemoryBackend* memdev
        bint aux_ram_share
        MemoryRegion* ram
        DeviceMemoryState* device_memory
        char* audiodev
        ram_addr_t ram_size
        ram_addr_t maxram_size
        uint64_t ram_slots
        BootConfiguration boot_config
        char* kernel_filename
        char* kernel_cmdline
        char* shim_filename
        char* initrd_filename
        const char* cpu_type
        AccelState* accelerator
        CPUArchIdList* possible_cpus
        CpuTopology smp
        SmpCache smp_cache
        NVDIMMState* nvdimms_state
        NumaState* numa_state
        bint acpi_spcr_enabled
        bint new_accel_vmfd_on_reset
    void compat_props_add(GPtrArray*, GlobalProperty[], size_t)
    extern GlobalProperty hw_compat_11_1[]
    extern const size_t hw_compat_11_1_len
    extern GlobalProperty hw_compat_11_0[]
    extern const size_t hw_compat_11_0_len
    extern GlobalProperty hw_compat_10_2[]
    extern const size_t hw_compat_10_2_len
    extern GlobalProperty hw_compat_10_1[]
    extern const size_t hw_compat_10_1_len
    extern GlobalProperty hw_compat_10_0[]
    extern const size_t hw_compat_10_0_len
    extern GlobalProperty hw_compat_9_2[]
    extern const size_t hw_compat_9_2_len
    extern GlobalProperty hw_compat_9_1[]
    extern const size_t hw_compat_9_1_len
    extern GlobalProperty hw_compat_9_0[]
    extern const size_t hw_compat_9_0_len
    extern GlobalProperty hw_compat_8_2[]
    extern const size_t hw_compat_8_2_len
    extern GlobalProperty hw_compat_8_1[]
    extern const size_t hw_compat_8_1_len
    extern GlobalProperty hw_compat_8_0[]
    extern const size_t hw_compat_8_0_len
    extern GlobalProperty hw_compat_7_2[]
    extern const size_t hw_compat_7_2_len
    extern GlobalProperty hw_compat_7_1[]
    extern const size_t hw_compat_7_1_len
    extern GlobalProperty hw_compat_7_0[]
    extern const size_t hw_compat_7_0_len
    extern GlobalProperty hw_compat_6_2[]
    extern const size_t hw_compat_6_2_len
    extern GlobalProperty hw_compat_6_1[]
    extern const size_t hw_compat_6_1_len
    extern GlobalProperty hw_compat_6_0[]
    extern const size_t hw_compat_6_0_len
    extern GlobalProperty hw_compat_5_2[]
    extern const size_t hw_compat_5_2_len
    extern GlobalProperty hw_compat_5_1[]
    extern const size_t hw_compat_5_1_len
    extern GlobalProperty hw_compat_5_0[]
    extern const size_t hw_compat_5_0_len
    extern GlobalProperty hw_compat_4_2[]
    extern const size_t hw_compat_4_2_len


