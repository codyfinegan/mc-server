"""A fake Minecraft RCON server for tests.

It copies the vanilla server's quirks that the client has to cope with:

- each request is read with one ``recv(1460)``, and the connection is dropped
  unless that read is exactly one packet;
- replies are split into 4096-byte packets with the same request id;
- unknown packet types get ``Unknown request <type>``;
- a wrong password gets an auth reply with id -1.
"""

import socket
import socketserver
import struct
from collections.abc import Callable

_INT = struct.Struct("<i")
_HEADER = struct.Struct("<ii")

Respond = Callable[[socket.socket, int], None]
"""Replaces the normal reply to a command: gets the socket and the request id."""


def packet(request_id: int, kind: int, body: bytes) -> bytes:
    payload = _HEADER.pack(request_id, kind) + body + b"\x00\x00"
    return _INT.pack(len(payload)) + payload


class FakeRconServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, password: str = "secret") -> None:
        super().__init__(("127.0.0.1", 0), _Connection)
        self.password = password
        self.handler: Callable[[str], str] = lambda command: f"ran {command}"
        self.respond: Respond | None = None
        self.auth_reply_id: int | None = None
        self.commands: list[str] = []
        self.dropped = 0
        """Connections closed because a read wasn't exactly one packet."""

    @property
    def port(self) -> int:
        port: int = self.server_address[1]
        return port


class _Connection(socketserver.BaseRequestHandler):
    server: FakeRconServer
    request: socket.socket

    def handle(self) -> None:
        authed = False
        while True:
            data = self.request.recv(1460)
            if not data:
                return
            (length,) = _INT.unpack_from(data)
            if len(data) < 14 or length != len(data) - 4:
                self.server.dropped += 1
                return
            request_id, kind = _HEADER.unpack_from(data, 4)
            body = data[12:-2].decode("utf-8")

            if kind == 3:
                authed = body == self.server.password
                reply_id = request_id if authed else -1
                if self.server.auth_reply_id is not None:
                    reply_id = self.server.auth_reply_id
                self.request.sendall(packet(reply_id, 2, b""))
            elif kind == 2 and authed:
                self.server.commands.append(body)
                if self.server.respond is not None:
                    self.server.respond(self.request, request_id)
                    continue
                reply = self.server.handler(body).encode("utf-8")
                chunks = [reply[i : i + 4096] for i in range(0, len(reply), 4096)]
                for chunk in chunks or [b""]:
                    self.request.sendall(packet(request_id, 0, chunk))
            else:
                message = f"Unknown request {kind:x}".encode()
                self.request.sendall(packet(request_id, 0, message))
