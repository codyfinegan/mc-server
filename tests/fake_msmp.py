"""A fake Minecraft management server (MSMP) for tests.

JSON-RPC 2.0 over a WebSocket on a free localhost port, with Bearer-token auth
like the real server. Handlers can push notifications before replying, raise
JSON-RPC errors, or drop the connection without a close frame (as the real
server does on stop).
"""

import json
import threading
from collections.abc import Callable
from typing import Any

from websockets.http11 import Request, Response
from websockets.sync.server import ServerConnection, serve

from mctl.msmp import REQUIRED_METHODS

SECRET = "s" * 40


class RpcError(Exception):
    """Raise from a handler to answer with a JSON-RPC error."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class Session:
    """What a handler gets: the open connection, for side effects."""

    def __init__(self, ws: ServerConnection) -> None:
        self.ws = ws

    def notify(self, name: str, params: Any = None) -> None:
        self.ws.send(json.dumps({"jsonrpc": "2.0", "method": name, "params": params}))

    def send_raw(self, text: str) -> None:
        self.ws.send(text)

    def drop(self) -> None:
        """Close the socket without a close frame."""
        self.ws.socket.close()


Handler = Callable[[Session, Any], Any]


class FakeMsmpServer:
    def __init__(self, secret: str = SECRET) -> None:
        self.secret = secret
        self.offered = set(REQUIRED_METHODS)
        self.players: list[dict[str, str]] = []
        self.started = True
        self.reject_with: int | None = None
        """An HTTP status to refuse every handshake with."""
        self.requests: list[dict[str, Any]] = []
        self.handlers: dict[str, Handler] = {
            "rpc.discover": lambda session, params: {
                "methods": [{"name": name} for name in sorted(self.offered)]
            },
            "minecraft:server/status": lambda session, params: {
                "started": self.started,
                "version": {"name": "26.3", "protocol": 777},
                "players": self.players,
            },
            "minecraft:players": lambda session, params: self.players,
            "minecraft:server/system_message": lambda session, params: True,
        }
        self._server = serve(
            self._handle, "127.0.0.1", 0, process_request=self._authenticate
        )
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        port: int = self._server.socket.getsockname()[1]
        return port

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._thread.join()

    def methods_called(self) -> list[str]:
        return [request["method"] for request in self.requests]

    def _authenticate(self, ws: ServerConnection, request: Request) -> Response | None:
        if self.reject_with is not None:
            return ws.respond(self.reject_with, "Rejected\n")
        if request.headers.get("Authorization") != f"Bearer {self.secret}":
            return ws.respond(401, "Unauthorized\n")
        return None

    def _handle(self, ws: ServerConnection) -> None:
        session = Session(ws)
        for raw in ws:
            request = json.loads(raw)
            self.requests.append(request)
            handler = self.handlers.get(request["method"])
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request["id"]}
            try:
                if handler is None:
                    raise RpcError(
                        -32601,
                        "Method not found",
                        f"Method not found: {request['method']}",
                    )
                reply["result"] = handler(session, request.get("params"))
            except RpcError as e:
                reply["error"] = {"code": e.code, "message": e.message, "data": e.data}
            except OSError:
                return  # the handler dropped the connection
            ws.send(json.dumps(reply))
