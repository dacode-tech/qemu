/*
 * CAN c support to connect to the Linux host SocketCAN interfaces
 *
 * Copyright (c) 2013-2014 Jin Yang
 * Copyright (c) 2014-2018 Pavel Pisa
 *
 * Initial development supported by Google GSoC 2013 from RTEMS project slot
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in
 * all copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL
 * THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
 * THE SOFTWARE.
 */

#include "qemu/osdep.h"
#include "qemu/log.h"
#include "qemu/main-loop.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qapi/error.h"
#include "migration/blocker.h"
#include "chardev/char.h"
#include "qemu/sockets.h"
#include "qemu/error-report.h"
#include "net/can_emu.h"
#include "net/can_host.h"
#include "net/can/can_socketcan.h"

#include <sys/ioctl.h>
#include <net/if.h>
#include <linux/can.h>
#include <linux/can/raw.h>
#include "qom/object.h"

#ifndef DEBUG_CAN
#define DEBUG_CAN 0
#endif /*DEBUG_CAN*/

OBJECT_DECLARE_SIMPLE_TYPE(CanHostSocketCAN, CAN_HOST_SOCKETCAN)

#define CAN_READ_BUF_LEN  5
#define CAN_SOCKETCAN_RETRY_MS 1000

struct CanHostSocketCAN {
    CanHostState       parent;
    char               *ifname;

    qemu_can_filter    *rfilter;
    int                rfilter_num;
    can_err_mask_t     err_mask;

    qemu_can_frame     buf[CAN_READ_BUF_LEN];

    int                fd;
    bool               ensure_fd;
    bool               error_frames;
    bool               iface_down;
    bool               retry_error_reported;
    bool               tx_drop_reported;
    QEMUTimer          *retry_timer;
    Error              *migration_blocker;
};

/* Check that QEMU and Linux kernel flags encoding and structure matches */
QEMU_BUILD_BUG_ON(QEMU_CAN_EFF_FLAG != CAN_EFF_FLAG);
QEMU_BUILD_BUG_ON(QEMU_CAN_RTR_FLAG != CAN_RTR_FLAG);
QEMU_BUILD_BUG_ON(QEMU_CAN_ERR_FLAG != CAN_ERR_FLAG);
QEMU_BUILD_BUG_ON(QEMU_CAN_INV_FILTER != CAN_INV_FILTER);
QEMU_BUILD_BUG_ON(sizeof(qemu_can_frame) != CANFD_MTU);
QEMU_BUILD_BUG_ON(offsetof(qemu_can_frame, can_dlc)
                  != offsetof(struct can_frame, can_dlc));
QEMU_BUILD_BUG_ON(offsetof(qemu_can_frame, flags)
                  != offsetof(struct can_frame, __pad));
QEMU_BUILD_BUG_ON(offsetof(qemu_can_frame, flags)
                  != offsetof(struct canfd_frame, flags));
QEMU_BUILD_BUG_ON(offsetof(qemu_can_frame, data)
                  != offsetof(struct can_frame, data));
QEMU_BUILD_BUG_ON(offsetof(qemu_can_frame, data)
                  != offsetof(struct canfd_frame, data));

bool can_socketcan_valid_read_len(size_t len, bool fd_mode)
{
    if (len == CAN_MTU) {
        return true;
    }
    return fd_mode && len == CANFD_MTU;
}

void can_socketcan_rx_to_qemu(qemu_can_frame *frame, size_t len, bool fd_mode)
{
    if (fd_mode && len == CANFD_MTU) {
        frame->flags &= QEMU_CAN_FRMF_BRS | QEMU_CAN_FRMF_ESI;
        frame->flags |= QEMU_CAN_FRMF_TYPE_FD;
    } else {
        /*
         * In struct can_frame byte 5 is __pad (len8_dlc is byte 7),
         * so the classic frame carries no QEMU flags.
         */
        frame->flags = 0;
    }
}

size_t can_socketcan_write_len(const qemu_can_frame *frame, bool fd_mode)
{
    if (frame->flags & QEMU_CAN_FRMF_TYPE_FD) {
        return fd_mode ? CANFD_MTU : 0;
    }
    return CAN_MTU;
}

bool can_socketcan_check_fd_mtu(int mtu, bool ensure_fd, Error **errp)
{
    if (mtu >= CANFD_MTU) {
        return true;
    }
    if (ensure_fd) {
        error_setg(errp, "SocketCAN host interface does not support CAN FD "
                   "(MTU %d < %zu)", mtu, (size_t)CANFD_MTU);
        return false;
    }
    return true;
}

