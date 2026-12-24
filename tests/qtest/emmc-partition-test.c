/*
 * QTest testcase for eMMC hardware partition backings
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/units.h"
#include "qemu/bswap.h"
#include "crypto/hmac.h"
#include "hw/sd/sdhci.h"
#include "hw/sd/sdhci-internal.h"
#include "libqtest-single.h"
#include "qapi/error.h"

#define EMMC_TEST_BASE              0x1e750100
#define EMMC_TEST_BLOCK_SIZE        512u
#define EMMC_TEST_BOOT_SIZE         131072u
#define EMMC_TEST_USER_SIZE         0x100000000ULL
#define EMMC_TEST_GPP_SIZE          0x80000u
#define EMMC_TEST_PART_CONFIG       179
#define EMMC_TEST_EXT_CSD_GP_MULT   143

#define EMMC_PART_USER              0
#define EMMC_PART_BOOT1             1
#define EMMC_PART_BOOT2             2
#define EMMC_PART_RPMB              3
#define EMMC_PART_GPP1              4

#define EMMC_CMD_GO_IDLE_STATE      (0 << 8)
#define EMMC_CMD_SEND_OP_COND       (1 << 8)
#define EMMC_CMD_ALL_SEND_CID       (2 << 8)
#define EMMC_CMD_SET_RELATIVE_ADDR  (3 << 8)
#define EMMC_CMD_SWITCH             (6 << 8)
#define EMMC_CMD_SELECT_CARD        (7 << 8)
#define EMMC_CMD_SEND_EXT_CSD       (8 << 8)
#define EMMC_CMD_STOP_TRANSMISSION  (12 << 8)
#define EMMC_CMD_READ_MULTIPLE      (18 << 8)
#define EMMC_CMD_SET_BLOCK_COUNT    (23 << 8)
#define EMMC_CMD_WRITE_MULTIPLE     (25 << 8)
#define EMMC_CMD_SET_WRITE_PROT     (28 << 8)
#define EMMC_CMD_CLR_WRITE_PROT     (29 << 8)
#define EMMC_CMD_ERASE_WR_BLK_START (35 << 8)
#define EMMC_CMD_ERASE_WR_BLK_END   (36 << 8)
#define EMMC_CMD_ERASE              (38 << 8)
#define EMMC_CMD_RESPONSE           (3 << 0)
#define EMMC_TRNS_WRITE             0x0000

#define RPMB_FRAME_DATA_OFF         228
#define RPMB_FRAME_KEY_MAC_OFF      196
#define RPMB_FRAME_NONCE_OFF        484
#define RPMB_FRAME_WRITE_COUNTER    500
#define RPMB_FRAME_ADDRESS_OFF      504
#define RPMB_FRAME_BLOCK_COUNT_OFF  506
#define RPMB_FRAME_RESULT_OFF       508
#define RPMB_FRAME_REQ_RESP_OFF     510
#define RPMB_HASH_LEN               284
#define RPMB_DATA_LEN               256
#define RPMB_REQ_AUTH_DATA_WRITE    3
#define RPMB_REQ_AUTH_DATA_READ     4

static void emmc_cmd_regs(QTestState *qts, uint16_t blksize, uint16_t blkcnt,
                          uint32_t argument, uint16_t trnmod, uint16_t cmdreg)
{
    qtest_writew(qts, EMMC_TEST_BASE + SDHC_BLKSIZE, blksize);
    qtest_writew(qts, EMMC_TEST_BASE + SDHC_BLKCNT, blkcnt);
    qtest_writel(qts, EMMC_TEST_BASE + SDHC_ARGUMENT, argument);
    qtest_writew(qts, EMMC_TEST_BASE + SDHC_TRNMOD, trnmod);
    qtest_writew(qts, EMMC_TEST_BASE + SDHC_CMDREG, cmdreg);
}

static void emmc_init(QTestState *qts)
{
    qtest_writew(qts, EMMC_TEST_BASE + SDHC_SWRST, SDHC_RESET_ALL);
    qtest_writew(qts, EMMC_TEST_BASE + SDHC_CLKCON,
                 SDHC_CLOCK_SDCLK_EN | SDHC_CLOCK_INT_STABLE |
                 SDHC_CLOCK_INT_EN);

    emmc_cmd_regs(qts, 0, 0, 0, 0, EMMC_CMD_GO_IDLE_STATE);
    emmc_cmd_regs(qts, 0, 0, 0x41200000, 0,
                  EMMC_CMD_SEND_OP_COND | EMMC_CMD_RESPONSE);
    emmc_cmd_regs(qts, 0, 0, 0, 0,
                  EMMC_CMD_ALL_SEND_CID | EMMC_CMD_RESPONSE);
    emmc_cmd_regs(qts, 0, 0, 1 << 16, 0,
                  EMMC_CMD_SET_RELATIVE_ADDR | EMMC_CMD_RESPONSE);
    emmc_cmd_regs(qts, 0, 0, 1 << 16, 0,
                  EMMC_CMD_SELECT_CARD | EMMC_CMD_RESPONSE);
}

static void emmc_switch_partition(QTestState *qts, unsigned int part)
{
    uint32_t arg = (3 << 24) | (EMMC_TEST_PART_CONFIG << 16) | (part << 8);

    emmc_cmd_regs(qts, 0, 0, arg, 0,
                  EMMC_CMD_SWITCH | EMMC_CMD_RESPONSE);
}

static void emmc_set_block_count(QTestState *qts, uint16_t count)
{
    emmc_cmd_regs(qts, 0, 0, count, 0,
                  EMMC_CMD_SET_BLOCK_COUNT | EMMC_CMD_RESPONSE);
}

static void emmc_read_block_ex(QTestState *qts, uint32_t arg, uint8_t *buf,
                               bool use_cmd23)
{
    uint32_t i;

    if (use_cmd23) {
        emmc_set_block_count(qts, 1);
    }
    emmc_cmd_regs(qts, EMMC_TEST_BLOCK_SIZE, 1, arg,
                  SDHC_TRNS_MULTI | SDHC_TRNS_READ | SDHC_TRNS_BLK_CNT_EN,
                  EMMC_CMD_READ_MULTIPLE | SDHC_CMD_DATA_PRESENT);
    for (i = 0; i < EMMC_TEST_BLOCK_SIZE; i += 4) {
        stl_le_p(buf + i, qtest_readl(qts, EMMC_TEST_BASE + SDHC_BDATA));
    }
    if (!use_cmd23) {
        emmc_cmd_regs(qts, 0, 0, 0,
                      SDHC_TRNS_MULTI | SDHC_TRNS_READ |
                      SDHC_TRNS_BLK_CNT_EN,
                      EMMC_CMD_STOP_TRANSMISSION);
    }
}

static void emmc_read_block(QTestState *qts, uint32_t arg, uint8_t *buf)
{
    emmc_read_block_ex(qts, arg, buf, false);
}

static void emmc_write_block_ex(QTestState *qts, uint32_t arg,
                                const uint8_t *buf, bool use_cmd23)
{
    uint32_t i;

    if (use_cmd23) {
        emmc_set_block_count(qts, 1);
    }
    emmc_cmd_regs(qts, EMMC_TEST_BLOCK_SIZE, 1, arg,
                  SDHC_TRNS_MULTI | EMMC_TRNS_WRITE | SDHC_TRNS_BLK_CNT_EN,
                  EMMC_CMD_WRITE_MULTIPLE | SDHC_CMD_DATA_PRESENT);
    for (i = 0; i < EMMC_TEST_BLOCK_SIZE; i += 4) {
        qtest_writel(qts, EMMC_TEST_BASE + SDHC_BDATA, ldl_le_p(buf + i));
    }
    if (!use_cmd23) {
        emmc_cmd_regs(qts, 0, 0, 0,
                      SDHC_TRNS_MULTI | EMMC_TRNS_WRITE |
                      SDHC_TRNS_BLK_CNT_EN,
                      EMMC_CMD_STOP_TRANSMISSION);
    }
}

static void emmc_write_block(QTestState *qts, uint32_t arg,
                             const uint8_t *buf)
{
    emmc_write_block_ex(qts, arg, buf, false);
}

static void emmc_read_ext_csd(QTestState *qts, uint8_t *buf)
{
    uint32_t i;

    emmc_cmd_regs(qts, EMMC_TEST_BLOCK_SIZE, 1, 0,
                  SDHC_TRNS_READ | SDHC_TRNS_BLK_CNT_EN,
                  EMMC_CMD_SEND_EXT_CSD | SDHC_CMD_DATA_PRESENT |
                  EMMC_CMD_RESPONSE);
    for (i = 0; i < EMMC_TEST_BLOCK_SIZE; i += 4) {
        stl_le_p(buf + i, qtest_readl(qts, EMMC_TEST_BASE + SDHC_BDATA));
    }
}

static void emmc_erase_range(QTestState *qts, uint32_t start, uint32_t end)
{
    emmc_cmd_regs(qts, 0, 0, start, 0,
                  EMMC_CMD_ERASE_WR_BLK_START | EMMC_CMD_RESPONSE);
    emmc_cmd_regs(qts, 0, 0, end, 0,
                  EMMC_CMD_ERASE_WR_BLK_END | EMMC_CMD_RESPONSE);
    emmc_cmd_regs(qts, 0, 0, 0, 0, EMMC_CMD_ERASE | EMMC_CMD_RESPONSE);
}

static void fill_pattern(uint8_t *buf, uint8_t seed)
{
    unsigned int i;

    for (i = 0; i < EMMC_TEST_BLOCK_SIZE; i++) {
        buf[i] = seed + i;
    }
}

static void assert_block_fill(const uint8_t *buf, uint8_t fill)
{
    unsigned int i;

    for (i = 0; i < EMMC_TEST_BLOCK_SIZE; i++) {
        g_assert_cmpuint(buf[i], ==, fill);
    }
}

static void create_file(const char *path, const uint8_t *data, size_t len)
{
    int fd = open(path, O_RDWR | O_CREAT | O_TRUNC, 0600);
    size_t done = 0;

    g_assert_cmpint(fd, >=, 0);
    while (done < len) {
        ssize_t ret = write(fd, data + done, len - done);

        g_assert_cmpint(ret, >, 0);
        done += ret;
    }
    close(fd);
}

static void write_file_at(const char *path, off_t offset,
                          const uint8_t *data, size_t len)
{
    int fd = open(path, O_RDWR);
    ssize_t ret;

    g_assert_cmpint(fd, >=, 0);
    ret = pwrite(fd, data, len, offset);
    g_assert_cmpint(ret, ==, (ssize_t)len);
    close(fd);
}

static void read_file_at(const char *path, off_t offset,
                         uint8_t *data, size_t len)
{
    int fd = open(path, O_RDONLY);
    ssize_t ret;

    g_assert_cmpint(fd, >=, 0);
    ret = pread(fd, data, len, offset);
    g_assert_cmpint(ret, ==, (ssize_t)len);
    close(fd);
}

static void rpmb_fill_mac(const uint8_t key[32], uint8_t *frame)
{
    g_autoptr(QCryptoHmac) hmac = NULL;
    g_autofree uint8_t *result = NULL;
    size_t result_len = 0;
    Error *err = NULL;

    hmac = qcrypto_hmac_new(QCRYPTO_HASH_ALGO_SHA256, key, 32, &err);
    g_assert_null(err);
    g_assert_nonnull(hmac);
    g_assert_cmpint(qcrypto_hmac_bytes(hmac, frame + RPMB_FRAME_DATA_OFF,
                                       RPMB_HASH_LEN, &result, &result_len,
                                       &err), ==, 0);
    g_assert_null(err);
    g_assert_cmpuint(result_len, ==, 32);
    memcpy(frame + RPMB_FRAME_KEY_MAC_OFF, result, 32);
}

static void rpmb_build_write(uint8_t *frame, const uint8_t key[32],
                             const uint8_t *data, uint16_t address,
                             uint32_t write_counter)
{
    memset(frame, 0, EMMC_TEST_BLOCK_SIZE);
    memcpy(frame + RPMB_FRAME_DATA_OFF, data, RPMB_DATA_LEN);
    memset(frame + RPMB_FRAME_NONCE_OFF, 0x5a, 16);
    stl_be_p(frame + RPMB_FRAME_WRITE_COUNTER, write_counter);
    stw_be_p(frame + RPMB_FRAME_ADDRESS_OFF, address);
    stw_be_p(frame + RPMB_FRAME_BLOCK_COUNT_OFF, 1);
    stw_be_p(frame + RPMB_FRAME_RESULT_OFF, 0);
    stw_be_p(frame + RPMB_FRAME_REQ_RESP_OFF, RPMB_REQ_AUTH_DATA_WRITE);
    rpmb_fill_mac(key, frame);
}

static void rpmb_build_read_req(uint8_t *frame, uint16_t address)
{
    memset(frame, 0, EMMC_TEST_BLOCK_SIZE);
    memset(frame + RPMB_FRAME_NONCE_OFF, 0xa5, 16);
    stw_be_p(frame + RPMB_FRAME_ADDRESS_OFF, address);
    stw_be_p(frame + RPMB_FRAME_BLOCK_COUNT_OFF, 1);
    stw_be_p(frame + RPMB_FRAME_RESULT_OFF, 0);
    stw_be_p(frame + RPMB_FRAME_REQ_RESP_OFF, RPMB_REQ_AUTH_DATA_READ);
}

static void rpmb_auth_read(QTestState *qts, uint16_t address, uint8_t *buf)
{
    uint8_t frame[EMMC_TEST_BLOCK_SIZE];

    rpmb_build_read_req(frame, address);
    emmc_write_block_ex(qts, 0, frame, true);
    emmc_read_block_ex(qts, 0, frame, true);
    memcpy(buf, frame + RPMB_FRAME_DATA_OFF, RPMB_DATA_LEN);
}

static void rpmb_auth_write(QTestState *qts, const uint8_t key[32],
                            const uint8_t *data, uint16_t address,
                            uint32_t write_counter)
{
    uint8_t frame[EMMC_TEST_BLOCK_SIZE];

    rpmb_build_write(frame, key, data, address, write_counter);
    emmc_write_block_ex(qts, 0, frame, true);
}

static void test_file_offset(void)
{
    g_autofree char *part_path = NULL;
    g_autofree char *user_path = NULL;
    uint8_t pattern1[EMMC_TEST_BLOCK_SIZE];
    uint8_t pattern2[EMMC_TEST_BLOCK_SIZE];
    uint8_t user_low[EMMC_TEST_BLOCK_SIZE];
    uint8_t user_high[EMMC_TEST_BLOCK_SIZE];
    uint8_t block[EMMC_TEST_BLOCK_SIZE];
    uint8_t file_block[EMMC_TEST_BLOCK_SIZE];
    uint8_t ext_csd[EMMC_TEST_BLOCK_SIZE];
    uint8_t gpp_data[EMMC_TEST_BLOCK_SIZE];
    QTestState *qts;
    const uint64_t gran = qemu_real_host_page_size();
    const uint64_t gpp_offsets[] = {
        2 * EMMC_TEST_BOOT_SIZE,
        4 * EMMC_TEST_BOOT_SIZE,
        6 * EMMC_TEST_BOOT_SIZE,
        8 * EMMC_TEST_BOOT_SIZE,
    };
    unsigned int i;
    struct stat st;
    int fd;

    fill_pattern(pattern1, 0x11);
    fill_pattern(pattern2, 0x42);
    fill_pattern(user_low, 0x21);
    fill_pattern(user_high, 0x52);

    fd = g_file_open_tmp("qemu-emmc-part-XXXXXX", &part_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(part_path, pattern1, sizeof(pattern1));

    fd = g_file_open_tmp("qemu-emmc-user-XXXXXX", &user_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(user_path, user_low, sizeof(user_low));
    write_file_at(user_path, EMMC_TEST_BLOCK_SIZE, user_high,
                  sizeof(user_high));

    qts = qtest_initf(
        "-machine ast2600-evb "
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-offset=%u "
        "-global emmc.user-size=%" PRIu64 " "
        "-global emmc.boot-partition-size=%u "
        "-global emmc.boot1-file=%s "
        "-global emmc.boot1-offset=0 "
        "-global emmc.boot2-file=%s "
        "-global emmc.boot2-offset=%u "
        "-global emmc.gpp1-file=%s "
        "-global emmc.gpp1-offset=%" PRIu64 " "
        "-global emmc.gpp1-size=%u "
        "-global emmc.gpp2-file=%s "
        "-global emmc.gpp2-offset=%" PRIu64 " "
        "-global emmc.gpp2-size=%u "
        "-global emmc.gpp3-file=%s "
        "-global emmc.gpp3-offset=%" PRIu64 " "
        "-global emmc.gpp3-size=%u "
        "-global emmc.gpp4-file=%s "
        "-global emmc.gpp4-offset=%" PRIu64 " "
        "-global emmc.gpp4-size=%u",
        user_path, EMMC_TEST_BLOCK_SIZE, (uint64_t)EMMC_TEST_USER_SIZE,
        EMMC_TEST_BOOT_SIZE, part_path, part_path, EMMC_TEST_BOOT_SIZE,
        part_path, gpp_offsets[0], EMMC_TEST_GPP_SIZE,
        part_path, gpp_offsets[1], EMMC_TEST_GPP_SIZE,
        part_path, gpp_offsets[2], EMMC_TEST_GPP_SIZE,
        part_path, gpp_offsets[3], EMMC_TEST_GPP_SIZE);

    emmc_init(qts);

    /* user backing starts at user-offset in the drive file */
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), user_high, sizeof(user_high));

    /* boot1 reads the beginning of part.img */
    emmc_switch_partition(qts, EMMC_PART_BOOT1);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), pattern1, sizeof(pattern1));

    /* boot2 is past the initial file length: erased fill */
    emmc_switch_partition(qts, EMMC_PART_BOOT2);
    emmc_read_block(qts, 0, block);
    assert_block_fill(block, 0xff);

    emmc_write_block(qts, 0, pattern2);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), pattern2, sizeof(pattern2));
    read_file_at(part_path, EMMC_TEST_BOOT_SIZE, file_block,
                 sizeof(file_block));
    g_assert_cmpmem(file_block, sizeof(file_block), pattern2,
                    sizeof(pattern2));

    /* boot1 data is unaffected; its old-EOF tail is now erased fill */
    emmc_switch_partition(qts, EMMC_PART_BOOT1);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), pattern1, sizeof(pattern1));
    emmc_read_block(qts, 1, block);
    assert_block_fill(block, 0xff);

    /* the touched boot2 host block prefilled its unwritten neighbour */
    emmc_switch_partition(qts, EMMC_PART_BOOT2);
    emmc_read_block(qts, 1, block);
    assert_block_fill(block, 0xff);

    /* GP1..GP4 backings are independent file+offset slices */
    for (i = 0; i < ARRAY_SIZE(gpp_offsets); i++) {
        fill_pattern(gpp_data, 0x73 + i * 0x11);
        emmc_switch_partition(qts, EMMC_PART_GPP1 + i);
        emmc_read_block(qts, 0, block);
        assert_block_fill(block, 0xff);
        emmc_write_block(qts, 0, gpp_data);
        emmc_read_block(qts, 0, block);
        g_assert_cmpmem(block, sizeof(block), gpp_data, sizeof(gpp_data));
        read_file_at(part_path, gpp_offsets[i], file_block,
                     sizeof(file_block));
        g_assert_cmpmem(file_block, sizeof(file_block), gpp_data,
                        sizeof(gpp_data));
    }

    /* GP partition sizes are reported through EXT_CSD GP_SIZE_MULT */
    emmc_switch_partition(qts, EMMC_PART_USER);
    emmc_read_ext_csd(qts, ext_csd);
    for (i = 0; i < 4; i++) {
        uint32_t mult = ldl_le_p(&ext_csd[EMMC_TEST_EXT_CSD_GP_MULT + i * 3]);

        g_assert_cmpuint(mult & 0xffffff, ==, 1);
    }

    g_assert_cmpint(stat(part_path, &st), ==, 0);
    g_assert_cmpint(st.st_size, ==,
                    (off_t)QEMU_ALIGN_UP(
                        gpp_offsets[ARRAY_SIZE(gpp_offsets) - 1] +
                        EMMC_TEST_BLOCK_SIZE, gran));
