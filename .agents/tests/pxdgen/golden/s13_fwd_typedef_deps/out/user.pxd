
cdef extern from "user.h":
    ctypedef int gboolean
    ctypedef void* gpointer
    ctypedef gboolean (*GSourceFunc)(gpointer)
    ctypedef struct IRQState:
        pass
    ctypedef IRQState* qemu_irq
    void user_add_timeout(GSourceFunc)
    void user_raise(qemu_irq)


