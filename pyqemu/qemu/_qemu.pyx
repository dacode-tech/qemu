# SPDX-License-Identifier: GPL-2.0-or-later
# cython: language_level=3
"""
Low-level QEMU bindings for one system target: qemu._qemu_<target>.

The extension is built once per target from this file (Meson passes
--module-name).  It links the target's own QEMU objects and the shared
target-independent core libpyqemu-core.so, which every target's
extension uses (D23).  It only cimports the raw declarations generated
by pxdgen (the per-target tree under <build>/pxd/<target> and the glib
tree under <build>/pyqemu/glib-2.0); there are no lifetime or error
wrappers yet.

One target per process (D23 process-model guard): importing the
extension selects its target in the process (target-select.c), and
importing a second target's extension into the same process raises
ImportError.  That ImportError is a diagnostic only, not a recovery:
the second extension's constructors have already registered its QOM
types and init functions into the shared core, so the process is
poisoned.  Neither extension may be used after it; report the error
and exit.  A machine child process that hits it exits.  Start each
target in its own process.

Apart from the target-info types, importing initializes nothing: no QOM
module init, no qemu_init(), no machine; qom_init() runs the QOM module
init on request.  Importing the extension still runs the constructors
of the linked QEMU code (for example the call_rcu thread), so import it
in a process that will not fork afterwards.
"""

from libc.stdint cimport intptr_t

from glib.gslist cimport (GSList, gconstpointer, gint, gpointer,
                          g_slist_free, g_slist_length, g_slist_nth_data,
                          g_slist_prepend, g_slist_sort_with_data)
from qapi.error cimport Error, error_free, error_get_pretty, \
    error_setg_internal
# Only compiled for now: under D15 every pxd re-declares the typedefs it
# uses, so no name is taken from here.  It keeps qemu/typedefs.h in the
# first binding's C compile.
cimport qemu.typedefs
from qom.object cimport (ObjectClass, object_class_get_list,
                         object_class_get_name)

cdef extern from "pyqemu-target.h":
    const char *pyqemu_select_target(Error **errp)

# Hand-declared: qemu/module.h is not in the generated trees yet.
cdef extern from "qemu/module.h":
    ctypedef enum module_init_type:
        MODULE_INIT_QOM
    void module_call_init(module_init_type type)


cdef str _select_target():
    """Select this extension's target in the process, or raise."""
    cdef Error *err = NULL
    cdef const char *name = pyqemu_select_target(&err)
    if name == NULL:
        try:
            msg = error_get_pretty(err).decode()
        finally:
            error_free(err)
        raise ImportError(msg)
    return name.decode()


TARGET = _select_target()


cdef gint _compare_int(gconstpointer a, gconstpointer b,
                       gpointer data) noexcept nogil:
    cdef intptr_t x = <intptr_t>a
    cdef intptr_t y = <intptr_t>b
    return (x > y) - (x < y)


def _error_roundtrip():
    """Create a QEMU Error, read its message and free it."""
    cdef Error *err = NULL
    # Known limitation (U8): pxdgen drops the "..." of the variadic
    # error_setg_internal(), so only a constant format without
    # conversions can be passed.
    error_setg_internal(&err, "_qemu.pyx", 0, "_error_roundtrip",
                        "pyqemu smoke")
    if err == NULL:
        return None
    try:
        return error_get_pretty(err).decode()
    finally:
        error_free(err)


def _gslist_sort(values):
    """Sort small integers with glib's g_slist_sort_with_data."""
    cdef GSList *lst = NULL
    cdef intptr_t v
    cdef unsigned int i, n
    try:
        for v in reversed(values):
            lst = g_slist_prepend(lst, <gpointer>v)
        lst = g_slist_sort_with_data(lst, _compare_int, NULL)
        n = g_slist_length(lst)
        return [<intptr_t>g_slist_nth_data(lst, i) for i in range(n)]
    finally:
        g_slist_free(lst)


def _class_names(str typename=None, bint include_abstract=False):
    """
    The sorted names of the QOM classes implementing typename (all
    classes for None).  The list holds QOM-owned ObjectClass pointers;
    only the list is freed, and the names are copied.  Without QOM
    module init only the constructor-registered "object" and
    "interface" types (qom/object.c register_types) and the target-info
    types registered at import exist.
    """
    cdef bytes name
    cdef const char *cname = NULL
    cdef GSList *classes
    cdef unsigned int i, n
    if typename is not None:
        name = typename.encode()
        cname = name
    classes = object_class_get_list(cname, include_abstract)
    try:
        n = g_slist_length(classes)
        names = [object_class_get_name(
                     <ObjectClass *>g_slist_nth_data(classes, i)).decode()
                 for i in range(n)]
        names.sort()
        return names
    finally:
        g_slist_free(classes)


def qom_init():
    """
    Run the QOM module init of this target: register every QOM type
    that the extension and the core link, as qemu-system-<target> does
    before it parses its options.  module_call_init() is one-shot per
    init type in QEMU itself, so a second call does nothing; a type
    registered twice aborts the process (qom/object.c type_new).  Like
    the import, this is per process: run it in a process of its own.
    """
    module_call_init(MODULE_INIT_QOM)


def machine_classes():
    """The sorted names of the non-abstract machine classes."""
    return _class_names('machine')


def smoke():
    """
    Exercise the link without initializing QEMU: a qapi Error round
    trip, a glib list sort, a QOM class listing and the selected target.
    No QOM module init runs, so there are no machine types.
    """
    return {
        'target': TARGET,
        'error': _error_roundtrip(),
        'sorted': _gslist_sort([3, 1, 2]),
        'qom_types': _class_names(None, True),
        'machine_classes': len(_class_names('machine')),
    }
