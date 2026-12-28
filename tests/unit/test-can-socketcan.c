/*
 * Tests for the SocketCAN host bridge helpers and properties
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include <linux/can.h>
#include <net/if.h>
#include "qapi/error.h"
#include "qemu/module.h"
#include "net/can/can_socketcan.h"
#include "net/can_host.h"
#include "qom/object.h"
#include "qom/object_interfaces.h"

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
    /*
     * In struct can_frame byte 5 is __pad, not QEMU flags
     * (len8_dlc is byte 7).
     */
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

static void test_error_frames(void)
{
    g_assert_cmphex(can_socketcan_error_filter_mask(false), ==, 0);
    g_assert_cmphex(can_socketcan_error_filter_mask(true), ==, UINT32_MAX);

    g_assert_false(can_socketcan_drop_error_frame(false, 0x123));
    g_assert_true(can_socketcan_drop_error_frame(false, QEMU_CAN_ERR_FLAG));
    g_assert_true(can_socketcan_drop_error_frame(false,
                                                 QEMU_CAN_ERR_FLAG | 0x123));
    g_assert_false(can_socketcan_drop_error_frame(true,
                                                  QEMU_CAN_ERR_FLAG | 0x123));
    g_assert_false(can_socketcan_drop_error_frame(true, 0x123));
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

static void test_properties_connected(void)
{
    Object *obj = object_new(TYPE_CAN_HOST_SOCKETCAN);
    CanHostState *ch = CAN_HOST(obj);
    CanBusState *bus = CAN_BUS(object_new(TYPE_CAN_BUS));
    char *ifname;
    Error *err = NULL;

    object_property_set_str(obj, "if", "can0", &error_abort);
    object_property_set_bool(obj, "ensure-fd", false, &error_abort);
    object_property_set_bool(obj, "error-frames", false, &error_abort);

    /*
     * can_host_connect() inserts the client after opening the socket.
     * Inserting it directly reaches the same connected state (including
     * the mark_down() state with fd == -1) without a host CAN interface.
     */
    can_bus_insert_client(bus, &ch->bus_client);

    err = NULL;
    g_assert_false(object_property_set_str(obj, "if", "can1", &err));
    g_assert_nonnull(err);
    error_free(err);

    err = NULL;
    g_assert_false(object_property_set_bool(obj, "ensure-fd", true, &err));
    g_assert_nonnull(err);
    error_free(err);

    err = NULL;
    g_assert_false(object_property_set_bool(obj, "error-frames", true, &err));
    g_assert_nonnull(err);
    error_free(err);

    ifname = object_property_get_str(obj, "if", &error_abort);
    g_assert_cmpstr(ifname, ==, "can0");
    g_free(ifname);
    g_assert_false(object_property_get_bool(obj, "ensure-fd", &error_abort));
    g_assert_false(object_property_get_bool(obj, "error-frames",
                                           &error_abort));

    can_bus_remove_client(&ch->bus_client);
    object_unref(obj);
    object_unref(OBJECT(bus));
}

static void test_real_vcan(void)
{
    Object *objects;
    Object *bus_obj;
    Object *obj;
    CanHostState *ch;
    Error *err = NULL;

    if (!if_nametoindex("vcan0")) {
        g_test_skip("vcan0 interface not available");
        return;
    }

    objects = object_get_objects_root();
    bus_obj = object_new(TYPE_CAN_BUS);
    obj = object_new(TYPE_CAN_HOST_SOCKETCAN);
    ch = CAN_HOST(obj);

    object_property_add_child(objects, "test-can-bus", bus_obj);
    object_property_add_child(objects, "test-can-host-socketcan", obj);
    object_property_set_link(obj, "canbus", bus_obj, &error_abort);

    object_property_set_str(obj, "if", "vcan0", &error_abort);
    g_assert_true(user_creatable_complete(USER_CREATABLE(obj), &err));
    g_assert_null(err);
    g_assert_nonnull(ch->bus_client.bus);

    err = NULL;
    g_assert_false(object_property_set_str(obj, "if", "vcan1", &err));
    g_assert_nonnull(err);
    error_free(err);

    object_unparent(obj);
    object_unref(obj);
    object_unparent(bus_obj);
    object_unref(bus_obj);
}

static void test_connect_failure_resets_fd_mode(void)
{
    Object *objects = object_get_objects_root();
    Object *bus_obj = object_new(TYPE_CAN_BUS);
    Object *obj = object_new(TYPE_CAN_HOST_SOCKETCAN);
    CanHostState *ch = CAN_HOST(obj);
    bool ok;
    Error *err = NULL;

    object_property_add_child(objects, "test-can-bus-fail", bus_obj);
    object_property_add_child(objects, "test-can-host-fail", obj);
    object_property_set_link(obj, "canbus", bus_obj, &error_abort);
    object_property_set_str(obj, "if", "lo", &error_abort);

    /*
     * lo is not a CAN interface.  On a host with CAN socket support, opening
     * reaches the bind failure after fd_mode was set by CAN_RAW_FD_FRAMES.
     */
    ok = user_creatable_complete(USER_CREATABLE(obj), &err);
    if (ok) {
        error_free(err);
        g_test_skip("loopback accepted as a SocketCAN interface");
    } else {
        g_assert_nonnull(err);
        if (strstr(error_get_pretty(err),
                   "failed to bind to host interface lo")) {
            g_assert_false(ch->bus_client.fd_mode);
        } else {
            g_test_skip("CAN socket setup failed before the bind path");
        }
        error_free(err);
    }

    object_unparent(obj);
    object_unref(obj);
    object_unparent(bus_obj);
    object_unref(bus_obj);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    module_call_init(MODULE_INIT_QOM);

    g_test_add_func("/can-socketcan/read-len", test_read_len);
    g_test_add_func("/can-socketcan/rx-convert", test_rx_convert);
    g_test_add_func("/can-socketcan/write-len", test_write_len);
    g_test_add_func("/can-socketcan/fd-mtu", test_fd_mtu);
    g_test_add_func("/can-socketcan/error-frames", test_error_frames);
    g_test_add_func("/can-socketcan/properties", test_properties);
    g_test_add_func("/can-socketcan/properties-connected",
                    test_properties_connected);
    g_test_add_func("/can-socketcan/connect-failure-fd-mode",
                    test_connect_failure_resets_fd_mode);
    g_test_add_func("/can-socketcan/real-vcan", test_real_vcan);

    return g_test_run();
}