uint32_t can_socketcan_error_filter_mask(bool error_frames)
{
    return error_frames ? 0xffffffffu : 0u;
}

bool can_socketcan_drop_error_frame(bool error_frames, qemu_canid_t can_id)
{
    return !error_frames && (can_id & QEMU_CAN_ERR_FLAG);
}

static void can_host_socketcan_display_msg(struct qemu_can_frame *msg)
{
    int i;
    FILE *logfile = qemu_log_trylock();

    if (logfile) {
        fprintf(logfile, "[cansocketcan]: %03X [%01d] %s %s",
                msg->can_id & QEMU_CAN_EFF_MASK,
                msg->can_dlc,
                msg->can_id & QEMU_CAN_EFF_FLAG ? "EFF" : "SFF",
                msg->can_id & QEMU_CAN_RTR_FLAG ? "RTR" : "DAT");

        for (i = 0; i < msg->can_dlc; i++) {
            fprintf(logfile, " %02X", msg->data[i]);
        }
        fprintf(logfile, "\n");
        qemu_log_unlock(logfile);
    }
}

static void can_host_socketcan_close_fd(CanHostSocketCAN *c)
{
    if (c->fd >= 0) {
        qemu_set_fd_handler(c->fd, NULL, NULL, c);
        close(c->fd);
        c->fd = -1;
    }

    c->parent.bus_client.fd_mode = false;

    g_free(c->rfilter);
    c->rfilter = NULL;
    c->rfilter_num = 0;
}

static void can_host_socketcan_schedule_retry(CanHostSocketCAN *c)
{
    timer_mod(c->retry_timer,
              qemu_clock_get_ms(QEMU_CLOCK_REALTIME) +
              CAN_SOCKETCAN_RETRY_MS);
}

static void can_host_socketcan_mark_down(CanHostSocketCAN *c, int err)
{
    can_host_socketcan_close_fd(c);
    if (!c->iface_down) {
        warn_report("SocketCAN host interface %s is down (%s), retrying",
                    c->ifname, strerror(err));
        c->iface_down = true;
        c->retry_error_reported = false;
        c->tx_drop_reported = false;
    }
    can_host_socketcan_schedule_retry(c);
}

static void can_host_socketcan_mark_closed(CanHostSocketCAN *c,
                                           const char *reason)
{
    can_host_socketcan_close_fd(c);
    if (c->retry_timer) {
        timer_del(c->retry_timer);
    }
    c->iface_down = false;
    warn_report("SocketCAN host interface %s removed (%s), closing",
                c->ifname, reason);
}

typedef enum {
    CAN_SOCKETCAN_OPEN_OK,
    CAN_SOCKETCAN_OPEN_DOWN,
    CAN_SOCKETCAN_OPEN_GONE,
    CAN_SOCKETCAN_OPEN_ERROR,
} CanSocketCanOpenResult;

