# SPDX-License-Identifier: GPL-2.0-or-later
# cython: language_level=3
"""
Low-level QEMU bindings for one system target: qemu._qemu_<target>.

The extension is built once per target from this file (Meson passes
--module-name).  It links the target's own QEMU objects and the shared
target-independent core libpyqemu-core.so, which every target's
extension uses (D23).  It only cimports the raw declarations generated
by pxdgen (the per-target tree under <build>/pxd/<target> and the glib
tree under <build>/pyqemu/glib-2.0); the lifetime and error rules are
the ones of this file, below.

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

QOM objects (U13).  The functions below are thin wrappers of the C
functions of the same name; there is no high-level object model here.

- ObjectHandle is one QOM reference held by Python.  A handle is made
  in exactly two ways: it adopts the reference that a creating call
  returns (object_new, qdev_new), or it takes a new reference with
  object_ref() on a pointer that QEMU only lends (object_ref,
  qdev_get_gpio_in[_named], qdev_get_clock_out, sysbus_get_default).
  A borrowed pointer is never wrapped without its own reference, so
  no handle ever drops a reference it did not take.
- object_unref(handle) drops the handle's reference and invalidates
  the handle; using it afterwards, including a second object_unref(),
  raises ValueError.  This is the contract: release every handle
  explicitly.  A handle that is garbage-collected unreleased drops its
  reference only if object_unref() would be allowed at that point (see
  the BQL rules below); otherwise the reference is leaked, never
  dropped without the lock.
- Another QOM owner may keep the object alive after the handle is
  released (a QOM parent, a bus, a link property); that is QEMU's
  lifetime, not Python's.
- ClassHandle is an ObjectClass pointer.  QOM classes live as long as
  the process, so it holds no reference and needs no release.
- Every QEMU Error becomes a QEMUError (the Error is freed); a bad
  argument that QEMU would assert on or abort for (error_abort,
  error_fatal, a missing GPIO/clock/MMIO index, an abstract type) is
  checked first and raises TypeError, ValueError, KeyError or
  IndexError.  No wrapper passes error_abort or error_fatal itself; the
  one C callee that does is qdev_unrealize(), whose "realized"=false
  path has no error in QEMU today.  A link target (object_property_
  set_link, sysbus_connect_irq) must be in the QOM tree: C would clear
  the link silently for an object without a canonical path, so that is
  refused with ValueError.

GIL and BQL.  Every call holds the GIL for its whole duration and none
releases it: no Python callback is registered with QEMU, and the calls
are short.  QEMU runs QOM, qdev and the memory API with the BQL held by
the main loop thread (qemu_init_subsystems() takes it before the QOM
module init); this extension neither initializes nor takes the BQL, so
a caller holds it only inside a QEMU that did (the machine construction
hook of D20, M1, stage 3).  The rules, checked by every call:

- Without the BQL, and only before a machine exists (the state after
  import and qom_init()), the object_* and object_class_* functions
  may be used on objects that are neither devices nor user-creatable,
  for example a machine object.  A device needs the BQL: device
  finalization uses the memory API, which asserts it.  A user-creatable
  object needs a machine too: some reach qdev_get_machine(), which
  asserts one exists (memory-backend-ram, for one).  Any other type
  whose instance_init or finalize assumes the BQL or a machine is not
  detected and must not be created here.
- The qdev_*, sysbus_* and create_unimplemented_device functions need
  the BQL; qdev_realize, qdev_unrealize, sysbus_mmio_map,
  sysbus_get_default, create_unimplemented_device and connecting an IRQ
  that has no QOM parent also need a created machine.
- A call that breaks a rule raises RuntimeError.
"""

from libc.stdint cimport (int32_t, int64_t, intptr_t, uint8_t, uint16_t,
                          uint32_t, uint64_t)
from libc.string cimport strcmp

from glib.gmem cimport g_free
from glib.gslist cimport (GSList, gconstpointer, gint, gpointer,
                          g_slist_free, g_slist_length, g_slist_nth_data,
                          g_slist_prepend, g_slist_sort_with_data)
from qapi.error cimport Error, error_free, error_get_pretty, \
    error_setg_internal
