# SPDX-License-Identifier: GPL-2.0-or-later
"""
Wire contract version 1: framing, message tables and validation.

Frame (section 2 of interconnect-protocol.md)::

    [u32 LE frame_len][u16 LE hdr_len][Envelope: hdr_len bytes][payload]
    frame_len = 2 + hdr_len + len(payload) <= MAX_FRAME

A frame over the cap, a length word that does not fit, a short read or
an Envelope that does not decode is a framing fault (`FrameError`): the
reader closes the transport and the link goes DOWN without an ERROR.

Everything here is a pure function of the generated schema module
``pb`` (`pyqemu.link.schema.load`) and the bytes; there is no state.
"""

import struct
from typing import Any, Dict, FrozenSet, Optional, Tuple

from .errors import FrameError, OversizeFrame


MAJOR = 1
MINOR = 0

MAX_FRAME = 256 * 1024              # frame_len cap, bytes after the u32
MAX_HEADER = 0xffff                 # hdr_len is a u16
MAX_MEM_CHUNK = 128 * 1024          # MEM_READ_REQ.len / MEM_WRITE payload
MAX_STREAM_CHUNK = 128 * 1024       # STREAM_DATA payload
MAX_DETAIL = 1024                   # ERROR.detail / REFUSE.reason, bytes
# Payloads are at most 128 KiB and the strings of a header are bounded,
# so a relay's rewrite of seq, corr_id and port can never push a valid
# frame over MAX_FRAME or a header over MAX_HEADER.
MMIO_SIZES = (1, 2, 4, 8)

_U32 = struct.Struct('<I')
_U16 = struct.Struct('<H')

# MsgType name -> Envelope oneof arm.
ARM: Dict[str, str] = {
    'MSG_HELLO': 'hello',
    'MSG_WELCOME': 'welcome',
    'MSG_REFUSE': 'refuse',
    'MSG_BYE': 'bye',
    'MSG_PORTS': 'ports',
    'MSG_MMIO_READ_REQ': 'mmio_read_req',
    'MSG_MMIO_READ_RSP': 'mmio_read_rsp',
    'MSG_MMIO_WRITE_REQ': 'mmio_write_req',
    'MSG_MMIO_WRITE_RSP': 'mmio_write_rsp',
    'MSG_MEM_READ_REQ': 'mem_read_req',
    'MSG_MEM_READ_RSP': 'mem_read_rsp',
    'MSG_MEM_WRITE_REQ': 'mem_write_req',
    'MSG_MEM_WRITE_RSP': 'mem_write_rsp',
    'MSG_GPIO_LEVEL': 'gpio_level',
    'MSG_IRQ': 'irq',
    'MSG_STREAM_DATA': 'stream',
    'MSG_CLAIM': 'claim',
    'MSG_GRANT': 'grant',
    'MSG_WAITING': 'waiting',
    'MSG_CLOCK': 'clock',
    'MSG_RESET': 'reset',
    'MSG_PING': 'ping',
    'MSG_PONG': 'pong',
    'MSG_ERROR': 'error',
}

# Request type -> its response type.  ERROR may answer any of them.
RESPONSE: Dict[str, str] = {
    'MSG_MMIO_READ_REQ': 'MSG_MMIO_READ_RSP',
    'MSG_MMIO_WRITE_REQ': 'MSG_MMIO_WRITE_RSP',
    'MSG_MEM_READ_REQ': 'MSG_MEM_READ_RSP',
    'MSG_MEM_WRITE_REQ': 'MSG_MEM_WRITE_RSP',
    'MSG_PING': 'MSG_PONG',
}
RESPONSES: FrozenSet[str] = frozenset(RESPONSE.values()) | {'MSG_ERROR'}

# Message types that carry a payload.
PAYLOAD: FrozenSet[str] = frozenset(
    {'MSG_MEM_READ_RSP', 'MSG_MEM_WRITE_REQ', 'MSG_STREAM_DATA'})

