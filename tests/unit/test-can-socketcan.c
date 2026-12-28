/*
 * Tests for the SocketCAN host bridge helpers and properties
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include <linux/can.h>
#include "qapi/error.h"
#include "qemu/module.h"
#include "net/can/can_socketcan.h"
#include "qom/object.h"

static void test_read_len(void)
{
    g_assert_false(can_socketcan_valid_read_len(0, false));
    g_assert_false(can_socketcan_valid_read_len(0, true));
    g_assert_false(can_socketcan_valid_read_len(CAN_MTU - 1, true));
    g_assert_true(can_socketcan_valid_read_len(CAN_MTU, false));
    g_assert_true(can_socketcan_valid_read_len(CAN_MTU, true));
    g_assert_false(can_socketcan_valid_read_len(CANFD_MTU, false));
    g_assert_true(can_socketcan_valid_read_len(CANFD_MTU, true));
    g_assert_false(can_socketcan_valid_read_len(CANFD_MTU + 1, true));
}

static void test_rx_convert(void)
{
    qemu_can_frame frame;

    memset(&frame, 0, sizeof(frame));
    /* A classic frame's byte 5 is len8_dlc, not QEMU flags. */
    frame.flags = 0x5a;
    can_socketcan_rx_to_qemu(&frame, CAN_MTU, true);
    g_assert_cmpuint(frame.flags, ==, 0);

    frame.flags = 0x5a;
    can_socketcan_rx_to_qemu(&frame, CAN_MTU, false);
    g_assert_cmpuint(frame.flags, ==, 0);

    frame.flags = QEMU_CAN_FRMF_BRS | QEMU_CAN_FRMF_ESI | 0x40;
    can_socketcan_rx_to_qemu(&frame, CANFD_MTU, true);
    g_assert_cmpuint(frame.flags, ==,
                     QEMU_CAN_FRMF_BRS | QEMU_CAN_FRMF_ESI |
                     QEMU_CAN_FRMF_TYPE_FD);
}

static void test_write_len(void)
{
    qemu_can_frame frame;

    memset(&frame, 0, sizeof(frame));
    g_assert_cmpuint(can_socketcan_write_len(&frame, false), ==, CAN_MTU);
    g_assert_cmpuint(can_socketcan_write_len(&frame, true), ==, CAN_MTU);

    frame.flags = QEMU_CAN_FRMF_TYPE_FD;
    g_assert_cmpuint(can_socketcan_write_len(&frame, true), ==, CANFD_MTU);
    g_assert_cmpuint(can_socketcan_write_len(&frame, false), ==, 0);
}

static void test_fd_mtu(void)
{
    Error *err = NULL;

    g_assert_true(can_socketcan_check_fd_mtu(CAN_MTU, false, &err));
    g_assert_null(err);
    g_assert_true(can_socketcan_check_fd_mtu(CANFD_MTU, false, &err));
    g_assert_null(err);
    g_assert_true(can_socketcan_check_fd_mtu(CANFD_MTU, true, &err));
    g_assert_null(err);

    g_assert_false(can_socketcan_check_fd_mtu(CAN_MTU, true, &err));
    g_assert_nonnull(err);
    error_free(err);
}

static void test_properties(void)
{
    Object *obj = object_new(TYPE_CAN_HOST_SOCKETCAN);

    g_assert_false(object_property_get_bool(obj, "ensure-fd", &error_abort));
    g_assert_false(object_property_get_bool(obj, "error-frames",
                                            &error_abort));

    object_property_set_bool(obj, "ensure-fd", true, &error_abort);
    g_assert_true(object_property_get_bool(obj, "ensure-fd", &error_abort));
    object_property_set_bool(obj, "error-frames", true, &error_abort);
    g_assert_true(object_property_get_bool(obj, "error-frames",
                                           &error_abort));

    object_property_set_bool(obj, "ensure-fd", false, &error_abort);
    g_assert_false(object_property_get_bool(obj, "ensure-fd", &error_abort));

    object_unref(obj);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    module_call_init(MODULE_INIT_QOM);

    g_test_add_func("/can-socketcan/read-len", test_read_len);
    g_test_add_func("/can-socketcan/rx-convert", test_rx_convert);
    g_test_add_func("/can-socketcan/write-len", test_write_len);
    g_test_add_func("/can-socketcan/fd-mtu", test_fd_mtu);
    g_test_add_func("/can-socketcan/properties", test_properties);

    return g_test_run();
}
