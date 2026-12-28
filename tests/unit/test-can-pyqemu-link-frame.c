/*
 * The 72-byte CAN frame payload of can-host-pyqemu-link (D77 O3)
 *
 * Golden vectors: the same bytes are checked against the Python codec
 * (pyqemu.link.can) by tests/pyqemu/test_can_link.py, so both ends of
 * a PORT_CAN stream agree on the layout.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "net/can/can_pyqemu_link.h"

/* standard id 0x123, 3 bytes 11 22 33 */
static const uint8_t golden_std[CAN_PQL_FRAME_SIZE] = {
    0x23, 0x01, 0x00, 0x00, 0x03, 0x00, 0x00, 0x00,
    0x11, 0x22, 0x33,
};

/* extended id 0x1abcdef0 (EFF), FD + BRS, 12 bytes 0..11 */
static const uint8_t golden_fd[CAN_PQL_FRAME_SIZE] = {
    0xf0, 0xde, 0xbc, 0x9a, 0x0c, 0x11, 0x00, 0x00,
    0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07,
    0x08, 0x09, 0x0a, 0x0b,
};

/* RTR, standard id 0x7ff, length 0 */
static const uint8_t golden_rtr[CAN_PQL_FRAME_SIZE] = {
    0xff, 0x07, 0x00, 0x40,
};

static void test_encode_golden(void)
{
    qemu_can_frame f;
    uint8_t out[CAN_PQL_FRAME_SIZE];
    int i;

    memset(&f, 0, sizeof(f));
    f.can_id = 0x123;
    f.can_dlc = 3;
    f.data[0] = 0x11;
    f.data[1] = 0x22;
    f.data[2] = 0x33;
    f.data[3] = 0xee;   /* past the length: not sent */
    g_assert_null(can_pql_frame_encode(&f, out));
    g_assert_cmpmem(out, sizeof(out), golden_std, sizeof(golden_std));

    memset(&f, 0, sizeof(f));
    f.can_id = 0x1abcdef0 | QEMU_CAN_EFF_FLAG;
    f.can_dlc = 12;
    f.flags = QEMU_CAN_FRMF_TYPE_FD | QEMU_CAN_FRMF_BRS;
    for (i = 0; i < 12; i++) {
        f.data[i] = i;
    }
    g_assert_null(can_pql_frame_encode(&f, out));
    g_assert_cmpmem(out, sizeof(out), golden_fd, sizeof(golden_fd));

    memset(&f, 0, sizeof(f));
    f.can_id = 0x7ff | QEMU_CAN_RTR_FLAG;
    g_assert_null(can_pql_frame_encode(&f, out));
    g_assert_cmpmem(out, sizeof(out), golden_rtr, sizeof(golden_rtr));
}

static void test_encode_normalise(void)
{
    qemu_can_frame f;
    uint8_t out[CAN_PQL_FRAME_SIZE];
    int i;

    /* O3: RTR and error frames go out with length 0 and no data */
    memset(&f, 0, sizeof(f));
    f.can_id = 0x7ff | QEMU_CAN_RTR_FLAG;
    f.can_dlc = 4;
    memset(f.data, 0xaa, sizeof(f.data));
    g_assert_null(can_pql_frame_encode(&f, out));
    g_assert_cmpmem(out, sizeof(out), golden_rtr, sizeof(golden_rtr));
    f.can_id = 0x4 | QEMU_CAN_ERR_FLAG;
    f.can_dlc = 8;
    g_assert_null(can_pql_frame_encode(&f, out));
    g_assert_cmphex(ldl_le_p(out), ==, 0x4 | QEMU_CAN_ERR_FLAG);
    for (i = 4; i < CAN_PQL_FRAME_SIZE; i++) {
        g_assert_cmpuint(out[i], ==, 0);
    }

    /* the receiver is lenient: an RTR frame with a length is taken */
    memcpy(out, golden_rtr, sizeof(out));
    out[4] = 2;
    g_assert_null(can_pql_frame_decode(out, sizeof(out), &f));
    g_assert_cmpuint(f.can_dlc, ==, 2);

    /* an FD length that is not a DLC size is carried as is */
    memset(&f, 0, sizeof(f));
    f.can_dlc = 13;
    f.flags = QEMU_CAN_FRMF_TYPE_FD;
    g_assert_null(can_pql_frame_encode(&f, out));
    g_assert_cmpuint(out[4], ==, 13);
    g_assert_null(can_pql_frame_decode(out, sizeof(out), &f));
    g_assert_cmpuint(f.can_dlc, ==, 13);
}