#ifdef CONFIG_LINUX
    g_assert_cmpuint(st.st_blocks * 512, <, st.st_size);
#endif

    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), user_high, sizeof(user_high));

    qtest_quit(qts);
    unlink(part_path);
    unlink(user_path);
}

static void test_sparse_write(void)
{
    g_autofree char *user_path = NULL;
    uint8_t initial[EMMC_TEST_BLOCK_SIZE];
    uint8_t pattern[EMMC_TEST_BLOCK_SIZE];
    uint8_t block[EMMC_TEST_BLOCK_SIZE];
    QTestState *qts;
    const uint64_t gran = qemu_real_host_page_size();
    struct stat st;
    int fd;

    fill_pattern(initial, 0x31);
    fill_pattern(pattern, 0x67);

    fd = g_file_open_tmp("qemu-emmc-sparse-XXXXXX", &user_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(user_path, initial, sizeof(initial));

    qts = qtest_initf(
        "-machine ast2600-evb "
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64,
        user_path, (uint64_t)EMMC_TEST_USER_SIZE);

    emmc_init(qts);

    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), initial, sizeof(initial));
    emmc_read_block(qts, 2049, block);
    assert_block_fill(block, 0xff);

    /* Write one block at 1 MiB in a 4 GiB partition; no 4 GiB file growth. */
    emmc_write_block(qts, 2048, pattern);

    emmc_read_block(qts, 2048, block);
    g_assert_cmpmem(block, sizeof(block), pattern, sizeof(pattern));
    emmc_read_block(qts, 2049, block);
    assert_block_fill(block, 0xff);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), initial, sizeof(initial));
    emmc_read_block(qts, 1, block);
    assert_block_fill(block, 0xff);

    g_assert_cmpint(stat(user_path, &st), ==, 0);
    g_assert_cmpint(st.st_size, ==,
                    (off_t)QEMU_ALIGN_UP(2048 * EMMC_TEST_BLOCK_SIZE +
                                         EMMC_TEST_BLOCK_SIZE, gran));
    g_assert_cmpuint(st.st_size, <, EMMC_TEST_USER_SIZE);
