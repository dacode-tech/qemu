
cdef extern from "user.h":
    ctypedef gboolean (*GSourceFunc)(gpointer)
    ctypedef IRQState* qemu_irq
    void user_add_timeout(GSourceFunc)
    void user_raise(qemu_irq)


