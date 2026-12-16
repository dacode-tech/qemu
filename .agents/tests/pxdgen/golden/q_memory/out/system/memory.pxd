from libc.stddef cimport size_t as size_t
from libc.stdint cimport uint64_t as uint64_t
from libc.stdint cimport uint32_t as uint32_t
from libc.stdint cimport uint8_t as uint8_t
from libc.stdint cimport int32_t as int32_t

cdef extern from "system/memory.h":
    # ctypedef MemoryRegion MemoryRegion
    # ctypedef IOMMUMemoryRegion IOMMUMemoryRegion
    ctypedef struct Range:
        pass
    # ctypedef Range Range
    ctypedef long long __int128_t
    ctypedef __int128_t Int128
    # ctypedef FlatView FlatView
    ctypedef uint64_t hwaddr
    # ctypedef AddressSpace AddressSpace
    ctypedef uint32_t MemTxResult
    ctypedef struct MemTxAttrs:
        pass
    # ctypedef MemTxAttrs MemTxAttrs
    ctypedef struct ObjectClass:
        pass
    # ctypedef ObjectClass ObjectClass
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    ctypedef struct CoalescedMemoryRange:
        pass
    ctypedef struct MemoryRegionIoeventfd:
        pass
    ctypedef struct Object:
        pass
    # ctypedef Object Object
    ctypedef struct RAMBlock:
        pass
    # ctypedef RAMBlock RAMBlock
    ctypedef struct DeviceState:
        pass
    # ctypedef DeviceState DeviceState
    ctypedef struct QTailQLink:
        pass
    # ctypedef QTailQLink QTailQLink
    ctypedef struct RamDiscardManager:
        pass
    # ctypedef RamDiscardManager RamDiscardManager
    # ctypedef MemoryListener MemoryListener
    # ctypedef MemoryRegionSection MemoryRegionSection
    ctypedef struct EventNotifier:
        pass
    # ctypedef EventNotifier EventNotifier
    ctypedef struct QEMUBH:
        pass
    # ctypedef QEMUBH QEMUBH
    struct rcu_head:
        pass
    ctypedef struct QemuMutex:
        pass
    # ctypedef QemuMutex QemuMutex
    ctypedef struct AddressSpaceDispatch:
        pass
    ctypedef struct FlatRange:
        pass
    struct _GList:
        pass
    ctypedef _GList GList
    struct _GSList:
        pass
    ctypedef _GSList GSList
    struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    ctypedef uint64_t ram_addr_t
    ctypedef struct DirtyBitmapSnapshot:
        pass
    # ctypedef DirtyBitmapSnapshot DirtyBitmapSnapshot
    ctypedef struct RamDiscardSource:
        pass
    # ctypedef RamDiscardSource RamDiscardSource
    cdef enum MemOp:
        pass
    # ctypedef MemOp MemOp
    cdef enum device_endian:
        DEVICE_NATIVE_ENDIAN = 0
        DEVICE_BIG_ENDIAN = 1
        DEVICE_LITTLE_ENDIAN = 2
    MemoryRegion* MEMORY_REGION(const void*)
    # ctypedef IOMMUMemoryRegionClass IOMMUMemoryRegionClass
    IOMMUMemoryRegion* IOMMU_MEMORY_REGION(const void*)
    IOMMUMemoryRegionClass* IOMMU_MEMORY_REGION_GET_CLASS(const void*)
    IOMMUMemoryRegionClass* IOMMU_MEMORY_REGION_CLASS(const void*)
    void fuzz_dma_read_cb(size_t, size_t, MemoryRegion*)
    extern unsigned int global_dirty_tracking
    # ctypedef MemoryRegionOps MemoryRegionOps
    ctypedef struct ReservedRegion:
        Range range
        unsigned int _type "type"
    ctypedef struct MemoryRegionSection:
        Int128 size
        MemoryRegion* mr
        FlatView* fv
        hwaddr offset_within_region
        hwaddr offset_within_address_space
        bint readonly
        bint nonvolatile
        bint unmergeable
    # ctypedef IOMMUTLBEntry IOMMUTLBEntry
    ctypedef enum IOMMUAccessFlags:
        IOMMU_NONE = 0
        IOMMU_RO = 1
        IOMMU_WO = 2
        IOMMU_RW = 3
        IOMMU_EXEC = 4
        IOMMU_PRIV = 8
        IOMMU_GLOBAL = 16
        IOMMU_UNTRANSLATED_ONLY = 32
    # ctypedef IOMMUAccessFlags IOMMUAccessFlags
    ctypedef struct IOMMUTLBEntry:
        AddressSpace* target_as
        hwaddr iova
        hwaddr translated_addr
        hwaddr addr_mask
        IOMMUAccessFlags perm
        uint32_t pasid
    ctypedef enum IOMMUNotifierFlag:
        IOMMU_NOTIFIER_NONE = 0
        IOMMU_NOTIFIER_UNMAP = 1
        IOMMU_NOTIFIER_MAP = 2
        IOMMU_NOTIFIER_DEVIOTLB_UNMAP = 4
    # ctypedef IOMMUNotifierFlag IOMMUNotifierFlag
    ctypedef void (*IOMMUNotify)(IOMMUNotifier*, IOMMUTLBEntry*)
    ctypedef struct pxdgen_anon_IOMMUNotifier_0 "__typeof__(((IOMMUNotifier *)0)->node)":
        IOMMUNotifier* le_next
        IOMMUNotifier** le_prev
    ctypedef struct IOMMUNotifier:
        IOMMUNotify notify
        IOMMUNotifierFlag notifier_flags
        hwaddr start
        hwaddr end
        int iommu_idx
        void* opaque
        pxdgen_anon_IOMMUNotifier_0 node
    # ctypedef IOMMUNotifier IOMMUNotifier
    ctypedef struct IOMMUTLBEvent:
        IOMMUNotifierFlag _type "type"
        IOMMUTLBEntry entry
    # ctypedef IOMMUTLBEvent IOMMUTLBEvent
    void iommu_notifier_init(IOMMUNotifier*, IOMMUNotify, IOMMUNotifierFlag, hwaddr, hwaddr, int)
    ctypedef struct pxdgen_anon_MemoryRegionOps_0 "__typeof__(((MemoryRegionOps *)0)->valid)":
        unsigned int min_access_size
        unsigned int max_access_size
        bint unaligned
        bint (*accepts)(void*, hwaddr, unsigned int, bint, MemTxAttrs)
    ctypedef struct pxdgen_anon_MemoryRegionOps_1 "__typeof__(((MemoryRegionOps *)0)->impl)":
        unsigned int min_access_size
        unsigned int max_access_size
        bint unaligned
    ctypedef struct MemoryRegionOps:
        uint64_t (*read)(void*, hwaddr, unsigned int)
        void (*write)(void*, hwaddr, uint64_t, unsigned int)
        MemTxResult (*read_with_attrs)(void*, hwaddr, uint64_t*, unsigned int, MemTxAttrs)
        MemTxResult (*write_with_attrs)(void*, hwaddr, uint64_t, unsigned int, MemTxAttrs)
        device_endian endianness
        pxdgen_anon_MemoryRegionOps_0 valid
        pxdgen_anon_MemoryRegionOps_1 impl
    ctypedef struct MemoryRegionClass:
        ObjectClass parent_class
    # ctypedef MemoryRegionClass MemoryRegionClass
    cdef enum IOMMUMemoryRegionAttr:
        IOMMU_ATTR_SPAPR_TCE_FD = 0
    ctypedef struct IOMMUMemoryRegionClass:
        MemoryRegionClass parent_class
        IOMMUTLBEntry (*translate)(IOMMUMemoryRegion*, hwaddr, IOMMUAccessFlags, int)
        uint64_t (*get_min_page_size)(IOMMUMemoryRegion*)
        int (*notify_flag_changed)(IOMMUMemoryRegion*, IOMMUNotifierFlag, IOMMUNotifierFlag, Error**)
        void (*replay)(IOMMUMemoryRegion*, IOMMUNotifier*)
        int (*get_attr)(IOMMUMemoryRegion*, IOMMUMemoryRegionAttr, void*)
        int (*attrs_to_index)(IOMMUMemoryRegion*, MemTxAttrs)
        int (*num_indexes)(IOMMUMemoryRegion*)
    MemoryRegion* memory_translate_iotlb(IOMMUTLBEntry*, hwaddr*, Error**)
    # ctypedef CoalescedMemoryRange CoalescedMemoryRange
    # ctypedef MemoryRegionIoeventfd MemoryRegionIoeventfd
    ctypedef union pxdgen_anon_MemoryRegion_0 "__typeof__(((MemoryRegion *)0)->subregions)":
        MemoryRegion* tqh_first
        QTailQLink tqh_circ
    ctypedef union pxdgen_anon_MemoryRegion_1 "__typeof__(((MemoryRegion *)0)->subregions_link)":
        MemoryRegion* tqe_next
        QTailQLink tqe_circ
    ctypedef union pxdgen_anon_MemoryRegion_2 "__typeof__(((MemoryRegion *)0)->coalesced)":
        CoalescedMemoryRange* tqh_first
        QTailQLink tqh_circ
    ctypedef struct MemoryRegion:
        Object parent_obj
        bint romd_mode
        bint ram
        bint subpage
        bint readonly
        bint nonvolatile
        bint rom_device
        bint flush_coalesced_mmio
        bint lockless_io
        bint unmergeable
        uint8_t dirty_log_mask
        bint is_iommu
        RAMBlock* ram_block
        Object* owner
        DeviceState* dev
        const MemoryRegionOps* ops
        void* opaque
        MemoryRegion* container
        int mapped_via_alias
        Int128 size
        hwaddr addr
        void (*destructor)(MemoryRegion*)
        uint64_t align
        bint terminates
        bint ram_device
        bint enabled
        uint8_t vga_logging_count
        MemoryRegion* alias
        hwaddr alias_offset
        int32_t priority
        pxdgen_anon_MemoryRegion_0 subregions
        pxdgen_anon_MemoryRegion_1 subregions_link
        pxdgen_anon_MemoryRegion_2 coalesced
        const char* name
        unsigned int ioeventfd_nb
        MemoryRegionIoeventfd* ioeventfds
        RamDiscardManager* rdm
        bint disable_reentrancy_guard
        bint ram_device_skip_iommu_map
    ctypedef struct pxdgen_anon_IOMMUMemoryRegion_0 "__typeof__(((IOMMUMemoryRegion *)0)->iommu_notify)":
        IOMMUNotifier* lh_first
    ctypedef struct IOMMUMemoryRegion:
        MemoryRegion parent_obj
        pxdgen_anon_IOMMUMemoryRegion_0 iommu_notify
        IOMMUNotifierFlag iommu_notify_flags
    ctypedef union pxdgen_anon_MemoryListener_0 "__typeof__(((MemoryListener *)0)->link)":
        MemoryListener* tqe_next
        QTailQLink tqe_circ
    ctypedef union pxdgen_anon_MemoryListener_1 "__typeof__(((MemoryListener *)0)->link_as)":
        MemoryListener* tqe_next
        QTailQLink tqe_circ
    ctypedef struct MemoryListener:
        void (*begin)(MemoryListener*)
        void (*commit)(MemoryListener*)
        void (*region_add)(MemoryListener*, MemoryRegionSection*)
        void (*region_del)(MemoryListener*, MemoryRegionSection*)
        void (*region_nop)(MemoryListener*, MemoryRegionSection*)
        void (*log_start)(MemoryListener*, MemoryRegionSection*, int, int)
        void (*log_stop)(MemoryListener*, MemoryRegionSection*, int, int)
        void (*log_sync)(MemoryListener*, MemoryRegionSection*)
        void (*log_sync_global)(MemoryListener*, bint)
        void (*log_clear)(MemoryListener*, MemoryRegionSection*)
        bint (*log_global_start)(MemoryListener*, Error**)
        void (*log_global_stop)(MemoryListener*)
        void (*log_global_after_sync)(MemoryListener*)
        void (*eventfd_add)(MemoryListener*, MemoryRegionSection*, bint, uint64_t, EventNotifier*)
        void (*eventfd_del)(MemoryListener*, MemoryRegionSection*, bint, uint64_t, EventNotifier*)
        void (*coalesced_io_add)(MemoryListener*, MemoryRegionSection*, hwaddr, hwaddr)
        void (*coalesced_io_del)(MemoryListener*, MemoryRegionSection*, hwaddr, hwaddr)
        unsigned int priority
        const char* name
        AddressSpace* address_space
        pxdgen_anon_MemoryListener_0 link
        pxdgen_anon_MemoryListener_1 link_as
    ctypedef struct pxdgen_anon_AddressSpaceMapClient_0 "__typeof__(((AddressSpaceMapClient *)0)->link)":
        AddressSpaceMapClient* le_next
        AddressSpaceMapClient** le_prev
    ctypedef struct AddressSpaceMapClient:
        QEMUBH* bh
        pxdgen_anon_AddressSpaceMapClient_0 link
    # ctypedef AddressSpaceMapClient AddressSpaceMapClient
    ctypedef union pxdgen_anon_AddressSpace_0 "__typeof__(((AddressSpace *)0)->listeners)":
        MemoryListener* tqh_first
        QTailQLink tqh_circ
    ctypedef union pxdgen_anon_AddressSpace_1 "__typeof__(((AddressSpace *)0)->address_spaces_link)":
        AddressSpace* tqe_next
        QTailQLink tqe_circ
    ctypedef struct pxdgen_anon_AddressSpace_2 "__typeof__(((AddressSpace *)0)->map_client_list)":
        AddressSpaceMapClient* lh_first
    ctypedef struct AddressSpace:
        rcu_head rcu
        char* name
        MemoryRegion* root
        FlatView* current_map
        int ioeventfd_nb
        int ioeventfd_notifiers
        MemoryRegionIoeventfd* ioeventfds
        pxdgen_anon_AddressSpace_0 listeners
        pxdgen_anon_AddressSpace_1 address_spaces_link
        size_t max_bounce_buffer_size
        size_t bounce_buffer_size
        QemuMutex map_client_list_lock
        pxdgen_anon_AddressSpace_2 map_client_list
    # ctypedef AddressSpaceDispatch AddressSpaceDispatch
    # ctypedef FlatRange FlatRange
    ctypedef struct FlatView:
        rcu_head rcu
        unsigned int ref
        FlatRange* ranges
        unsigned int nr
        unsigned int nr_allocated
        AddressSpaceDispatch* dispatch
        MemoryRegion* root
    FlatView* address_space_to_flatview(const AddressSpace*)
    ctypedef bint (*flatview_cb)(Int128, Int128, const MemoryRegion*, hwaddr, void*)
    void flatview_for_each_range(FlatView*, flatview_cb, void*)
    bint MemoryRegionSection_eq(MemoryRegionSection*, MemoryRegionSection*)
    MemoryRegionSection* memory_region_section_new_copy(MemoryRegionSection*)
    void memory_region_section_free_copy(MemoryRegionSection*)
    bint memory_region_section_intersect_range(MemoryRegionSection*, uint64_t, uint64_t)
    void memory_region_init(MemoryRegion*, Object*, const char*, uint64_t)
    void memory_region_ref(MemoryRegion*)
    void memory_region_unref(MemoryRegion*)
    ctypedef MemoryRegion* MemoryRegion_autoptr
    ctypedef GList* MemoryRegion_listautoptr
    ctypedef GSList* MemoryRegion_slistautoptr
    ctypedef GQueue* MemoryRegion_queueautoptr
    void glib_autoptr_clear_MemoryRegion(MemoryRegion*)
    void glib_autoptr_cleanup_MemoryRegion(MemoryRegion**)
    void glib_autoptr_destroy_MemoryRegion(void*)
    void glib_listautoptr_cleanup_MemoryRegion(GList**)
    void glib_slistautoptr_cleanup_MemoryRegion(GSList**)
    void glib_queueautoptr_cleanup_MemoryRegion(GQueue**)
    void memory_region_init_io(MemoryRegion*, Object*, const MemoryRegionOps*, void*, const char*, uint64_t)
    bint memory_region_init_ram_flags_nomigrate(MemoryRegion*, Object*, const char*, uint64_t, uint32_t, Error**)
    bint memory_region_init_resizeable_ram(MemoryRegion*, Object*, const char*, uint64_t, uint64_t, void (*)(const char*, uint64_t, void*), Error**)
    bint memory_region_init_ram_from_file(MemoryRegion*, Object*, const char*, uint64_t, uint64_t, uint32_t, const char*, ram_addr_t, Error**)
    bint memory_region_init_ram_from_fd(MemoryRegion*, Object*, const char*, uint64_t, uint32_t, int, ram_addr_t, Error**)
    void memory_region_init_ram_ptr(MemoryRegion*, Object*, const char*, uint64_t, void*)
    void memory_region_init_ram_device_ptr(MemoryRegion*, Object*, const char*, uint64_t, void*)
    void memory_region_init_alias(MemoryRegion*, Object*, const char*, MemoryRegion*, hwaddr, uint64_t)
    void memory_region_init_iommu(void*, size_t, const char*, Object*, const char*, uint64_t)
    bint memory_region_init_ram(MemoryRegion*, Object*, const char*, uint64_t, Error**)
    bint memory_region_init_ram_guest_memfd_private(MemoryRegion*, Object*, const char*, uint64_t, Error**)
    bint memory_region_init_rom(MemoryRegion*, Object*, const char*, uint64_t, Error**)
    bint memory_region_init_rom_device(MemoryRegion*, Object*, const MemoryRegionOps*, void*, const char*, uint64_t, Error**)
    Object* memory_region_owner(const MemoryRegion*)
    uint64_t memory_region_size(const MemoryRegion*)
    bint memory_region_is_ram(const MemoryRegion*)
    bint memory_region_is_ram_device(const MemoryRegion*)
    bint memory_region_is_romd(const MemoryRegion*)
    bint memory_region_is_protected(const MemoryRegion*)
    bint memory_region_skip_iommu_map(const MemoryRegion*)
    void memory_region_set_skip_iommu_map(MemoryRegion*, bint)
    bint memory_region_has_guest_memfd_private(const MemoryRegion*)
    IOMMUMemoryRegion* memory_region_get_iommu(const MemoryRegion*)
    IOMMUMemoryRegionClass* memory_region_get_iommu_class_nocheck(IOMMUMemoryRegion*)
    uint64_t memory_region_iommu_get_min_page_size(IOMMUMemoryRegion*)
    void memory_region_notify_iommu(IOMMUMemoryRegion*, int, const IOMMUTLBEvent)
    void memory_region_notify_iommu_one(IOMMUNotifier*, const IOMMUTLBEvent*)
    void memory_region_unmap_iommu_notifier_range(IOMMUNotifier*)
    int memory_region_register_iommu_notifier(MemoryRegion*, IOMMUNotifier*, Error**)
    void memory_region_iommu_replay(IOMMUMemoryRegion*, IOMMUNotifier*)
    void memory_region_unregister_iommu_notifier(MemoryRegion*, IOMMUNotifier*)
    int memory_region_iommu_get_attr(IOMMUMemoryRegion*, IOMMUMemoryRegionAttr, void*)
    int memory_region_iommu_attrs_to_index(IOMMUMemoryRegion*, MemTxAttrs)
    int memory_region_iommu_num_indexes(IOMMUMemoryRegion*)
    const char* memory_region_name(const MemoryRegion*)
    bint memory_region_is_logging(const MemoryRegion*, uint8_t)
    uint8_t memory_region_get_dirty_log_mask(const MemoryRegion*)
    bint memory_region_is_rom(const MemoryRegion*)
    bint memory_region_is_nonvolatile(const MemoryRegion*)
    int memory_region_get_fd(const MemoryRegion*)
    MemoryRegion* memory_region_from_host(void*, ram_addr_t*)
    void* memory_region_get_ram_ptr(const MemoryRegion*)
    void memory_region_ram_resize(MemoryRegion*, ram_addr_t, Error**)
    void memory_region_msync(MemoryRegion*, hwaddr, hwaddr)
    void memory_region_writeback(MemoryRegion*, hwaddr, hwaddr)
    void memory_region_set_log(MemoryRegion*, bint, unsigned int)
    void memory_region_set_dirty(MemoryRegion*, hwaddr, hwaddr)
    void memory_region_clear_dirty_bitmap(MemoryRegion*, hwaddr, hwaddr)
    DirtyBitmapSnapshot* memory_region_snapshot_and_clear_dirty(MemoryRegion*, hwaddr, hwaddr, unsigned int)
    bint memory_region_snapshot_get_dirty(MemoryRegion*, DirtyBitmapSnapshot*, hwaddr, hwaddr)
    void memory_region_reset_dirty(MemoryRegion*, hwaddr, hwaddr, unsigned int)
    void memory_region_flush_rom_device(MemoryRegion*, hwaddr, hwaddr)
    void memory_region_set_readonly(MemoryRegion*, bint)
    void memory_region_set_nonvolatile(MemoryRegion*, bint)
    void memory_region_rom_device_set_romd(MemoryRegion*, bint)
    void memory_region_set_coalescing(MemoryRegion*)
    void memory_region_add_coalescing(MemoryRegion*, hwaddr, uint64_t)
    void memory_region_clear_coalescing(MemoryRegion*)
    void memory_region_set_flush_coalesced(MemoryRegion*)
    void memory_region_clear_flush_coalesced(MemoryRegion*)
    void memory_region_enable_lockless_io(MemoryRegion*)
    void memory_region_add_eventfd(MemoryRegion*, hwaddr, unsigned int, bint, uint64_t, EventNotifier*)
    void memory_region_del_eventfd(MemoryRegion*, hwaddr, unsigned int, bint, uint64_t, EventNotifier*)
    void memory_region_add_subregion(MemoryRegion*, hwaddr, MemoryRegion*)
    void memory_region_add_subregion_overlap(MemoryRegion*, hwaddr, MemoryRegion*, int)
    ram_addr_t memory_region_get_ram_addr(const MemoryRegion*)
    uint64_t memory_region_get_alignment(const MemoryRegion*)
    void memory_region_del_subregion(MemoryRegion*, MemoryRegion*)
    void memory_region_set_enabled(MemoryRegion*, bint)
    void memory_region_set_address(MemoryRegion*, hwaddr)
    void memory_region_set_size(MemoryRegion*, uint64_t)
    void memory_region_set_alias_offset(MemoryRegion*, hwaddr)
    void memory_region_set_unmergeable(MemoryRegion*, bint)
    bint memory_region_present(MemoryRegion*, hwaddr)
    bint memory_region_is_mapped(const MemoryRegion*)
    RamDiscardManager* memory_region_get_ram_discard_manager(MemoryRegion*)
    bint memory_region_has_ram_discard_manager(MemoryRegion*)
    int memory_region_add_ram_discard_source(MemoryRegion*, RamDiscardSource*)
    int memory_region_del_ram_discard_source(MemoryRegion*, RamDiscardSource*)
    MemoryRegionSection memory_region_find(MemoryRegion*, hwaddr, uint64_t)
    void memory_global_dirty_log_sync(bint)
    void memory_global_after_dirty_log_sync()
    void memory_region_transaction_begin()
    void memory_region_transaction_commit()
    void memory_listener_register(MemoryListener*, AddressSpace*)
    void memory_listener_unregister(MemoryListener*)
    bint memory_global_dirty_log_start(unsigned int, Error**)
    void memory_global_dirty_log_stop(unsigned int)
    void mtree_info(bint, bint, bint, bint)
    bint memory_region_access_valid(MemoryRegion*, hwaddr, unsigned int, bint, MemTxAttrs)
    MemTxResult memory_region_dispatch_read(MemoryRegion*, hwaddr, uint64_t*, MemOp, MemTxAttrs)
    MemTxResult memory_region_dispatch_write(MemoryRegion*, hwaddr, uint64_t, MemOp, MemTxAttrs)
    void address_space_init(AddressSpace*, MemoryRegion*, const char*)
    void address_space_destroy(AddressSpace*)
    void address_space_destroy_free(AddressSpace*)
    void address_space_remove_listeners(const AddressSpace*)
    MemTxResult address_space_rw(const AddressSpace*, hwaddr, MemTxAttrs, void*, hwaddr, bint)
    MemTxResult address_space_write(const AddressSpace*, hwaddr, MemTxAttrs, const void*, hwaddr)
    MemTxResult address_space_write_rom(AddressSpace*, hwaddr, MemTxAttrs, const void*, hwaddr)
    void address_space_flush_icache_range(AddressSpace*, hwaddr, hwaddr)
    IOMMUTLBEntry address_space_get_iotlb_entry(AddressSpace*, hwaddr, bint, MemTxAttrs)
    MemoryRegion* flatview_translate(FlatView*, hwaddr, hwaddr*, hwaddr*, bint, MemTxAttrs)
    MemoryRegion* address_space_translate(AddressSpace*, hwaddr, hwaddr*, hwaddr*, bint, MemTxAttrs)
    bint address_space_access_valid(const AddressSpace*, hwaddr, hwaddr, bint, MemTxAttrs)
    bint address_space_is_io(AddressSpace*, hwaddr)
    void* address_space_map(AddressSpace*, hwaddr, hwaddr*, bint, MemTxAttrs)
    void address_space_unmap(AddressSpace*, void*, hwaddr, bint, hwaddr)
    void address_space_register_map_client(AddressSpace*, QEMUBH*)
    void address_space_unregister_map_client(AddressSpace*, QEMUBH*)
    void qemu_ram_move(void*, const void*, size_t)
    MemTxResult address_space_read_full(const AddressSpace*, hwaddr, MemTxAttrs, void*, hwaddr)
    MemTxResult flatview_read_continue(FlatView*, hwaddr, MemTxAttrs, void*, hwaddr, hwaddr, hwaddr, MemoryRegion*)
    void* qemu_map_ram_ptr(RAMBlock*, ram_addr_t)
    int memory_access_size(MemoryRegion*, unsigned int, hwaddr)
    bint prepare_mmio_access(MemoryRegion*)
    bint memory_region_supports_direct_access(const MemoryRegion*)
    bint memory_access_is_direct(const MemoryRegion*, bint, MemTxAttrs)
    MemTxResult address_space_read(const AddressSpace*, hwaddr, MemTxAttrs, void*, hwaddr)
    MemTxResult address_space_set(const AddressSpace*, hwaddr, uint8_t, hwaddr, MemTxAttrs)
    void qemu_flush_coalesced_mmio_buffer()
    int ram_block_discard_disable(bint)
    int ram_block_uncoordinated_discard_disable(bint)
    int ram_block_discard_require(bint)
    int ram_block_coordinated_discard_require(bint)
    bint ram_block_discard_is_disabled()
    bint ram_block_discard_is_required()
    void ram_block_add_cpr_blocker(RAMBlock*, Error**)
    void ram_block_del_cpr_blocker(RAMBlock*)
    void* gpa2hva(MemoryRegion**, hwaddr, uint64_t, Error**)


