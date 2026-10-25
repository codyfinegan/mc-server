"""Client for Minecraft's server management protocol (MSMP)."""

import json
import time
from collections import deque
from contextlib import ExitStack
from types import TracebackType
from typing import Any, Self

from websockets import ConnectionClosed, InvalidStatus, WebSocketException
from websockets.sync.client import ClientConnection, connect

REQUIRED_METHODS = frozenset(
    {
        "minecraft:players",
        "minecraft:server/save",
        "minecraft:server/status",
        "minecraft:server/stop",
        "minecraft:server/system_message",
        "minecraft:serversettings/autosave/set",
        "minecraft:notification/server/saved",
        "minecraft:notification/server/started",
    }
)
"""Methods and notifications mctl relies on. Checked with ``missing_methods()``."""


class MsmpError(Exception):
    """Couldn't talk to the management server, or it sent something unexpected."""


class MsmpCallError(MsmpError):
    """The server answered a call with a JSON-RPC error."""

    def __init__(self, method: str, code: int, message: str, data: Any) -> None:
        detail = f": {data}" if data else ""
        super().__init__(f"{method} failed ({code} {message}){detail}")
        self.method = method
        self.code = code
        self.data = data


class Msmp:
    """An open MSMP connection. Use ``Msmp.connect()`` to make one."""

    def __init__(self, ws: ClientConnection, stack: ExitStack, timeout: float) -> None:
        self._ws = ws
        self._stack = stack
        self._timeout = timeout
        self._last_id = 0
        self._notifications: deque[tuple[str, Any]] = deque(maxlen=100)

    @classmethod
    def connect(cls, host: str, port: int, secret: str, timeout: float = 5.0) -> Self:
        # websockets 17 wants its connection used as a context manager; the
        # ExitStack holds it open until close().
        stack = ExitStack()
        try:
            ws = stack.enter_context(
                connect(
                    f"ws://{host}:{port}",
                    additional_headers={"Authorization": f"Bearer {secret}"},
                    open_timeout=timeout,
                    close_timeout=1,
                )
            )
        except InvalidStatus as e:
            if e.response.status_code == 401:
                raise MsmpError(
                    "authentication failed: check management-server-secret"
                ) from e
            raise MsmpError(f"can't connect to {host}:{port}: {e}") from e
        except (OSError, WebSocketException) as e:
            reason = e.strerror if isinstance(e, OSError) and e.strerror else e
            raise MsmpError(f"can't connect to {host}:{port}: {reason}") from e
        return cls(ws, stack, timeout)

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """Call ``method`` and return its result."""
        self._last_id += 1
        request: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": self._last_id,
            "method": method,
        }
        if params is not None:
            request["params"] = params
        self._send(request)
        deadline = time.monotonic() + self._timeout
        while True:
            message = self._receive(deadline)
            if "method" in message:
                self._notifications.append((message["method"], message.get("params")))
                continue
            if message.get("id") != self._last_id:
                raise MsmpError(
                    f"reply id {message.get('id')!r}, expected {self._last_id}"
                )
            if "error" in message:
                error = message["error"]
                raise MsmpCallError(
                    method, error.get("code"), error.get("message"), error.get("data")
                )
            return message.get("result")

    def wait_for(self, notification: str, timeout: float) -> Any:
        """Wait for ``notification`` and return its params."""
        for index, (name, params) in enumerate(self._notifications):
            if name == notification:
                del self._notifications[index]
                return params
        deadline = time.monotonic() + timeout
        while True:
            message = self._receive(deadline)
            if message.get("method") == notification:
                return message.get("params")
            if "method" in message:
                self._notifications.append((message["method"], message.get("params")))

    def missing_methods(self, required: frozenset[str] = REQUIRED_METHODS) -> set[str]:
        """Which of ``required`` this server doesn't offer, per ``rpc.discover``."""
        offered = {method["name"] for method in self.call("rpc.discover")["methods"]}
        return set(required) - offered

    def close(self) -> None:
        self._stack.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def _send(self, request: dict[str, Any]) -> None:
        try:
            self._ws.send(json.dumps(request))
        except ConnectionClosed as e:
            raise MsmpError("connection closed by the server") from e

    def _receive(self, deadline: float) -> dict[str, Any]:
        remaining = deadline - time.monotonic()
        try:
            if remaining <= 0:
                raise TimeoutError
            raw = self._ws.recv(timeout=remaining)
        except TimeoutError as e:
            raise MsmpError("timed out waiting for the server") from e
        except ConnectionClosed as e:
            raise MsmpError("connection closed by the server") from e

        try:
            message = json.loads(raw)
        except json.JSONDecodeError as e:
            raise MsmpError(f"invalid JSON from the server: {e}") from e
        if not isinstance(message, dict):
            raise MsmpError(f"unexpected message from the server: {message!r}")

        return message
