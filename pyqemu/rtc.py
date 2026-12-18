# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.rtc: the RTC policy of a composition (U48, D5).

`RTCPolicy` is a small immutable value that says how the guest RTC of
every machine launched with it is started, and turns that into the one
QEMU ``-rtc`` argument the machine is launched with
(.agents/knowledge/patterns/synchronization-design.md section 5):

- ``mode="emulated"`` (the default, D5): the RTC follows the emulated
  timeline, ``-rtc base=<start>,clock=vm``.  A run starts at
  ``start = epoch + offset_s`` at virtual time 0 and advances with the
  machine's virtual clock only.  ``epoch`` is an ISO UTC datetime
  string in a form QEMU's ``-rtc base=`` accepts (``YYYY-MM-DD`` or
  ``YYYY-MM-DDTHH:MM:SS``, optionally with a trailing ``Z``), a
  timezone-aware `datetime.datetime` with whole seconds, or signed
  integer seconds from the Unix epoch.  Without an epoch the policy
  captures the host UTC time once, when it is created, so every machine
  launched with the same policy object gets the identical explicit
  ``base=``: create one policy at composition start and pass it to every
  peer.  ``offset_s`` (default 0) is signed integer seconds added to the
  epoch.
- ``mode="host"``: the RTC follows the host UTC clock,
  ``-rtc base=utc,clock=host``, independently of the emulated timeline
  and of the other peers.  ``epoch`` and ``offset_s`` are refused in
  this mode: QEMU would turn a base into a per-process offset from the
  host clock taken at each peer's own startup, which follows neither
  the host clock nor a shared timeline.

QEMU's monotonic ``clock=rt`` is deliberately not offered (D5 Q9).

Everything is checked when the policy is created, so a bad policy
raises TypeError or ValueError before any machine is launched: an
unknown mode, a malformed or out-of-range epoch, a non-integer offset,
an epoch or offset in host mode, and a start outside the datetimes
QEMU's ``-rtc base=`` accepts (years 1-9999, not
1969-12-31T23:59:59, which QEMU's parser cannot tell from its error
value).  Dates outside what a guest RTC model can hold (the 32-bit
PL031 counts seconds from 1970 up to 2106) are the guest's matter.

Reset and restart semantics (section 5.2, Q4): QEMU applies the base
once, at machine creation; a machine reset (``Machine.reset``, QMP
``system_reset``) leaves the RTC on the emulated timeline and never
reloads the host date.  A new run, a restarted machine or a reconnected
peer is a new launch with the same policy, so it starts again at
``start``.  A link ``MSG_RESET`` notice does not rewind anything: the
policy has no runtime action, only launch arguments.

