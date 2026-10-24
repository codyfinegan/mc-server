"""A small RCON client for Minecraft's protocol.

We only use so little of it we are not pulling in a library.
Vanilla Minecraft reads each request with a single 1460-byte read
and drops the connection if it isn't exactly one packet. This client
can never have two requests in flight, and refuses bodies the server cannot read."""

import socket
import struct
from types import TracebackType
from typing import Self

RESPONSE = 0
COMMAND = 2
AUTH = 3

MAX_BODY = 1446
"""Longest request body, in bytes, that fits the server's 1460-byte read."""

_MAX_PACKET = 4096 + 10
_INT = struct.Struct("<i")
_HEADER = struct.Struct("<ii")


class RconError(Exception):
    """RCON failed: couldn't connect, wrong password, or a broken reply."""


def encode(request_id: int, kind: int, body: bytes) -> bytes:
    """Build one RCON packet."""
    payload = _HEADER.pack(request_id, kind) + body + b"\x00\x00"
    return _INT.pack(len(payload)) + payload


class Rcon:
    """An authenticated RCON connection. Use ``Rcon.connect()`` to make one."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._last_id = 0

    @classmethod
    def connect(cls, host: str, port: int, password: str, timeout: float = 5.0) -> Self:
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as e:
            raise RconError(f"can't connect to {host}:{port}: {e.strerror or e}") from e
        rcon = cls(sock)
        try:
            rcon._authenticate(password)
        except BaseException:
            rcon.close()
            raise
        return rcon

    def command(self, command: str) -> str:
        """Execute a command and return the result."""
        request_id = self._send(COMMAND, command)
        parts = [self._expect(request_id, self._read_packet())]
        # The reply is already fully written once its first packet arrives, so
        # the marker's echo comes straight after the reply's last packet.
        marker_id = self._send(RESPONSE, "")
        while (packet := self._read_packet())[0] != marker_id:
            parts.append(self._expect(request_id, packet))
        return b"".join(parts).decode("utf-8", errors="replace")

    def close(self) -> None:
        self._sock.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def _authenticate(self, password: str) -> None:
        request_id = self._send(AUTH, password)
        reply_id, _, _ = self._read_packet()
        if reply_id == -1:
            raise RconError("authentication failed: check rcon.password")
        if reply_id != request_id:
            raise RconError(f"unexpected auth reply id {reply_id}")

    def _send(self, kind: int, body: str) -> int:
        data = body.encode("utf-8")
        if len(data) > MAX_BODY:
            raise RconError(f"request is {len(data)} bytes; the limit is {MAX_BODY}")
        self._last_id += 1
        try:
            self._sock.sendall(encode(self._last_id, kind, data))
        except OSError as e:
            raise RconError(f"send failed: {e.strerror or e}") from e
        return self._last_id

    def _expect(self, request_id: int, packet: tuple[int, int, bytes]) -> bytes:
        reply_id, _, body = packet
        if reply_id != request_id:
            raise RconError(f"unexpected reply id {reply_id}, expected {request_id}")
        return body

    def _read_packet(self) -> tuple[int, int, bytes]:
        (length,) = _INT.unpack(self._recv(_INT.size))
        if not 10 <= length <= _MAX_PACKET:
            raise RconError(f"invalid packet length: {length}")
        data = self._recv(length)
        reply_id, kind = _HEADER.unpack_from(data)
        return reply_id, kind, data[_HEADER.size : -2]

    def _recv(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            try:
                chunk = self._sock.recv(size - len(data))
            except OSError as e:
                raise RconError(f"recv failed: {e.strerror or e}") from e
            if not chunk:
                raise RconError("connection closed by the server")
            data += chunk
        return data
