/*
 * QTest for the net-core rule that a NIC peered with a link-down
 * backend starts link-down (D94), using virtio-net-device on the
 * arm/virt virtio-mmio transport with the generic stream (client and
 * server) and socket (listen) netdevs.
 *
 * A stream or socket-listen backend starts link-down while it has no
 * connection.  The NIC realizes after the backend and must start with
 * VIRTIO_NET_S_LINK_UP clear in its config space; once a connection is
 * made both the backend and the NIC come up; closing the connection
 * takes both down again.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "libqtest.h"
#include "standard-headers/linux/virtio_ids.h"
#include "standard-headers/linux/virtio_mmio.h"
#include "standard-headers/linux/virtio_net.h"

#include <fcntl.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <arpa/inet.h>
#include <netinet/in.h>

/*
 * arm/virt maps its 32 virtio-mmio transports at 0x0a000000 + i*0x200;
 * qbus_realize() prepends the buses, so the first -device gets the
 * highest address, 0x0a003e00 (the same as libqos' VIRTIO_MMIO_BASE_ADDR).
 */
#define VIRTIO_MMIO_BASE 0x0a003e00
#define VIRT_MAGIC       0x74726976

static uint16_t net_status(QTestState *qts)
{
    uint32_t magic, device_id;

    magic = qtest_readl(qts, VIRTIO_MMIO_BASE + VIRTIO_MMIO_MAGIC_VALUE);
    device_id = qtest_readl(qts, VIRTIO_MMIO_BASE + VIRTIO_MMIO_DEVICE_ID);
    g_assert_cmphex(magic, ==, VIRT_MAGIC);
    g_assert_cmpuint(device_id, ==, VIRTIO_ID_NET);

    return qtest_readw(qts, VIRTIO_MMIO_BASE + VIRTIO_MMIO_CONFIG +
                       offsetof(struct virtio_net_config, status));
}

static void wait_link(QTestState *qts, bool up)
{
    unsigned n;

    for (n = 0; n < 5000; n++) {
        if (!!(net_status(qts) & VIRTIO_NET_S_LINK_UP) == up) {
            return;
        }
        g_usleep(1000);
    }
    g_assert_not_reached();
}

static int accept_retry(int lfd)
{
    int64_t deadline = g_get_monotonic_time() + 5 * G_TIME_SPAN_SECOND;

    for (;;) {
        int fd = accept(lfd, NULL, NULL);

        if (fd >= 0) {
            return fd;
        }
        g_assert_true(errno == EAGAIN || errno == EWOULDBLOCK);
        g_assert_cmpint(g_get_monotonic_time(), <, deadline);
        g_usleep(1000);
    }
}

static int unix_listen(const struct sockaddr_un *addr)
{
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    int flags;

    g_assert_cmpint(fd, >=, 0);
    flags = fcntl(fd, F_GETFL, 0);
    g_assert_cmpint(flags, >=, 0);
    g_assert_cmpint(fcntl(fd, F_SETFL, flags | O_NONBLOCK), ==, 0);
    g_assert_cmpint(bind(fd, (const struct sockaddr *)addr, sizeof(*addr)), ==,
                    0);
    g_assert_cmpint(listen(fd, 1), ==, 0);
    return fd;
}

static int unix_connect_retry(const struct sockaddr_un *addr)
{
    int64_t deadline = g_get_monotonic_time() + 5 * G_TIME_SPAN_SECOND;

    for (;;) {
        int fd = socket(AF_UNIX, SOCK_STREAM, 0);

        g_assert_cmpint(fd, >=, 0);
        if (connect(fd, (const struct sockaddr *)addr, sizeof(*addr)) == 0) {
            return fd;
        }
        g_assert_true(errno == ENOENT || errno == ECONNREFUSED ||
                      errno == EINTR || errno == EAGAIN ||
                      errno == EWOULDBLOCK);
        g_assert_cmpint(g_get_monotonic_time(), <, deadline);
        close(fd);
        g_usleep(1000);
    }
}

static void test_link_down_stream(void)
{
    GError *gerr = NULL;
    g_autofree char *tmpdir = g_dir_make_tmp("virtio-net-link-XXXXXX",
                                             &gerr);
    g_autofree char *path = NULL;
    struct sockaddr_un addr;
    QTestState *qts;
    int lfd, cfd;

    g_assert_no_error(gerr);
    path = g_build_filename(tmpdir, "stream.sock", NULL);
    g_assert_cmpuint(strlen(path), <, sizeof(addr.sun_path));
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    g_strlcpy(addr.sun_path, path, sizeof(addr.sun_path));
    /*
     * Leave no directory until we are ready to listen: the stream
     * client fails to connect and retries, so its link stays down
     * while the NIC realizes and while the config status is read.
     */
    g_assert_cmpint(g_rmdir(tmpdir), ==, 0);

    qts = qtest_initf("-M virt -nodefaults -display none "
                      "-netdev stream,id=n0,server=off,addr.type=unix,"
                      "addr.path=%s,reconnect-ms=50 "
                      "-device virtio-net-device,netdev=n0", path);
    /* the backend is an idle stream netdev: the NIC starts link-down */
    g_assert_cmphex(net_status(qts) & VIRTIO_NET_S_LINK_UP, ==, 0);

    /* the retry connects: the stream netdev and the NIC come up */
    g_assert_cmpint(g_mkdir(tmpdir, 0700), ==, 0);
    lfd = unix_listen(&addr);
    wait_link(qts, true);
    cfd = accept_retry(lfd);
    /* the path and directory are no longer needed once connected */
    unlink(path);
    g_rmdir(tmpdir);
    close(lfd);
    g_assert_cmphex(net_status(qts) & VIRTIO_NET_S_LINK_UP, ==,
                    VIRTIO_NET_S_LINK_UP);

    /* closing the connection takes both down; the retry cannot connect */
    close(cfd);
    wait_link(qts, false);
    g_assert_cmphex(net_status(qts) & VIRTIO_NET_S_LINK_UP, ==, 0);

    qtest_quit(qts);
}