# Port traffic: message type -> capability that gates it.
TYPE_CAP: Dict[str, str] = {
    'MSG_MMIO_READ_REQ': 'port.mmio',
    'MSG_MMIO_WRITE_REQ': 'port.mmio',
    'MSG_MEM_READ_REQ': 'port.mem',
    'MSG_MEM_WRITE_REQ': 'port.mem',
    'MSG_GPIO_LEVEL': 'port.gpio',
    'MSG_IRQ': 'port.irq',
    'MSG_STREAM_DATA': 'port.stream',
    'MSG_CLAIM': 'time.lockstep',
    'MSG_GRANT': 'time.lockstep',
    'MSG_WAITING': 'time.lockstep',
}

# PortKind name -> (capability, message types a port of the kind carries)
KIND: Dict[str, Tuple[str, FrozenSet[str]]] = {
    'PORT_MMIO': ('port.mmio', frozenset(
        {'MSG_MMIO_READ_REQ', 'MSG_MMIO_WRITE_REQ'})),
    'PORT_MEM': ('port.mem', frozenset(
        {'MSG_MEM_READ_REQ', 'MSG_MEM_WRITE_REQ'})),
    'PORT_GPIO': ('port.gpio', frozenset({'MSG_GPIO_LEVEL'})),
    'PORT_IRQ_LINE': ('port.irq', frozenset({'MSG_IRQ'})),
    'PORT_UART': ('port.stream', frozenset({'MSG_STREAM_DATA'})),
    'PORT_CAN': ('port.stream', frozenset({'MSG_STREAM_DATA'})),
    'PORT_ETH': ('port.stream', frozenset({'MSG_STREAM_DATA'})),
}
LINE_KINDS: FrozenSet[str] = frozenset({'PORT_GPIO', 'PORT_IRQ_LINE'})

# The capabilities every endpoint of this implementation serves.
# route.direct is reserved by the note and not implemented (U38).
CAPS: Dict[str, int] = {
    'port.mmio': 1,
    'port.mem': 1,
    'port.gpio': 1,
    'port.irq': 1,
    'port.stream': 1,
}
# The lockstep time mechanism (U47): offered in addition to CAPS only by
# a coordinator with a clock_synchronized policy and by a peer with a
# virtual-clock hook, so a plain endpoint never negotiates it.
TIME_CAPS: Dict[str, int] = {'time.lockstep': 1}
# The time messages (section 6): CLAIM and GRANT go coordinator -> peer,
# WAITING and CLOCK peer -> coordinator; all are events on port 0.
TIME_TYPES: FrozenSet[str] = frozenset(
    {'MSG_CLAIM', 'MSG_GRANT', 'MSG_WAITING', 'MSG_CLOCK'})


def type_name(pb: Any, env: Any) -> Optional[str]:
    """The MsgType name of ``env``, or None for a value outside v1."""
    try:
        return str(pb.MsgType.Name(env.type))
    except ValueError:
        return None


def is_request(pb: Any, env: Any) -> bool:
    """True if ``env`` expects a response (by type, or by corr_id when
    the type is unknown)."""
    name = type_name(pb, env)
    if name is None or name == 'MSG_UNSPECIFIED':
        return bool(env.corr_id != 0)
    return name in RESPONSE


def make(pb: Any, name: str, **common: int) -> Any:
    """An Envelope of type ``name`` with its (empty) body arm set."""
    env = pb.Envelope(type=pb.MsgType.Value(name), **common)
    getattr(env, ARM[name]).SetInParent()
    return env


def body(env: Any, name: str) -> Any:
    """The body message of an Envelope of type ``name``."""
    return getattr(env, ARM[name])


