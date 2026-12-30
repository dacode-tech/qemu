# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.peripheral: the Python side of a Python peripheral (U27, U28,
U217, U300, U386, U393).

The descriptors and error classes of a peripheral implemented in Python
and hosted by the fork's generic ``pyqemu-peripheral`` sysbus device
(.agents/knowledge/patterns/python-peripheral-api.md sections 3, 6 and
7); `pyqemu.board` re-exports them and `Machine.add_peripheral` binds an
instance.  Pure Python: importing this module imports no extension.

A `Peripheral` subclass declares its MMIO regions as `MMIORegion`
descriptors in ``REGIONS`` and implements ``read``/``write``; every
guest access to a region calls one of them with the region index, the
region-relative offset, the access size in bytes and the access's
`Attrs`.  A read returns an int (masked to the size); a write returns
nothing.  A bus error is signalled by raising a `PeripheralAccessError`
(``PeripheralBusError``, ``PeripheralDecodeError``,
``PeripheralAccessDenied``), whose ``result`` is a MemTxResult bit set:
the extension keeps 1..7 and turns 0 or anything else into
``MEMTX_ERROR``.  Any other exception, and a read that does not return
an int, is ``MEMTX_ERROR`` too; no exception reaches QEMU.

Callbacks run with QEMU's BQL and the GIL held, on the thread that made
the access (a vCPU thread or the thread that built the machine): they
must be short, touch only the peripheral's own state and pure Python
helpers, and never call QEMU or the `pyqemu.board` wrappers: inside a
callback every `Machine`, `Device`, `Memory`, `Region`, `Clock` or `Bus`
call that would reach QEMU raises RuntimeError before it does (U29), and
the callback's exception then follows the rules above and below.  QEMU
itself refuses a second access to the same device from inside one of
its callbacks (MEMTX_ACCESS_ERROR, the memory core's re-entrancy
guard), and an access from a thread without the BQL
(MEMTX_ACCESS_ERROR), without calling Python.

The lifecycle (U28), with the same threading and no-QEMU rules:

- ``realize()`` is called once, when the device is realized (inside
  `Machine.add_peripheral`), after its regions exist and before any
  access.  If it raises, the device's realize fails (a `RealizeError`,
  and inside the construction hook a construction failure, D26) and
  ``unrealize()`` is *not* called: ``realize()`` must leave the
  instance as it found it (or unusable) when it raises.