#ifdef CONFIG_LINUX
    g_assert_cmpuint(st.st_blocks * 512, <, st.st_size);
#endif

    qtest_quit(qts);
    unlink(user_path);
}

static void test_nonaligned_sparse_write(void)
{
    g_autofree char *user_path = NULL;
    uint8_t initial[EMMC_TEST_BLOCK_SIZE];
    uint8_t pattern[EMMC_TEST_BLOCK_SIZE];
    uint8_t block[EMMC_TEST_BLOCK_SIZE];
    QTestState *qts;
    const uint64_t gran = qemu_real_host_page_size();
    struct stat st;
    int fd;

    fill_pattern(initial, 0x41);
    fill_pattern(pattern, 0x63);

    fd = g_file_open_tmp("qemu-emmc-unaligned-XXXXXX", &user_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(user_path, initial, sizeof(initial));

    qts = qtest_initf(
        "-machine ast2600-evb "
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64,
        user_path, (uint64_t)EMMC_TEST_USER_SIZE);

    emmc_init(qts);

    /* 512B guest write at 2048, not aligned to a host allocation block. */
    emmc_write_block(qts, 4, pattern);

    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), initial, sizeof(initial));
    emmc_read_block(qts, 3, block);
    assert_block_fill(block, 0xff);
    emmc_read_block(qts, 4, block);
    g_assert_cmpmem(block, sizeof(block), pattern, sizeof(pattern));
    emmc_read_block(qts, 5, block);
    assert_block_fill(block, 0xff);

    g_assert_cmpint(stat(user_path, &st), ==, 0);
    g_assert_cmpint(st.st_size, ==, (off_t)gran);
    g_assert_cmpuint(st.st_size, <, EMMC_TEST_USER_SIZE);

    qtest_quit(qts);
    unlink(user_path);
}

