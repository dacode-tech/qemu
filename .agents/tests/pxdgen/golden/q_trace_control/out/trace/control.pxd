from libc.stddef cimport size_t as size_t
from libc.stdio cimport FILE as FILE

cdef extern from "trace/control.h":
    ctypedef struct TraceEvent:
        pass
    # ctypedef TraceEvent TraceEvent
    ctypedef struct _IO_FILE:
        pass
    ctypedef struct QemuOptsList:
        pass
    # ctypedef QemuOptsList QemuOptsList
    ctypedef struct TraceEventIter:
        size_t event
        size_t group
        size_t group_id
        const char* pattern
    # ctypedef TraceEventIter TraceEventIter
    void trace_event_iter_init_all(TraceEventIter*)
    void trace_event_iter_init_pattern(TraceEventIter*, const char*)
    void trace_event_iter_init_group(TraceEventIter*, size_t)
    TraceEvent* trace_event_iter_next(TraceEventIter*)
    TraceEvent* trace_event_name(const char*)
    bint trace_event_is_pattern(const char*)
    const char* trace_event_get_name(TraceEvent*)
    bint trace_event_get_state_dynamic(TraceEvent*)
    void trace_event_set_state_dynamic(TraceEvent*, bint)
    bint trace_init_backends()
    void trace_init_file()
    void trace_list_events(FILE*)
    void trace_enable_events(const char*)
    extern QemuOptsList qemu_trace_opts
    void trace_opt_parse(const char*)


