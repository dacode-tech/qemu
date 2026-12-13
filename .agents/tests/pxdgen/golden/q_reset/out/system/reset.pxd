
cdef extern from "system/reset.h":
    ctypedef struct Object:
        pass
    # ctypedef Object Object
    cdef enum ResetType:
        pass
    # ctypedef ResetType ResetType
    ctypedef void QEMUResetHandler(void*)
    void qemu_register_resettable(Object*)
    void qemu_unregister_resettable(Object*)
    void qemu_register_reset(QEMUResetHandler*, void*)
    void qemu_register_reset_nosnapshotload(QEMUResetHandler*, void*)
    void qemu_unregister_reset(QEMUResetHandler*, void*)
    void qemu_devices_reset(ResetType)