static void test_crossing_eof_write(void)
{
    g_autofree char *user_path = NULL;
    uint8_t initial[768];
    uint8_t pattern[EMMC_TEST_BLOCK_SIZE];
    uint8_t block[EMMC_TEST_BLOCK_SIZE];
    QTestState *qts;
    const uint64_t gran = qemu_real_host_page_size();
    struct stat st;
    unsigned int i;
    int fd;

    for (i = 0; i < sizeof(initial); i++) {
        initial[i] = 0x20 + i;
    }
    fill_pattern(pattern, 0x47);

    fd = g_file_open_tmp("qemu-emmc-eof-XXXXXX", &user_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(user_path, initial, sizeof(initial));

    qts = qtest_initf(
        "-machine ast2600-evb "
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64,
        user_path, (uint64_t)EMMC_TEST_USER_SIZE);

    emmc_init(qts);

    /* Write offset 512..1024, crossing the pre-existing EOF at 768. */
    emmc_write_block(qts, 1, pattern);

    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), initial, EMMC_TEST_BLOCK_SIZE);
    emmc_read_block(qts, 1, block);
    g_assert_cmpmem(block, sizeof(block), pattern, sizeof(pattern));
    emmc_read_block(qts, 2, block);
    assert_block_fill(block, 0xff);

    g_assert_cmpint(stat(user_path, &st), ==, 0);
    g_assert_cmpint(st.st_size, ==, (off_t)gran);
    g_assert_cmpuint(st.st_size, <, EMMC_TEST_USER_SIZE);

    qtest_quit(qts);
    unlink(user_path);
}

