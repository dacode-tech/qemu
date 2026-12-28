/*
 * QTests for the can-host-socketcan migration blocker (D77 O6)
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include <net/if.h>
#include "libqtest.h"
#include "qapi/error.h"
#include "qobject/qdict.h"
#include "qobject/qjson.h"
#include "qobject/qlist.h"
#include "qobject/qstring.h"

#define BRIDGE_REASON "CAN host socketcan bridge"
#define MACHINE_ARGS  "-M virt -m 64M -nodefaults -object can-bus,id=can0"

static QDict *qmp_object_add(QTestState *qts, const char *props)
{
    QObject *args = qobject_from_json(props, &error_abort);
    QDict *resp = qtest_qmp(qts, "{'execute': 'object-add',"
                            " 'arguments': %p }", qobject_ref(args));

    qobject_unref(args);
    g_assert_nonnull(resp);
    return resp;
}

static void object_add_ok(QTestState *qts, const char *props)
{
    QDict *resp = qmp_object_add(qts, props);

    g_assert_false(qdict_haskey(resp, "error"));
    g_assert_true(qdict_haskey(resp, "return"));
    qobject_unref(resp);
}

static char *object_add_error(QTestState *qts, const char *props)
{
    QDict *resp = qmp_object_add(qts, props);
    QDict *err;
    char *desc;

    g_assert_true(qdict_haskey(resp, "error"));
    err = qobject_to(QDict, qdict_get(resp, "error"));
    g_assert_nonnull(err);
    desc = g_strdup(qdict_get_try_str(err, "desc"));
    g_assert_nonnull(desc);
    qobject_unref(resp);
    return desc;
}

static void object_del_ok(QTestState *qts, const char *id)
{
    QDict *resp = qtest_qmp(qts, "{'execute': 'object-del',"
                            " 'arguments': {'id': '%s'}}", id);

    g_assert_nonnull(resp);
    g_assert_false(qdict_haskey(resp, "error"));
    g_assert_true(qdict_haskey(resp, "return"));
    qobject_unref(resp);
}

static bool migrate_has_blocker(QTestState *qts, const char *needle)
{
    QDict *resp = qtest_qmp_assert_success_ref(qts,
                                     "{ 'execute': 'query-migrate' }");
    QList *reasons = qobject_to(QList, qdict_get(resp, "blocked-reasons"));
    const QListEntry *entry;
    bool found = false;

    if (reasons) {
        QLIST_FOREACH_ENTRY(reasons, entry) {
            QString *reason = qobject_to(QString, qlist_entry_obj(entry));

            if (reason && strstr(qstring_get_str(reason), needle)) {
                found = true;
                break;
            }
        }
    }
    qobject_unref(resp);
    return found;
}

static QTestState *qtest_init_bridge(void)
{
    QTestState *qts = qtest_init(MACHINE_ARGS);

    g_assert_false(migrate_has_blocker(qts, BRIDGE_REASON));
    return qts;
}

static void test_failed_realize_no_blocker(void)
{
    QTestState *qts = qtest_init_bridge();
    QDict *resp;

    /*
     * lo is not a SocketCAN interface, so the host open fails and the
     * realization must not leave its migration blocker behind.
     */
    resp = qmp_object_add(qts,
                          "{'qom-type': 'can-host-socketcan', 'id': 'host1',"
                          " 'canbus': '/objects/can0', 'if': 'lo'}");
    if (qdict_haskey(resp, "error")) {
        g_assert_false(migrate_has_blocker(qts, BRIDGE_REASON));
    } else {
        /* if loopback is accepted, the bridge exists and must block */
        g_assert_true(migrate_has_blocker(qts, BRIDGE_REASON));
        qobject_unref(resp);
        object_del_ok(qts, "host1");
        g_assert_false(migrate_has_blocker(qts, BRIDGE_REASON));
        qtest_quit(qts);
        return;
    }
    qobject_unref(resp);

    qtest_quit(qts);
}

static void test_only_migratable_refuses_bridge(void)
{
    QTestState *qts = qtest_init(MACHINE_ARGS " -only-migratable");
    g_autofree char *desc = NULL;

    /*
     * The blocker is attempted before the host socket is opened, so
     * -only-migratable refuses the bridge with the blocker reason.
     */
    desc = object_add_error(qts,
                            "{'qom-type': 'can-host-socketcan', 'id': 'host0',"
                            " 'canbus': '/objects/can0', 'if': 'lo'}");
    g_assert_nonnull(strstr(desc, BRIDGE_REASON));
    g_assert_nonnull(strstr(desc, "--only-migratable"));
    g_assert_false(migrate_has_blocker(qts, BRIDGE_REASON));

    qtest_quit(qts);
}

static void test_vcan_blocks_and_unblocks_migration(void)
{
    QTestState *qts;
    QDict *resp;
    QDict *err;
    const char *desc;

    if (!if_nametoindex("vcan0")) {
        g_test_skip("vcan0 interface not available");
        return;
    }

    qts = qtest_init_bridge();
    object_add_ok(qts,
                  "{'qom-type': 'can-host-socketcan', 'id': 'host0',"
                  " 'canbus': '/objects/can0', 'if': 'vcan0'}");
    g_assert_true(migrate_has_blocker(qts, BRIDGE_REASON));

    resp = qtest_qmp(qts, "{'execute': 'migrate', 'arguments':"
                     " {'uri': 'exec:cat > /dev/null'}}");
    g_assert_nonnull(resp);
    g_assert_true(qdict_haskey(resp, "error"));
    err = qobject_to(QDict, qdict_get(resp, "error"));
    g_assert_nonnull(err);
    desc = qdict_get_try_str(err, "desc");
    g_assert_nonnull(desc);
    g_assert_nonnull(strstr(desc, BRIDGE_REASON));
    g_assert_nonnull(strstr(desc, "cannot be migrated"));
    qobject_unref(resp);

    object_del_ok(qts, "host0");
    g_assert_false(migrate_has_blocker(qts, BRIDGE_REASON));
    qtest_quit(qts);
}

int main(int argc, char **argv)
{
    g_test_init(&argc, &argv, NULL);

    qtest_add_func("/can-host-socketcan/failed-realize-no-blocker",
                   test_failed_realize_no_blocker);
    qtest_add_func("/can-host-socketcan/only-migratable-refuses-bridge",
                   test_only_migratable_refuses_bridge);
    qtest_add_func("/can-host-socketcan/vcan-blocks-and-unblocks-migration",
                   test_vcan_blocks_and_unblocks_migration);

    return g_test_run();
}
