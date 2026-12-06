
cdef extern from "board.h":
    ctypedef struct NVDIMMState:
        pass
    ctypedef struct MachineState:
        int ram_slots
        MachineState.NVDIMMState* nvdimms_state
    # ctypedef MachineState MachineState
    void machine_init_nvdimms(MachineState*)