static void test_crossing_host_block_write(void)
{
    g_autofree char *user_path = NULL;
    uint8_t initial[EMMC_TEST_BLOCK_SIZE];
    uint8_t pattern[EMMC_TEST_BLOCK_SIZE];
    uint8_t block[EMMC_TEST_BLOCK_SIZE];
    QTestState *qts;
    const uint64_t gran = qemu_real_host_page_size();
    const uint64_t offset = gran - 256;
    struct stat st;
    int fd;

    fill_pattern(initial, 0x51);
    fill_pattern(pattern, 0x6b);

    fd = g_file_open_tmp("qemu-emmc-crosspage-XXXXXX", &user_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(user_path, initial, sizeof(initial));

    qts = qtest_initf(
        "-machine ast2600-evb "
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-offset=%" PRIu64 " "
        "-global emmc.user-size=%" PRIu64,
        user_path, offset, (uint64_t)EMMC_TEST_USER_SIZE);

    emmc_init(qts);

    emmc_write_block(qts, 0, pattern);

    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), pattern, sizeof(pattern));
    emmc_read_block(qts, 1, block);
    assert_block_fill(block, 0xff);

    read_file_at(user_path, 0, block, sizeof(block));
    g_assert_cmpmem(block, sizeof(block), initial, sizeof(initial));
    read_file_at(user_path, offset, block, sizeof(block));
    g_assert_cmpmem(block, sizeof(block), pattern, sizeof(pattern));
    read_file_at(user_path, offset + EMMC_TEST_BLOCK_SIZE, block,
                 sizeof(block));
    assert_block_fill(block, 0xff);

    g_assert_cmpint(stat(user_path, &st), ==, 0);
    g_assert_cmpint(st.st_size, ==, (off_t)(2 * gran));
    g_assert_cmpuint(st.st_size, <, EMMC_TEST_USER_SIZE);

    qtest_quit(qts);
    unlink(user_path);
}

