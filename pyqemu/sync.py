# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.sync: the synchronization policy of a composition (U47, D5).

`SyncPolicy` is a small immutable value, like `pyqemu.rtc.RTCPolicy`
which it embeds as ``rtc``, that selects how the machines of one
composition share time
(.agents/knowledge/patterns/synchronization-design.md sections 2-7 and
11):

- ``mode="clock_synchronized"`` (the default, D5): lockstep.  The link
  coordinator is the single time master; it CLAIMs every declared peer
  and grants equal quanta of virtual nanoseconds, the next one only once
  every peer is WAITING at its horizon.  Each peer runs under
  ``-icount shift=N,sleep=off`` with a fixed N and the virtual-clock hook
  (virtual-clock-hook.md).
- ``mode="performance"`` (U46): no barrier; each machine paces itself
  with its own emulator pacing (the host-paced default virtual clock, a
  fixed ``-icount shift=N`` or adaptive ``-icount shift=auto``, checked
  by `icount_pacing`).  Linked peers send advisory CLOCK heartbeats that
  the coordinator records and reports with the measured pace; nothing
  is claimed, granted or waited for, and a link DOWN only detaches.

Quantization (Q1): ``quantum_ns`` or ``quantum_cycles``, never both;
the default is 1,000,000 ns.  Cycles are cycles of the composition's
reference frequency, never of a local core: ``quantum_ns =
ceil(quantum_cycles * 1e9 / reference_hz)``.  The applied quantum must
lie in 1,000..1,000,000,000 ns inclusive.  The reference frequency
(Q2) is the explicit ``reference_hz`` when given, else the slowest
positive core clock declared across the peers, else 1 GHz (logged);
`SyncPolicy.resolve` derives it once the composition's declarations are
known, before any peer is launched.

Skew (Q5): ``skew_policy="report"`` (the only policy): performance mode
reports skew and logs a WARNING above ``max_skew_ns``; a lockstep
invariant mismatch or a late event fails the run whatever the
threshold.  ``claim_timeout_ms`` (Q6, default 5,000) bounds the lockstep
start gate: every declared peer must be claimed and WAITING within it
from the start of the coordinator's first ``run_until`` (D34), or the
run fails.

`check_icount` validates the ``-icount`` argument of a lockstep peer
(virtual-clock-hook.md section 4, T7): a fixed ``shift=N`` (0..10) and
``sleep=off``; ``shift=auto`` (also with ``sleep=off``, which QEMU itself
accepts, section 11), ``sleep=on``, ``align=on``, ``rr=`` and a missing
argument are refused with a lockstep-specific ValueError.
`icount_shift_for` is the default N for a declared core clock and
core count (D75: the total peer rate ``hz * cores``, default 1; an
approximation for symmetric RR guests).
`icount_pacing` validates the ``-icount`` argument of a performance-mode
peer instead (prefix ``performance:``) and names its pacing source.

