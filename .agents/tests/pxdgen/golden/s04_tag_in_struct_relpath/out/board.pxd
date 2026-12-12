
cdef extern from "board.h":
    struct NVDIMMState:
        pass
    ctypedef struct MachineState:
        int ram_slots
        NVDIMMState* nvdimms_state
    # ctypedef MachineState MachineState
    void machine_init_nvdimms(MachineState*)