def check(pb: Any, env: Any, payload: bytes) -> Optional[Tuple[str, str]]:
    """
    Validate one decoded message.

    :return: None, or ``(ErrorCode name, detail)``.  The caller answers
        a request with that ERROR and drops anything else.
    """
    # pylint: disable=too-many-return-statements,too-many-branches
    name = type_name(pb, env)
    if name is None or name == 'MSG_UNSPECIFIED':
        return 'ERR_UNSUPPORTED', f'unknown message type {env.type}'
    arm = env.WhichOneof('body')
    if arm != ARM[name]:
        return 'ERR_MALFORMED', f'{name} with body {arm}'
    if payload and name not in PAYLOAD:
        return 'ERR_MALFORMED', f'{name} carries no payload'
    if name in RESPONSE and env.corr_id == 0:
        return 'ERR_MALFORMED', f'{name} without corr_id'
    if name in ('MSG_MMIO_READ_REQ', 'MSG_MMIO_WRITE_REQ'):
        req = body(env, name)
        if req.size not in MMIO_SIZES:
            return 'ERR_MALFORMED', f'access size {req.size}'
        if name == 'MSG_MMIO_WRITE_REQ' and req.value >> (8 * req.size):
            return 'ERR_MALFORMED', \
                f'value {req.value:#x} wider than {req.size} bytes'
    elif name == 'MSG_MEM_READ_REQ':
        if not 0 < env.mem_read_req.len <= MAX_MEM_CHUNK:
            return 'ERR_MALFORMED', f'length {env.mem_read_req.len}'
    elif name == 'MSG_MEM_WRITE_REQ':
        if not 0 < len(payload) <= MAX_MEM_CHUNK:
            return 'ERR_MALFORMED', f'length {len(payload)}'
    elif name == 'MSG_STREAM_DATA':
        if not 0 < len(payload) <= MAX_STREAM_CHUNK:
            return 'ERR_MALFORMED', f'stream payload of {len(payload)}'
    return None


def detail(text: str) -> str:
    """``text`` cut to at most MAX_DETAIL bytes of UTF-8."""
    raw = text.encode('utf-8', 'replace')
    if len(raw) <= MAX_DETAIL:
        return text
    return raw[:MAX_DETAIL - 3].decode('utf-8', 'ignore') + '...'


def encode(env: Any, payload: bytes = b'') -> bytes:
    """
    One frame.

    :raise OversizeFrame: the header or the frame exceeds its cap;
        nothing is sent.
    """
    header = env.SerializeToString()
    if len(header) > MAX_HEADER:
        raise OversizeFrame(f'header of {len(header)} bytes')
    frame_len = 2 + len(header) + len(payload)
    if frame_len > MAX_FRAME:
        raise OversizeFrame(f'frame of {frame_len} bytes over {MAX_FRAME}')
    return b''.join((_U32.pack(frame_len), _U16.pack(len(header)),
                     header, payload))


def decode(pb: Any, read: Any) -> Optional[Tuple[Any, bytes]]:
    """
    Read one frame with ``read(n) -> bytes`` (exactly n bytes, or fewer
    only at end of stream).

    :return: ``(envelope, payload)``, or None at a clean end of stream
        (no byte of a new frame read).
    :raise FrameError: a framing fault.
    """
    head = read(4)
    if not head:
        return None
    if len(head) < 4:
        raise FrameError('end of stream inside the length word')
    (frame_len,) = _U32.unpack(head)
    if frame_len > MAX_FRAME:
        raise FrameError(f'frame_len {frame_len} over {MAX_FRAME}')
    if frame_len < 2:
        raise FrameError(f'frame_len {frame_len} below 2')
    rest = read(frame_len)
    if len(rest) < frame_len:
        raise FrameError('end of stream inside a frame')
    (hdr_len,) = _U16.unpack_from(rest)
    if hdr_len > frame_len - 2:
        raise FrameError(f'hdr_len {hdr_len} over frame_len {frame_len}')
    env = pb.Envelope()
    try:
        env.ParseFromString(rest[2:2 + hdr_len])
    except Exception as exc:  # google.protobuf.message.DecodeError
        raise FrameError(f'header does not decode: {exc}') from exc
    return env, bytes(rest[2 + hdr_len:])


def intersect(mine: Dict[str, int], caps: Any) -> Dict[str, int]:
    """Capability intersection, per name at the lower version."""
    out = {}
    for cap in caps:
        if cap.name in mine and cap.version > 0:
            out[cap.name] = min(mine[cap.name], cap.version)
    return out


def add_caps(field: Any, caps: Dict[str, int]) -> None:
    """Fill a repeated Capability field in name order."""
    for name in sorted(caps):
        field.add(name=name, version=caps[name])
