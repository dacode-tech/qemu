/*
 * can-host-pyqemu-link: the 72-byte CAN frame payload codec
 *
 * See can_pyqemu_link.h for the layout and the validation rules.  The
 * functions are pure: no state and no allocation, so the codec is unit
 * tested without a link, a bus or a main loop.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "net/can/can_pyqemu_link.h"

QEMU_BUILD_BUG_ON(sizeof(qemu_can_frame) != CAN_PQL_FRAME_SIZE);
QEMU_BUILD_BUG_ON(offsetof(qemu_can_frame, can_dlc) != 4);
QEMU_BUILD_BUG_ON(offsetof(qemu_can_frame, flags) != 5);
QEMU_BUILD_BUG_ON(offsetof(qemu_can_frame, data) != 8);

static const char *can_pql_check(uint8_t len, uint8_t flags)
{
    if (flags & ~CAN_PQL_FLAGS) {
        return "unknown flag bits";
    }
    if (flags & QEMU_CAN_FRMF_TYPE_FD) {
        if (len > CAN_PQL_FD_MAX) {
            return "CAN FD length over 64";
        }
    } else if (len > CAN_PQL_CLASSIC_MAX) {
        return "classical CAN length over 8";
    }
    return NULL;
}

const char *can_pql_frame_check(const qemu_can_frame *frame)
{
    return can_pql_check(frame->can_dlc, frame->flags);
}

const char *can_pql_frame_encode(const qemu_can_frame *frame, uint8_t *out)
{
    const char *err = can_pql_frame_check(frame);

    if (err) {
        return err;
    }
    memset(out, 0, CAN_PQL_FRAME_SIZE);
    stl_le_p(out, frame->can_id);
    out[5] = frame->flags;
    /* O3: an RTR or error frame is sent with length 0 and no data */
    if (!(frame->can_id & (QEMU_CAN_RTR_FLAG | QEMU_CAN_ERR_FLAG))) {
        out[4] = frame->can_dlc;
        memcpy(out + 8, frame->data, frame->can_dlc);
    }
    return NULL;
}

const char *can_pql_frame_decode(const uint8_t *buf, size_t len,
                                 qemu_can_frame *frame)
{
    const char *err;

    if (len != CAN_PQL_FRAME_SIZE) {
        return "CAN frame payload is not 72 bytes";
    }
    err = can_pql_check(buf[4], buf[5]);
    if (err) {
        return err;
    }
    memset(frame, 0, sizeof(*frame));
    frame->can_id = ldl_le_p(buf);
    frame->can_dlc = buf[4];
    frame->flags = buf[5];
    memcpy(frame->data, buf + 8, frame->can_dlc);
    return NULL;
}
