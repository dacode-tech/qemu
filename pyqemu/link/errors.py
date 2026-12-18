# SPDX-License-Identifier: GPL-2.0-or-later
"""
Typed errors of the link.

`RemoteError` and its subclasses mirror the wire ``ErrorCode`` values:
a peer that answers a request with ``ERROR{code, detail}`` raises the
matching class in the requester, and a request handler that raises one
answers with its code.  `LinkTimeout` is also raised locally when a
request's deadline expires.  `LinkDown` means the session is over: the
transport closed, a framing or sequence fault, a heartbeat timeout,
BYE, or REFUSE; `TlsError` is the `LinkDown` of a failed TLS handshake.
`LockstepError` reports a failed lockstep run (U47).
"""

from typing import Dict, Optional, Type


class LinkError(Exception):
    """Base class of every link error."""


class SchemaUnavailable(LinkError):
    """The generated schema module cannot be loaded."""


class FrameError(LinkError):
    """A received frame violates the framing rules (section 2 of the
    note); the session goes DOWN."""


class OversizeFrame(LinkError):
    """A frame to be sent exceeds a cap; nothing is sent and the
    session stays up.  Not a `FrameError`: that one is a receive-side
    fault."""


class LinkDown(LinkError):
    """The session is over; no request on it can complete."""


class TlsError(LinkDown):
    """
    A TLS failure (U38): `tls_connect` failed (certificate verification,
    a TLS alert, or no handshake within its timeout), a listener's TLS
    handshake failed with an ``ssl.SSLError``, or `PeerLink.start` saw
    the session end on an ``ssl.SSLError``.  A TCP connect failure
    before any TLS is a plain `OSError`, as is a listener's connection
    that fails outside TLS (a reset, the handshake timeout).
    """


class LockstepError(LinkError):
    """
    The lockstep run failed (U47): a declared peer was not claimed in
    time, a lockstep session went DOWN, a WAITING broke the grant
    ledger, an event was later than the quantum, or a peer's
    virtual-clock hook failed.  The coordinator has stopped every peer;
    ``reason`` says why.
    """

    def __init__(self, reason: str):
        super().__init__(f'lockstep run failed: {reason}')
        self.reason = reason


class RemoteError(LinkError):
    """
    An ``ERROR`` or ``REFUSE`` code, received or to be sent.

    ``code`` is the wire ``ErrorCode`` name, e.g. ``'ERR_BUS_ERROR'``.
    """
    code = 'ERR_INTERNAL'

    def __init__(self, detail: str = '', code: Optional[str] = None):
        super().__init__(detail)
        if code is not None:
            self.code = code
        self.detail = detail

    def __str__(self) -> str:
        return f'{self.code}: {self.detail}' if self.detail else self.code


class VersionError(RemoteError):
    """Major version mismatch."""
    code = 'ERR_VERSION'


class AuthError(RemoteError):
    """Credential missing or rejected."""
    code = 'ERR_AUTH'


class UnknownPortError(RemoteError):
    """The port is not bound in this session."""
    code = 'ERR_UNKNOWN_PORT'


class BusError(RemoteError):
    """The target device faulted the access."""
    code = 'ERR_BUS_ERROR'


class LinkTimeout(RemoteError):
    """The request's deadline expired."""
    code = 'ERR_TIMEOUT'


class BusyError(RemoteError):
    """The peer cannot take the request now."""
    code = 'ERR_BUSY'


class ClosedError(RemoteError):
    """The serving session is closing or gone."""
    code = 'ERR_CLOSED'


class InternalError(RemoteError):
    """The peer failed on a valid message."""
    code = 'ERR_INTERNAL'


class MalformedError(RemoteError):
    """The message decoded but is invalid."""
    code = 'ERR_MALFORMED'


class UnsupportedError(RemoteError):
    """The message type or operation is not supported here."""
    code = 'ERR_UNSUPPORTED'


class Refused(LinkDown):
    """The coordinator refused the handshake."""

    def __init__(self, code: str, reason: str):
        super().__init__(f'{code}: {reason}')
        self.code = code
        self.reason = reason


_BY_CODE: Dict[str, Type[RemoteError]] = {
    cls.code: cls for cls in (
        VersionError, AuthError, UnknownPortError, BusError, LinkTimeout,
        BusyError, ClosedError, InternalError, MalformedError,
        UnsupportedError)
}


def from_code(code: str, detail: str) -> RemoteError:
    """The exception for a received ``ErrorCode`` name."""
    cls = _BY_CODE.get(code)
    if cls is None:
        return RemoteError(detail, code=code)
    return cls(detail)