static void test_exact_erased_sector(void)
{
    g_autofree char *user_path = NULL;
    uint8_t initial[EMMC_TEST_BLOCK_SIZE];
    uint8_t pattern1[EMMC_TEST_BLOCK_SIZE];
    uint8_t pattern2[EMMC_TEST_BLOCK_SIZE];
    uint8_t block[EMMC_TEST_BLOCK_SIZE];
    QTestState *qts;
    const uint64_t gran = qemu_real_host_page_size();
    const uint32_t addr = 2048;
    struct stat st;
    int fd;

    fill_pattern(initial, 0x39);
    fill_pattern(pattern1, 0x57);
    fill_pattern(pattern2, 0x79);

    fd = g_file_open_tmp("qemu-emmc-erase-XXXXXX", &user_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(user_path, initial, sizeof(initial));

    qts = qtest_initf(
        "-machine ast2600-evb "
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%u",
        user_path, (uint32_t)(2 * MiB));

    emmc_init(qts);

    emmc_write_block(qts, addr, pattern1);
    emmc_write_block(qts, addr + EMMC_TEST_BLOCK_SIZE, pattern2);

    emmc_read_block(qts, addr - EMMC_TEST_BLOCK_SIZE, block);
    assert_block_fill(block, 0xff);
    emmc_read_block(qts, addr, block);
    g_assert_cmpmem(block, sizeof(block), pattern1, sizeof(pattern1));
    emmc_read_block(qts, addr + EMMC_TEST_BLOCK_SIZE, block);
    g_assert_cmpmem(block, sizeof(block), pattern2, sizeof(pattern2));
    emmc_read_block(qts, addr + 2 * EMMC_TEST_BLOCK_SIZE, block);
    assert_block_fill(block, 0xff);

    /* Erase exactly one 512B sector; the neighbour in the block survives. */
    emmc_erase_range(qts, addr, addr + EMMC_TEST_BLOCK_SIZE - 1);

    emmc_read_block(qts, addr, block);
    assert_block_fill(block, 0xff);
    emmc_read_block(qts, addr + EMMC_TEST_BLOCK_SIZE, block);
    g_assert_cmpmem(block, sizeof(block), pattern2, sizeof(pattern2));
    read_file_at(user_path, addr, block, sizeof(block));
    assert_block_fill(block, 0xff);
    read_file_at(user_path, addr + EMMC_TEST_BLOCK_SIZE, block,
                 sizeof(block));
    g_assert_cmpmem(block, sizeof(block), pattern2, sizeof(pattern2));

    g_assert_cmpint(stat(user_path, &st), ==, 0);
    g_assert_cmpint(st.st_size, ==, (off_t)gran);

    qtest_quit(qts);
    unlink(user_path);
}

static void test_rpmb_backing(void)
{
    g_autofree char *user_path = NULL;
    g_autofree char *rpmb_path = NULL;
    uint8_t initial[EMMC_TEST_BLOCK_SIZE];
    uint8_t key[32];
    uint8_t data1[RPMB_DATA_LEN];
    uint8_t data2[RPMB_DATA_LEN];
    uint8_t read_data[RPMB_DATA_LEN];
    uint8_t file_data[RPMB_DATA_LEN];
    QTestState *qts;
    unsigned int i;
    int fd;

    fill_pattern(initial, 0x29);
    memset(key, 0x11, sizeof(key));
    for (i = 0; i < RPMB_DATA_LEN; i++) {
        data1[i] = i;
        data2[i] = 0xff - i;
    }

    fd = g_file_open_tmp("qemu-emmc-rpmb-user-XXXXXX", &user_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(user_path, initial, sizeof(initial));

    fd = g_file_open_tmp("qemu-emmc-rpmb-XXXXXX", &rpmb_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(rpmb_path, NULL, 0);

    qts = qtest_initf(
        "-machine ast2600-evb "
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64 " "
        "-global emmc.rpmb-partition-size=%u "
        "-global emmc.rpmb-file=%s "
        "-global emmc.rpmb-offset=0 "
        "-global emmc.auth-key="
        "1111111111111111111111111111111111111111111111111111111111111111",
        user_path, (uint64_t)EMMC_TEST_USER_SIZE,
        EMMC_TEST_BOOT_SIZE, rpmb_path);

    emmc_init(qts);
    emmc_switch_partition(qts, EMMC_PART_RPMB);

    /* Unwritten RPMB block reads erased fill from the backing file. */
    rpmb_auth_read(qts, 1, read_data);
    for (i = 0; i < RPMB_DATA_LEN; i++) {
        g_assert_cmpuint(read_data[i], ==, 0xff);
    }

    rpmb_auth_write(qts, key, data1, 0, 0);
    read_file_at(rpmb_path, 0, file_data, sizeof(file_data));
    g_assert_cmpmem(file_data, sizeof(file_data), data1, sizeof(data1));

    rpmb_auth_read(qts, 0, read_data);
    g_assert_cmpmem(read_data, sizeof(read_data), data1, sizeof(data1));

    rpmb_auth_write(qts, key, data2, 1, 1);
    read_file_at(rpmb_path, RPMB_DATA_LEN, file_data, sizeof(file_data));
    g_assert_cmpmem(file_data, sizeof(file_data), data2, sizeof(data2));
    rpmb_auth_read(qts, 1, read_data);
    g_assert_cmpmem(read_data, sizeof(read_data), data2, sizeof(data2));

    qtest_quit(qts);
    unlink(user_path);
    unlink(rpmb_path);
}

static void emmc_volatile_warning_subprocess(void)
{
    g_autofree char *user_path = NULL;
    g_autoptr(QDict) resp = NULL;
    uint8_t initial[EMMC_TEST_BLOCK_SIZE];
    uint8_t pattern1[EMMC_TEST_BLOCK_SIZE];
    uint8_t pattern2[EMMC_TEST_BLOCK_SIZE];
    uint8_t gpp_data[EMMC_TEST_BLOCK_SIZE];
    uint8_t block[EMMC_TEST_BLOCK_SIZE];
    uint8_t key[32];
    uint8_t rpmb_data[RPMB_DATA_LEN];
    uint8_t rpmb_read[RPMB_DATA_LEN];
    QTestState *qts;
    unsigned int i;
    int fd;

    fill_pattern(initial, 0x19);
    fill_pattern(pattern1, 0x44);
    fill_pattern(pattern2, 0x77);
    fill_pattern(gpp_data, 0x61);
    memset(key, 0x11, sizeof(key));
    for (i = 0; i < RPMB_DATA_LEN; i++) {
        rpmb_data[i] = i ^ 0x5a;
    }

    fd = g_file_open_tmp("qemu-emmc-volatile-XXXXXX", &user_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(user_path, initial, sizeof(initial));

    qts = qtest_initf(
        "-machine ast2600-evb "
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64 " "
        "-global emmc.boot-partition-size=%u "
        "-global emmc.rpmb-partition-size=%u "
        "-global emmc.gpp1-size=%u "
        "-global emmc.auth-key="
        "1111111111111111111111111111111111111111111111111111111111111111",
        user_path, (uint64_t)EMMC_TEST_USER_SIZE,
        EMMC_TEST_BOOT_SIZE, EMMC_TEST_BOOT_SIZE, EMMC_TEST_GPP_SIZE);

    emmc_init(qts);

    /* Migration must be refused while volatile partitions are in use. */
    resp = qtest_qmp_assert_failure_ref(
        qts, "{ 'execute': 'migrate', 'arguments': { 'uri': 'exec:true' } }");

    emmc_switch_partition(qts, EMMC_PART_BOOT1);
    emmc_read_block(qts, 0, block);
    assert_block_fill(block, 0xff);
    emmc_write_block(qts, 0, pattern1);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), pattern1, sizeof(pattern1));

    /* BOOT2 has independent volatile storage. */
    emmc_switch_partition(qts, EMMC_PART_BOOT2);
    emmc_read_block(qts, 0, block);
    assert_block_fill(block, 0xff);
    emmc_write_block(qts, 0, pattern2);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), pattern2, sizeof(pattern2));

    emmc_switch_partition(qts, EMMC_PART_BOOT1);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), pattern1, sizeof(pattern1));

    /* GP1 volatile backing exercises the volatile path for GPPs. */
    emmc_switch_partition(qts, EMMC_PART_GPP1);
    emmc_read_block(qts, 0, block);
    assert_block_fill(block, 0xff);
    emmc_write_block(qts, 0, gpp_data);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), gpp_data, sizeof(gpp_data));

    /* Volatile RPMB has a working backing data path. */
    emmc_switch_partition(qts, EMMC_PART_RPMB);
    rpmb_auth_write(qts, key, rpmb_data, 0, 0);
    rpmb_auth_read(qts, 0, rpmb_read);
    g_assert_cmpmem(rpmb_read, sizeof(rpmb_read), rpmb_data,
                    sizeof(rpmb_data));

    qtest_quit(qts);
    unlink(user_path);
}

