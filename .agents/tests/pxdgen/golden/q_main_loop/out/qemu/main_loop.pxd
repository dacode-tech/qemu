from libc.stdint cimport uint8_t as uint8_t
from libc.stdint cimport uint32_t as uint32_t

cdef extern from "qemu/main-loop.h":
    cdef enum pxdgen_anon_toplevel_0:
        MAIN_LOOP_POLL_FILL = 0
        MAIN_LOOP_POLL_ERR = 1
        MAIN_LOOP_POLL_OK = 2
    ctypedef struct MainLoopClass:
        pass
    ctypedef struct _GList:
        pass
    ctypedef _GList GList
    ctypedef struct _GSList:
        pass
    ctypedef _GSList GSList
    ctypedef struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    ctypedef struct EventLoopBase:
        pass
    # ctypedef EventLoopBase EventLoopBase
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    ctypedef struct AioContext:
        pass
    # ctypedef AioContext AioContext
    ctypedef void IOHandler(void*)
    ctypedef struct EventNotifier:
        pass
    # ctypedef EventNotifier EventNotifier
    ctypedef void EventNotifierHandler(EventNotifier*)
    ctypedef struct _GSource:
        pass
    ctypedef _GSource GSource
    ctypedef struct QemuMutex:
        pass
    # ctypedef QemuMutex QemuMutex
    ctypedef struct BQLLockAuto:
        pass
    ctypedef struct QemuCond:
        pass
    # ctypedef QemuCond QemuCond
    ctypedef struct QEMUBH:
        pass
    # ctypedef QEMUBH QEMUBH
    ctypedef void QEMUBHFunc(void*)
    ctypedef struct MemReentrancyGuard:
        pass
    ctypedef struct _GArray:
        pass
    ctypedef _GArray GArray
    ctypedef struct Notifier:
        pass
    # ctypedef Notifier Notifier
    # ctypedef MainLoop MainLoop
    # ctypedef MainLoopClass MainLoopClass
    ctypedef MainLoop* MainLoop_autoptr
    ctypedef GList* MainLoop_listautoptr
    ctypedef GSList* MainLoop_slistautoptr
    ctypedef GQueue* MainLoop_queueautoptr
    void glib_autoptr_clear_MainLoop(MainLoop*)
    void glib_autoptr_cleanup_MainLoop(MainLoop**)
    void glib_autoptr_destroy_MainLoop(void*)
    void glib_listautoptr_cleanup_MainLoop(GList**)
    void glib_slistautoptr_cleanup_MainLoop(GSList**)
    void glib_queueautoptr_cleanup_MainLoop(GQueue**)
    MainLoop* MAIN_LOOP(const void*)
    MainLoopClass* MAIN_LOOP_GET_CLASS(const void*)
    MainLoopClass* MAIN_LOOP_CLASS(const void*)
    ctypedef struct MainLoop:
        EventLoopBase parent_obj
    # ctypedef MainLoop MainLoop
    int qemu_init_main_loop(Error**)
    void main_loop_wait(int)
    AioContext* qemu_get_aio_context()
    void qemu_notify_event()
    ctypedef void IOReadHandler(void*, uint8_t*, int)
    ctypedef int IOCanReadHandler(void*)
    void qemu_set_fd_handler(int, IOHandler*, IOHandler*, void*)
    void event_notifier_set_handler(EventNotifier*, EventNotifierHandler*)
    GSource* iohandler_get_g_source()
    AioContext* iohandler_get_aio_context()
    void rust_bql_mock_lock()
    bint bql_locked()
    bint mutex_is_bql(QemuMutex*)
    void bql_update_status(bint)
    void bql_block_unlock(bint)
    bint qemu_in_main_thread()
    void bql_lock_impl(const char*, int)
    void bql_unlock()
    # ctypedef BQLLockAuto BQLLockAuto
    BQLLockAuto* bql_auto_lock(const char*, int)
    void bql_auto_unlock(BQLLockAuto*)
    ctypedef BQLLockAuto* BQLLockAuto_autoptr
    ctypedef GList* BQLLockAuto_listautoptr
    ctypedef GSList* BQLLockAuto_slistautoptr
    ctypedef GQueue* BQLLockAuto_queueautoptr
    void glib_autoptr_clear_BQLLockAuto(BQLLockAuto*)
    void glib_autoptr_cleanup_BQLLockAuto(BQLLockAuto**)
    void glib_autoptr_destroy_BQLLockAuto(void*)
    void glib_listautoptr_cleanup_BQLLockAuto(GList**)
    void glib_slistautoptr_cleanup_BQLLockAuto(GSList**)
    void glib_queueautoptr_cleanup_BQLLockAuto(GQueue**)
    void qemu_cond_wait_bql(QemuCond*)
    void qemu_cond_timedwait_bql(QemuCond*, int)
    QEMUBH* qemu_bh_new_full(QEMUBHFunc*, void*, const char*, MemReentrancyGuard*)
    void qemu_bh_schedule_idle(QEMUBH*)
    ctypedef struct MainLoopPoll:
        int state
        uint32_t timeout
        GArray* pollfds
    # ctypedef MainLoopPoll MainLoopPoll
    void main_loop_poll_add_notifier(Notifier*)
    void main_loop_poll_remove_notifier(Notifier*)
    void sigwinch_add_notifier(Notifier*)
    void sigwinch_remove_notifier(Notifier*)