- ``reset(kind)`` is called on every reset of the realized device (the
  machine's, `Device.reset`), with a `ResetType`; it restores the
  model's reset values.  It is a required override.  An exception is
  written to stderr and dropped: the reset goes on.
- ``unrealize()`` is called once if ``realize()`` succeeded: when the
  device is destroyed (`Device.destroy`), or at `Machine.close`, which
  retires every peripheral before ``qemu_cleanup()`` (QEMU itself never
  unrealizes devices at exit).  Accesses no longer reach the instance
  afterwards; an exception is written to stderr and dropped.  Then the
  device drops its reference to the instance.

The device is not migratable: savevm and migration of a machine with a
Python peripheral fail (no Python state is serialized).  ``accepts``
(valid.accepts) is deferred: it can be reached without the BQL (U225).

IRQ outputs and link ports (U217, D44, amending U230 option B):

- ``IRQ_OUTPUTS = n`` gives the device n sysbus IRQ outputs
  (``Device.irq_out[0..n-1]``, at most `MAX_IRQ_OUTPUTS`), all low at
  first.  A callback (or a link callback below) sets a line with
  ``self.handle.set_irq(i, level)``: that only changes a pure-Python
  level; when the callback returns, the extension commits the lines
  that changed with QEMU's ``qemu_set_irq()``, under the BQL, so Python
  itself never calls QEMU.  ``reset()`` runs in the hold phase of the
  reset, where driving outputs is allowed (docs/devel/reset.rst): a
  model sets its lines' reset levels there.  The exit phase of the reset
  drives every output again at its committed level (U388), so an input
  that forgot its level in its own reset (a GIC) sees a level held
  across the reset.  That calls ``qemu_set_irq()`` on every output at
  every reset, low lines included: a level receiver (GIC, NVIC,
  pyqemu-attrs-gate, a Python peripheral's GPIO input) ignores the
  repeat, but a C receiver that counts calls or treats a high call as
  an event sees one more.  A level set outside a callback (in
  ``build`` after ``add_peripheral`` returned, or from another thread)
  and a level set in ``realize()`` are committed after the device's
  next callback returns; inside ``build`` that is the machine-ready
  reset, whose ``reset()`` may set the line again first.  So a level a
  model wants at start is set by ``reset()``, after ``build`` connected
  the outputs.
- ``LINK_PORTS`` declares the ports the peripheral exports on the D6
  link of a spawned machine (`LinkPort`, like ``REGIONS``; checked in
  Python before QEMU is called).  Inside a child spawned with
  ``Machine.spawn(..., link=, peer_id=)`` each port appears on the link
  as ``<device name>.<port name>`` (``Machine.add_peripheral`` needs
  ``name=`` then).  An ``mmio`` port with direction ``in`` (or
  ``inout``) serves link MMIO requests on one of the regions: the
  link thread takes the BQL and dispatches the access to the region,
  so it reaches ``read``/``write`` exactly as a guest access does, with
  the port's ``attrs`` template (D72) or unspecified attributes.  An
  ``irq`` or ``gpio`` port with direction ``in`` (or ``inout``) calls
  ``link_event(port, line, level, vtime_ns, applied_ns)`` for each level
  event it receives, under the BQL, as a callback: ``vtime_ns`` is the
  sender's stamp, ``applied_ns`` this machine's virtual time at which
  the event is applied, read by the extension under the BQL just
  before the call (U301, D46).  Events are applied on receipt:
  ``applied_ns - vtime_ns`` is how late (positive) or early (negative)
  the event is; only late events are counted (the link's
  ``events_late`` and ``max_lateness_ns``).  The other directions are
  initiated through the handle: ``self.handle.set_level(port, line,
  level)`` queues a level event (inside a callback it is stamped, when
  the callback returns, with the virtual time the extension reads under
  the BQL; outside one with the link's clock at the call),
  ``self.handle.mmio_read``/``mmio_write`` queue an initiator
  request whose result comes back as a callback (``done(value,
  error)``).  Nothing is sent from the callback itself: a link service
  thread of the child sends the queue, so a callback never waits for
  I/O.  The queue holds at most `PORT_QUEUE_MAX` operations; past that,
  and without a link (a local machine, or a spawn without ``link=``),
  operations are dropped and counted (``handle.stats``).
- Sync semantics across the link (D71): **event-mirrored state is the
  default**.  A doorbell, an IPCC- or EXTI-like flag keeps its state in
  each instance and mirrors changes as level events (stamped, applied on
  receipt) and asynchronous requests, so no guest access ever waits for
  the link.  A device with one owner whose state must not be mirrored
  (an HSEM-like semaphore, where the access itself takes the lock) is
  marked explicitly instead: an ``out`` mmio `LinkPort` with
  ``sync=True`` and a ``region`` makes that region a synchronous
  blocking proxy of the owner's served (``in``) port.  The accessing
  thread (a vCPU) releases the BQL and waits on a condition until the
  child's link thread (``link-<id>-sync-<n>``) has the answer, so the
  access completes before the guest's next instruction, under icount
  lockstep too (the vCPU does not reach its park while it waits; the
  owner serves on its reader thread whatever its own state).  A region
  is either served/local or proxied, never both; the owner is the one
  peer whose ``in`` port the proxy port is connected to.  Without a
  link, after the link stopped, or past the port's ``deadline_ms`` an
  access fails with a bus error; see `LinkPort`.
- ``GPIO_INPUTS = n`` (U300, D44) gives the device n unnamed qdev GPIO
  inputs (``Device.gpio_in(0..n-1)``, at most `MAX_GPIO_INPUTS`), all
  low at first, which a C device's IRQ/GPIO output (or another
  peripheral's ``irq_out``) is connected to.  Each change of an input's
  level (an edge: a repeated level is dropped) calls
  ``gpio_input(line, level)`` as a callback, under the BQL, inside the
  driver's ``qemu_set_irq()``; ``self.handle.input_level(line)`` is the
  level last seen.  A level event the callback queues with
  ``self.handle.set_level`` is stamped with the virtual time of the edge
  (the commit after the callback reads it), so forwarding an input to
  an ``out`` gpio/irq link port is ``self.handle.set_level(port, line,
  level)`` in ``gpio_input``.  The IRQ levels it sets are committed when
  it returns, as for any callback; a peripheral's own output connected
  to its own input re-enters it from that commit (a model that inverts
  such a loop never settles, like a combinational loop).  Before the
  realize and once the device was retired (destroyed, the machine
  closing) no edge reaches the instance.

Virtual time (U373): before every callback (``read``, ``write``,
``reset``, ``gpio_input``, ``link_event`` and the link ``done``
callbacks) the extension reads QEMU_CLOCK_VIRTUAL under the BQL it holds
and stores it, in ns, where ``self.handle.vtime_ns`` returns it, so a
model that keeps time (an RTC, a timer read on access) follows the
emulated timeline (D5) without calling QEMU itself (D44): under icount
and lockstep it is the instruction-count time, so it is deterministic.
The value is the one read for the current callback; outside a callback
it is the last callback's (0 before the first).  It does not advance
while the VM is stopped and is not reset by a machine reset.

Timer (U386): each peripheral has one one-shot timer on
QEMU_CLOCK_VIRTUAL, so a model can raise a flag or an IRQ when an
instant of the emulated timeline passes without waiting for a guest
access.  ``self.handle.timer_mod_ns(deadline_ns)`` arms (or moves) it
to an absolute virtual time in ns (``handle.vtime_ns`` plus a delay;
a time already past expires at once), ``self.handle.timer_cancel()``
cancels it, ``self.handle.timer_deadline_ns`` is the deadline last
requested (None: not armed).  As IRQ levels, the request only changes
pure-Python state: the extension commits it, under the BQL, when the
current callback returns (one made outside a callback, after the next
callback of the device), so Python never calls QEMU (D44).  When the
deadline passes, the extension calls ``timer_expired()`` as a callback
(BQL and GIL held, ``vtime_ns`` set, the IRQ levels it sets and a timer
it re-arms committed when it returns); it never runs nested, nor while
the VM is stopped (virtual time stands still), nor before the realize
or after the retirement.  Every reset of the device cancels the timer
before ``reset()`` runs: a model that keeps running over a reset (a
backup-domain RTC) arms it again there.  The one exception (U392) is
the machine-ready reset, the machine's first reset once ``build``
returned: a timer armed or requested before it (in ``realize()``, in
``build`` after ``add_peripheral``, or by a callback during ``build``)
survives it and expires at its deadline; ``reset()`` sees it in
``handle.timer_deadline_ns`` and may still cancel it
(``timer_cancel()``) or move it (``timer_mod_ns()``), and the request
is committed when ``reset()`` returns.  A ``Device.reset`` inside
``build`` (before that reset) and every later reset cancel it as above.
A peripheral that never arms it is unchanged.  The timer is in the
extension's device and goes with it: nothing to release.

Clocks (U393): ``CLOCK_INPUTS`` and ``CLOCK_OUTPUTS`` (tuples of
names, like ``REGIONS``' names; at most `MAX_CLOCKS` each, unique among
the clocks and the region names) give the device qdev clock inputs and
outputs (docs/devel/clocks.rst), ``Device.clock_in(name)`` and
``Device.clock_out(name)``, the same clock tree a C device uses: a
Python peripheral distributes a frequency and enable to another
peripheral (or a C device) and consumes one from it, wired by the
machine (``Machine.add_peripheral(clocks=)``, an IR ``clock_in``
`ClockRef`), never by one model reading another's state.  A clock
carries one value, its frequency in Hz; 0 is a stopped (gated) clock.
An output starts stopped; ``self.handle.set_clock(name, hz)`` requests
a frequency, which, as an IRQ level, only changes pure-Python state:
the extension commits it under the BQL when the current callback
returns (QEMU's ``clock_update_hz``, which propagates a change to every
connected input; not before the realize: a request made in
``realize()`` is committed after the machine-ready reset).
``self.handle.clock_hz(name)`` is an input's current frequency (or an
output's last request): the extension refreshes the inputs before
``realize()`` and every ``reset()``, and on each change it records the
new value and calls ``clock_changed(name, hz)`` as a callback (BQL and
GIL held, ``vtime_ns`` set, the IRQ levels, timer and clocks it sets
committed when it returns), inside the propagation of the source's
change: an RCC-like model's write callback reaches a consumer's
``clock_changed`` from its commit, so the consumer re-derives its rates
and re-arms its timer before the guest's next instruction.  Clock
values are whole Hz (QEMU's ``clock_update_hz``/``clock_get_hz``; a
whole-Hz rate round-trips exactly, a fractional rate is truncated by
its producer).  Clocks are not reset by a device reset (QEMU's clock
rule): a model sets its outputs' reset values in ``reset()``.

The handle (``self.handle``, a `PeripheralHandle`) is bound by
``Machine.add_peripheral`` and cleared when the device releases its
binding; it is None before and after.  One instance has at most one
live binding: a second ``add_peripheral`` of it is refused while the
first device holds it.  The handle's methods are pure Python, call no
QEMU function and may be called from any callback.
"""

import enum
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Union

__all__ = ('MEMTX_OK', 'MEMTX_ERROR', 'MEMTX_DECODE_ERROR',
           'MEMTX_ACCESS_ERROR', 'MAX_REGIONS', 'MAX_IRQ_OUTPUTS',
           'MAX_GPIO_INPUTS', 'MAX_CLOCKS',
           'MAX_LINK_PORTS', 'MAX_SYNC_DEADLINE_MS', 'PORT_QUEUE_MAX',
           'AccessSize', 'Attrs',
           'Endian', 'LinkPort', 'MMIORegion', 'Peripheral',
           'PeripheralAccessDenied', 'PeripheralAccessError',
           'PeripheralBusError',
           'PeripheralDecodeError', 'PeripheralHandle', 'ResetType')

# include/exec/memattrs.h
MEMTX_OK = 0
MEMTX_ERROR = 1 << 0
MEMTX_DECODE_ERROR = 1 << 1
MEMTX_ACCESS_ERROR = 1 << 2
# QDEV_MAX_MMIO (include/hw/core/sysbus.h): sysbus_init_mmio() asserts it
MAX_REGIONS = 32
# PYQEMU_PERIPHERAL_MAX_IRQS (pyqemu-peripheral.h): a pyqemu limit
MAX_IRQ_OUTPUTS = 64
# PYQEMU_PERIPHERAL_MAX_GPIO_INPUTS (pyqemu-peripheral.h): a pyqemu limit
MAX_GPIO_INPUTS = 64
# PYQEMU_PERIPHERAL_MAX_CLOCKS (pyqemu-peripheral.h): inputs, and outputs
MAX_CLOCKS = 32
# QEMU's clock_update_hz() takes an unsigned (32-bit) frequency
_MAX_HZ = 0xffff_ffff
# the link ports of one peripheral (a pyqemu limit)
MAX_LINK_PORTS = 64
# the operations a child's link port service queues (a pyqemu limit)
PORT_QUEUE_MAX = 1024
# the longest deadline of a synchronous proxy access, in ms: the
# coordinator's default cap on a relayed request's deadline
# (pyqemu.link.coordinator.DEFAULT_MAX_DEADLINE_MS), which also bounds
# how long a waiting vCPU delays RCU grace periods
MAX_SYNC_DEADLINE_MS = 60000
# the wire's PortDecl.width is a uint32
_MAX_WIDTH = (1 << 32) - 1
_LINK_KINDS = ('mmio', 'irq', 'gpio')
_LINK_DIRS = ('in', 'out', 'inout')

_NAME = re.compile(r'[A-Za-z0-9_.-]+$')
_ACCESS_SIZES = (1, 2, 4, 8)
_UINT64 = (1 << 64) - 1
_INT64_MAX = (1 << 63) - 1


class PeripheralAccessError(Exception):
    """
    Raised by a peripheral's read/write to fail the access: ``result``
    is the MemTxResult (a nonzero bit set of the MEMTX_* values).  The
    class default is ``MEMTX_ERROR``; ``result=`` overrides it.
    """

    result: Any = MEMTX_ERROR

    def __init__(self, *args: Any, result: Any = None):
        super().__init__(*args)
        if result is not None:
            self.result = result


class PeripheralBusError(PeripheralAccessError):
    """The device returned an error (MEMTX_ERROR)."""

    result = MEMTX_ERROR


class PeripheralDecodeError(PeripheralAccessError):
    """Nothing at that offset (MEMTX_DECODE_ERROR)."""

    result = MEMTX_DECODE_ERROR


class PeripheralAccessDenied(PeripheralAccessError):
    """The access is not allowed (MEMTX_ACCESS_ERROR)."""

    result = MEMTX_ACCESS_ERROR


class Endian(enum.Enum):
    """
    A region's endianness (enum device_endian).  ``NATIVE`` is QEMU's
    legacy DEVICE_NATIVE_ENDIAN, which some targets opt out of: it is
    refused; name ``LITTLE`` or ``BIG``.
    """

    NATIVE = 0
    BIG = 1
    LITTLE = 2


class ResetType(enum.Enum):
    """
    The kind of a reset (QEMU's ResetType, docs/devel/reset.rst), the
    argument of `Peripheral.reset`.  A reset type QEMU adds later and
    this enum does not know is passed as ``COLD``.
    """

    COLD = 0
    SNAPSHOT_LOAD = 1
    WAKEUP = 2
    S390_CPU_INITIAL = 3
    S390_CPU_NORMAL = 4


def _check_int(what: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f'{what} must be an int')


@dataclass(frozen=True)
class AccessSize:
    """
    Access sizes in bytes: ``min`` and ``max`` are 1, 2, 4 or 8, min <=
    max; ``unaligned`` allows unaligned accesses.  As ``valid`` they are
    guest-visible (QEMU fails other accesses with MEMTX_DECODE_ERROR);
    as ``impl`` they are what the callbacks see (QEMU splits or rounds
    other accesses).
    """

    min: int = 1
    max: int = 8
    unaligned: bool = False

    def __post_init__(self) -> None:
        for what in ('min', 'max'):
            value = getattr(self, what)
            _check_int(f'AccessSize.{what}', value)
            if value not in _ACCESS_SIZES:
                raise ValueError(f'AccessSize.{what} must be 1, 2, 4 or 8, '
                                 f'not {value}')
        if self.min > self.max:
            raise ValueError(f'AccessSize: min {self.min} > max {self.max}')
        if not isinstance(self.unaligned, bool):
            raise TypeError('AccessSize.unaligned must be a bool')


@dataclass(frozen=True)
class MMIORegion:
    """
    One MMIO region of a peripheral: a name (letters, digits, ``_.-``),
    a size in bytes (non-zero, below 2**64 - 1), the endianness
    (``LITTLE`` by default; ``NATIVE`` is refused) and the ``valid`` and
    ``impl`` access sizes (default 1..8, aligned).  ``impl.unaligned``
    needs ``valid.unaligned``, and a ``BIG`` region needs ``impl.min <=
    valid.min`` (QEMU's rounding of a big-endian access computes a
    negative shift).  ``accepts`` is deferred and must be None.  Where
    the region is mapped is decided when it is mapped
    (``Device.mmio[n].map``), not here.

    QEMU rounds an access smaller than ``impl.min`` up to ``impl.min``
    bytes at the same offset, so a legal guest access can cross the end
    of the region: with ``valid.min=1`` and ``impl.min=4``, a byte
    access to one of the last three bytes of the region does; the
    access then fails with MEMTX_DECODE_ERROR without calling the
    peripheral.  Choose ``impl.min`` accordingly (``valid.min >=
    impl.min``, or ``impl.min=1``) or leave room at the region's end.
    """

    name: str
    size: int
    endian: Endian = Endian.LITTLE
    valid: AccessSize = AccessSize()
    impl: AccessSize = AccessSize()
    accepts: Optional[Any] = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _NAME.match(self.name):
            raise ValueError(f'invalid region name {self.name!r}')
        _check_int('MMIORegion.size', self.size)
        # QEMU reads a size of UINT64_MAX as 2**64
        if not 0 < self.size < _UINT64:
            raise ValueError(f'region {self.name}: size {self.size:#x} is '
                             f'out of range')
        if not isinstance(self.endian, Endian):
            raise TypeError(f'region {self.name}: endian must be an Endian')
        if self.endian is Endian.NATIVE:
            raise ValueError(f'region {self.name}: Endian.NATIVE is the '
                             f'legacy native endianness, which targets may '
                             f'opt out of; use Endian.LITTLE or Endian.BIG')
        for what in ('valid', 'impl'):
            if not isinstance(getattr(self, what), AccessSize):
                raise TypeError(f'region {self.name}: {what} must be an '
                                f'AccessSize')
        if self.impl.unaligned and not self.valid.unaligned:
            raise ValueError(f'region {self.name}: impl.unaligned needs '
                             f'valid.unaligned')
        if self.endian is Endian.BIG and self.impl.min > self.valid.min:
            raise ValueError(f'region {self.name}: a big-endian region '
                             f'needs impl.min <= valid.min')
        if self.accepts is not None:
            raise ValueError(f'region {self.name}: accepts is not supported '
                             f'yet (valid.accepts can be called without '
                             f'the BQL; U225)')


@dataclass(frozen=True)
class Attrs:
    """The MemTxAttrs of an access (include/exec/memattrs.h)."""

    secure: bool = False
    space: int = 0
    user: bool = False
    memory: bool = False
    debug: bool = False
    requester_id: int = 0
    pid: int = 0
    address_type: int = 0
    unspecified: bool = False


# The MemTxAttrs bitfield ranges (include/exec/memattrs.h).  Keep in
# sync with _qemu.pyx's _board_attrs(), which checks the same ranges
# again before the conversion (this module imports no extension)
_ATTRS_INTS = (('space', 3), ('requester_id', 0xffff), ('pid', 0xff),
               ('address_type', 1))
_ATTRS_BOOLS = ('secure', 'user', 'memory', 'debug', 'unspecified')


def _check_attrs_fields(what: str, attrs: 'Attrs') -> None:
    """
    attrs's fields against the MemTxAttrs bitfields: TypeError for a
    field of the wrong type, ValueError for one out of range.
    """
    for field, high in _ATTRS_INTS:
        value = getattr(attrs, field)
        _check_int(f'{what}.{field}', value)
        if not 0 <= value <= high:
            raise ValueError(f'{what}.{field} {value} is out of range '
                             f'[0, {high}]')
    for field in _ATTRS_BOOLS:
        if not isinstance(getattr(attrs, field), bool):
            raise TypeError(f'{what}.{field} must be a bool')


@dataclass(frozen=True)
class LinkPort:
    """
    One link port of a peripheral (U217, D44): a ``name`` (letters,
    digits, ``_.-``; unique in the peripheral), a ``kind`` (``mmio``,
    ``irq`` or ``gpio``), a ``direction`` (``in``: the peripheral is the
    target/sink, ``out``: the initiator/source, ``inout``: both), a
    ``width`` (the number of lines of an ``irq``/``gpio`` port, 1 or
    more; 0 for ``mmio``) and, for an ``mmio`` port that serves requests
    (``in``/``inout``), the ``region`` it serves: an index into
    ``REGIONS`` or a region name (checked against ``REGIONS`` by
    ``Machine.add_peripheral``).  A served request's address is an
    offset in that region.  An ``out`` port, and a line port, has no
    region.  A serving mmio port may additionally carry an ``attrs``
    template and an ``out`` mmio port may be a synchronous proxy.

    ``attrs`` (D72) is the transaction-attribute template of a serving
    ``mmio`` port (``in``/``inout``): an `Attrs` whose fields fit the
    MemTxAttrs bitfields (``space`` 0..3, ``requester_id`` 0..0xffff,
    ``pid`` 0..0xff, ``address_type`` 0..1, the flags bools) and whose
    ``unspecified`` is False.  Every request the port serves is
    dispatched to the region with these attributes, so ``read``/
    ``write`` see e.g. ``attrs.secure`` and ``attrs.requester_id`` as
    configured.  None (the default) keeps the unspecified attributes
    (MEMTXATTRS_UNSPECIFIED: ``Attrs(unspecified=True)``).  The link
    carries no attributes (link.proto is unchanged): the port's
    attributes are the ceiling of what a served request may claim; a
    future wire attribute (capability ``'mem.attrs'/1``, deferred) may
    only narrow them, clamped by the coordinator.  Filtering the
    initiator's accesses by their attributes before they reach its link
    window is the ``pyqemu-attrs-gate`` device's job, not the port's.
    TypeError for attrs that is not an Attrs (or a field of the wrong
    type), ValueError for attrs on a port that does not serve mmio, a
    field out of range or ``unspecified=True``.

    ``sync=True`` (D71) marks an ``out`` mmio port as the synchronous
    blocking proxy of ``region``: every access to that region (by the
    guest, or any other BQL holder) is forwarded on the port and the
    accessing thread waits, with the BQL released, until the peer's
    answer arrives; the peripheral's ``read``/``write`` never see it.
    Use it for a device with one owner whose state must not be mirrored
    (an HSEM-like semaphore, where the lock is taken by the access
    itself); the default for everything else (doorbells, IPCC- or
    EXTI-like flags) is event-mirrored state: level events on
    ``irq``/``gpio`` ports and asynchronous `PeripheralHandle` requests.
    ``deadline_ms`` (sync ports only, 1 to `MAX_SYNC_DEADLINE_MS`; None:
    the link's default, 5000 ms) bounds
    each forwarded access: an access that is not answered in time, or
    once the link is down or the machine stops, fails with a bus error
    (MEMTX_ERROR); one made from a thread that may not wait (inside a
    peripheral callback, or holding the GIL, as the machine's own thread
    does in ``build`` or with ``Machine.memory``) fails at once with
    MEMTX_ACCESS_ERROR.
    """

    name: str
    kind: str
    direction: str
    width: int = 0
    region: Optional[Union[int, str]] = None
    attrs: Optional[Attrs] = None
    sync: bool = False
    deadline_ms: Optional[int] = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _NAME.match(self.name):
            raise ValueError(f'invalid link port name {self.name!r}')
        if self.kind not in _LINK_KINDS:
            raise ValueError(f'link port {self.name}: kind {self.kind!r} is '
                             f'not one of {", ".join(_LINK_KINDS)}')
        if self.direction not in _LINK_DIRS:
            raise ValueError(f'link port {self.name}: direction '
                             f'{self.direction!r} is not one of '
                             f'{", ".join(_LINK_DIRS)}')
        _check_int(f'link port {self.name}: width', self.width)
        if not isinstance(self.sync, bool):
            raise TypeError(f'link port {self.name}: sync must be a bool')
        if self.deadline_ms is not None:
            if not self.sync:
                raise ValueError(f'link port {self.name}: deadline_ms goes '
                                 f'with sync=True')
            _check_int(f'link port {self.name}: deadline_ms',
                       self.deadline_ms)
            if not 0 < self.deadline_ms <= MAX_SYNC_DEADLINE_MS:
                raise ValueError(f'link port {self.name}: deadline_ms must '
                                 f'be 1 to {MAX_SYNC_DEADLINE_MS}, not '
                                 f'{self.deadline_ms}')
        if self.sync and (self.kind != 'mmio' or self.direction != 'out'):
            raise ValueError(f'link port {self.name}: only an out mmio port '
                             f'can be a synchronous proxy')
        if self.kind == 'mmio':
            if self.width != 0:
                raise ValueError(f'link port {self.name}: an mmio port has '
                                 f'width 0')
            if self.sync:
                if self.region is None:
                    raise ValueError(f'link port {self.name}: a synchronous '
                                     f'proxy names the region it forwards')
            elif self.direction == 'out':
                if self.region is not None:
                    raise ValueError(f'link port {self.name}: an out mmio '
                                     f'port serves no region')
            elif self.region is None:
                raise ValueError(f'link port {self.name}: an {self.direction}'
                                 f' mmio port names the region it serves')
        else:
            if not 0 < self.width <= _MAX_WIDTH:
                raise ValueError(f'link port {self.name}: a {self.kind} port '
                                 f'has 1 to {_MAX_WIDTH} lines, not '
                                 f'{self.width}')
            if self.region is not None:
                raise ValueError(f'link port {self.name}: a {self.kind} port '
                                 f'serves no region')
        if self.region is not None and (
                isinstance(self.region, bool) or
                not isinstance(self.region, (int, str))):
            raise TypeError(f'link port {self.name}: region must be an index '
                            f'or a region name')
        if self.attrs is not None:
            if not isinstance(self.attrs, Attrs):
                raise TypeError(f'link port {self.name}: attrs must be a '
                                f'pyqemu.peripheral.Attrs or None, not '
                                f'{type(self.attrs).__name__}')
            if self.kind != 'mmio' or not self.serves:
                raise ValueError(f'link port {self.name}: attrs= is the '
                                 f'template of a serving mmio port (in or '
                                 f'inout), not of a {self.direction} '
                                 f'{self.kind} port')
            _check_attrs_fields(f'link port {self.name}: attrs', self.attrs)
            if self.attrs.unspecified:
                raise ValueError(f'link port {self.name}: attrs.unspecified '
                                 f'is the absence of a template; leave '
                                 f'attrs=None instead')

    @property
    def serves(self) -> bool:
        """Whether the port receives (direction in or inout)."""
        return self.direction in ('in', 'inout')

    @property
    def sends(self) -> bool:
        """Whether the port initiates (direction out or inout)."""
        return self.direction in ('out', 'inout')


class PeripheralHandle:
    """
    The handle of a bound peripheral (``Peripheral.handle``, U217): its
    IRQ output levels and its link operations.  Made by
    ``Machine.add_peripheral``; it is the instance's ``handle`` from
    then until the device releases its binding (`Device.destroy`,
    `Machine.close`, a failed ``add_peripheral``), when ``handle``
    becomes None again; one instance has at most one live binding.
    Every method is pure Python, calls no QEMU function and may be
    called from the peripheral's callbacks (with the BQL and the GIL
    held) or any other thread.

    - `set_irq`/`irq`: the pure-Python level of an IRQ output, committed
      to QEMU after the next callback of the device returns.
    - `vtime_ns` (U373): QEMU_CLOCK_VIRTUAL in ns, as the extension read
      it under the BQL just before the current (or last) callback.
    - `input_level`: the level last seen on a GPIO input (U300), set by
      the extension before ``gpio_input`` is called.
    - `set_level`: queue a level event on an ``irq``/``gpio`` link port
      that sends (``out``/``inout``).  Called inside a callback it only
      records the event: when the callback returns, the extension reads
      the virtual clock under the BQL it holds, stamps the events the
      callback recorded with it and hands them to the link service
      (QEMU is read by the wrapper, never by Python; D44).  Called
      outside a callback, the event is stamped with the link's clock at
      once.
    - `mmio_read`/`mmio_write`: queue a request on an ``mmio`` link port
      that sends; ``done(value, error)`` is called back as a callback of
      the peripheral (BQL and GIL held, IRQ levels committed after it)
      with the value read (None for a write) and None, or None and the
      exception (a ``pyqemu.link`` error, e.g. ``BusError``, or
      ``LinkDown``).  Once the device was retired (unrealized, or the
      machine closing), ``done`` is not called.
    - `timer_mod_ns`/`timer_cancel`/`timer_deadline_ns` (U386): arm,
      cancel and read the peripheral's one-shot QEMU_CLOCK_VIRTUAL timer
      (module doc); committed after the current (or next) callback, like
      the IRQ levels.
    - `set_clock`/`clock_hz` (U393): request an output clock's
      frequency (committed after the current, or next, callback) and
      read an input's current frequency or an output's last request.
    - `flush_code` (D70): request the explicit code flush of shared RAM
      at a release point (a link event, a release-from-hold GPIO edge,
      a guest's doorbell write): committed by the extension, under the
      BQL, after the next callback of the device returns, as IRQ levels
      are.  A refused flush is a recorded callback error.
    - `request_system_reset` (qemu:U472, D88): request a guest-initiated
      machine reset, as a hardware reset controller does on a guest
      write; committed by the extension, under the BQL, after the
      current ``read``/``write`` callback returns normally, as
      ``qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET)``: the
      main loop then resets the whole machine (or, with QEMU's
      no-reboot policy, shuts it down).  A request made in any other
      callback (``reset``, ``unrealize``, ``gpio_input``,
      ``timer_expired``, ``clock_changed``, a link callback), in a
      callback that raised, or outside a callback and still pending at
      such a commit, is dropped and counted as a callback error, so a
      ``reset()`` that requests a reset cannot loop.

    The link service queues at most ``PORT_QUEUE_MAX`` operations of a
    child; past that, without a link service, or once it stopped, an
    operation is dropped (``done`` is not called).  ``linked`` says
    whether a link service took the handle; ``stats`` counts
    ``queued``, ``sent``, ``dropped`` and ``failed`` operations under a
    leaf lock (held for an increment only): every operation that was
    not dropped at once ends in exactly one of ``sent``, ``failed`` and
    ``dropped``.  Lines and addresses are checked here (ValueError,
    TypeError, KeyError for an unknown port).
    """

    def __init__(self, name: Optional[str], irqs: int,
                 ports: tuple, gpio_inputs: int = 0,
                 clock_inputs: tuple = (), clock_outputs: tuple = ()):
        self.name = name
        # the lists the extension's binding shares: items set or
        # appended and cleared, never replaced
        self._levels: List[bool] = [False] * irqs
        self._inputs: List[bool] = [False] * gpio_inputs
        self._unstamped: List[tuple] = []
        # D70: (region path, offset, size) code flushes, committed and
        # cleared by the extension after a callback
        self._flushes: List[tuple] = []
        # U373: item 0 set by the extension to QEMU_CLOCK_VIRTUAL (ns)
        # before each callback; never replaced
        self._vclock: List[int] = [0]
        # U472: item 0 set here by request_system_reset(), cleared by
        # the extension when it commits the request; never replaced
        self._reset_req: List[bool] = [False]
        # U386: [pending, deadline]: the extension arms or cancels the
        # timer when pending after a callback; never replaced
        self._timer: List[Any] = [False, None]
        # U393: Hz per clock input (set by the extension) and per output
        # (requested here, committed by the extension); never replaced
        self._clock_in_names = tuple(clock_inputs)
        self._clock_out_names = tuple(clock_outputs)
        self._clock_in: List[int] = [0] * len(self._clock_in_names)
        self._clock_out: List[int] = [0] * len(self._clock_out_names)
        self._ports: Dict[str, LinkPort] = {p.name: p for p in ports}
        self._service: Any = None
        self._lock = threading.Lock()
        self.stats: Dict[str, int] = {'queued': 0, 'sent': 0,
                                      'dropped': 0, 'failed': 0}

    def _count(self, key: str, n: int = 1) -> None:
        with self._lock:
            self.stats[key] += n

    @property
    def vtime_ns(self) -> int:
        """
        QEMU_CLOCK_VIRTUAL in ns, read by the extension under the BQL
        just before the current callback (outside one: the last one's;
        0 before the first).  Pure Python: no QEMU call (D44, U373).
        """
        return self._vclock[0]

    @property
    def timer_deadline_ns(self) -> Optional[int]:
        """
        U386: the absolute QEMU_CLOCK_VIRTUAL deadline of the timer, in
        ns, as last requested (committed or not); None when it is not
        armed (cancelled, expired, or a reset other than the
        machine-ready one cancelled it, U392).
        """
        return self._timer[1]

    def timer_mod_ns(self, deadline_ns: int) -> None:
        """
        U386: arm (or move) the timer to the absolute virtual time
        deadline_ns (an int, 0 <= deadline_ns < 2**63); committed when
        the current (or next) callback of the device returns, then
        ``timer_expired()`` is called once the virtual clock reaches it.
        """
        _check_int('deadline_ns', deadline_ns)
        if not 0 <= deadline_ns <= _INT64_MAX:
            raise ValueError(f'deadline {deadline_ns} is out of range')
        # an unchanged deadline is pending or committed already
        if self._timer[1] != deadline_ns:
            self._timer[1] = deadline_ns
            self._timer[0] = True

    @property
    def clock_inputs(self) -> tuple:
        """U393: the clock input names."""
        return self._clock_in_names

    @property
    def clock_outputs(self) -> tuple:
        """U393: the clock output names."""
        return self._clock_out_names

    def set_clock(self, name: str, hz: int) -> None:
        """
        U393: request hz (an int, 0 <= hz < 2**32; 0: stopped) on the
        clock output name; committed when the current (or next) callback
        returns, and propagated to the connected inputs if it changed.
        KeyError for an unknown output.
        """
        if not isinstance(name, str):
            raise TypeError('the clock name must be a str')
        if name not in self._clock_out_names:
            raise KeyError(f'no clock output {name!r}')
        _check_int('hz', hz)
        if not 0 <= hz <= _MAX_HZ:
            raise ValueError(f'hz {hz} is out of range')
        self._clock_out[self._clock_out_names.index(name)] = hz

    def clock_hz(self, name: str) -> int:
        """
        U393: the current frequency in Hz of the clock input name, as
        the extension last handed it over (0 before), or the last
        request on the clock output name.  KeyError for neither.
        """
        if not isinstance(name, str):
            raise TypeError('the clock name must be a str')
        if name in self._clock_in_names:
            return self._clock_in[self._clock_in_names.index(name)]
        if name in self._clock_out_names:
            return self._clock_out[self._clock_out_names.index(name)]
        raise KeyError(f'no clock {name!r}')

    @property
    def system_reset_pending(self) -> bool:
        """
        U472: whether a `request_system_reset` is waiting for its commit
        (the extension clears it when it hands the request to QEMU).
        """
        return self._reset_req[0]

    def request_system_reset(self) -> None:
        """
        U472 (D88): request a guest-initiated reset of the whole machine,
        as a reset controller does when the guest writes its reset bit.
        Pure Python: it only records the request; when the current
        ``read`` or ``write`` callback returns normally, the extension,
        under the BQL, calls
        ``qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET)`` once
        (two requests before a commit are one).  The commit after any
        other callback, or after one that raised, drops the request and
        records an error (class doc): call it from the access that
        writes the guest's reset bit.  The main loop then
        resets every device, this one included (``reset()`` is called),
        asynchronously: the guest may run on briefly before the reset,
        as after a write to a real reset controller.
        """
        self._reset_req[0] = True

    def timer_cancel(self) -> None:
        """U386: cancel the timer (committed like `timer_mod_ns`)."""
        if self._timer[1] is not None:
            self._timer[1] = None
            self._timer[0] = True

    @property
    def irq_outputs(self) -> int:
        """The number of IRQ outputs."""
        return len(self._levels)

    @property
    def gpio_inputs(self) -> int:
        """The number of GPIO inputs."""
        return len(self._inputs)

    def input_level(self, n: int) -> bool:
        """The level last seen on GPIO input n (False before any edge)."""
        _check_int('the GPIO input', n)
        if not 0 <= n < len(self._inputs):
            raise ValueError(f'GPIO input {n} of {len(self._inputs)}')
        return self._inputs[n]

    @property
    def link_ports(self) -> tuple:
        """The declared link ports."""
        return tuple(self._ports.values())

    @property
    def linked(self) -> bool:
        """Whether a link service serves the ports."""
        return self._service is not None

    def _irq_index(self, n: Any) -> int:
        _check_int('the IRQ output', n)
        if not 0 <= n < len(self._levels):
            raise ValueError(f'IRQ output {n} of {len(self._levels)}')
        return n

    def set_irq(self, n: int, level: Any) -> None:
        """Set the level of IRQ output n (committed after the callback)."""
        self._levels[self._irq_index(n)] = bool(level)

    def irq(self, n: int) -> bool:
        """The level last set on IRQ output n (not necessarily committed)."""
        return self._levels[self._irq_index(n)]

    def _port(self, name: str, kinds: tuple) -> LinkPort:
        if not isinstance(name, str):
            raise TypeError('the port name must be a str')
        port = self._ports.get(name)
        if port is None:
            raise KeyError(f'no link port {name!r}')
        if port.kind not in kinds:
            raise ValueError(f'link port {name} is a {port.kind} port')
        if not port.sends:
            raise ValueError(f'link port {name} does not send (direction '
                             f'{port.direction})')
        return port

    def _post(self, item: tuple) -> bool:
        service = self._service
        if service is None or not service.post(self, item):
            self._count('dropped')
            return False
        self._count('queued')
        return True

    def _stamp(self, vtime_ns: int) -> None:
        """
        The extension, after a callback of the device returned, with the
        BQL held: stamp the events recorded inside callbacks with
        vtime_ns and queue them.
        """
        with self._lock:
            items = list(self._unstamped)
            self._unstamped.clear()
        for port, line, level in items:
            self._post(('level', port, line, level, vtime_ns))

    def flush_code(self, region: Any, offset: int = 0,
                   size: Optional[int] = None) -> None:
        """
        D70: invalidate the translated code of [offset, offset + size)
        of region (a ``pyqemu.board.Region`` of shared RAM or an alias
        window of it; size defaults to the rest) when the current (or
        next) callback of the device returns.  Pure Python: the region's
        path and size are read from the wrapper here (no QEMU call); the
        flush itself runs in the commit.
        """
        path = getattr(region, 'path', None)
        total = getattr(region, '_flush_size', None)
        if not isinstance(path, str):
            raise TypeError('region must be a pyqemu.board.Region')
        _check_int('offset', offset)
        if size is not None:
            _check_int('size', size)
        if total is not None:
            if size is None:
                size = total - offset
            if offset < 0 or size <= 0 or offset + size > total:
                raise ValueError(f'flush_code: {offset:#x}+{size:#x} is '
                                 f'empty or outside the region {path} '
                                 f'(size {total:#x})')
        elif size is None or offset < 0 or size <= 0:
            raise ValueError('flush_code: give offset and a positive size')
        with self._lock:
            self._flushes.append((path, offset, size))

    def set_level(self, port: str, line: int, level: Any) -> None:
        """Queue a level event on line of the irq/gpio port."""
        p = self._port(port, ('irq', 'gpio'))
        _check_int('line', line)
        if not 0 <= line < p.width:
            raise ValueError(f'line {line} of the {p.width}-line port {port}')
        service = self._service
        if service is None:
            self._count('dropped')
        elif service.in_callback():
            # stamped by the extension when the callback returns
            with self._lock:
                self._unstamped.append((port, line, bool(level)))
        else:
            self._post(('level', port, line, bool(level), service.clock()))

    def _check_access(self, port: str, addr: Any, size: Any) -> None:
        self._port(port, ('mmio',))
        _check_int('addr', addr)
        _check_int('size', size)
        if not 0 <= addr <= _UINT64:
            raise ValueError(f'address {addr:#x} is out of range')
        if size not in _ACCESS_SIZES:
            raise ValueError(f'access size {size} is not 1, 2, 4 or 8')

    def mmio_read(self, port: str, addr: int, size: int,
                  done: Callable[[Any, Any], None]) -> None:
        """Queue a read of size bytes at addr; done(value, error)."""
        self._check_access(port, addr, size)
        if not callable(done):
            raise TypeError('done must be callable')
        self._post(('read', port, addr, size, 0, done))

    def mmio_write(self, port: str, addr: int, size: int, value: int,
                   done: Optional[Callable[[Any, Any], None]] = None) -> None:
        """Queue a write of the size-byte value at addr."""
        self._check_access(port, addr, size)
        _check_int('value', value)
        if not 0 <= value < (1 << (8 * size)):
            raise ValueError(f'value {value:#x} does not fit {size} bytes')
        if done is not None and not callable(done):
            raise TypeError('done must be callable or None')
        self._post(('write', port, addr, size, value, done))


class Peripheral:
    """
    The base class of a Python peripheral; see the module docstring.
    A subclass sets ``REGIONS`` (at most `MAX_REGIONS`), optionally
    ``IRQ_OUTPUTS`` (at most `MAX_IRQ_OUTPUTS`), ``GPIO_INPUTS`` (at
    most `MAX_GPIO_INPUTS`), ``CLOCK_INPUTS``/``CLOCK_OUTPUTS`` (names,
    at most `MAX_CLOCKS` each, U393) and ``LINK_PORTS`` (at most
    `MAX_LINK_PORTS` `LinkPort` descriptors), and overrides ``reset``
    and the accessors it implements: the default ``read`` and ``write``
    raise `PeripheralDecodeError`; the default ``realize``,
    ``unrealize``, ``link_event``, ``gpio_input`` and ``clock_changed``
    do nothing.
    ``handle`` is the `PeripheralHandle` once ``Machine.add_peripheral``
    bound it.
    """

    REGIONS: tuple = ()
    IRQ_OUTPUTS: int = 0
    GPIO_INPUTS: int = 0
    CLOCK_INPUTS: tuple = ()
    CLOCK_OUTPUTS: tuple = ()
    LINK_PORTS: tuple = ()
    handle: Optional[PeripheralHandle] = None

    def realize(self) -> None:
        """Called once when the device is realized; rollback-safe."""

    def reset(self, kind: ResetType) -> None:
        """Required override: restore the reset values."""
        raise NotImplementedError('a Peripheral subclass implements reset()')

    def unrealize(self) -> None:
        """Called once at the end, if realize() succeeded."""

    def read(self, region: int, offset: int, size: int,
             attrs: Attrs) -> int:
        """The value of the size-byte access at offset of region."""
        raise PeripheralDecodeError(f'no read at {offset:#x} of region '
                                    f'{region}')

    def write(self, region: int, offset: int, value: int, size: int,
              attrs: Attrs) -> None:
        """Store the size-byte value at offset of region."""
        raise PeripheralDecodeError(f'no write at {offset:#x} of region '
                                    f'{region}')

    def link_event(self, port: str, line: int, level: bool,
                   vtime_ns: int, applied_ns: int) -> None:
        """
        A level event on line of the receiving irq/gpio link port port
        (its name in LINK_PORTS), stamped with the sender's virtual time
        vtime_ns (0: unclocked), applied now, at this machine's virtual
        time applied_ns (U301, D46; applied_ns - vtime_ns > 0: late, < 0:
        early).  A callback: BQL and GIL held, no QEMU call, the IRQ
        levels it sets are committed when it returns.
        """

    def gpio_input(self, line: int, level: bool) -> None:
        """
        GPIO input line changed to level (U300): a callback, run inside
        the qemu_set_irq() of the input's driver (BQL and GIL held, no
        QEMU call); the link events it queues are stamped with the
        virtual time of the edge, the IRQ levels it sets are committed
        when it returns.  An exception is written to stderr and dropped.
        """

    def clock_changed(self, name: str, hz: int) -> None:
        """
        The clock input name changed to hz Hz (0: stopped), U393: a
        callback run inside the propagation of the source's change (BQL
        and GIL held, no QEMU call, ``handle.vtime_ns`` set,
        ``handle.clock_hz(name)`` already hz); what it sets is committed
        when it returns.  An exception is written to stderr and dropped.
        """

    def timer_expired(self) -> None:
        """
        The timer armed with ``self.handle.timer_mod_ns`` expired (U386):
        a callback (BQL and GIL held, no QEMU call), ``handle.vtime_ns``
        is the virtual time of the expiry (at or a little after the
        deadline); ``handle.timer_deadline_ns`` is None again unless it
        re-arms.  The IRQ levels it sets and a re-arm are committed when
        it returns.  An exception is written to stderr and dropped.
        """


def _regions(obj: Any) -> tuple:
    """
    obj's checked region descriptors, before QEMU is called: TypeError
    for a non-Peripheral or a bad REGIONS, ValueError for more than
    MAX_REGIONS regions, duplicate names or a missing reset override.
    """
    if not isinstance(obj, Peripheral):
        raise TypeError('the peripheral must be a pyqemu.board.Peripheral '
                        'instance')
    if type(obj).reset is Peripheral.reset:
        raise ValueError(f'{type(obj).__name__} does not override reset()')
    regions = obj.REGIONS
    if not isinstance(regions, (tuple, list)):
        raise TypeError('REGIONS must be a tuple of MMIORegion')
    regions = tuple(regions)
    for r in regions:
        if not isinstance(r, MMIORegion):
            raise TypeError('REGIONS must be a tuple of MMIORegion')
    if len(regions) > MAX_REGIONS:
        raise ValueError(f'{type(obj).__name__}: {len(regions)} regions; a '
                         f'sysbus device has at most {MAX_REGIONS}')
    names = [r.name for r in regions]
    if len(set(names)) != len(names):
        raise ValueError(f'{type(obj).__name__}: duplicate region names')
    return regions


def _irq_outputs(obj: Any) -> int:
    """obj's checked IRQ_OUTPUTS: TypeError, ValueError."""
    n = obj.IRQ_OUTPUTS
    _check_int(f'{type(obj).__name__}.IRQ_OUTPUTS', n)
    if not 0 <= n <= MAX_IRQ_OUTPUTS:
        raise ValueError(f'{type(obj).__name__}: {n} IRQ outputs; at most '
                         f'{MAX_IRQ_OUTPUTS}')
    return n


def _gpio_inputs(obj: Any) -> int:
    """obj's checked GPIO_INPUTS: TypeError, ValueError."""
    n = obj.GPIO_INPUTS
    _check_int(f'{type(obj).__name__}.GPIO_INPUTS', n)
    if not 0 <= n <= MAX_GPIO_INPUTS:
        raise ValueError(f'{type(obj).__name__}: {n} GPIO inputs; at most '
                         f'{MAX_GPIO_INPUTS}')
    return n


def _clocks(obj: Any, regions: tuple) -> tuple:
    """
    U393: obj's checked (CLOCK_INPUTS, CLOCK_OUTPUTS): TypeError for a
    bad declaration, ValueError for more than MAX_CLOCKS, an invalid
    name, or a name used twice (among the clocks and the region names:
    both are QOM children of the device).
    """
    who = type(obj).__name__
    out = []
    for what in ('CLOCK_INPUTS', 'CLOCK_OUTPUTS'):
        names = getattr(obj, what)
        if not isinstance(names, (tuple, list)) or \
                not all(isinstance(n, str) for n in names):
            raise TypeError(f'{who}.{what} must be a tuple of names')
        names = tuple(names)
        if len(names) > MAX_CLOCKS:
            raise ValueError(f'{who}: {len(names)} {what}; at most '
                             f'{MAX_CLOCKS}')
        for n in names:
            if not _NAME.match(n) or n.startswith('sysbus-'):
                raise ValueError(f'{who}: invalid clock name {n!r}')
        out.append(names)
    used = list(out[0]) + list(out[1]) + [r.name for r in regions]
    if len(set(used)) != len(used):
        raise ValueError(f'{who}: a clock name is used twice, or is a '
                         f'region name')
    return out[0], out[1]


def _link_ports(obj: Any, regions: tuple) -> tuple:
    """
    obj's checked LINK_PORTS against its checked regions, before QEMU is
    called: a tuple of (LinkPort, region index or None).  TypeError for
    a bad LINK_PORTS, ValueError for more than MAX_LINK_PORTS ports,
    duplicate names or a region that REGIONS does not have.
    """
    who = type(obj).__name__
    ports = obj.LINK_PORTS
    if not isinstance(ports, (tuple, list)):
        raise TypeError('LINK_PORTS must be a tuple of LinkPort')
    ports = tuple(ports)
    for p in ports:
        if not isinstance(p, LinkPort):
            raise TypeError('LINK_PORTS must be a tuple of LinkPort')
    if len(ports) > MAX_LINK_PORTS:
        raise ValueError(f'{who}: {len(ports)} link ports; at most '
                         f'{MAX_LINK_PORTS}')
    names = [p.name for p in ports]
    if len(set(names)) != len(names):
        raise ValueError(f'{who}: duplicate link port names')
    out = []
    # D71: a region is owned here (local or served) or proxied to its
    # one remote owner, never both, and by at most one sync port
    proxied: Dict[int, str] = {}
    served: Dict[int, str] = {}
    for p in ports:
        index = None
        if p.region is not None:
            if isinstance(p.region, str):
                found = [i for i, r in enumerate(regions)
                         if r.name == p.region]
                if not found:
                    raise ValueError(f'{who}: link port {p.name}: no region '
                                     f'{p.region!r}')
                index = found[0]
            else:
                if not 0 <= p.region < len(regions):
                    raise ValueError(f'{who}: link port {p.name}: no region '
                                     f'{p.region}')
                index = p.region
        if index is not None:
            if p.sync:
                if index in proxied or index in served:
                    raise ValueError(f'{who}: link port {p.name}: region '
                                     f'{regions[index].name} is proxied or '
                                     f'served by another port already')
                proxied[index] = p.name
            else:
                if index in proxied:
                    raise ValueError(f'{who}: link port {p.name}: region '
                                     f'{regions[index].name} is a '
                                     f'synchronous proxy; it is not served')
                served[index] = p.name
        out.append((p, index))
    return tuple(out)


def _sync_regions(ports: tuple) -> Dict[int, LinkPort]:
    """The synchronous proxy regions of checked ports: index -> port."""
    return {index: p for p, index in ports if p.sync}