static CanSocketCanOpenResult can_host_socketcan_open(CanHostSocketCAN *c,
                                                      bool check_up,
                                                      Error **errp)
{
    int s; /* can raw socket */
    int mtu;
    int err = 0;
    int enable_canfd = 1;
    struct sockaddr_can addr;
    struct ifreq ifr;

    c->parent.bus_client.fd_mode = false;

    /* open socket */
    s = qemu_socket(PF_CAN, SOCK_RAW, CAN_RAW);
    if (s < 0) {
        err = errno;
        error_setg_errno(errp, err, "failed to create CAN_RAW socket");
        return err == ENODEV ? CAN_SOCKETCAN_OPEN_GONE
                             : CAN_SOCKETCAN_OPEN_ERROR;
    }

    addr.can_family = AF_CAN;
    memset(&ifr.ifr_name, 0, sizeof(ifr.ifr_name));
    strcpy(ifr.ifr_name, c->ifname);
    /* check if the frame fits into the CAN netdevice */
    if (ioctl(s, SIOCGIFINDEX, &ifr) < 0) {
        err = errno;
        error_setg_errno(errp, err,
                         "SocketCAN host interface %s not available",
                         c->ifname);
        goto fail;
    }
    addr.can_ifindex = ifr.ifr_ifindex;

    if (check_up) {
        if (ioctl(s, SIOCGIFFLAGS, &ifr) < 0) {
            err = errno;
            error_setg_errno(errp, err,
                             "SocketCAN host interface %s SIOCGIFFLAGS failed",
                             c->ifname);
            goto fail;
        }
        if (!(ifr.ifr_flags & IFF_UP)) {
            error_setg(errp, "SocketCAN host interface %s is down",
                       c->ifname);
            close(s);
            return CAN_SOCKETCAN_OPEN_DOWN;
        }
    }

    if (ioctl(s, SIOCGIFMTU, &ifr) < 0) {
        err = errno;
        error_setg_errno(errp, err,
                         "SocketCAN host interface %s SIOCGIFMTU failed",
                         c->ifname);
        goto fail;
    }
    mtu = ifr.ifr_mtu;

    if (!can_socketcan_check_fd_mtu(mtu, c->ensure_fd, errp)) {
        err = EINVAL;
        goto fail;
    }

    if (mtu >= CANFD_MTU) {
        /* interface is ok - try to switch the socket into CAN FD mode */
        if (setsockopt(s, SOL_CAN_RAW, CAN_RAW_FD_FRAMES,
                       &enable_canfd, sizeof(enable_canfd))) {
            if (c->ensure_fd) {
                err = errno;
                error_setg_errno(errp, err,
                                 "SocketCAN host interface %s enabling CAN FD "
                                 "failed", c->ifname);
                goto fail;
            }
            warn_report("SocketCAN host interface %s enabling CAN FD failed",
                        c->ifname);
        } else {
            c->parent.bus_client.fd_mode = true;
        }
    }

    if (!qemu_set_blocking(s, false, errp)) {
        /* errp describes this failure; do not reclassify a stale errno. */
        err = 0;
        goto fail;
    }

    c->err_mask = can_socketcan_error_filter_mask(c->error_frames);
    setsockopt(s, SOL_CAN_RAW, CAN_RAW_ERR_FILTER,
               &c->err_mask, sizeof(c->err_mask));

    c->rfilter_num = 1;
    c->rfilter = g_new(struct qemu_can_filter, c->rfilter_num);

    /* Receive all data frame. If |= CAN_INV_FILTER no data. */
    c->rfilter[0].can_id = 0;
    c->rfilter[0].can_mask = 0;
    c->rfilter[0].can_mask &= ~CAN_ERR_FLAG;

    setsockopt(s, SOL_CAN_RAW, CAN_RAW_FILTER, c->rfilter,
               c->rfilter_num * sizeof(struct qemu_can_filter));

    if (bind(s, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        err = errno;
        error_setg_errno(errp, err, "failed to bind to host interface %s",
                         c->ifname);
        goto fail;
    }

    c->fd = s;
    return CAN_SOCKETCAN_OPEN_OK;

fail:
    c->parent.bus_client.fd_mode = false;
    close(s);
    g_free(c->rfilter);
    c->rfilter = NULL;
    c->rfilter_num = 0;
    if (err == ENETDOWN) {
        return CAN_SOCKETCAN_OPEN_DOWN;
    }
    if (err == ENODEV) {
        return CAN_SOCKETCAN_OPEN_GONE;
    }
    return CAN_SOCKETCAN_OPEN_ERROR;
}

static void can_host_socketcan_read(void *opaque);

static void can_host_socketcan_retry(void *opaque)
{
    CanHostSocketCAN *c = opaque;
    Error *err = NULL;
    CanSocketCanOpenResult res;

    res = can_host_socketcan_open(c, true, &err);
    switch (res) {
    case CAN_SOCKETCAN_OPEN_OK:
        error_free(err);
        c->iface_down = false;
        c->retry_error_reported = false;
        c->tx_drop_reported = false;
        qemu_set_fd_handler(c->fd, can_host_socketcan_read, NULL, c);
        break;
    case CAN_SOCKETCAN_OPEN_DOWN:
        error_free(err);
        can_host_socketcan_schedule_retry(c);
        break;
    case CAN_SOCKETCAN_OPEN_GONE:
        can_host_socketcan_mark_closed(c,
                                       err ? error_get_pretty(err)
                                           : strerror(ENODEV));
        error_free(err);
        break;
    case CAN_SOCKETCAN_OPEN_ERROR:
    default:
        if (!c->retry_error_reported && err) {
            warn_report("SocketCAN host interface %s reopen failed: %s",
                        c->ifname, error_get_pretty(err));
            c->retry_error_reported = true;
        }
        error_free(err);
        can_host_socketcan_schedule_retry(c);
        break;
    }
}

static void can_host_socketcan_read(void *opaque)
{
    CanHostSocketCAN *c = opaque;
    CanHostState *ch = CAN_HOST(c);
    ssize_t len;

    /* Host frames are delivered even while the VM is paused. */
    /* CAN_READ_BUF_LEN for multiple messages syscall is possible for future */
    len = read(c->fd, c->buf, sizeof(qemu_can_frame));
    if (len < 0) {
        if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK) {
            return;
        }
        if (errno == ENETDOWN) {
            can_host_socketcan_mark_down(c, errno);
            return;
        }
        if (errno == ENODEV) {
            can_host_socketcan_mark_closed(c, strerror(errno));
            return;
        }
        warn_report("CAN bus host read failed (%s)", strerror(errno));
        return;
    }

    if (!can_socketcan_valid_read_len(len, ch->bus_client.fd_mode)) {
        warn_report("CAN bus host read returned invalid frame size %zd", len);
        return;
    }

    if (can_socketcan_drop_error_frame(c->error_frames, c->buf[0].can_id)) {
        return;
    }

    can_socketcan_rx_to_qemu(&c->buf[0], len, ch->bus_client.fd_mode);

    can_bus_client_send(&ch->bus_client, c->buf, 1);

    if (DEBUG_CAN) {
        can_host_socketcan_display_msg(c->buf);
    }
}

