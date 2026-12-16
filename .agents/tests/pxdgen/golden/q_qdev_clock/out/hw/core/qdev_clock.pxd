from libc.stddef cimport size_t as size_t

cdef extern from "hw/core/qdev-clock.h":
    ctypedef struct Clock:
        pass
    # ctypedef Clock Clock
    ctypedef struct DeviceState:
        pass
    # ctypedef DeviceState DeviceState
    cdef enum ClockEvent:
        pass
    # ctypedef ClockEvent ClockEvent
    ctypedef void ClockCallback(void*, ClockEvent)
    Clock* qdev_init_clock_in(DeviceState*, const char*, ClockCallback*, void*, unsigned int)
    Clock* qdev_init_clock_out(DeviceState*, const char*)
    Clock* qdev_get_clock_in(DeviceState*, const char*)
    Clock* qdev_get_clock_out(DeviceState*, const char*)
    void qdev_connect_clock_in(DeviceState*, const char*, Clock*)
    Clock* qdev_alias_clock(DeviceState*, const char*, DeviceState*, const char*)
    void qdev_finalize_clocklist(DeviceState*)
    struct ClockPortInitElem:
        const char* name
        bint is_output
        ClockCallback* callback
        unsigned int callback_events
        size_t offset
    ctypedef ClockPortInitElem[] ClockPortInitArray
    void qdev_init_clocks(DeviceState*, const ClockPortInitArray)


