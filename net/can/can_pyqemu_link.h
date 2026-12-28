/*
 * can-host-pyqemu-link: the CAN frame payload of a pyqemu link stream
 *
 * One CAN frame travels as the payload of one STREAM_DATA message on a
 * PORT_CAN port.  The payload is a fixed 72-byte little-endian frame
 * with the layout of qemu_can_frame and of SocketCAN's canfd_frame:
 *
 *   offset  size  field
 *   0       4     can_id: bits 0-28 identifier, 29 ERR, 30 RTR, 31 EFF
 *   4       1     length: data bytes, 0..8 classical, 0..64 CAN FD
 *   5       1     flags: 0x01 BRS, 0x02 ESI, 0x10 TYPE_FD
 *   6       2     reserved, sent as zero, ignored on receipt
 *   8       64    data, zero past length
 *
 * A receiver refuses a payload whose size is not 72, whose flags have
 * a bit outside BRS, ESI and TYPE_FD, or whose length exceeds 8
 * without TYPE_FD or 64 with it.  CAN XL is not carried.
 *
 * A sender normalises an RTR or error frame to length 0 with no data;
 * a receiver does not check that.  A CAN FD length need not be a DLC
 * size (0-8, 12, 16, ..., 64): any 0..64 is carried as is.  The wire is
 * little-endian; qemu_can_frame is in host byte order.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef NET_CAN_PYQEMU_LINK_H
#define NET_CAN_PYQEMU_LINK_H

#include "net/can_emu.h"

#define TYPE_CAN_HOST_PYQEMU_LINK "can-host-pyqemu-link"

#define CAN_PQL_FRAME_SIZE      72
#define CAN_PQL_CLASSIC_MAX     8
#define CAN_PQL_FD_MAX          64
#define CAN_PQL_FLAGS           (QEMU_CAN_FRMF_BRS | QEMU_CAN_FRMF_ESI | \
                                 QEMU_CAN_FRMF_TYPE_FD)

/*
 * Check @frame against the payload rules: NULL if it is valid, else a
 * static description of the first rule it breaks.
 */
const char *can_pql_frame_check(const qemu_can_frame *frame);

/*
 * Encode @frame into @out (CAN_PQL_FRAME_SIZE bytes), an RTR or error
 * frame with length 0 and no data.  Returns NULL, or the rule @frame
 * breaks, leaving @out unspecified.
 */
const char *can_pql_frame_encode(const qemu_can_frame *frame, uint8_t *out);

/*
 * Decode the @len byte payload @buf into @frame (data zeroed past the
 * length).  Returns NULL, or the rule the payload breaks.
 */
const char *can_pql_frame_decode(const uint8_t *buf, size_t len,
                                 qemu_can_frame *frame);

#endif