static void test_volatile_warning(void)
{
    g_test_trap_subprocess("/emmc/volatile-warning/subprocess", 0, 0);
    g_test_trap_assert_passed();
    g_test_trap_assert_stderr(
        "*eMMC boot1 partition has no backing file, using volatile "
        "in-memory storage*");
    g_test_trap_assert_stderr(
        "*eMMC boot2 partition has no backing file, using volatile "
        "in-memory storage*");
    g_test_trap_assert_stderr(
        "*eMMC rpmb partition has no backing file, using volatile "
        "in-memory storage*");
    g_test_trap_assert_stderr(
        "*eMMC gpp1 partition has no backing file, using volatile "
        "in-memory storage*");
}

static void test_boot_erase_out_of_range(void)
{
    g_autofree char *part_path = NULL;
    g_autofree char *user_path = NULL;
    uint8_t pattern[EMMC_TEST_BLOCK_SIZE];
    uint8_t initial[EMMC_TEST_BLOCK_SIZE];
    uint8_t block[EMMC_TEST_BLOCK_SIZE];
    QTestState *qts;
    int fd;

    fill_pattern(pattern, 0x15);
    fill_pattern(initial, 0x2b);

    fd = g_file_open_tmp("qemu-emmc-erase-part-XXXXXX", &part_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(part_path, pattern, sizeof(pattern));

    fd = g_file_open_tmp("qemu-emmc-erase-user-XXXXXX", &user_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(user_path, initial, sizeof(initial));

    qts = qtest_initf(
        "-machine ast2600-evb "
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64 " "
        "-global emmc.boot-partition-size=%u "
        "-global emmc.boot1-file=%s "
        "-global emmc.boot2-file=%s "
        "-global emmc.boot2-offset=%u",
        user_path, (uint64_t)EMMC_TEST_USER_SIZE,
        EMMC_TEST_BOOT_SIZE, part_path, part_path, EMMC_TEST_BOOT_SIZE);

    emmc_init(qts);
    emmc_switch_partition(qts, EMMC_PART_BOOT1);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), pattern, sizeof(pattern));

    /* Erase range starts inside BOOT1 but ends past it (within user size). */
    emmc_erase_range(qts, 0, 1024);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), pattern, sizeof(pattern));

    qtest_quit(qts);
    unlink(part_path);
    unlink(user_path);
}

static void test_gpp_wp_erase_bounds(void)
{
    g_autofree char *gpp_path = NULL;
    g_autofree char *user_path = NULL;
    uint8_t pattern[EMMC_TEST_BLOCK_SIZE];
    uint8_t initial[EMMC_TEST_BLOCK_SIZE];
    uint8_t block[EMMC_TEST_BLOCK_SIZE];
    const uint32_t test_addr = (uint32_t)(130 * MiB);
    const uint32_t gpp_size = (uint32_t)(256 * MiB);
    QTestState *qts;
    int fd;

    fill_pattern(pattern, 0x35);
    fill_pattern(initial, 0x4b);

    fd = g_file_open_tmp("qemu-emmc-gpp-XXXXXX", &gpp_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(gpp_path, NULL, 0);

    fd = g_file_open_tmp("qemu-emmc-gpp-user-XXXXXX", &user_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(user_path, initial, sizeof(initial));

    qts = qtest_initf(
        "-machine ast2600-evb "
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%u "
        "-global emmc.gpp1-file=%s "
        "-global emmc.gpp1-size=%u",
        user_path, (uint32_t)(2 * MiB), gpp_path, gpp_size);

    emmc_init(qts);
    emmc_switch_partition(qts, EMMC_PART_GPP1);

    emmc_write_block(qts, test_addr, pattern);
    emmc_read_block(qts, test_addr, block);
    g_assert_cmpmem(block, sizeof(block), pattern, sizeof(pattern));

    emmc_cmd_regs(qts, 0, 0, test_addr, 0,
                  EMMC_CMD_SET_WRITE_PROT | EMMC_CMD_RESPONSE);
    emmc_cmd_regs(qts, 0, 0, test_addr, 0,
                  EMMC_CMD_CLR_WRITE_PROT | EMMC_CMD_RESPONSE);

    emmc_erase_range(qts, test_addr, test_addr + EMMC_TEST_BLOCK_SIZE - 1);
    emmc_read_block(qts, test_addr, block);
    assert_block_fill(block, 0xff);

    qtest_quit(qts);
    unlink(gpp_path);
    unlink(user_path);
}

static void test_legacy_image(void)
{
    g_autofree char *image_path = NULL;
    uint8_t boot1_data[EMMC_TEST_BLOCK_SIZE];
    uint8_t boot2_data[EMMC_TEST_BLOCK_SIZE];
    uint8_t user_data[EMMC_TEST_BLOCK_SIZE];
    uint8_t block[EMMC_TEST_BLOCK_SIZE];
    const size_t user_size = 2 * MiB;
    const size_t image_size = user_size + 2 * EMMC_TEST_BOOT_SIZE;
    QTestState *qts;
    int fd;

    fill_pattern(boot1_data, 0x13);
    fill_pattern(boot2_data, 0x37);
    fill_pattern(user_data, 0x59);

    fd = g_file_open_tmp("qemu-emmc-legacy-XXXXXX", &image_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    g_assert_cmpint(ftruncate(fd, image_size), ==, 0);
    close(fd);
    write_file_at(image_path, 0, boot1_data, sizeof(boot1_data));
    write_file_at(image_path, EMMC_TEST_BOOT_SIZE, boot2_data,
                  sizeof(boot2_data));
    write_file_at(image_path, 2 * EMMC_TEST_BOOT_SIZE, user_data,
                  sizeof(user_data));

    qts = qtest_initf(
        "-machine ast2600-evb "
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.boot-partition-size=%u",
        image_path, EMMC_TEST_BOOT_SIZE);

    emmc_init(qts);

    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), user_data, sizeof(user_data));

    emmc_switch_partition(qts, EMMC_PART_BOOT1);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), boot1_data, sizeof(boot1_data));

    emmc_switch_partition(qts, EMMC_PART_BOOT2);
    emmc_read_block(qts, 0, block);
    g_assert_cmpmem(block, sizeof(block), boot2_data, sizeof(boot2_data));

    qtest_quit(qts);
    unlink(image_path);
}