# Only compiled for now: under D15 every pxd re-declares the typedefs it
# uses, so no name is taken from here.  It keeps qemu/typedefs.h in the
# first binding's C compile.
cimport qemu.typedefs
# Under D15 each generated pxd declares its own Object, DeviceState,
# Error, ...: they are the same C types, so the pointers are cast
# between the modules' declarations.
cimport qemu.main_loop as main_loop
cimport qom.object as qom
cimport hw.core.clock as clock
cimport hw.core.qdev as qdev
cimport hw.core.qdev_clock as qdev_clock
cimport hw.core.sysbus as sysbus
cimport hw.misc.unimp as unimp
cimport system.address_spaces as address_spaces

cdef extern from "pyqemu-target.h":
    const char *pyqemu_select_target(Error **errp)

# Hand-declared: qemu/module.h is not in the generated trees yet.
cdef extern from "qemu/module.h":
    ctypedef enum module_init_type:
        MODULE_INIT_QOM
    void module_call_init(module_init_type type)

# QOM type names whose headers are not generated with their macros.
cdef const char *TYPE_DEVICE = b'device'            # hw/core/qdev.h
cdef const char *TYPE_SYS_BUS_DEVICE = b'sys-bus-device'  # hw/core/sysbus.h
cdef const char *TYPE_IRQ = b'irq'                  # hw/core/irq.h
cdef const char *TYPE_CLOCK = b'clock'              # hw/core/clock.h
cdef const char *TYPE_USER_CREATABLE = b'user-creatable'
# (qom/object_interfaces.h)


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
    classes = <GSList *>qom.object_class_get_list(cname, include_abstract)
    try:
        n = g_slist_length(classes)
        names = [qom.object_class_get_name(
                     <qom.ObjectClass *>g_slist_nth_data(classes, i)).decode()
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


# --- Errors and calling context -------------------------------------------

class QEMUError(RuntimeError):
    """A QEMU Error, converted to an exception; the Error is freed."""


cdef int _raise_error(void *errp) except -1:
    """Raise the QEMU Error errp as QEMUError and free it."""
    cdef Error *err = <Error *>errp
    try:
        msg = error_get_pretty(err).decode(errors='replace')
    finally:
        error_free(err)
    raise QEMUError(msg)


cdef bint _class_ok(qom.ObjectClass *cls) noexcept:
    """Whether objects of cls may be used here (the module's BQL rules)."""
    if main_loop.bql_locked():
        return True
    return (not qdev.phase_check(qdev.PHASE_MACHINE_CREATED) and
            qom.object_class_dynamic_cast(cls, TYPE_DEVICE) == NULL and
            qom.object_class_dynamic_cast(cls, TYPE_USER_CREATABLE) == NULL)


cdef int _check_class(qom.ObjectClass *cls) except -1:
    if not _class_ok(cls):
        raise RuntimeError(
            f'{qom.object_class_get_name(cls).decode()}: a device, a '
            f'user-creatable object, or any object once a machine exists, '
            f'needs the BQL, held by the QEMU main loop thread')
    return 0


cdef int _check_bql(str what) except -1:
    if not main_loop.bql_locked():
        raise RuntimeError(f'{what} needs the BQL, held by the QEMU main '
                           f'loop thread')
    return 0


cdef int _check_machine(str what) except -1:
    _check_bql(what)
    if not qdev.phase_check(qdev.PHASE_MACHINE_CREATED):
        raise RuntimeError(f'{what} needs a created machine; none exists '
                           f'in this process')
    return 0


# --- Handles --------------------------------------------------------------

cdef class ClassHandle:
    """A QOM ObjectClass.  Classes live as long as the process."""
    cdef qom.ObjectClass *_cls

    def __init__(self):
        raise TypeError('ClassHandle comes from object_class_by_name() or '
                        'object_get_class()')

    def __repr__(self):
        if self._cls == NULL:
            return '<ClassHandle empty>'
        return f'<ClassHandle {qom.object_class_get_name(self._cls).decode()}>'


cdef qom.ObjectClass *_get_cls(ClassHandle h) except NULL:
    # ClassHandle.__new__() bypasses __init__ and leaves no class
    if h._cls == NULL:
        raise ValueError('the ClassHandle holds no class')
    return h._cls


cdef ClassHandle _class_handle(qom.ObjectClass *cls):
    cdef ClassHandle h = ClassHandle.__new__(ClassHandle)
    h._cls = cls
    return h


cdef class ObjectHandle:
    """
    One QOM reference held by Python (see the module docstring).
    object_unref() releases it; a released handle raises ValueError.
    """
    cdef qom.Object *_obj

    def __init__(self):
        raise TypeError('ObjectHandle comes from object_new(), qdev_new() '
                        'or another call of this module')

    def __dealloc__(self):
        # A safety net, not the contract: release with object_unref().
        if self._obj != NULL and _class_ok(qom.object_get_class(self._obj)):
            qom.object_unref(self._obj)
        self._obj = NULL

    @property
    def released(self):
        """Whether the handle's reference was dropped."""
        return self._obj == NULL

    def __repr__(self):
        if self._obj == NULL:
            return '<ObjectHandle released>'
        return (f'<ObjectHandle '
                f'{qom.object_get_typename(self._obj).decode()}>')


cdef ObjectHandle _adopt(qom.Object *obj):
    """Wrap obj, taking over one reference that the caller holds."""
    cdef ObjectHandle h
    try:
        h = ObjectHandle.__new__(ObjectHandle)
    except BaseException:
        qom.object_unref(obj)
        raise
    h._obj = obj
    return h


cdef ObjectHandle _acquire(void *obj):
    """Wrap a pointer QEMU only lends: the handle takes its own reference."""
    cdef ObjectHandle h = ObjectHandle.__new__(ObjectHandle)
    h._obj = qom.object_ref(obj)
    return h


cdef qom.Object *_get(ObjectHandle h) except NULL:
    if h._obj == NULL:
        raise ValueError('the handle holds no object (released by '
                         'object_unref(), or never set)')
    return h._obj


cdef qom.Object *_use(ObjectHandle h) except NULL:
    """_get(h), if the BQL rules allow h's object to be used here."""
    cdef qom.Object *obj = _get(h)
    _check_class(qom.object_get_class(obj))
    return obj


cdef qom.Object *_get_typed(ObjectHandle h, const char *typename,
                            str what) except NULL:
    cdef qom.Object *obj = _get(h)
    if qom.object_dynamic_cast(obj, typename) == NULL:
        raise TypeError(f'{what} must be a {typename.decode()}, not '
                        f'{qom.object_get_typename(obj).decode()}')
    return obj


cdef int _check_canonical_path(qom.Object *obj, str what) except -1:
    """
    object_property_set_link() passes the target's canonical path and
    clears the link, without an error, when there is none (an object
    not in the QOM tree): refuse such a target instead.
    """
    cdef char *path = qom.object_get_canonical_path(obj)
    if path == NULL:
        raise ValueError(f'{what} ({qom.object_get_typename(obj).decode()}) '
                         f'is not in the QOM tree: it has no canonical path')
    g_free(path)
    return 0


cdef qom.ObjectClass *_get_class(str typename) except NULL:
    """The class of typename, or KeyError."""
    cdef qom.ObjectClass *cls = qom.object_class_by_name(typename.encode())
    if cls == NULL:
        raise KeyError(f'no QOM type {typename!r}')
    return cls


cdef qom.ObjectClass *_get_instantiable(str typename,
                                        const char *parent) except NULL:
    """The class of typename if object_new() may create it, or raise."""
    cdef qom.ObjectClass *cls = _get_class(typename)
    if qom.object_class_is_abstract(cls):
        raise TypeError(f'QOM type {typename!r} is abstract')
    if parent != NULL and qom.object_class_dynamic_cast(cls, parent) == NULL:
        raise TypeError(f'QOM type {typename!r} is not a {parent.decode()}')
    return cls


# --- QOM types and objects ------------------------------------------------

def object_class_by_name(str typename):
    """The class of typename, or None if no such type is registered."""
    cdef qom.ObjectClass *cls = qom.object_class_by_name(typename.encode())
    return None if cls == NULL else _class_handle(cls)


def object_class_get_name(ClassHandle cls not None):
    return qom.object_class_get_name(_get_cls(cls)).decode()


def object_class_is_abstract(ClassHandle cls not None):
    return qom.object_class_is_abstract(_get_cls(cls))


def object_class_dynamic_cast(ClassHandle cls not None, str typename):
    """cls if it is or implements typename, else None."""
    cdef qom.ObjectClass *c = qom.object_class_dynamic_cast(
        _get_cls(cls), typename.encode())
    return None if c == NULL else _class_handle(c)


def object_get_class(ObjectHandle obj not None):
    return _class_handle(qom.object_get_class(_get(obj)))


def object_get_typename(ObjectHandle obj not None):
    return qom.object_get_typename(_get(obj)).decode()


def object_new(str typename):
    """
    Create an object of the non-abstract type typename.  The returned
    handle owns the creation reference.  The type's instance_init runs.
    """
    cdef qom.ObjectClass *cls = _get_instantiable(typename, NULL)
    _check_class(cls)
    return _adopt(qom.object_new_with_class(cls))


def object_ref(ObjectHandle obj not None):
    """A new handle that owns a new reference to obj's object."""
    return _acquire(_use(obj))


def object_unref(ObjectHandle obj not None):
    """
    Drop obj's reference and invalidate obj.  The object is finalized
    if this was its last reference.
    """
    cdef qom.Object *o = _use(obj)
    obj._obj = NULL
    qom.object_unref(o)


def _refcount(ObjectHandle obj not None):
    """The object's QOM reference count, for tests."""
    return _get(obj).ref


def object_property_get_str(ObjectHandle obj not None, str name):
    cdef qom.Error *err = NULL
    cdef char *value = qom.object_property_get_str(_use(obj), name.encode(),
                                                   &err)
    if err != NULL:
        _raise_error(err)
    if value == NULL:
        return None
    try:
        return value.decode()
    finally:
        g_free(value)


def object_property_get_bool(ObjectHandle obj not None, str name):
    cdef qom.Error *err = NULL
    cdef bint value = qom.object_property_get_bool(_use(obj), name.encode(),
                                                   &err)
    if err != NULL:
        _raise_error(err)
    return value


def object_property_get_int(ObjectHandle obj not None, str name):
    cdef qom.Error *err = NULL
    cdef int64_t value = qom.object_property_get_int(_use(obj),
                                                     name.encode(), &err)
    if err != NULL:
        _raise_error(err)
    return value


def object_property_get_uint(ObjectHandle obj not None, str name):
    cdef qom.Error *err = NULL
    cdef uint64_t value = qom.object_property_get_uint(_use(obj),
                                                       name.encode(), &err)
    if err != NULL:
        _raise_error(err)
    return value


def object_property_set_link(ObjectHandle obj not None, str name,
                             ObjectHandle target):
    """Set the link property name of obj to target (None clears it)."""
    cdef qom.Object *o = _use(obj)
    cdef qom.Object *t = NULL if target is None else _use(target)
    cdef qom.Error *err = NULL
    if t != NULL:
        _check_canonical_path(t, 'target')
    if not qom.object_property_set_link(o, name.encode(), t, &err):
        _raise_error(err)


# --- qdev and sysbus construction (the L3 surface) ------------------------

cdef qdev.DeviceState *_get_device(ObjectHandle dev) except NULL:
    return <qdev.DeviceState *>_get_typed(dev, TYPE_DEVICE, 'dev')


cdef sysbus.SysBusDevice *_get_sysbus(ObjectHandle dev) except NULL:
    return <sysbus.SysBusDevice *>_get_typed(dev, TYPE_SYS_BUS_DEVICE, 'dev')


cdef qdev.NamedClockList *_find_clock(qdev.DeviceState *dev,
                                      const char *name):
    """qdev-clock.c qdev_get_clocklist() without its abort path."""
    cdef qdev.NamedClockList *ncl = dev.clocks.lh_first
    while ncl != NULL:
        if strcmp(name, ncl.name) == 0:
            return ncl
        ncl = ncl.node.le_next
    return NULL


def qdev_new(str typename):
    """
    Create a device of the non-abstract device type typename (not
    realized).  The returned handle owns the creation reference.
    """
    _check_bql('qdev_new()')
    _get_instantiable(typename, TYPE_DEVICE)
    return _adopt(<qom.Object *>qdev.qdev_new(typename.encode()))


# The qdev_prop_set_*() helpers of hw/core/qdev-properties.c pass
# error_abort; these make the same QOM property calls with an Error.

cdef int _prop_set_int(ObjectHandle dev, str name, int64_t value) except -1:
    _check_bql('qdev_prop_set_*()')
    cdef qom.Object *o = <qom.Object *>_get_device(dev)
    cdef qom.Error *err = NULL
    if not qom.object_property_set_int(o, name.encode(), value, &err):
        _raise_error(err)
    return 0


def qdev_prop_set_bit(ObjectHandle dev not None, str name, bint value):
    _check_bql('qdev_prop_set_bit()')
    cdef qom.Object *o = <qom.Object *>_get_device(dev)
    cdef qom.Error *err = NULL
    if not qom.object_property_set_bool(o, name.encode(), value, &err):
        _raise_error(err)


def qdev_prop_set_uint8(ObjectHandle dev not None, str name, uint8_t value):
    _prop_set_int(dev, name, value)


def qdev_prop_set_uint16(ObjectHandle dev not None, str name,
                         uint16_t value):
    _prop_set_int(dev, name, value)


def qdev_prop_set_uint32(ObjectHandle dev not None, str name,
                         uint32_t value):
    _prop_set_int(dev, name, value)


def qdev_prop_set_int32(ObjectHandle dev not None, str name, int32_t value):
    _prop_set_int(dev, name, value)


def qdev_prop_set_uint64(ObjectHandle dev not None, str name,
                         uint64_t value):
    # as qdev_prop_set_uint64(): object_property_set_int() of the value
    _prop_set_int(dev, name, <int64_t>value)


def qdev_prop_set_string(ObjectHandle dev not None, str name, str value):
    _check_bql('qdev_prop_set_string()')
    cdef qom.Object *o = <qom.Object *>_get_device(dev)
    cdef qom.Error *err = NULL
    if not qom.object_property_set_str(o, name.encode(), value.encode(),
                                       &err):
        _raise_error(err)


def sysbus_get_default():
    """A new reference to the main system bus."""
    _check_machine('sysbus_get_default()')
    return _acquire(qdev.sysbus_get_default())


def qdev_realize(ObjectHandle dev not None, ObjectHandle bus=None):
    """
    Realize dev, plugged into bus if dev's class has a bus type (for a
    sysbus device: sysbus_get_default()).  The handle keeps its
    reference; release it with object_unref() as after qdev_realize()
    in C.
    """
    _check_machine('qdev_realize()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef qdev.DeviceClass *dc = qdev.DEVICE_GET_CLASS(d)
    cdef qdev.BusState *b = NULL
    cdef qom.Error *err = NULL
    if d.realized or d.parent_bus != NULL:
        raise ValueError('dev is already realized or plugged')
    if dc.bus_type == NULL:
        if bus is not None:
            raise ValueError(f'{object_get_typename(dev)} has no bus type')
    else:
        if bus is None:
            raise ValueError(f'{object_get_typename(dev)} needs a '
                             f'{dc.bus_type.decode()} bus')
        b = <qdev.BusState *>_get_typed(bus, dc.bus_type, 'bus')
    if not qdev.qdev_realize(d, b, <qdev.Error **>&err):
        _raise_error(err)


def qdev_unrealize(ObjectHandle dev not None):
    """
    Unrealize dev.  The C function passes error_abort to the "realized"
    property; unrealizing has no error path in QEMU today, so the call
    is made as in C (see the module docstring).
    """
    _check_machine('qdev_unrealize()')
    qdev.qdev_unrealize(_get_device(dev))


def qdev_get_gpio_in(ObjectHandle dev not None, int n):
    """A new reference to dev's unnamed input GPIO line n."""
    return _gpio_in(dev, None, n)


def qdev_get_gpio_in_named(ObjectHandle dev not None, str name, int n):
    """A new reference to dev's input GPIO line n of the list name."""
    return _gpio_in(dev, name, n)


cdef ObjectHandle _gpio_in(ObjectHandle dev, str name, int n):
    _check_bql('qdev_get_gpio_in[_named]()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef bytes bname
    cdef const char *cname = NULL
    cdef qdev.NamedGPIOList *ngl = d.gpios.lh_first
    if name is not None:
        bname = name.encode()
        cname = bname
    # The walk of hw/core/gpio.c qdev_get_named_gpio_list(), which adds
    # an empty list for an unknown name, and the assertion of
    # qdev_get_gpio_in_named() on n.
    while ngl != NULL:
        if ((cname == NULL and ngl.name == NULL) or
                (cname != NULL and ngl.name != NULL and
                 strcmp(cname, ngl.name) == 0)):
            break
        ngl = ngl.node.le_next
    if ngl == NULL or n < 0 or n >= ngl.num_in:
        raise IndexError(f'{object_get_typename(dev)} has no input GPIO '
                         f'{name or "(unnamed)"}[{n}]')
    return _acquire(qdev.qdev_get_gpio_in_named(d, cname, n))


def sysbus_connect_irq(ObjectHandle dev not None, int n, ObjectHandle irq):
    """Connect dev's sysbus IRQ output n to irq (None disconnects)."""
    _check_bql('sysbus_connect_irq()')
    cdef sysbus.SysBusDevice *s = _get_sysbus(dev)
    cdef qom.Object *i = NULL
    if n < 0 or not sysbus.sysbus_has_irq(s, n):
        raise IndexError(f'{object_get_typename(dev)} has no sysbus IRQ {n}')
    if irq is not None:
        i = _get_typed(irq, TYPE_IRQ, 'irq')
        if i.parent == NULL:
            # qdev_connect_gpio_out_named() then parents it under the
            # machine's /unattached container
            _check_machine('sysbus_connect_irq() of an IRQ without parent')
        else:
            _check_canonical_path(i, 'irq')
    sysbus.sysbus_connect_irq(s, n, <sysbus.qemu_irq>i)


def sysbus_mmio_map(ObjectHandle dev not None, int n, uint64_t addr):
    """Map dev's MMIO region n at addr in the system memory."""
    _check_machine('sysbus_mmio_map()')
    cdef sysbus.SysBusDevice *s = _get_sysbus(dev)
    if n < 0 or not sysbus.sysbus_has_mmio(s, n):
        raise IndexError(f'{object_get_typename(dev)} has no MMIO region {n}')
    if address_spaces.get_system_memory() == NULL:
        raise RuntimeError('sysbus_mmio_map() needs the system memory')
    sysbus.sysbus_mmio_map(s, n, addr)


def qdev_get_clock_out(ObjectHandle dev not None, str name):
    """A new reference to dev's output clock name."""
    _check_bql('qdev_get_clock_out()')
    cdef qdev.NamedClockList *ncl = _find_clock(_get_device(dev),
                                                name.encode())
    if ncl == NULL or not ncl.output:
        raise KeyError(f'{object_get_typename(dev)} has no output clock '
                       f'{name!r}')
    return _acquire(ncl.clock)


def qdev_connect_clock_in(ObjectHandle dev not None, str name,
                          ObjectHandle source not None):
    """Connect dev's input clock name to source, before realize."""
    _check_bql('qdev_connect_clock_in()')
    cdef qdev.DeviceState *d = _get_device(dev)
    cdef qom.Object *src = _get_typed(source, TYPE_CLOCK, 'source')
    cdef bytes bname = name.encode()
    cdef qdev.NamedClockList *ncl = _find_clock(d, bname)
    if ncl == NULL or ncl.output:
        raise KeyError(f'{object_get_typename(dev)} has no input clock '
                       f'{name!r}')
    if d.realized:
        raise ValueError(f'{object_get_typename(dev)} is realized')
    if clock.clock_has_source(<clock.Clock *>ncl.clock):
        raise ValueError(f'input clock {name!r} is already connected')
    qdev_clock.qdev_connect_clock_in(<qdev_clock.DeviceState *>d, bname,
                                     <qdev_clock.Clock *>src)


def create_unimplemented_device(str name, uint64_t base, uint64_t size):
    """
    Create, realize and map an unimplemented-device at base, priority
    -1000, as create_unimplemented_device() in hw/misc/unimp.h, whose
    errors are fatal; here they raise QEMUError.
    """
    _check_machine('create_unimplemented_device()')
    cdef qom.Error *err = NULL
    cdef qdev.DeviceState *d = qdev.qdev_new(unimp.TYPE_UNIMPLEMENTED_DEVICE)
    cdef qom.Object *o = <qom.Object *>d
    if (not qom.object_property_set_str(o, b'name', name.encode(), &err) or
            not qom.object_property_set_int(o, b'size', <int64_t>size,
                                            &err)):
        qom.object_unref(o)
        _raise_error(err)
    # drops the creation reference on success and on failure
    if not sysbus.sysbus_realize_and_unref(<sysbus.SysBusDevice *>d,
                                           <sysbus.Error **>&err):
        _raise_error(err)
    sysbus.sysbus_mmio_map_overlap(<sysbus.SysBusDevice *>d, 0, base, -1000)