The policy holds no process state; nothing here is module-global, and
the module imports no extension.  ``Machine.local``/``Machine.spawn``
take it as ``rtc=``; for a stock ``pyqemu.MachineProcess`` append
`RTCPolicy.qemu_args` to the machine's arguments.
"""

import datetime
import re
import time
from typing import Any, Dict, Optional, Tuple, Union

__all__ = ('RTC_MODES', 'RTCPolicy', 'struct_tm_to_datetime')

RTC_MODES = ('emulated', 'host')

_UTC = datetime.timezone.utc
_UNIX_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=_UTC)
# The datetimes QEMU's -rtc base= takes (system/rtc.c,
# configure_rtc_base_datetime()) that Python can also represent and
# print: years 1-9999.
MIN_START = int((datetime.datetime(1, 1, 1, tzinfo=_UTC) -
                 _UNIX_EPOCH).total_seconds())
MAX_START = int((datetime.datetime(9999, 12, 31, 23, 59, 59, tzinfo=_UTC) -
                 _UNIX_EPOCH).total_seconds())
# mktimegm() returns -1 for this second as well as for its error, and
# configure_rtc_base_datetime() exits on -1.
_QEMU_DATE_FAIL = -1
_ISO = re.compile(r'(\d{4})-(\d{2})-(\d{2})'
                  r'(?:T(\d{2}):(\d{2}):(\d{2}))?Z?$')

Epoch = Union[int, str, datetime.datetime]


def _parse_iso(text: str) -> int:
    m = _ISO.match(text)
    if m is None:
        raise ValueError(f'epoch {text!r} is not "YYYY-MM-DD" or '
                         f'"YYYY-MM-DDTHH:MM:SS" (UTC, optional "Z")')
    fields = [int(f) if f is not None else 0 for f in m.groups()]
    try:
        value = datetime.datetime(*fields, tzinfo=_UTC)
    except ValueError as exc:
        raise ValueError(f'epoch {text!r}: {exc}') from exc
    return _seconds(value)


def _seconds(value: datetime.datetime) -> int:
    delta = value - _UNIX_EPOCH
    return delta.days * 86400 + delta.seconds


def _epoch_seconds(epoch: Any) -> int:
    if isinstance(epoch, bool):
        raise TypeError('epoch must be an ISO UTC string, an aware '
                        'datetime or int seconds, not bool')
    if isinstance(epoch, int):
        return epoch
    if isinstance(epoch, str):
        return _parse_iso(epoch)
    if isinstance(epoch, datetime.datetime):
        if epoch.tzinfo is None or epoch.utcoffset() is None:
            raise ValueError('epoch datetime must be timezone-aware')
        if epoch.microsecond:
            raise ValueError('epoch datetime must have whole seconds '
                             '(QEMU -rtc base= has second resolution)')
        return _seconds(epoch.astimezone(_UTC))
    raise TypeError(f'epoch must be an ISO UTC string, an aware datetime '
                    f'or int seconds, not {type(epoch).__name__}')


def _format(start: int) -> str:
    value = _UNIX_EPOCH + datetime.timedelta(seconds=start)
    return (f'{value.year:04d}-{value.month:02d}-{value.day:02d}T'
            f'{value.hour:02d}:{value.minute:02d}:{value.second:02d}')


def struct_tm_to_datetime(tm: Dict[str, int]) -> datetime.datetime:
    """
    A QAPI ``StructTm`` (the value of an RTC's ``date``/``rtc-time``
    QOM property: ``tm_year`` since 1900, ``tm_mon`` 0-11) as an aware
    UTC datetime.  The RTC models that expose it compute it in UTC for
    the ``base=<datetime>``/``base=utc`` this policy passes.
    """
    return datetime.datetime(tm['tm_year'] + 1900, tm['tm_mon'] + 1,
                             tm['tm_mday'], tm['tm_hour'], tm['tm_min'],
                             tm['tm_sec'], tzinfo=_UTC)


class RTCPolicy:
    """
    How a composition starts its guest RTCs; immutable, see the module
    docstring.

    :param mode: ``"emulated"`` (default) or ``"host"``.
    :param epoch: emulated mode only: an ISO UTC datetime string, an
        aware datetime or int seconds from the Unix epoch; None (the
        default) captures the host UTC time now, once.
    :param offset_s: emulated mode only: int seconds added to the epoch.
    """

    __slots__ = ('_mode', '_epoch', '_epoch_source', '_offset_s')

    def __init__(self, mode: str = 'emulated', epoch: Optional[Epoch] = None,
                 offset_s: int = 0):
        if not isinstance(mode, str):
            raise TypeError(f'mode must be a str, not {type(mode).__name__}')
        if mode not in RTC_MODES:
            raise ValueError(f'unknown RTC mode {mode!r}; expected '
                             f'{" or ".join(RTC_MODES)}')
        if isinstance(offset_s, bool) or not isinstance(offset_s, int):
            raise TypeError(f'offset_s must be an int (seconds), not '
                            f'{type(offset_s).__name__}')
        source: Optional[str]
        if mode == 'host':
            if epoch is not None or offset_s:
                raise ValueError('epoch and offset_s apply to the emulated '
                                 'RTC; a host-clock RTC follows host UTC')
            seconds: Optional[int] = None
            source = None
        elif epoch is None:
            seconds = int(time.time())
            source = 'captured'
        else:
            seconds = _epoch_seconds(epoch)
            source = 'configured'
        if seconds is not None:
            start = seconds + offset_s
            if not MIN_START <= start <= MAX_START:
                raise ValueError(f'RTC start {seconds} + {offset_s} s is '
                                 f'outside the years 1-9999 that QEMU '
                                 f'-rtc base= takes')
            if start == _QEMU_DATE_FAIL:
                raise ValueError('RTC start 1969-12-31T23:59:59 is refused '
                                 'by QEMU -rtc base= (its error value)')
        object.__setattr__(self, '_mode', mode)
        object.__setattr__(self, '_epoch', seconds)
        object.__setattr__(self, '_epoch_source', source)
        object.__setattr__(self, '_offset_s', offset_s)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError('RTCPolicy is immutable')

    def __delattr__(self, name: str) -> None:
        raise AttributeError('RTCPolicy is immutable')

    @property
    def mode(self) -> str:
        """``"emulated"`` or ``"host"``."""
        return self._mode

    @property
    def epoch(self) -> Optional[int]:
        """The epoch in seconds from the Unix epoch; None in host mode."""
        return self._epoch

    @property
    def epoch_source(self) -> Optional[str]:
        """``"configured"``, ``"captured"`` (host UTC at creation), or
        None in host mode."""
        return self._epoch_source

    @property
    def offset_s(self) -> int:
        return self._offset_s

    @property
    def start(self) -> Optional[int]:
        """``epoch + offset_s`` in seconds: the RTC at virtual time 0 of
        every run; None in host mode."""
        if self._epoch is None:
            return None
        return self._epoch + self._offset_s

    @property
    def start_datetime(self) -> Optional[datetime.datetime]:
        """`start` as an aware UTC datetime; None in host mode."""
        start = self.start
        if start is None:
            return None
        return _UNIX_EPOCH + datetime.timedelta(seconds=start)

    @property
    def argument(self) -> str:
        """The value of the ``-rtc`` option every machine gets."""
        start = self.start
        if start is None:
            return 'base=utc,clock=host'
        return f'base={_format(start)},clock=vm'

    def qemu_args(self) -> Tuple[str, str]:
        """The QEMU arguments: ``("-rtc", argument)``."""
        return ('-rtc', self.argument)

    def report(self) -> Dict[str, Any]:
        """The policy as a JSON object, for status and measurement."""
        start = self.start
        return {
            'mode': self._mode,
            'epoch': self._epoch,
            'epoch_source': self._epoch_source,
            'offset_s': self._offset_s,
            'start': start,
            'start_iso': None if start is None else _format(start),
            'argument': self.argument,
        }

    def _config(self) -> Dict[str, Any]:
        """The JSON form a spawned child rebuilds the policy from."""
        return {'mode': self._mode, 'epoch': self._epoch,
                'epoch_source': self._epoch_source,
                'offset_s': self._offset_s}

    @classmethod
    def _from_config(cls, config: Dict[str, Any]) -> 'RTCPolicy':
        """The policy of `_config`, with its explicit (never
        recaptured) epoch and its original epoch source."""
        policy = cls(config['mode'], config['epoch'], config['offset_s'])
        object.__setattr__(policy, '_epoch_source', config['epoch_source'])
        return policy

    def _key(self) -> Tuple[Any, ...]:
        return (self._mode, self._epoch, self._offset_s)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, RTCPolicy):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __repr__(self) -> str:
        if self._mode == 'host':
            return "RTCPolicy(mode='host')"
        return (f"RTCPolicy(mode='emulated', epoch={self._epoch} "
                f"[{self._epoch_source}], offset_s={self._offset_s}, "
                f"start={_format(self.start)})")