static bool can_host_socketcan_can_receive(CanBusClientState *client)
{
    return true;
}

static ssize_t can_host_socketcan_receive(CanBusClientState *client,
                            const qemu_can_frame *frames, size_t frames_cnt)
{
    CanHostState *ch = container_of(client, CanHostState, bus_client);
    CanHostSocketCAN *c = CAN_HOST_SOCKETCAN(ch);

    size_t len;
    int res;

    if (c->fd < 0) {
        return -1;
    }

    len = can_socketcan_write_len(frames, ch->bus_client.fd_mode);
    if (!len) {
        return 0;
    }

    do {
        res = write(c->fd, frames, len);
    } while (res < 0 && errno == EINTR);

    if (res < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == ENOBUFS) {
            if (!c->tx_drop_reported) {
                warn_report("[cansocketcan]: host write queue full, "
                            "dropping frame");
                c->tx_drop_reported = true;
            }
            return 0;
        }
        if (errno == ENETDOWN) {
            can_host_socketcan_mark_down(c, errno);
            return -1;
        }
        if (errno == ENODEV) {
            can_host_socketcan_mark_closed(c, strerror(errno));
            return -1;
        }
        warn_report("[cansocketcan]: write to host failed (%s)",
                    strerror(errno));
        return -1;
    }

    if (!res) {
        warn_report("[cansocketcan]: write message to host returns zero");
        return -1;
    }

    if (res != len) {
        warn_report("[cansocketcan]: write to host truncated");
        return -1;
    }

    c->tx_drop_reported = false;
    return 1;
}

static void can_host_socketcan_disconnect(CanHostState *ch)
{
    CanHostSocketCAN *c = CAN_HOST_SOCKETCAN(ch);

    migrate_del_blocker(&c->migration_blocker);
    can_host_socketcan_close_fd(c);
    timer_free(c->retry_timer);
    c->retry_timer = NULL;
    c->iface_down = false;
    c->retry_error_reported = false;
    c->tx_drop_reported = false;
}

static CanBusClientInfo can_host_socketcan_bus_client_info = {
    .can_receive = can_host_socketcan_can_receive,
    .receive = can_host_socketcan_receive,
};

static void can_host_socketcan_connect(CanHostState *ch, Error **errp)
{
    CanHostSocketCAN *c = CAN_HOST_SOCKETCAN(ch);
    Error *local_err = NULL;
    CanSocketCanOpenResult res;

    if (!c->ifname) {
        error_setg(errp, "'if' property not set");
        return;
    }

    /*
     * A live SocketCAN host bridge has no state that a migration
     * stream could reproduce, so block migration until the bridge is
     * torn down.  If the interface cannot be opened, the failed
     * realization must not leave the blocker behind.
     */
    error_setg(&c->migration_blocker,
               "CAN host socketcan bridge on %s cannot be migrated",
               c->ifname);
    if (migrate_add_blocker(&c->migration_blocker, errp) < 0) {
        /* migrate_add_blocker() freed the reason */
        return;
    }

    res = can_host_socketcan_open(c, false, &local_err);
    if (res != CAN_SOCKETCAN_OPEN_OK) {
        migrate_del_blocker(&c->migration_blocker);
        if (local_err) {
            error_propagate(errp, local_err);
        } else {
            error_setg(errp, "failed to open SocketCAN host interface %s",
                       c->ifname);
        }
        return;
    }

    c->retry_timer = timer_new_ms(QEMU_CLOCK_REALTIME,
                                  can_host_socketcan_retry, c);
    c->iface_down = false;
    c->retry_error_reported = false;
    c->tx_drop_reported = false;
    ch->bus_client.info = &can_host_socketcan_bus_client_info;
    qemu_set_fd_handler(c->fd, can_host_socketcan_read, NULL, c);
}

