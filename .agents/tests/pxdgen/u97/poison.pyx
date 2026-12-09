# SPDX-License-Identifier: GPL-2.0-or-later
# cython: language_level=3
#
# Local harness code (qemu:U97); not QEMU source.
#
# Negative control for the D16 consumer rule: the tree declares the
# host API, so Cython accepts these calls, and the C compile under
# "-include qemu/osdep.h" must reject them.  g_slist_sort is poisoned
# by include/glib-compat.h; g_ptr_array_new_null_terminated is glib
# 2.74, above GLIB_VERSION_MAX_ALLOWED (2.66).
from glib.gslist cimport GSList, g_slist_sort
from glib.garray cimport GPtrArray, g_ptr_array_new_null_terminated


def poisoned(size_t lst):
    return <size_t>g_slist_sort(<GSList *>lst, NULL)


def post_floor():
    return <size_t>g_ptr_array_new_null_terminated(0, NULL, 1)