static void test_link_down_stream_server(void)
{
    GError *gerr = NULL;
    g_autofree char *tmpdir = g_dir_make_tmp("virtio-net-link-srv-XXXXXX",
                                             &gerr);
    g_autofree char *path = NULL;
    struct sockaddr_un addr;
    QTestState *qts;
    int cfd;

    g_assert_no_error(gerr);
    path = g_build_filename(tmpdir, "stream.sock", NULL);
    g_assert_cmpuint(strlen(path), <, sizeof(addr.sun_path));
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    g_strlcpy(addr.sun_path, path, sizeof(addr.sun_path));

    qts = qtest_initf("-M virt -nodefaults -display none "
                      "-netdev stream,id=n0,server=on,addr.type=unix,"
                      "addr.path=%s "
                      "-device virtio-net-device,netdev=n0", path);
    /* the server netdev starts link-down, before it is even listening */
    if (net_status(qts) & VIRTIO_NET_S_LINK_UP) {
        qtest_quit(qts);
        unlink(path);
        g_rmdir(tmpdir);
        g_assert_not_reached();
    }

    /* the async listen runs: connect, the backend and the NIC come up */
    cfd = unix_connect_retry(&addr);
    unlink(path);
    g_rmdir(tmpdir);
    wait_link(qts, true);
    g_assert_cmphex(net_status(qts) & VIRTIO_NET_S_LINK_UP, ==,
                    VIRTIO_NET_S_LINK_UP);

    /* closing the connection takes both down */
    close(cfd);
    wait_link(qts, false);
    g_assert_cmphex(net_status(qts) & VIRTIO_NET_S_LINK_UP, ==, 0);

    qtest_quit(qts);
}

static int free_loopback_port(void)
{
    struct sockaddr_in addr = {
        .sin_family = AF_INET,
        .sin_addr.s_addr = htonl(INADDR_LOOPBACK),
        .sin_port = 0,
    };
    socklen_t len = sizeof(addr);
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    int port;

    g_assert_cmpint(fd, >=, 0);
    g_assert_cmpint(bind(fd, (struct sockaddr *)&addr, sizeof(addr)), ==, 0);
    g_assert_cmpint(getsockname(fd, (struct sockaddr *)&addr, &len), ==, 0);
    port = ntohs(addr.sin_port);
    close(fd);
    return port;
}

static int loopback_connect_retry(int port)
{
    struct sockaddr_in addr = {
        .sin_family = AF_INET,
        .sin_addr.s_addr = htonl(INADDR_LOOPBACK),
        .sin_port = htons(port),
    };
    int64_t deadline = g_get_monotonic_time() + 5 * G_TIME_SPAN_SECOND;

    for (;;) {
        int fd = socket(AF_INET, SOCK_STREAM, 0);

        g_assert_cmpint(fd, >=, 0);
        if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0) {
            return fd;
        }
        g_assert_true(errno == ECONNREFUSED || errno == EINTR ||
                      errno == EAGAIN || errno == EWOULDBLOCK);
        g_assert_cmpint(g_get_monotonic_time(), <, deadline);
        close(fd);
        g_usleep(1000);
    }
}

static void test_link_down_socket(void)
{
    QTestState *qts;
    int port = free_loopback_port();
    int cfd;

    qts = qtest_initf("-M virt -nodefaults -display none "
                      "-netdev socket,id=n0,listen=127.0.0.1:%d "
                      "-device virtio-net-device,netdev=n0", port);
    /* the socket listen netdev starts link-down: the NIC starts down */
    g_assert_cmphex(net_status(qts) & VIRTIO_NET_S_LINK_UP, ==, 0);

    cfd = loopback_connect_retry(port);
    wait_link(qts, true);
    g_assert_cmphex(net_status(qts) & VIRTIO_NET_S_LINK_UP, ==,
                    VIRTIO_NET_S_LINK_UP);

    close(cfd);
    wait_link(qts, false);
    g_assert_cmphex(net_status(qts) & VIRTIO_NET_S_LINK_UP, ==, 0);

    qtest_quit(qts);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);

    qtest_add_func("/virtio-net/link-down-stream", test_link_down_stream);
    qtest_add_func("/virtio-net/link-down-stream-server",
                   test_link_down_stream_server);
    qtest_add_func("/virtio-net/link-down-socket", test_link_down_socket);

    return g_test_run();
}
