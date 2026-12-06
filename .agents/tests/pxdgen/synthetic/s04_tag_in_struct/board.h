/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Synthetic pxdgen fixture input (qemu:U7); not a QEMU header. */
#ifndef S04_BOARD_H
#define S04_BOARD_H
/* Mirrors MachineState::nvdimms_state: the tag is first declared here. */
typedef struct MachineState {
    int ram_slots;
    struct NVDIMMState *nvdimms_state;
} MachineState;
void machine_init_nvdimms(MachineState *ms);
#endif