Everything is checked when the policy is created (or, for a cycle
quantum whose reference frequency comes from the peers, by `resolve`),
so a bad policy raises TypeError or ValueError before any machine is
launched.  The policy holds no process state; nothing here is
module-global and the module imports no extension.
"""

import logging
import math
import types
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

from .rtc import RTCPolicy

__all__ = ('DEFAULT_CLAIM_TIMEOUT_MS', 'DEFAULT_QUANTUM_NS',
           'DEFAULT_REFERENCE_HZ', 'MAX_ICOUNT_SHIFT', 'QUANTUM_MAX_NS',
           'QUANTUM_MIN_NS', 'SKEW_POLICIES', 'SYNC_MODES', 'SyncPolicy',
           'check_icount', 'cycles_to_ns', 'icount_pacing',
           'icount_shift_for')

LOG = logging.getLogger(__name__)

SYNC_MODES = ('clock_synchronized', 'performance')
SKEW_POLICIES = ('report',)
DEFAULT_QUANTUM_NS = 1_000_000
QUANTUM_MIN_NS = 1_000
QUANTUM_MAX_NS = 1_000_000_000
DEFAULT_REFERENCE_HZ = 1_000_000_000
DEFAULT_CLAIM_TIMEOUT_MS = 5_000
# accel/tcg/icount-common.c: MAX_ICOUNT_SHIFT
MAX_ICOUNT_SHIFT = 10
_NS_PER_S = 1_000_000_000
# practical upper bound on a peer's total rate (hz * cores), well above
# any CPU clock; also keeps 1e9 / total a finite positive float
_MAX_PEER_RATE_HZ = 1 << 62
# QEMU's boolean option words (qapi_bool_parse); read-only
_BOOL_WORDS: Mapping[str, bool] = types.MappingProxyType({
    'on': True, 'yes': True, 'true': True, 'y': True,
    'off': False, 'no': False, 'false': False, 'n': False})


def _check_int(name: str, value: Any, low: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f'{name} must be an int, not '
                        f'{type(value).__name__}')
    if value < low:
        raise ValueError(f'{name} must be at least {low}, not {value}')
    return value


def _check_quantum(quantum_ns: int, what: str) -> int:
    if not QUANTUM_MIN_NS <= quantum_ns <= QUANTUM_MAX_NS:
        raise ValueError(f'quantum {what} is outside {QUANTUM_MIN_NS}..'
                         f'{QUANTUM_MAX_NS} ns')
    return quantum_ns


def cycles_to_ns(cycles: int, reference_hz: int) -> int:
    """``ceil(cycles * 1e9 / reference_hz)``, in integers."""
    return -(-cycles * _NS_PER_S // reference_hz)


def icount_shift_for(hz: Optional[int], cores: int = 1) -> int:
    """
    The default fixed icount shift of a peer declared at ``hz`` per core
    across ``cores`` cores (virtual-clock-hook.md section 4, D75).  The
    total peer rate is ``hz * cores`` and the shift is
    ``round(log2(1e9 / (hz * cores)))`` clamped to 0..`MAX_ICOUNT_SHIFT`.
    With icount one instruction on any vCPU advances global virtual time
    by ``2^N`` ns, so each of N round-robin cores averages ``N * 2^N``
    ns per instruction (about the core period ``1/hz``).  ``cores``
    defaults to 1 (the single-core rule).  None (no declared clock)
    gives 0, one instruction per ns; ``cores`` without ``hz`` has no
    total rate and is ignored.  A total peer rate above
    ``_MAX_PEER_RATE_HZ`` raises ValueError.

    This is an approximation (D75): under round-robin each of N vCPUs
    advances about 1/N of the virtual time, so their total instruction
    rate is taken as the total peer rate; before clamping to 0..10 the
    power of two is rounded to the nearest shift (off by up to a factor
    sqrt(2)).
    """
    _check_int('cores', cores)
    if hz is None:
        return 0
    _check_int('hz', hz)
    total = hz * cores
    if total > _MAX_PEER_RATE_HZ:
        raise ValueError(f'total peer rate {total} Hz is too high '
                         f'(max {_MAX_PEER_RATE_HZ} Hz)')
    shift = round(math.log2(_NS_PER_S / total))
    return max(0, min(MAX_ICOUNT_SHIFT, shift))


def check_icount(value: Any) -> int:
    """
    Validate the ``-icount`` argument of a lockstep peer and return its
    shift.  It must be ``shift=N,sleep=off`` (in any order) with a fixed
    ``0 <= N <= 10``; nothing else is accepted.

    :raise ValueError: a lockstep-specific message for a missing
        argument, ``shift=auto``, ``sleep=on`` (or no ``sleep=off``),
        ``align=on``, ``rr=``/``rrfile=``/``rrsnapshot=``, an unknown or
        repeated suboption, or a shift out of range.
    :raise TypeError: not a str.
    """
    if value is None or value == '':
        raise ValueError('lockstep (clock_synchronized) needs -icount '
                         'shift=N,sleep=off; no icount was given')
    if not isinstance(value, str):
        raise TypeError(f'icount must be a str, not {type(value).__name__}')
    opts: Dict[str, str] = {}
    for item in value.split(','):
        key, sep, val = item.partition('=')
        if not sep:
            # QEMU's implied key: "-icount 3" is shift=3
            key, val = ('shift', key) if not opts else (key, '')
        if key in opts:
            raise ValueError(f'lockstep: -icount {value}: {key} repeated')
        opts[key] = val
    for key in ('rr', 'rrfile', 'rrsnapshot'):
        if key in opts:
            raise ValueError(f'lockstep: -icount {value}: record/replay '
                             f'({key}=) is not supported under lockstep')
    if opts.get('align', 'off') != 'off':
        raise ValueError(f'lockstep: -icount {value}: align=on is not '
                         f'supported under lockstep')
    shift = opts.get('shift')
    if shift is None:
        raise ValueError(f'lockstep: -icount {value}: needs a fixed '
                         f'shift=N')
    if shift == 'auto':
        raise ValueError(f'lockstep: -icount {value}: shift=auto is '
                         f'adaptive icount (host-paced); lockstep needs a '
                         f'fixed shift=N')
    if opts.get('sleep') != 'off':
        raise ValueError(f'lockstep: -icount {value}: needs sleep=off '
                         f'(sleep=on warps by host time past the grant '
                         f'boundary)')
    unknown = sorted(set(opts) - {'shift', 'sleep', 'align'})
    if unknown:
        raise ValueError(f'lockstep: -icount {value}: unknown suboption '
                         f'{", ".join(unknown)}')
    if not shift.isdigit() or not 0 <= int(shift) <= MAX_ICOUNT_SHIFT:
        raise ValueError(f'lockstep: -icount {value}: shift must be '
                         f'0..{MAX_ICOUNT_SHIFT}')
    return int(shift)


def icount_pacing(value: Any) -> Dict[str, Any]:
    """
    Validate the ``-icount`` argument of a performance-mode peer (U46,
    synchronization-design.md section 2.1) and classify its pacing
    source.  Performance mode leaves pacing to the instance, so every
    pacing QEMU offers is accepted; only what is not a pacing source or
    what QEMU documents as incompatible is refused, before any launch:

    - None: ``{"pacing": "host", ...}``, the default virtual clock,
      which follows the host monotonic clock while the VM runs;
    - ``shift=N`` (``0 <= N <= 10``, decimal), ``sleep=on|off``,
      ``align=on|off`` (QEMU's spellings: also yes/no/true/false/y/n
      and the bare ``sleep``/``nosleep`` flags): ``"icount"``, fixed
      instruction counting, one instruction per ``2^N`` virtual ns;
    - ``shift=auto`` (``sleep=on``, ``align=off``): ``"icount_auto"``,
      adaptive icount, its shift fed back from host time.

    Returns ``{"pacing", "icount", "icount_shift"}`` (the shift is None
    for the host clock and for ``shift=auto``).

    :raise ValueError: with the prefix ``performance:``: no ``shift``
        (QEMU would not enable icount at all), ``shift=auto`` with
        ``sleep=off`` or ``align=on``, ``align=on`` with ``sleep=off``
        (``accel/tcg/icount-common.c`` icount_configure), a shift out of
        range, a value other than on/off, an unknown or repeated
        suboption, and record/replay (``rr=``, ``rrfile=``,
        ``rrsnapshot=``), which is not a pacing source.
    :raise TypeError: not a str, or an empty one.
    """
    if value is None:
        return {'pacing': 'host', 'icount': None, 'icount_shift': None}
    if not isinstance(value, str) or not value:
        raise TypeError('icount must be a non-empty str (the -icount '
                        'argument)')
    opts: Dict[str, str] = {}
    for index, item in enumerate(value.split(',')):
        key, sep, val = item.partition('=')
        if not sep:
            if index == 0:
                # QEMU's implied key: "-icount 3" is shift=3
                key, val = 'shift', key
            elif key.startswith('no'):
                # QEMU's (deprecated) short-form flag: "nosleep"
                key, val = key[2:], 'off'
            else:
                # "sleep" is sleep=on (util/qemu-option.c)
                val = 'on'
        if key in opts:
            raise ValueError(f'performance: -icount {value}: {key} repeated')
        opts[key] = val
    for key in ('rr', 'rrfile', 'rrsnapshot'):
        if key in opts:
            raise ValueError(f'performance: -icount {value}: record/replay '
                             f'({key}=) is not a pacing source')
    unknown = sorted(set(opts) - {'shift', 'sleep', 'align'})
    if unknown:
        raise ValueError(f'performance: -icount {value}: unknown suboption '
                         f'{", ".join(unknown)}')
    flags = {}
    for key, default in (('sleep', True), ('align', False)):
        word = opts.get(key)
        if word is None:
            flags[key] = default
        elif word in _BOOL_WORDS:
            flags[key] = _BOOL_WORDS[word]
        else:
            raise ValueError(f'performance: -icount {value}: {key} must be '
                             f'on or off')
    sleep, align = flags['sleep'], flags['align']
    shift = opts.get('shift')
    if shift is None:
        raise ValueError(f'performance: -icount {value}: needs shift=N or '
                         f'shift=auto (without a shift QEMU does not enable '
                         f'icount)')
    if align and not sleep:
        raise ValueError(f'performance: -icount {value}: align=on and '
                         f'sleep=off are incompatible')
    if shift == 'auto':
        if not sleep or align:
            raise ValueError(f'performance: -icount {value}: shift=auto '
                             f'needs sleep=on and align=off')
        return {'pacing': 'icount_auto', 'icount': value,
                'icount_shift': None}
    if not shift.isdigit() or not 0 <= int(shift) <= MAX_ICOUNT_SHIFT:
        raise ValueError(f'performance: -icount {value}: shift must be '
                         f'0..{MAX_ICOUNT_SHIFT} or auto')
    return {'pacing': 'icount', 'icount': value, 'icount_shift': int(shift)}


class SyncPolicy:
    """
    How a composition shares time; immutable, see the module docstring.

    :param mode: ``"clock_synchronized"`` (default) or ``"performance"``.
    :param quantum_ns: the lockstep quantum in ns (default 1,000,000
        when ``quantum_cycles`` is not given either).
    :param quantum_cycles: the quantum in cycles of the reference
        frequency instead; never with ``quantum_ns``.
    :param reference_hz: the composition reference frequency; None
        derives it from the peers' declared core clocks (`resolve`).
    :param skew_policy: ``"report"``.
    :param max_skew_ns: optional WARNING threshold (performance mode:
        event lateness and the spread of the peers' virtual times).
    :param claim_timeout_ms: the lockstep start gate (default 5,000).
    :param rtc: the composition's `RTCPolicy`; default ``RTCPolicy()``,
        captured now.
    """

    __slots__ = ('_mode', '_quantum_ns', '_quantum_cycles', '_reference_hz',
                 '_skew_policy', '_max_skew_ns', '_claim_timeout_ms',
                 '_rtc')

    def __init__(self, mode: str = 'clock_synchronized', *,
                 quantum_ns: Optional[int] = None,
                 quantum_cycles: Optional[int] = None,
                 reference_hz: Optional[int] = None,
                 skew_policy: str = 'report',
                 max_skew_ns: Optional[int] = None,
                 claim_timeout_ms: int = DEFAULT_CLAIM_TIMEOUT_MS,
                 rtc: Optional[RTCPolicy] = None):
        # pylint: disable=too-many-arguments
        if not isinstance(mode, str):
            raise TypeError(f'mode must be a str, not {type(mode).__name__}')
        if mode not in SYNC_MODES:
            raise ValueError(f'unknown sync mode {mode!r}; expected '
                             f'{" or ".join(SYNC_MODES)}')
        if quantum_ns is not None and quantum_cycles is not None:
            raise ValueError('give quantum_ns or quantum_cycles, not both')
        if reference_hz is not None:
            _check_int('reference_hz', reference_hz)
        if quantum_cycles is not None:
            _check_int('quantum_cycles', quantum_cycles)
            if reference_hz is not None:
                _check_quantum(cycles_to_ns(quantum_cycles, reference_hz),
                               f'{quantum_cycles} cycles at {reference_hz} '
                               f'Hz')
        elif quantum_ns is not None:
            _check_quantum(_check_int('quantum_ns', quantum_ns),
                           f'{quantum_ns} ns')
        if not isinstance(skew_policy, str):
            raise TypeError('skew_policy must be a str')
        if skew_policy not in SKEW_POLICIES:
            raise ValueError(f'unknown skew_policy {skew_policy!r}; '
                             f'expected {" or ".join(SKEW_POLICIES)}')
        if max_skew_ns is not None:
            _check_int('max_skew_ns', max_skew_ns)
        _check_int('claim_timeout_ms', claim_timeout_ms)
        if rtc is None:
            rtc = RTCPolicy()
        elif not isinstance(rtc, RTCPolicy):
            raise TypeError(f'rtc must be a pyqemu.rtc.RTCPolicy, not '
                            f'{type(rtc).__name__}')
        for name, value in (('_mode', mode), ('_quantum_ns', quantum_ns),
                            ('_quantum_cycles', quantum_cycles),
                            ('_reference_hz', reference_hz),
                            ('_skew_policy', skew_policy),
                            ('_max_skew_ns', max_skew_ns),
                            ('_claim_timeout_ms', claim_timeout_ms),
                            ('_rtc', rtc)):
            object.__setattr__(self, name, value)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError('SyncPolicy is immutable')

    def __delattr__(self, name: str) -> None:
        raise AttributeError('SyncPolicy is immutable')

    @property
    def mode(self) -> str:
        """``"clock_synchronized"`` or ``"performance"``."""
        return self._mode

    @property
    def lockstep(self) -> bool:
        """True in ``clock_synchronized`` mode."""
        return self._mode == 'clock_synchronized'

    @property
    def quantum_ns(self) -> Optional[int]:
        """The requested quantum in ns, or None (cycles or default)."""
        return self._quantum_ns

    @property
    def quantum_cycles(self) -> Optional[int]:
        """The requested quantum in reference cycles, or None."""
        return self._quantum_cycles

    @property
    def reference_hz(self) -> Optional[int]:
        """The explicit reference frequency, or None (derived)."""
        return self._reference_hz

    @property
    def skew_policy(self) -> str:
        return self._skew_policy

    @property
    def max_skew_ns(self) -> Optional[int]:
        return self._max_skew_ns

    @property
    def claim_timeout_ms(self) -> int:
        return self._claim_timeout_ms

    @property
    def rtc(self) -> RTCPolicy:
        """The composition's RTC policy (U48)."""
        return self._rtc

    def resolve(self, core_hz: Iterable[Optional[int]] = ()) -> Dict[str, Any]:
        """
        The applied values for a composition whose peers declared the
        core clocks ``core_hz`` (None for a peer without one), before any
        peer is launched (Q1, Q2):

        - ``reference_hz`` and ``reference_source``: ``"configured"``,
          ``"peers"`` (the minimum positive declared clock) or
          ``"default"`` (1 GHz, logged when a cycle quantum uses it);
        - ``quantum_ns``, the wire quantum, and ``quantum_cycles``, its
          length in reference cycles (``quantum_ns * reference_hz /
          1e9``, a float when it is not whole).

        :raise ValueError: the converted quantum is out of range.
        """
        hz = [h for h in core_hz if h is not None]
        for value in hz:
            _check_int('core_hz', value)
        source: str
        if self._reference_hz is not None:
            ref, source = self._reference_hz, 'configured'
        elif hz:
            ref, source = min(hz), 'peers'
        else:
            ref, source = DEFAULT_REFERENCE_HZ, 'default'
        if self._quantum_cycles is not None:
            if source == 'default':
                LOG.warning('sync: quantum_cycles=%d at the default '
                            'reference frequency of 1 GHz (no reference_hz '
                            'and no declared core clock)',
                            self._quantum_cycles)
            quantum = _check_quantum(
                cycles_to_ns(self._quantum_cycles, ref),
                f'{self._quantum_cycles} cycles at {ref} Hz')
        elif self._quantum_ns is not None:
            quantum = self._quantum_ns
        else:
            quantum = DEFAULT_QUANTUM_NS
        cycles: Any = quantum * ref / _NS_PER_S
        if float(cycles).is_integer():
            cycles = int(cycles)
        return {'mode': self._mode, 'quantum_ns': quantum,
                'quantum_cycles': cycles, 'reference_hz': ref,
                'reference_source': source}

    def report(self) -> Dict[str, Any]:
        """The requested policy as a JSON object."""
        return {
            'mode': self._mode,
            'quantum_ns': self._quantum_ns,
            'quantum_cycles': self._quantum_cycles,
            'reference_hz': self._reference_hz,
            'skew_policy': self._skew_policy,
            'max_skew_ns': self._max_skew_ns,
            'claim_timeout_ms': self._claim_timeout_ms,
            'rtc': self._rtc.report(),
        }

    def _key(self) -> Tuple[Any, ...]:
        return (self._mode, self._quantum_ns, self._quantum_cycles,
                self._reference_hz, self._skew_policy, self._max_skew_ns,
                self._claim_timeout_ms, self._rtc)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SyncPolicy):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __repr__(self) -> str:
        parts = [repr(self._mode)]
        for name in ('quantum_ns', 'quantum_cycles', 'reference_hz',
                     'max_skew_ns'):
            value = getattr(self, '_' + name)
            if value is not None:
                parts.append(f'{name}={value}')
        if self._claim_timeout_ms != DEFAULT_CLAIM_TIMEOUT_MS:
            parts.append(f'claim_timeout_ms={self._claim_timeout_ms}')
        parts.append(f'rtc={self._rtc!r}')
        return f'SyncPolicy({", ".join(parts)})'
