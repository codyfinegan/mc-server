import json
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fake_msmp import SECRET, FakeMsmpServer, RpcError, Session

from mctl.msmp import REQUIRED_METHODS, Msmp, MsmpCallError, MsmpError

STARTED = "minecraft:notification/server/started"
SAVED = "minecraft:notification/server/saved"


def connect(server: FakeMsmpServer, timeout: float = 5.0) -> Msmp:
    return Msmp.connect("127.0.0.1", server.port, server.secret, timeout=timeout)


@pytest.fixture
def silent_port() -> Iterator[int]:
    """A port that accepts TCP connections but never answers."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield sock.getsockname()[1]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


# --- calls -----------------------------------------------------------------


def test_call_returns_result(msmp_server: FakeMsmpServer) -> None:
    with connect(msmp_server) as msmp:
        result = msmp.call("minecraft:server/status")

    assert result == {
        "started": True,
        "version": {"name": "26.3", "protocol": 777},
        "players": [],
    }


def test_request_shape(msmp_server: FakeMsmpServer) -> None:
    with connect(msmp_server) as msmp:
        msmp.call("minecraft:players")
        msmp.call("minecraft:server/system_message", {"message": {"overlay": False}})

    assert msmp_server.requests == [
        {"jsonrpc": "2.0", "id": 1, "method": "minecraft:players"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "minecraft:server/system_message",
            "params": {"message": {"overlay": False}},
        },
    ]


def test_error_reply(msmp_server: FakeMsmpServer) -> None:
    with connect(msmp_server) as msmp, pytest.raises(MsmpCallError) as exc:
        msmp.call("minecraft:nope")

    assert exc.value.code == -32601
    assert exc.value.method == "minecraft:nope"
    assert exc.value.data == "Method not found: minecraft:nope"
    assert str(exc.value) == (
        "minecraft:nope failed (-32601 Method not found): "
        "Method not found: minecraft:nope"
    )


def test_error_reply_without_data(msmp_server: FakeMsmpServer) -> None:
    def fail(session: Session, params: Any) -> Any:
        raise RpcError(-32602, "Invalid params")

    msmp_server.handlers["minecraft:server/save"] = fail

    with connect(msmp_server) as msmp, pytest.raises(MsmpCallError) as exc:
        msmp.call("minecraft:server/save", {})

    assert str(exc.value) == "minecraft:server/save failed (-32602 Invalid params)"


def test_not_initialised_error_keeps_code(msmp_server: FakeMsmpServer) -> None:
    def early(session: Session, params: Any) -> Any:
        raise RpcError(-32600, "Invalid Request", "pre server initialization")

    msmp_server.handlers["minecraft:server/status"] = early

    with connect(msmp_server) as msmp, pytest.raises(MsmpCallError) as exc:
        msmp.call("minecraft:server/status")

    assert exc.value.code == -32600


def test_reply_for_another_request(msmp_server: FakeMsmpServer) -> None:
    def wrong_id(session: Session, params: Any) -> Any:
        session.send_raw(json.dumps({"jsonrpc": "2.0", "id": 99, "result": None}))

    msmp_server.handlers["minecraft:players"] = wrong_id

    with connect(msmp_server) as msmp, pytest.raises(MsmpError, match="reply id 99"):
        msmp.call("minecraft:players")


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("not json", "invalid JSON from the server"),
        ("[1, 2]", "unexpected message from the server: \\[1, 2\\]"),
    ],
)
def test_bad_message(msmp_server: FakeMsmpServer, raw: str, message: str) -> None:
    msmp_server.handlers["minecraft:players"] = lambda session, params: (
        session.send_raw(raw)
    )

    with connect(msmp_server) as msmp, pytest.raises(MsmpError, match=message):
        msmp.call("minecraft:players")


def test_call_times_out(msmp_server: FakeMsmpServer) -> None:
    msmp_server.handlers["minecraft:players"] = lambda session, params: time.sleep(1)

    with connect(msmp_server, timeout=0.2) as msmp:
        with pytest.raises(MsmpError, match="timed out waiting for the server"):
            msmp.call("minecraft:players")


def test_connection_dropped_during_call(msmp_server: FakeMsmpServer) -> None:
    msmp_server.handlers["minecraft:server/stop"] = lambda session, params: (
        session.drop()
    )

    with connect(msmp_server) as msmp:
        with pytest.raises(MsmpError, match="connection closed by the server"):
            msmp.call("minecraft:server/stop")


def test_call_after_close(msmp_server: FakeMsmpServer) -> None:
    msmp = connect(msmp_server)
    msmp.close()

    with pytest.raises(MsmpError, match="connection closed by the server"):
        msmp.call("minecraft:players")


# --- notifications -----------------------------------------------------------


def test_notification_before_reply_is_kept(msmp_server: FakeMsmpServer) -> None:
    def save(session: Session, params: Any) -> Any:
        session.notify("minecraft:notification/server/saving")
        session.notify(SAVED)
        return True

    msmp_server.handlers["minecraft:server/save"] = save

    with connect(msmp_server) as msmp:
        assert msmp.call("minecraft:server/save", {"flush": True}) is True
        assert msmp.wait_for(SAVED, timeout=1) is None


def test_queued_notifications_come_out_oldest_first(
    msmp_server: FakeMsmpServer,
) -> None:
    def joins(session: Session, params: Any) -> Any:
        for name in ("Alice", "Bob"):
            session.notify(
                "minecraft:notification/players/joined", {"player": {"name": name}}
            )
        return []

    msmp_server.handlers["minecraft:players"] = joins
    joined = "minecraft:notification/players/joined"

    with connect(msmp_server) as msmp:
        msmp.call("minecraft:players")

        assert msmp.wait_for(joined, 1) == {"player": {"name": "Alice"}}
        assert msmp.wait_for(joined, 1) == {"player": {"name": "Bob"}}


def test_wait_for_reads_new_notifications(msmp_server: FakeMsmpServer) -> None:
    def later(session: Session, params: Any) -> Any:
        def send() -> None:
            time.sleep(0.05)
            session.notify("minecraft:notification/server/activity")
            session.notify(STARTED)

        threading.Thread(target=send).start()
        return True

    msmp_server.handlers["minecraft:players"] = later

    with connect(msmp_server) as msmp:
        msmp.call("minecraft:players")

        assert msmp.wait_for(STARTED, timeout=2) is None
        # The other notification read on the way was kept, not dropped.
        assert msmp.wait_for("minecraft:notification/server/activity", 0) is None


def test_wait_for_skips_stray_replies(msmp_server: FakeMsmpServer) -> None:
    def later(session: Session, params: Any) -> Any:
        def send() -> None:
            time.sleep(0.05)
            session.send_raw(json.dumps({"jsonrpc": "2.0", "id": 42, "result": None}))
            session.notify(STARTED)

        threading.Thread(target=send).start()
        return True

    msmp_server.handlers["minecraft:players"] = later

    with connect(msmp_server) as msmp:
        msmp.call("minecraft:players")

        assert msmp.wait_for(STARTED, timeout=2) is None


def test_wait_for_times_out(msmp_server: FakeMsmpServer) -> None:
    with connect(msmp_server) as msmp:
        with pytest.raises(MsmpError, match="timed out waiting for the server"):
            msmp.wait_for(STARTED, timeout=0.1)


def test_wait_for_with_no_time_left(msmp_server: FakeMsmpServer) -> None:
    with connect(msmp_server) as msmp:
        with pytest.raises(MsmpError, match="timed out waiting for the server"):
            msmp.wait_for(STARTED, timeout=0)


# --- rpc.discover --------------------------------------------------------------


def test_nothing_missing(msmp_server: FakeMsmpServer) -> None:
    with connect(msmp_server) as msmp:
        assert msmp.missing_methods() == set()

    assert msmp_server.methods_called() == ["rpc.discover"]


def test_missing_methods(msmp_server: FakeMsmpServer) -> None:
    msmp_server.offered -= {"minecraft:server/stop", STARTED}

    with connect(msmp_server) as msmp:
        assert msmp.missing_methods() == {"minecraft:server/stop", STARTED}


def test_missing_methods_custom_list(msmp_server: FakeMsmpServer) -> None:
    with connect(msmp_server) as msmp:
        assert msmp.missing_methods(frozenset({"minecraft:new"})) == {"minecraft:new"}


def test_required_methods_cover_what_the_commands_call() -> None:
    assert {
        "minecraft:players",
        "minecraft:server/status",
        "minecraft:server/system_message",
    } <= REQUIRED_METHODS


# --- connecting ----------------------------------------------------------------


def test_sends_bearer_secret(msmp_server: FakeMsmpServer) -> None:
    with connect(msmp_server) as msmp:
        assert msmp.call("minecraft:players") == []


def test_wrong_secret(msmp_server: FakeMsmpServer) -> None:
    with pytest.raises(MsmpError, match="authentication failed"):
        Msmp.connect("127.0.0.1", msmp_server.port, "x" * 40)

    assert msmp_server.requests == []


def test_secret_must_match_exactly(msmp_server: FakeMsmpServer) -> None:
    with pytest.raises(MsmpError, match="authentication failed"):
        Msmp.connect("127.0.0.1", msmp_server.port, SECRET + "x")


def test_other_http_status(msmp_server: FakeMsmpServer) -> None:
    msmp_server.reject_with = 503

    with pytest.raises(MsmpError, match="can't connect to 127.0.0.1:.*HTTP 503"):
        connect(msmp_server)


def test_connection_refused() -> None:
    port = free_port()

    with pytest.raises(
        MsmpError, match=f"can't connect to 127.0.0.1:{port}: Connection refused"
    ):
        Msmp.connect("127.0.0.1", port, SECRET)


def test_handshake_times_out(silent_port: int) -> None:
    with pytest.raises(MsmpError, match=f"can't connect to 127.0.0.1:{silent_port}"):
        Msmp.connect("127.0.0.1", silent_port, SECRET, timeout=0.2)


def test_not_a_websocket_server() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]

        def answer() -> None:
            conn, _ = listener.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
            conn.close()

        threading.Thread(target=answer, daemon=True).start()

        with pytest.raises(MsmpError, match=f"can't connect to 127.0.0.1:{port}"):
            Msmp.connect("127.0.0.1", port, SECRET, timeout=2)
