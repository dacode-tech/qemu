
cdef extern from "main.h":
    ctypedef int gboolean
    ctypedef void* gpointer
    ctypedef gpointer SibHandle
    struct IRQState:
        pass
    ctypedef IRQState* SibIrq
    ctypedef gboolean (*SibCallback)(SibHandle, SibIrq)
    struct SibExternal:
        pass
    ctypedef struct SibRecord:
        pass
    # ctypedef SibRecord SibRecord
    void main_set_callback(SibCallback)
    void main_take_external(SibExternal*)
    void main_use_record(SibRecord*)


