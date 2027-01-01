# SPDX-License-Identifier: GPL-2.0-or-later
"""
A small GDB remote serial protocol client for the pyqemu gdb tests
(D91, qemu:U490; .agents/knowledge/patterns/pyqemu-gdb.md section 7).

Not a debugger: enough of the protocol to drive QEMU's gdb stub from a
test without an Arm gdb on the host.  Packet framing (``$data#cs``),
checksums, acknowledgements (``+``/``-``), run-length decoding, the
interrupt byte ``\\x03``, ``qSupported:multiprocess+``, ``?``,
``qfThreadInfo``/``qsThreadInfo``, ``qThreadExtraInfo``, ``Hg``,
``g``/``p``/``P``, ``m``, ``Z0``/``z0``, ``vCont``, ``vAttach``, ``D``
and ``k``, over TCP or a Unix socket.  Thread ids are the stub's
``p<pid>.<tid>`` in hex once multiprocess is negotiated.
"""

import re
import socket
import time
from typing import List, Optional, Tuple


class RSPError(Exception):
    """A protocol failure: a bad checksum, an ``E`` reply, EOF."""


class RSPClient:
    """One connection to a gdb stub; use as a context manager."""

    def __init__(self, sock: socket.socket, timeout: float = 10.0):
        self.sock = sock
        self.timeout = timeout
        self._buf = b''
        self.sock.settimeout(timeout)

    @classmethod
    def tcp(cls, host: str, port: int, timeout: float = 10.0) -> 'RSPClient':
        return cls(socket.create_connection((host, port), timeout), timeout)

    @classmethod
    def unix(cls, path: str, timeout: float = 10.0) -> 'RSPClient':
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(path)
        return cls(s, timeout)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self) -> 'RSPClient':
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # Framing

    @staticmethod
    def checksum(data: bytes) -> int:
        return sum(data) & 0xff

    def _read_more(self, deadline: float) -> None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError('no reply from the gdb stub')
        self.sock.settimeout(left)
        try:
            chunk = self.sock.recv(4096)
        except socket.timeout as exc:
            raise TimeoutError('no reply from the gdb stub') from exc
        if not chunk:
            raise EOFError('the gdb stub closed the connection')
        self._buf += chunk

    def send_raw(self, data: bytes) -> None:
        self.sock.sendall(data)

    def send(self, payload: str) -> None:
        """Send one packet and wait for its acknowledgement."""
        data = payload.encode('latin-1')
        frame = b'$' + data + b'#' + b'%02x' % self.checksum(data)
        for _ in range(3):
            self.send_raw(frame)
            deadline = time.monotonic() + self.timeout
            while True:
                while not self._buf:
                    self._read_more(deadline)
                ack, self._buf = self._buf[:1], self._buf[1:]
                if ack == b'+':
                    return
                if ack == b'-':
                    break
                # anything else before the ack is noise; keep looking
        raise RSPError(f'packet {payload!r} was not acknowledged')

    def recv(self, timeout: Optional[float] = None) -> str:
        """The next packet's payload (acknowledged), RLE-decoded."""
        deadline = time.monotonic() + (self.timeout if timeout is None
                                       else timeout)
        while True:
            start = self._buf.find(b'$')
            if start >= 0:
                end = self._buf.find(b'#', start)
                if end >= 0 and len(self._buf) >= end + 3:
                    data = self._buf[start + 1:end]
                    cs = int(self._buf[end + 1:end + 3], 16)
                    self._buf = self._buf[end + 3:]
                    if self.checksum(data) != cs:
                        self.send_raw(b'-')
                        continue
                    self.send_raw(b'+')
                    return self._rle(data).decode('latin-1')
            self._read_more(deadline)

    @staticmethod
    def _rle(data: bytes) -> bytes:
        out = bytearray()
        i = 0
        while i < len(data):
            if data[i:i + 1] == b'*' and out:
                out += out[-1:] * (data[i + 1] - 29)
                i += 2
            else:
                out += data[i:i + 1]
                i += 1
        return bytes(out)

    def command(self, payload: str, timeout: Optional[float] = None) -> str:
        """Send a packet and return the reply; RSPError for ``Exx``."""
        self.send(payload)
        reply = self.recv(timeout)
        if re.fullmatch(r'E[0-9a-fA-F]{2}', reply):
            raise RSPError(f'{payload!r}: {reply}')
        return reply

    # Session

    def handshake(self) -> str:
        """``qSupported`` with multiprocess, then ``?``: the stop reply."""
        features = self.command('qSupported:multiprocess+;'
                                'swbreak+;hwbreak+;vContSupported+')
        if 'multiprocess+' not in features:
            raise RSPError(f'no multiprocess support: {features}')
        return self.command('?')

    def threads(self) -> List[str]:
        """``qfThreadInfo``/``qsThreadInfo``: the thread ids."""
        out: List[str] = []
        reply = self.command('qfThreadInfo')
        while reply.startswith('m'):
            out += reply[1:].split(',')
            reply = self.command('qsThreadInfo')
        if reply != 'l':
            raise RSPError(f'qfThreadInfo: {reply}')
        return out

    def thread_extra(self, tid: str) -> str:
        return bytes.fromhex(self.command(f'qThreadExtraInfo,{tid}')
                             ).decode('latin-1')

    def select(self, tid: str) -> None:
        if self.command(f'Hg{tid}') != 'OK':
            raise RSPError(f'Hg{tid} refused')

    def register(self, n: int) -> int:
        """``p``: register n of the selected thread, little endian."""
        return int.from_bytes(bytes.fromhex(self.command(f'p{n:x}')),
                              'little')

    def set_register(self, n: int, value: int, width: int = 4) -> None:
        """``P``: register n of the selected thread, little endian."""
        data = value.to_bytes(width, 'little').hex()
        if self.command(f'P{n:x}={data}') != 'OK':
            raise RSPError(f'P{n:x} refused')

    def registers(self) -> bytes:
        return bytes.fromhex(self.command('g'))

    def read_memory(self, addr: int, size: int) -> bytes:
        return bytes.fromhex(self.command(f'm{addr:x},{size:x}'))

    def read_u32(self, addr: int) -> int:
        return int.from_bytes(self.read_memory(addr, 4), 'little')

    def set_breakpoint(self, addr: int, kind: int = 4) -> None:
        if self.command(f'Z0,{addr:x},{kind:x}') != 'OK':
            raise RSPError(f'Z0 at {addr:#x} refused')

    def remove_breakpoint(self, addr: int, kind: int = 4) -> None:
        if self.command(f'z0,{addr:x},{kind:x}') != 'OK':
            raise RSPError(f'z0 at {addr:#x} refused')

    def resume(self, action: str = 'vCont;c') -> None:
        """Send a resume packet; the stub replies only when it stops."""
        self.send(action)

    def wait_stop(self, timeout: Optional[float] = None) -> str:
        """The next stop reply (``T..``/``S..``/``W..``)."""
        return self.recv(timeout)

    def interrupt(self, timeout: Optional[float] = None) -> str:
        """``\\x03``: stop the VM; the stop reply."""
        self.send_raw(b'\x03')
        return self.wait_stop(timeout)

    def attach(self, pid: int) -> str:
        return self.command(f'vAttach;{pid:x}')

    def detach(self, pid: Optional[int] = None) -> str:
        return self.command('D' if pid is None else f'D;{pid:x}')


def stop_thread(reply: str) -> Optional[Tuple[int, int]]:
    """``(pid, tid)`` of a ``T`` stop reply's ``thread:p<pid>.<tid>;``."""
    match = re.search(r'thread:p([0-9a-f]+)\.([0-9a-f]+);', reply)
    if not match:
        return None
    return int(match.group(1), 16), int(match.group(2), 16)


def parse_thread(tid: str) -> Tuple[int, int]:
    """``p<pid>.<tid>`` → (pid, tid)."""
    match = re.fullmatch(r'p([0-9a-f]+)\.([0-9a-f]+)', tid)
    if not match:
        raise RSPError(f'not a multiprocess thread id: {tid}')
    return int(match.group(1), 16), int(match.group(2), 16)