static void test_decode_golden(void)
{
    qemu_can_frame f;
    uint8_t buf[CAN_PQL_FRAME_SIZE];

    g_assert_null(can_pql_frame_decode(golden_fd, sizeof(golden_fd), &f));
    g_assert_cmphex(f.can_id, ==, 0x9abcdef0);
    g_assert_cmpuint(f.can_dlc, ==, 12);
    g_assert_cmphex(f.flags, ==, 0x11);
    g_assert_cmpuint(f.data[11], ==, 11);
    g_assert_cmpuint(f.data[12], ==, 0);

    /* reserved bytes and data past the length are ignored */
    memcpy(buf, golden_std, sizeof(buf));
    buf[6] = 0xaa;
    buf[7] = 0xbb;
    buf[20] = 0xcc;
    g_assert_null(can_pql_frame_decode(buf, sizeof(buf), &f));
    g_assert_cmphex(f.can_id, ==, 0x123);
    g_assert_cmpuint(f.can_dlc, ==, 3);
    g_assert_cmpuint(f.data[2], ==, 0x33);
    g_assert_cmpuint(f.data[12], ==, 0);
}

static void test_decode_reject(void)
{
    qemu_can_frame f;
    uint8_t buf[CAN_PQL_FRAME_SIZE + 1];

    memset(buf, 0, sizeof(buf));
    /* size: classical can_frame (16), one short, one long, XL-sized */
    g_assert_nonnull(can_pql_frame_decode(buf, 0, &f));
    g_assert_nonnull(can_pql_frame_decode(buf, 16, &f));
    g_assert_nonnull(can_pql_frame_decode(buf, CAN_PQL_FRAME_SIZE - 1, &f));
    g_assert_nonnull(can_pql_frame_decode(buf, CAN_PQL_FRAME_SIZE + 1, &f));
    g_assert_null(can_pql_frame_decode(buf, CAN_PQL_FRAME_SIZE, &f));

    /* length gating */
    buf[4] = 8;
    g_assert_null(can_pql_frame_decode(buf, CAN_PQL_FRAME_SIZE, &f));
    buf[4] = 9;
    g_assert_nonnull(can_pql_frame_decode(buf, CAN_PQL_FRAME_SIZE, &f));
    buf[5] = QEMU_CAN_FRMF_TYPE_FD;
    g_assert_null(can_pql_frame_decode(buf, CAN_PQL_FRAME_SIZE, &f));
    buf[4] = 64;
    g_assert_null(can_pql_frame_decode(buf, CAN_PQL_FRAME_SIZE, &f));
    buf[4] = 65;
    g_assert_nonnull(can_pql_frame_decode(buf, CAN_PQL_FRAME_SIZE, &f));

    /* unknown flag bits, one at a time (0x80 is the CAN XL bit) */
    buf[4] = 0;
    for (int bit = 0; bit < 8; bit++) {
        buf[5] = 1 << bit;
        if ((1 << bit) & CAN_PQL_FLAGS) {
            g_assert_null(can_pql_frame_decode(buf, CAN_PQL_FRAME_SIZE, &f));
        } else {
            g_assert_nonnull(can_pql_frame_decode(buf, CAN_PQL_FRAME_SIZE,
                                                  &f));
        }
    }
}

static void test_encode_reject(void)
{
    qemu_can_frame f;
    uint8_t out[CAN_PQL_FRAME_SIZE];

    memset(&f, 0, sizeof(f));
    f.can_dlc = 9;
    g_assert_nonnull(can_pql_frame_encode(&f, out));
    f.flags = QEMU_CAN_FRMF_TYPE_FD;
    g_assert_null(can_pql_frame_encode(&f, out));
    f.can_dlc = 65;
    g_assert_nonnull(can_pql_frame_encode(&f, out));
    f.can_dlc = 0;
    f.flags = 0x20;
    g_assert_nonnull(can_pql_frame_encode(&f, out));
    g_assert_nonnull(can_pql_frame_check(&f));
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);
    g_test_add_func("/can-pyqemu-link/frame/encode-golden",
                    test_encode_golden);
    g_test_add_func("/can-pyqemu-link/frame/encode-normalise",
                    test_encode_normalise);
    g_test_add_func("/can-pyqemu-link/frame/decode-golden",
                    test_decode_golden);
    g_test_add_func("/can-pyqemu-link/frame/decode-reject",
                    test_decode_reject);
    g_test_add_func("/can-pyqemu-link/frame/encode-reject",
                    test_encode_reject);
    return g_test_run();
}