static bool can_host_socketcan_check_not_connected(CanHostSocketCAN *c,
                                                   Error **errp)
{
    if (c->parent.bus_client.bus) {
        error_setg(errp, "CAN interface already connected");
        return false;
    }
    return true;
}

static bool can_host_socketcan_get_ensure_fd(Object *obj, Error **errp)
{
    CanHostSocketCAN *c = CAN_HOST_SOCKETCAN(obj);

    return c->ensure_fd;
}

static void can_host_socketcan_set_ensure_fd(Object *obj, bool value,
                                             Error **errp)
{
    CanHostSocketCAN *c = CAN_HOST_SOCKETCAN(obj);

    if (!can_host_socketcan_check_not_connected(c, errp)) {
        return;
    }
    c->ensure_fd = value;
}

static bool can_host_socketcan_get_error_frames(Object *obj, Error **errp)
{
    CanHostSocketCAN *c = CAN_HOST_SOCKETCAN(obj);

    return c->error_frames;
}

static void can_host_socketcan_set_error_frames(Object *obj, bool value,
                                                Error **errp)
{
    CanHostSocketCAN *c = CAN_HOST_SOCKETCAN(obj);

    if (!can_host_socketcan_check_not_connected(c, errp)) {
        return;
    }
    c->error_frames = value;
}

static char *can_host_socketcan_get_if(Object *obj, Error **errp)
{
    CanHostSocketCAN *c = CAN_HOST_SOCKETCAN(obj);

    return g_strdup(c->ifname);
}

static void can_host_socketcan_set_if(Object *obj, const char *value,
                                      Error **errp)
{
    CanHostSocketCAN *c = CAN_HOST_SOCKETCAN(obj);
    struct ifreq ifr;

    if (strlen(value) >= sizeof(ifr.ifr_name)) {
        error_setg(errp, "CAN interface name longer than %zd characters",
                   sizeof(ifr.ifr_name) - 1);
        return;
    }

    if (!can_host_socketcan_check_not_connected(c, errp)) {
        return;
    }

    g_free(c->ifname);
    c->ifname = g_strdup(value);
}

static void can_host_socketcan_instance_init(Object *obj)
{
    CanHostSocketCAN *c = CAN_HOST_SOCKETCAN(obj);

    c->fd = -1;
}

static void can_host_socketcan_class_init(ObjectClass *klass,
                                          const void *class_data G_GNUC_UNUSED)
{
    CanHostClass *chc = CAN_HOST_CLASS(klass);

    object_class_property_add_str(klass, "if",
                                  can_host_socketcan_get_if,
                                  can_host_socketcan_set_if);
    object_class_property_add_bool(klass, "ensure-fd",
                                   can_host_socketcan_get_ensure_fd,
                                   can_host_socketcan_set_ensure_fd);
    object_class_property_set_description(klass, "ensure-fd",
        "Fail realize if the host interface cannot enable CAN FD");
    object_class_property_add_bool(klass, "error-frames",
                                   can_host_socketcan_get_error_frames,
                                   can_host_socketcan_set_error_frames);
    object_class_property_set_description(klass, "error-frames",
        "Pass host error frames to the CAN bus (default: drop)");
    chc->connect = can_host_socketcan_connect;
    chc->disconnect = can_host_socketcan_disconnect;
}

static void can_host_socketcan_finalize(Object *obj)
{
    CanHostSocketCAN *c = CAN_HOST_SOCKETCAN(obj);

    migrate_del_blocker(&c->migration_blocker);
    can_host_socketcan_close_fd(c);
    timer_free(c->retry_timer);
    c->retry_timer = NULL;
    g_free(c->ifname);
}

static const TypeInfo can_host_socketcan_info = {
    .parent = TYPE_CAN_HOST,
    .name = TYPE_CAN_HOST_SOCKETCAN,
    .instance_size = sizeof(CanHostSocketCAN),
    .instance_init = can_host_socketcan_instance_init,
    .instance_finalize = can_host_socketcan_finalize,
    .class_init = can_host_socketcan_class_init,
};

static void can_host_register_types(void)
{
    type_register_static(&can_host_socketcan_info);
}

type_init(can_host_register_types);
