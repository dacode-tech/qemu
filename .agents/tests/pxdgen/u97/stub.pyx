# SPDX-License-Identifier: GPL-2.0-or-later
# cython: language_level=3
#
# Local harness code (qemu:U97); not QEMU source.
#
# cimports every module of the consumer-scoped glib tree and the QEMU
# tree, passes the QEMU GSList (qom/object.pxd re-declares it) to the
# glib tree's g_slist_length, and calls only names available in glib
# 2.66 and not poisoned by include/glib-compat.h.  Compiled, not run.
from glib.gtypes cimport gboolean, gpointer, guint
from glib.gslist cimport GSList, g_slist_length, g_slist_free
from glib.glist cimport GList, g_list_length
from glib.gqueue cimport GQueue, g_queue_get_length
from glib.ghash cimport GHashTable, g_hash_table_size
from glib.garray cimport GPtrArray
from glib.gmain cimport GMainContext, g_main_context_default
from gmodule cimport g_module_supported
cimport qom.object


def count_classes(bytes typename):
    cdef GSList *classes = qom.object.object_class_get_list(typename, False)
    cdef guint n = g_slist_length(classes)
    g_slist_free(classes)
    return n


def sizes(size_t lst, size_t queue, size_t table, size_t array):
    cdef GPtrArray *a = <GPtrArray *>array
    return (g_list_length(<GList *>lst),
            g_queue_get_length(<GQueue *>queue),
            g_hash_table_size(<GHashTable *>table),
            a.len if a else 0)


def main_context():
    cdef GMainContext *ctx = g_main_context_default()
    return <size_t>ctx


def modules_supported():
    cdef gboolean ok = g_module_supported()
    return bool(ok)
