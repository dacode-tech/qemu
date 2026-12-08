
cdef extern from "main.h":
    ctypedef gboolean (*SibCallback)(SibHandle, SibIrq)
    ctypedef struct SibExternal:
        pass
    ctypedef struct SibRecord:
        pass
    void main_set_callback(SibCallback)
    void main_take_external(SibExternal*)
    void main_use_record(SibRecord*)


