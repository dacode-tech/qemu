
cdef extern from "system/runstate.h":
    cdef enum RunState:
        pass
    # ctypedef RunState RunState
    ctypedef struct VMChangeStateEntry:
        pass
    # ctypedef VMChangeStateEntry VMChangeStateEntry
    ctypedef struct DeviceState:
        pass
    # ctypedef DeviceState DeviceState
    cdef enum ShutdownCause:
        pass
    # ctypedef ShutdownCause ShutdownCause
    ctypedef struct Notifier:
        pass
    # ctypedef Notifier Notifier
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    ctypedef int __pid_t
    ctypedef __pid_t pid_t
    ctypedef struct GuestPanicInformation:
        pass
    # ctypedef GuestPanicInformation GuestPanicInformation
    bint runstate_check(RunState)
    void runstate_set(RunState)
    RunState runstate_get()
    bint runstate_is_running()
    bint runstate_needs_reset()
    void runstate_replay_enable()
    ctypedef void VMChangeStateHandler(void*, bint, RunState)
    ctypedef int VMChangeStateHandlerWithRet(void*, bint, RunState)
    VMChangeStateEntry* qemu_add_vm_change_state_handler(VMChangeStateHandler*, void*)
    VMChangeStateEntry* qemu_add_vm_change_state_handler_prio(VMChangeStateHandler*, void*, int)
    VMChangeStateEntry* qemu_add_vm_change_state_handler_prio_full(VMChangeStateHandler*, VMChangeStateHandler*, VMChangeStateHandlerWithRet*, void*, int)
    VMChangeStateEntry* qdev_add_vm_change_state_handler(DeviceState*, VMChangeStateHandler*, VMChangeStateHandlerWithRet*, void*)
    VMChangeStateEntry* qdev_add_vm_change_state_handler_full(DeviceState*, VMChangeStateHandler*, VMChangeStateHandler*, VMChangeStateHandlerWithRet*, void*)
    void qemu_del_vm_change_state_handler(VMChangeStateEntry*)
    int vm_state_notify(bint, RunState)
    bint shutdown_caused_by_guest(ShutdownCause)
    bint runstate_is_live(RunState)
    void vm_start()
    int vm_prepare_start(bint)
    void vm_resume(RunState)
    int vm_stop(RunState)
    int vm_stop_force_state(RunState)
    int vm_shutdown()
    void vm_set_suspended(bint)
    bint vm_get_suspended()
    cdef enum WakeupReason:
        QEMU_WAKEUP_REASON_NONE = 0
        QEMU_WAKEUP_REASON_RTC = 1
        QEMU_WAKEUP_REASON_PMTIMER = 2
        QEMU_WAKEUP_REASON_OTHER = 3
    # ctypedef WakeupReason WakeupReason
    void qemu_system_reset_request(ShutdownCause)
    void qemu_system_suspend_request()
    void qemu_register_suspend_notifier(Notifier*)
    bint qemu_wakeup_suspend_enabled()
    void qemu_system_wakeup_request(WakeupReason, Error**)
    void qemu_system_wakeup_enable(WakeupReason, bint)
    void qemu_register_wakeup_notifier(Notifier*)
    void qemu_register_wakeup_support()
    void qemu_system_shutdown_request_with_code(ShutdownCause, int)
    void qemu_system_shutdown_request(ShutdownCause)
    void qemu_system_powerdown_request()
    void qemu_register_powerdown_notifier(Notifier*)
    void qemu_register_shutdown_notifier(Notifier*)
    void qemu_system_debug_request()
    void qemu_system_vmstop_request(RunState)
    void qemu_system_vmstop_request_prepare()
    bint qemu_vmstop_requested(RunState*)
    ShutdownCause qemu_shutdown_requested_get()
    bint qemu_force_shutdown_requested()
    ShutdownCause qemu_reset_requested_get()
    void qemu_system_killed(int, pid_t)
    void qemu_system_reset(ShutdownCause)
    void qemu_system_guest_panicked(GuestPanicInformation*)
    void qemu_system_guest_crashloaded(GuestPanicInformation*)
    void qemu_system_guest_pvshutdown()
    bint qemu_system_dump_in_progress()


