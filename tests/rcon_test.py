import socket

import pytest
from fake_rcon import FakeRconServer, packet

from mctl.rcon import MAX_BODY, Rcon, RconError, encode


def connect(server: FakeRconServer, timeout: float = 5.0) -> Rcon:
    return Rcon.connect("127.0.0.1", server.port, server.password, timeout=timeout)


def free_port() -> int:
    """A localhost port that nothing is listening on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


def test_encode_layout() -> None:
    assert encode(7, 2, b"list") == (
        b"\x0e\x00\x00\x00"  # length: 4 + 4 + 4 + 2
        b"\x07\x00\x00\x00"  # request id
        b"\x02\x00\x00\x00"  # type: command
        b"list\x00\x00"
    )


# --- commands --------------------------------------------------------------


def test_command_returns_reply(rcon_server: FakeRconServer) -> None:
    with connect(rcon_server) as rcon:
        assert rcon.command("list") == "ran list"

    assert rcon_server.commands == ["list"]


def test_several_commands_on_one_connection(rcon_server: FakeRconServer) -> None:
    with connect(rcon_server) as rcon:
        replies = [rcon.command(f"say {n}") for n in range(3)]

    assert replies == ["ran say 0", "ran say 1", "ran say 2"]
    assert rcon_server.dropped == 0


def test_empty_reply(rcon_server: FakeRconServer) -> None:
    rcon_server.handler = lambda command: ""

    with connect(rcon_server) as rcon:
        assert rcon.command("say hi") == ""


@pytest.mark.parametrize("size", [4095, 4096, 4097, 6799, 4096 * 3 + 1])
def test_reply_split_across_packets(rcon_server: FakeRconServer, size: int) -> None:
    reply = "".join(chr(ord("a") + n % 26) for n in range(size))
    rcon_server.handler = lambda command: reply

    with connect(rcon_server) as rcon:
        assert rcon.command("help") == reply


def test_utf8_character_split_across_packets(rcon_server: FakeRconServer) -> None:
    # "é" is two bytes in UTF-8; this puts one in each packet.
    reply = "a" * 4095 + "é" + "b"
    rcon_server.handler = lambda command: reply

    with connect(rcon_server) as rcon:
        assert rcon.command("help") == reply


def test_utf8_command(rcon_server: FakeRconServer) -> None:
    with connect(rcon_server) as rcon:
        assert rcon.command("say café") == "ran say café"


def test_longest_command_fits(rcon_server: FakeRconServer) -> None:
    command = "x" * MAX_BODY

    with connect(rcon_server) as rcon:
        assert rcon.command(command) == f"ran {command}"

    assert rcon_server.dropped == 0


def test_command_too_long_is_not_sent(rcon_server: FakeRconServer) -> None:
    with connect(rcon_server) as rcon:
        with pytest.raises(RconError, match="request is 1447 bytes; the limit is 1446"):
            rcon.command("x" * (MAX_BODY + 1))

        assert rcon.command("list") == "ran list"

    assert rcon_server.commands == ["list"]


def test_limit_counts_bytes_not_characters(rcon_server: FakeRconServer) -> None:
    with connect(rcon_server) as rcon, pytest.raises(RconError, match="1448 bytes"):
        rcon.command("é" * 724)


# --- connecting --------------------------------------------------------------


def test_wrong_password(rcon_server: FakeRconServer) -> None:
    with pytest.raises(RconError, match="authentication failed"):
        Rcon.connect("127.0.0.1", rcon_server.port, "wrong")


def test_unexpected_auth_reply_id(rcon_server: FakeRconServer) -> None:
    rcon_server.auth_reply_id = 99

    with pytest.raises(RconError, match="unexpected auth reply id 99"):
        connect(rcon_server)


def test_connection_refused() -> None:
    port = free_port()

    with pytest.raises(RconError, match=f"can't connect to 127.0.0.1:{port}"):
        Rcon.connect("127.0.0.1", port, "secret")


# --- broken replies ------------------------------------------------------------


def test_server_closes_mid_reply(rcon_server: FakeRconServer) -> None:
    def respond(sock: socket.socket, request_id: int) -> None:
        sock.sendall(packet(request_id, 0, b"partial")[:9])
        sock.shutdown(socket.SHUT_RDWR)

    rcon_server.respond = respond

    with connect(rcon_server) as rcon:
        with pytest.raises(RconError, match="connection closed by the server"):
            rcon.command("list")


@pytest.mark.parametrize("length", [5, 4096 + 11, -1])
def test_bad_packet_length(rcon_server: FakeRconServer, length: int) -> None:
    def respond(sock: socket.socket, request_id: int) -> None:
        sock.sendall(length.to_bytes(4, "little", signed=True))

    rcon_server.respond = respond

    with connect(rcon_server) as rcon:
        with pytest.raises(RconError, match=f"invalid packet length: {length}"):
            rcon.command("list")


def test_reply_for_another_request(rcon_server: FakeRconServer) -> None:
    def respond(sock: socket.socket, request_id: int) -> None:
        sock.sendall(packet(42, 0, b"not yours"))

    rcon_server.respond = respond

    with connect(rcon_server) as rcon:
        with pytest.raises(RconError, match="reply id 42, expected 2"):
            rcon.command("list")


def test_wrong_id_after_first_packet(rcon_server: FakeRconServer) -> None:
    def respond(sock: socket.socket, request_id: int) -> None:
        sock.sendall(packet(request_id, 0, b"first"))
        sock.recv(1460)  # the client's marker
        sock.sendall(packet(42, 0, b"stray"))

    rcon_server.respond = respond

    with connect(rcon_server) as rcon:
        with pytest.raises(RconError, match="reply id 42, expected 2"):
            rcon.command("list")


def test_no_reply_times_out(rcon_server: FakeRconServer) -> None:
    rcon_server.respond = lambda sock, request_id: None

    with connect(rcon_server, timeout=0.2) as rcon:
        with pytest.raises(RconError, match="recv failed: timed out"):
            rcon.command("list")


def test_command_after_close(rcon_server: FakeRconServer) -> None:
    with connect(rcon_server) as rcon:
        pass

    with pytest.raises(RconError, match="send failed"):
        rcon.command("list")
