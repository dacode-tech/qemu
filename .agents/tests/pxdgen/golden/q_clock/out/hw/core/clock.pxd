from libc.stdint cimport uint64_t as uint64_t
from libc.stdint cimport uint32_t as uint32_t

cdef extern from "hw/core/clock.h":
    struct _GList:
        pass
    ctypedef _GList GList
    struct _GSList:
        pass
    ctypedef _GSList GSList
    struct _GQueue:
        pass
    ctypedef _GQueue GQueue
    ctypedef struct Object:
        pass
    # ctypedef Object Object
    ctypedef struct VMStateDescription:
        pass
    # ctypedef VMStateDescription VMStateDescription
    # ctypedef Clock Clock
    ctypedef Clock* Clock_autoptr
    ctypedef GList* Clock_listautoptr
    ctypedef GSList* Clock_slistautoptr
    ctypedef GQueue* Clock_queueautoptr
    void glib_autoptr_clear_Clock(Clock*)
    void glib_autoptr_cleanup_Clock(Clock**)
    void glib_autoptr_destroy_Clock(void*)
    void glib_listautoptr_cleanup_Clock(GList**)
    void glib_slistautoptr_cleanup_Clock(GSList**)
    void glib_queueautoptr_cleanup_Clock(GQueue**)
    Clock* CLOCK(const void*)
    cdef enum ClockEvent:
        ClockUpdate = 1
        ClockPreUpdate = 2
    # ctypedef ClockEvent ClockEvent
    ctypedef void ClockCallback(void*, ClockEvent)
    ctypedef struct pxdgen_anon_Clock_0 "__typeof__(((Clock *)0)->children)":
        Clock* lh_first
    ctypedef struct pxdgen_anon_Clock_1 "__typeof__(((Clock *)0)->sibling)":
        Clock* le_next
        Clock** le_prev
    ctypedef struct Clock:
        Object parent_obj
        uint64_t period
        char* canonical_path
        ClockCallback* callback
        void* callback_opaque
        unsigned int callback_events
        uint32_t multiplier
        uint32_t divider
        Clock* source
        pxdgen_anon_Clock_0 children
        pxdgen_anon_Clock_1 sibling
    extern const VMStateDescription vmstate_clock
    void clock_setup_canonical_path(Clock*)
    Clock* clock_new(Object*, const char*)
    void clock_set_callback(Clock*, ClockCallback*, void*, unsigned int)
    void clock_set_source(Clock*, Clock*)
    bint clock_has_source(const Clock*)
    bint clock_set(Clock*, uint64_t)
    bint clock_set_hz(Clock*, unsigned int)
    bint clock_set_ns(Clock*, unsigned int)
    void clock_propagate(Clock*)
    void clock_update(Clock*, uint64_t)
    void clock_update_hz(Clock*, unsigned int)
    void clock_update_ns(Clock*, unsigned int)
    uint64_t clock_get(const Clock*)
    unsigned int clock_get_hz(Clock*)
    uint64_t clock_ticks_to_ns(const Clock*, uint64_t)
    uint64_t clock_ns_to_ticks(const Clock*, uint64_t)
    bint clock_is_enabled(const Clock*)
    char* clock_display_freq(Clock*)
    bint clock_set_mul_div(Clock*, uint32_t, uint32_t)