static void expect_qemu_failure(const char *extra_args, const char *needle)
{
    g_autofree char *qemu = g_shell_quote(qtest_qemu_binary(NULL));
    g_autofree char *cmd = g_strdup_printf(
        "%s -machine ast2600-evb -display none -serial none -audio none %s",
        qemu, extra_args);
    g_autofree char *stderr_out = NULL;
    g_auto(GStrv) argv = NULL;
    int argc;
    int wait_status;
    GError *error = NULL;

    g_assert_true(g_shell_parse_argv(cmd, &argc, &argv, &error));
    g_assert_no_error(error);
    g_assert_true(g_spawn_sync(NULL, argv, NULL, G_SPAWN_SEARCH_PATH, NULL,
                               NULL, NULL, &stderr_out, &wait_status, &error));
    g_assert_no_error(error);
    g_assert_cmpint(wait_status, !=, 0);
    g_assert_nonnull(strstr(stderr_out, needle));
    g_assert_null(strstr(stderr_out, "LeakSanitizer"));
}

static void test_realize_errors(void)
{
    g_autofree char *user_path = NULL;
    g_autofree char *args = NULL;
    uint8_t initial[EMMC_TEST_BLOCK_SIZE];
    int fd;

    fill_pattern(initial, 0x23);
    fd = g_file_open_tmp("qemu-emmc-error-XXXXXX", &user_path, NULL);
    g_assert_cmpint(fd, >=, 0);
    close(fd);
    create_file(user_path, initial, sizeof(initial));

    args = g_strdup_printf(
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64 " "
        "-global emmc.user-file=%s",
        user_path, (uint64_t)EMMC_TEST_USER_SIZE, user_path);
    expect_qemu_failure(args, "Cannot use both 'drive' and 'user-file'");
    g_clear_pointer(&args, g_free);

    args = g_strdup_printf(
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64 " "
        "-global emmc.boot1-file=%s",
        user_path, (uint64_t)EMMC_TEST_USER_SIZE, user_path);
    expect_qemu_failure(args, "boot partition backing requires "
                        "boot-partition-size");
    g_clear_pointer(&args, g_free);

    args = g_strdup_printf(
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64 " "
        "-global emmc.rpmb-file=%s",
        user_path, (uint64_t)EMMC_TEST_USER_SIZE, user_path);
    expect_qemu_failure(args, "RPMB partition backing requires "
                        "rpmb-partition-size");
    g_clear_pointer(&args, g_free);

    args = g_strdup_printf(
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64 " "
        "-global emmc.gpp1-size=65536",
        user_path, (uint64_t)EMMC_TEST_USER_SIZE);
    expect_qemu_failure(args, "Invalid eMMC gpp1 partition size");
    g_clear_pointer(&args, g_free);

    args = g_strdup_printf(
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64 " "
        "-global emmc.gpp1-offset=512",
        user_path, (uint64_t)EMMC_TEST_USER_SIZE);
    expect_qemu_failure(args, "offset requires a backing file");
    g_clear_pointer(&args, g_free);

    args = g_strdup_printf(
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=%" PRIu64 " "
        "-global emmc.boot-partition-size=%u "
        "-global emmc.boot1-file=%s "
        "-global emmc.boot1-offset=9223372036854775808",
        user_path, (uint64_t)EMMC_TEST_USER_SIZE, EMMC_TEST_BOOT_SIZE,
        user_path);
    expect_qemu_failure(args, "exceed the supported 64-bit range");
    g_clear_pointer(&args, g_free);

    args = g_strdup_printf(
        "-drive if=sd,index=2,file=%s,format=raw,auto-read-only=off "
        "-global emmc.user-size=2199023255552",
        user_path);
    expect_qemu_failure(args, "exceeds the EXT_CSD sector count limit");

    unlink(user_path);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);

    g_test_add_func("/emmc/file-offset", test_file_offset);
    g_test_add_func("/emmc/sparse-write", test_sparse_write);
    g_test_add_func("/emmc/nonaligned-sparse-write",
                    test_nonaligned_sparse_write);
    g_test_add_func("/emmc/crossing-eof-write", test_crossing_eof_write);
    g_test_add_func("/emmc/crossing-host-block-write",
                    test_crossing_host_block_write);
    g_test_add_func("/emmc/exact-erased-sector", test_exact_erased_sector);
    g_test_add_func("/emmc/rpmb-backing", test_rpmb_backing);
    g_test_add_func("/emmc/volatile-warning", test_volatile_warning);
    g_test_add_func("/emmc/volatile-warning/subprocess",
                    emmc_volatile_warning_subprocess);
    g_test_add_func("/emmc/boot-erase-out-of-range",
                    test_boot_erase_out_of_range);
    g_test_add_func("/emmc/gpp-wp-erase-bounds", test_gpp_wp_erase_bounds);
    g_test_add_func("/emmc/legacy-image", test_legacy_image);
    g_test_add_func("/emmc/realize-errors", test_realize_errors);

    return g_test_run();
}
