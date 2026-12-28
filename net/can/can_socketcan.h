/*
 * SocketCAN host bridge helpers
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef NET_CAN_SOCKETCAN_H
#define NET_CAN_SOCKETCAN_H

#include "qapi/error.h"
#include "net/can_emu.h"

#define TYPE_CAN_HOST_SOCKETCAN "can-host-socketcan"

bool can_socketcan_valid_read_len(size_t len, bool fd_mode);
void can_socketcan_rx_to_qemu(qemu_can_frame *frame, size_t len, bool fd_mode);
size_t can_socketcan_write_len(const qemu_can_frame *frame, bool fd_mode);
bool can_socketcan_check_fd_mtu(int mtu, bool ensure_fd, Error **errp);
uint32_t can_socketcan_error_filter_mask(bool error_frames);
bool can_socketcan_drop_error_frame(bool error_frames, qemu_canid_t can_id);

#endif
