
cdef extern from "qapi/error.h":
    ctypedef struct Error:
        pass
    # ctypedef Error Error
    ctypedef void* __builtin_va_list
    ctypedef void* __gnuc_va_list
    ctypedef __gnuc_va_list va_list
    struct _GList:
        pass
    ctypedef _GList GList
    struct _GSList:
        pass
    ctypedef _GSList GSList
    struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    cdef enum ErrorClass:
        ERROR_CLASS_GENERIC_ERROR = 0
        ERROR_CLASS_COMMAND_NOT_FOUND = 1
        ERROR_CLASS_DEVICE_NOT_ACTIVE = 2
        ERROR_CLASS_DEVICE_NOT_FOUND = 3
        ERROR_CLASS_KVM_MISSING_CAP = 4
    # ctypedef ErrorClass ErrorClass
    const char* error_get_pretty(const Error*)
    ErrorClass error_get_class(const Error*)
    void error_setg_internal(Error**, const char*, int, const char*, const char*, ...)
    void error_setg_errno_internal(Error**, const char*, int, const char*, int, const char*, ...)
    void error_propagate(Error**, Error*)
    void error_propagate_prepend(Error**, Error*, const char*, ...)
    void error_vprepend(Error* const*, const char*, va_list)
    void error_prepend(Error* const*, const char*, ...)
    void error_append_hint(Error* const*, const char*, ...)
    void error_setg_file_open_internal(Error**, const char*, int, const char*, int, const char*)
    Error* error_copy(const Error*)
    void error_free(Error*)
    void error_free_poisoned(Error*)
    ctypedef Error* Error_autoptr
    ctypedef GList* Error_listautoptr
    ctypedef GSList* Error_slistautoptr
    ctypedef GQueue* Error_queueautoptr
    void glib_autoptr_clear_Error(Error*)
    void glib_autoptr_cleanup_Error(Error**)
    void glib_autoptr_destroy_Error(void*)
    void glib_listautoptr_cleanup_Error(GList**)
    void glib_slistautoptr_cleanup_Error(GSList**)
    void glib_queueautoptr_cleanup_Error(GQueue**)
    void error_free_or_abort(Error**)
    void warn_report_err(Error*)
    void error_report_err(Error*)
    void warn_reportf_err(Error*, const char*, ...)
    void error_reportf_err(Error*, const char*, ...)
    bint warn_report_err_once_cond(bint*, Error*)
    void error_set_internal(Error**, const char*, int, const char*, ErrorClass, const char*, ...)
    ctypedef struct ErrorPropagator:
        Error* local_err
        Error** errp
    # ctypedef ErrorPropagator ErrorPropagator
    void error_propagator_cleanup(ErrorPropagator*)
    void glib_auto_cleanup_ErrorPropagator(ErrorPropagator*)
    extern Error* error_abort
    extern Error* error_fatal


