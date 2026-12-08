from libc.stdint cimport int64_t as int64_t

cdef extern from "monitor/monitor.h":
    ctypedef struct Monitor:
        pass
    ctypedef struct MonitorClass:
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
    ctypedef struct MonitorQMP:
        pass
    ctypedef struct MonitorQMPClass:
        pass
    ctypedef struct MonitorOptions:
        pass
    ctypedef struct QemuOptsList:
        pass
    # ctypedef QemuOptsList QemuOptsList
    ctypedef struct Coroutine:
        pass
    # ctypedef Coroutine Coroutine
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    ctypedef struct QemuOpts:
        pass
    # ctypedef QemuOpts QemuOpts
    ctypedef struct AddfdInfo:
        pass
    # ctypedef AddfdInfo AddfdInfo
    # ctypedef Monitor Monitor
    # ctypedef MonitorClass MonitorClass
    ctypedef Monitor* Monitor_autoptr
    ctypedef GList* Monitor_listautoptr
    ctypedef GSList* Monitor_slistautoptr
    ctypedef GQueue* Monitor_queueautoptr
    void glib_autoptr_clear_Monitor(Monitor*)
    void glib_autoptr_cleanup_Monitor(Monitor**)
    void glib_autoptr_destroy_Monitor(void*)
    void glib_listautoptr_cleanup_Monitor(GList**)
    void glib_slistautoptr_cleanup_Monitor(GSList**)
    void glib_queueautoptr_cleanup_Monitor(GQueue**)
    Monitor* MONITOR(const void*)
    MonitorClass* MONITOR_GET_CLASS(const void*)
    MonitorClass* MONITOR_CLASS(const void*)
    # ctypedef MonitorQMP MonitorQMP
    # ctypedef MonitorQMPClass MonitorQMPClass
    ctypedef MonitorQMP* MonitorQMP_autoptr
    ctypedef GList* MonitorQMP_listautoptr
    ctypedef GSList* MonitorQMP_slistautoptr
    ctypedef GQueue* MonitorQMP_queueautoptr
    void glib_autoptr_clear_MonitorQMP(MonitorQMP*)
    void glib_autoptr_cleanup_MonitorQMP(MonitorQMP**)
    void glib_autoptr_destroy_MonitorQMP(void*)
    void glib_listautoptr_cleanup_MonitorQMP(GList**)
    void glib_slistautoptr_cleanup_MonitorQMP(GSList**)
    void glib_queueautoptr_cleanup_MonitorQMP(GQueue**)
    MonitorQMP* MONITOR_QMP(const void*)
    MonitorQMPClass* MONITOR_QMP_GET_CLASS(const void*)
    MonitorQMPClass* MONITOR_QMP_CLASS(const void*)
    # ctypedef MonitorOptions MonitorOptions
    extern QemuOptsList qemu_mon_opts
    Monitor* monitor_cur()
    Monitor* monitor_set_cur(Coroutine*, Monitor*)
    void monitor_init_globals()
    void monitor_init_globals_core()
    char* monitor_compat_id()
    void monitor_new_qmp(const char*, const char*, bint, Error**)
    int monitor_new(MonitorOptions*, bint, Error**)
    int monitor_new_opts(QemuOpts*, Error**)
    void monitor_cleanup()
    void monitor_suspend(Monitor*)
    void monitor_resume(Monitor*)
    int monitor_get_fd(Monitor*, const char*, Error**)
    int monitor_fd_param(Monitor*, const char*, Error**)
    int monitor_puts(Monitor*, const char*)
    void monitor_flush(Monitor*)
    int monitor_puts_locked(Monitor*, const char*)
    void monitor_flush_locked(Monitor*)
    AddfdInfo* monitor_fdset_add_fd(int, bint, int64_t, const char*, Error**)
    int monitor_fdset_dup_fd_add(int64_t, int, Error**)
    void monitor_fdset_dup_fd_remove(int)


