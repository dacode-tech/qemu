from libc.stddef cimport size_t as size_t
from libc.stdint cimport uintptr_t as uintptr_t
from libc.stdint cimport uint8_t as uint8_t
from libc.stdio cimport FILE as FILE
from libc.stdint cimport int64_t as int64_t
from libc.stdint cimport uint32_t as uint32_t
from libc.stdint cimport uint64_t as uint64_t
from libc.stdint cimport uint16_t as uint16_t
from libc.stdint cimport int32_t as int32_t
from libc.setjmp cimport sigjmp_buf as sigjmp_buf

cdef extern from "hw/core/cpu.h":
    ctypedef struct CPUWatchpoint:
        pass
    struct CPUAddressSpace:
        pass
    struct CPUJumpCache:
        pass
    struct AccelCPUClass:
        pass
    struct SysemuCPUOps:
        pass
    struct SemihostingCPUOps:
        pass
    ctypedef struct DeviceClass:
        pass
    # ctypedef DeviceClass DeviceClass
    ctypedef struct ObjectClass:
        pass
    # ctypedef ObjectClass ObjectClass
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    # ctypedef CPUState CPUState
    ctypedef uintptr_t vaddr
    struct _IO_FILE:
        pass
    ctypedef struct CpuInfoFast:
        pass
    # ctypedef CpuInfoFast CpuInfoFast
    struct _GByteArray:
        pass
    ctypedef _GByteArray GByteArray
    ctypedef struct disassemble_info:
        pass
    # ctypedef disassemble_info disassemble_info
    ctypedef struct TCGCPUOps:
        pass
    # ctypedef TCGCPUOps TCGCPUOps
    ctypedef uint64_t hwaddr
    ctypedef struct MemoryRegionSection:
        pass
    # ctypedef MemoryRegionSection MemoryRegionSection
    ctypedef struct MemTxAttrs:
        pass
    # ctypedef MemTxAttrs MemTxAttrs
    cdef union CPUTLBEntry:
        pass
    # ctypedef CPUTLBEntry CPUTLBEntry
    # ctypedef CPUTLBEntryFull CPUTLBEntryFull
    ctypedef struct QemuSpin:
        pass
    # ctypedef QemuSpin QemuSpin
    ctypedef struct CPUTLBDescFast:
        pass
    # ctypedef CPUTLBDescFast CPUTLBDescFast
    struct _GArray:
        pass
    ctypedef _GArray GArray
    struct KVMState:
        pass
    struct kvm_run:
        pass
    struct qemu_work_item:
        pass
    ctypedef struct DeviceState:
        pass
    # ctypedef DeviceState DeviceState
    ctypedef struct QemuThread:
        pass
    ctypedef struct QemuCond:
        pass
    ctypedef struct QemuMutex:
        pass
    # ctypedef QemuMutex QemuMutex
    ctypedef struct AddressSpace:
        pass
    # ctypedef AddressSpace AddressSpace
    ctypedef struct MemoryRegion:
        pass
    # ctypedef MemoryRegion MemoryRegion
    ctypedef struct QTailQLink:
        pass
    # ctypedef QTailQLink QTailQLink
    ctypedef struct CPUBreakpoint:
        pass
    struct kvm_dirty_gfn:
        pass
    ctypedef struct QemuLockCnt:
        pass
    # ctypedef QemuLockCnt QemuLockCnt
    ctypedef struct CPUPluginState:
        pass
    # ctypedef CPUPluginState CPUPluginState
    ctypedef struct AccelCPUState:
        pass
    # ctypedef AccelCPUState AccelCPUState
    ctypedef struct MemoryMappingList:
        pass
    # ctypedef MemoryMappingList MemoryMappingList
    ctypedef struct ArchDumpInfo:
        pass
    # ctypedef ArchDumpInfo ArchDumpInfo
    ctypedef struct GuestPhysBlockList:
        pass
    # ctypedef GuestPhysBlockList GuestPhysBlockList
    ctypedef long __ssize_t
    ctypedef __ssize_t ssize_t
    ctypedef struct GuestPanicInformation:
        pass
    # ctypedef GuestPanicInformation GuestPanicInformation
    # ctypedef CPUBreakpoint CPUBreakpoint
    ctypedef struct VMStateDescription:
        pass
    # ctypedef VMStateDescription VMStateDescription
    ctypedef int (*WriteCoreDumpFunction)(const void*, size_t, void*)
    # ctypedef CPUClass CPUClass
    CPUClass* CPU_GET_CLASS(const void*)
    CPUClass* CPU_CLASS(const void*)
    # ctypedef CPUWatchpoint CPUWatchpoint
    ctypedef struct CPUClass:
        DeviceClass parent_class
        ObjectClass* (*class_by_name)(const char*)
        void (*list_cpus)()
        void (*parse_features)(const char*, char*, Error**)
        int (*memory_rw_debug)(CPUState*, vaddr, uint8_t*, size_t, bint)
        void (*dump_state)(CPUState*, FILE*, int)
        void (*query_cpu_fast)(CPUState*, CpuInfoFast*)
        int64_t (*get_arch_id)(CPUState*)
        void (*set_pc)(CPUState*, vaddr)
        vaddr (*get_pc)(CPUState*)
        int (*gdb_read_register)(CPUState*, GByteArray*, int)
        int (*gdb_write_register)(CPUState*, uint8_t*, int)
        vaddr (*gdb_adjust_breakpoint)(CPUState*, vaddr)
        const char* gdb_core_xml_file
        const char* (*gdb_arch_name)(CPUState*)
        const char* (*gdb_get_core_xml_file)(CPUState*)
        const char* (*exception_name)(int)
        void (*disas_set_info)(const CPUState*, disassemble_info*)
        const char* deprecation_note
        AccelCPUClass* accel_cpu
        const SysemuCPUOps* sysemu_ops
        const TCGCPUOps* tcg_ops
        const SemihostingCPUOps* semi_ops
        int reset_dump_flags
        int gdb_num_core_regs
        bint gdb_stop_before_watchpoint
        int max_as
    ctypedef uint32_t MMUIdxMap
    ctypedef struct pxdgen_anon_pxdgen_anon_CPUTLBEntryFull_0_0 "__typeof__(((CPUTLBEntryFull *)0)->extra.arm)":
        uint8_t pte_attrs
        uint8_t shareability
        bint guarded
    ctypedef union pxdgen_anon_CPUTLBEntryFull_0 "__typeof__(((CPUTLBEntryFull *)0)->extra)":
        pxdgen_anon_pxdgen_anon_CPUTLBEntryFull_0_0 arm
    ctypedef struct CPUTLBEntryFull:
        hwaddr xlat_offset
        MemoryRegionSection* section
        hwaddr phys_addr
        MemTxAttrs attrs
        uint8_t prot
        uint8_t lg_page_size
        uint8_t tlb_fill_flags
        uint8_t slow_flags[3]
        pxdgen_anon_CPUTLBEntryFull_0 extra
    ctypedef struct CPUTLBDesc:
        vaddr large_page_addr
        vaddr large_page_mask
        int64_t window_begin_ns
        size_t window_max_entries
        size_t n_used_entries
        size_t vindex
        CPUTLBEntry vtable[8]
        CPUTLBEntryFull vfulltlb[8]
        CPUTLBEntryFull* fulltlb
    # ctypedef CPUTLBDesc CPUTLBDesc
    ctypedef struct CPUTLBCommon:
        QemuSpin lock
        MMUIdxMap dirty
        size_t full_flush_count
        size_t part_flush_count
        size_t elide_flush_count
    # ctypedef CPUTLBCommon CPUTLBCommon
    ctypedef struct CPUTLB:
        CPUTLBCommon c
        CPUTLBDesc d[22]
        CPUTLBDescFast f[22]
    # ctypedef CPUTLB CPUTLB
    ctypedef struct pxdgen_anon_IcountDecr_0 "__typeof__(((union IcountDecr *)0)->u16)":
        uint16_t low
        uint16_t high
    cdef union IcountDecr:
        uint32_t u32
        pxdgen_anon_IcountDecr_0 u16
    # ctypedef IcountDecr IcountDecr
    ctypedef struct CPUNegativeOffsetState:
        CPUTLB tlb
        GArray* plugin_mem_cbs
        uint64_t plugin_mem_value_low
        uint64_t plugin_mem_value_high
        int32_t plugin_cb_flags
        IcountDecr icount_decr
        bint can_do_io
    # ctypedef CPUNegativeOffsetState CPUNegativeOffsetState
    ctypedef union run_on_cpu_data:
        int host_int
        unsigned long host_ulong
        void* host_ptr
        vaddr target_ptr
    # ctypedef run_on_cpu_data run_on_cpu_data
    ctypedef void (*run_on_cpu_func)(CPUState*, run_on_cpu_data)
    ctypedef struct pxdgen_anon_CPUState_0 "__typeof__(((CPUState *)0)->work_list)":
        qemu_work_item* sqh_first
        qemu_work_item** sqh_last
    ctypedef union pxdgen_anon_CPUState_1 "__typeof__(((CPUState *)0)->node)":
        CPUState* tqe_next
        QTailQLink tqe_circ
    ctypedef union pxdgen_anon_CPUState_2 "__typeof__(((CPUState *)0)->breakpoints)":
        CPUBreakpoint* tqh_first
        QTailQLink tqh_circ
    ctypedef union pxdgen_anon_CPUState_3 "__typeof__(((CPUState *)0)->watchpoints)":
        CPUWatchpoint* tqh_first
        QTailQLink tqh_circ
    ctypedef struct CPUState:
        DeviceState parent_obj
        const CPUClass* cc
        int nr_threads
        QemuThread* thread
        int thread_id
        bint running
        bint has_waiter
        QemuCond* halt_cond
        bint thread_kicked
        bint created
        bint stop
        bint stopped
        bint start_powered_off
        bint unplug
        bint crash_occurred
        bint exit_request
        int exclusive_context_count
        uint32_t cflags_next_tb
        uint32_t interrupt_request
        unsigned int singlestep_flags
        int64_t icount_budget
        int64_t icount_extra
        uint64_t random_seed
        sigjmp_buf jmp_env
        QemuMutex work_mutex
        pxdgen_anon_CPUState_0 work_list
        CPUAddressSpace* cpu_ases
        AddressSpace* _as "as"
        MemoryRegion* memory
        CPUJumpCache* tb_jmp_cache
        GArray* gdb_regs
        int gdb_num_regs
        int gdb_num_g_regs
        pxdgen_anon_CPUState_1 node
        pxdgen_anon_CPUState_2 breakpoints
        pxdgen_anon_CPUState_3 watchpoints
        CPUWatchpoint* watchpoint_hit
        void* opaque
        uintptr_t mem_io_pc
        int kvm_fd
        KVMState* kvm_state
        kvm_run* kvm_run
        kvm_dirty_gfn* kvm_dirty_gfns
        uint32_t kvm_fetch_index
        uint64_t dirty_pages
        int kvm_vcpu_stats_fd
        QemuLockCnt in_ioctl_lock
        CPUPluginState* plugin_state
        int cpu_index
        int cluster_index
        uint32_t tcg_cflags
        uint32_t halted
        int32_t exception_index
        bint vcpu_dirty
        AccelCPUState* accel
        bint throttle_thread_scheduled
        int64_t throttle_us_per_full
        bint ignore_memory_transaction_failures
        bint prctl_unalign_sigbus
        GArray* iommu_notifiers
        char neg_align[0]
        CPUNegativeOffsetState neg
    int mmuidx_to_fast_index(int)
    CPUTLBDescFast* cpu_tlb_fast(CPUState*, int)
    cdef union CPUTailQ:
        CPUState* tqh_first
        QTailQLink tqh_circ
    # ctypedef CPUTailQ CPUTailQ
    extern CPUTailQ cpus_queue
    extern CPUState* current_cpu
    bint cpu_paging_enabled(const CPUState*)
    bint cpu_get_memory_mapping(CPUState*, MemoryMappingList*, Error**)
    int cpu_write_elf64_note(WriteCoreDumpFunction, CPUState*, int, void*)
    int cpu_write_elf64_qemunote(WriteCoreDumpFunction, CPUState*, void*)
    int cpu_write_elf32_note(WriteCoreDumpFunction, CPUState*, int, void*)
    int cpu_write_elf32_qemunote(WriteCoreDumpFunction, CPUState*, void*)
    int cpu_get_dump_info(const CPUState*, ArchDumpInfo*, const GuestPhysBlockList*)
    ssize_t cpu_get_note_size(const CPUState*, int, int, int)
    int cpu_memory_rw_debug(CPUState*, vaddr, void*, size_t, bint)
    GuestPanicInformation* cpu_get_crash_info(CPUState*)
    cdef enum CPUDumpFlags:
        CPU_DUMP_CODE = 65536
        CPU_DUMP_FPU = 131072
        CPU_DUMP_CCOP = 262144
        CPU_DUMP_VPU = 524288
    void cpu_dump_state(CPUState*, FILE*, int)
    ctypedef struct TranslateForDebugResult:
        hwaddr physaddr
        MemTxAttrs attrs
        uint8_t lg_page_size
    # ctypedef TranslateForDebugResult TranslateForDebugResult
    bint cpu_translate_for_debug(CPUState*, vaddr, TranslateForDebugResult*)
    int cpu_asidx_from_attrs(CPUState*, MemTxAttrs)
    bint cpu_internal_is_big_endian(CPUState*)
    bint cpu_has_work(CPUState*)
    void cpu_list_add(CPUState*)
    void cpu_list_remove(CPUState*)
    void cpu_reset(CPUState*)
    ObjectClass* cpu_class_by_name(const char*, const char*)
    char* cpu_model_from_type(const char*)
    CPUState* cpu_create(const char*)
    const char* parse_cpu_option(const char*)
    bint qemu_cpu_is_self(CPUState*)
    void qemu_cpu_kick(CPUState*)
    bint cpu_is_stopped(const CPUState*)
    void do_run_on_cpu(CPUState*, run_on_cpu_func, run_on_cpu_data, QemuMutex*)
    void run_on_cpu(CPUState*, run_on_cpu_func, run_on_cpu_data)
    void async_run_on_cpu(CPUState*, run_on_cpu_func, run_on_cpu_data)
    void async_safe_run_on_cpu(CPUState*, run_on_cpu_func, run_on_cpu_data)
    bint cpu_in_exclusive_context(const CPUState*)
    CPUState* qemu_get_cpu(int)
    bint cpu_exists(int64_t)
    CPUState* cpu_by_arch_id(int64_t)
    void cpu_interrupt(CPUState*, int)
    bint cpu_test_interrupt(const CPUState*, int)
    void cpu_set_interrupt(CPUState*, int)
    void cpu_set_pc(CPUState*, vaddr)
    void cpu_reset_interrupt(CPUState*, int)
    void cpu_exit(CPUState*)
    void cpu_pause(CPUState*)
    void cpu_resume(CPUState*)
    void cpu_remove_sync(CPUState*)
    void free_queued_cpu_work(CPUState*)
    void process_queued_cpu_work(CPUState*)
    void cpu_exec_start(CPUState*)
    void cpu_exec_end(CPUState*)
    void start_exclusive()
    void end_exclusive()
    void qemu_init_vcpu(CPUState*)
    void cpu_single_step(CPUState*, unsigned int)
    bint cpu_single_stepping(const CPUState*)
    int cpu_breakpoint_insert(CPUState*, vaddr, int, CPUBreakpoint**)
    int cpu_breakpoint_remove(CPUState*, vaddr, int)
    void cpu_breakpoint_remove_by_ref(CPUState*, CPUBreakpoint*)
    void cpu_breakpoint_remove_all(CPUState*, int)
    bint cpu_breakpoint_test(CPUState*, vaddr, int)
    AddressSpace* cpu_get_address_space(CPUState*, int)
    void cpu_abort(CPUState*, const char*, ...)
    void qemu_process_cpu_events(CPUState*)
    bint cpu_common_realize(CPUState*, Error**)
    void cpu_common_unrealize(CPUState*)
    void cpu_exec_reset_hold(CPUState*)
    extern const VMStateDescription vmstate_cpu_common
    cdef enum CacheType:
        DATA_CACHE = 0
        INSTRUCTION_CACHE = 1
        UNIFIED_CACHE = 2
    ctypedef struct CPUCoreCaches:
        CacheType _type "type"
        uint32_t sets
        uint32_t size
        uint32_t level
        uint16_t linesize
        uint8_t attributes
        uint8_t associativity
    # ctypedef CPUCoreCaches CPUCoreCaches


