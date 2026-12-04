import pytest

from xc_tool import protocol
from xc_tool.protocol import ConfigError


@pytest.mark.parametrize(
    ("raw", "from_id", "index", "address", "payload"),
    [
        (
            b"FROMID=00:08:DC:75:79:8E:N000B[IP=192.168.1.171]\r\n",
            "00:08:DC:75:79:8E",
            None,
            "N000B",
            "IP=192.168.1.171",
        ),
        (b"FROMID=LOBBY:N000B[PORTIN=5000]", "LOBBY", None, "N000B", "PORTIN=5000"),
        (b"N000B[IP=192.168.1.171]\x00", None, None, "N000B", "IP=192.168.1.171"),
        (b"#00001:FROMID=LOBBY:N000B[IP=192.168.1.171]@>", "LOBBY", 1, "N000B", "IP=192.168.1.171"),
        (b"#00012:X001B[Dz=XX]\r", None, 12, "X001B", "Dz=XX"),
        (b"FROMID=UNIT1:X001B[Dz=03]", "UNIT1", None, "X001B", "Dz=03"),
        (b"FROMID=A:B:N000B[ACK]", "A:B", None, "N000B", "ACK"),
    ],
)
def test_parse(raw, from_id, index, address, payload):
    msg = protocol.parse(raw)
    assert msg is not None
    assert (msg.from_id, msg.index, msg.address, msg.payload) == (from_id, index, address, payload)


@pytest.mark.parametrize("raw", [b"", b"hello", b"N000B IP=1", b"FROMID=X:garbage]"])
def test_parse_rejects(raw):
    assert protocol.parse(raw) is None


def test_key_value():
    msg = protocol.parse(b"N000B[MAC=34:C9:08:ED:90:2A]")
    assert msg.key_value() == ("MAC", "34:C9:08:ED:90:2A")
    assert protocol.parse(b"N000B[NACK]").key_value() == ("NACK", None)


def test_command():
    assert protocol.command("MAC?") == "N000B[MAC?]"
    assert protocol.command("BLINK!", to_id="ABC") == "TOID=ABC:N000B[BLINK!]"
    assert protocol.identify("CONFIGURED") == "N000B[IDENTIFY=CONFIGURED]"
    with pytest.raises(ValueError):
        protocol.identify("SOME")


def test_validators():
    assert protocol.validate_ip(" 192.168.1.172 ") == "192.168.1.172"
    assert protocol.validate_netmask("255.255.254.0") == "255.255.254.0"
    assert protocol.validate_port("4999") == 4999
    for bad in ("300.1.1.1", "abc"):
        with pytest.raises(ConfigError):
            protocol.validate_ip(bad)
    with pytest.raises(ConfigError):
        protocol.validate_netmask("255.0.255.0")
    for bad in ("0", "65536", "x"):
        with pytest.raises(ConfigError):
            protocol.validate_port(bad)


@pytest.mark.parametrize(
    ("value", "arg", "data"),
    [
        ("none", "", b""),
        ("00", "00", b"\x00"),
        ("CR", "CR", b"\r"),
        ("lf", "LF", b"\n"),
        ("CRLF", "CRLF", b"\r\n"),
        ("@", "@", b"@"),
        ("@>", "@|>", b"@>"),
        ("@|>", "@|>", b"@>"),
    ],
)
def test_termination(value, arg, data):
    assert protocol.validate_termination(value) == arg
    assert protocol.termination_bytes(arg) == data


@pytest.mark.parametrize("value", ["", "abc", "[", " "])
def test_termination_rejects(value):
    with pytest.raises(ConfigError):
        protocol.validate_termination(value)


def test_controller_id():
    assert protocol.validate_controller_id(" SEC1 ") == "SEC1"
    assert protocol.validate_controller_id("00:08:DC:75:79:8E") == "00:08:DC:75:79:8E"
    for bad in ("", "x" * 25, "A B", "A[1]", "Ä"):
        with pytest.raises(ConfigError):
            protocol.validate_controller_id(bad)


def test_runtime_hours():
    assert protocol.runtime_hours("00168HOUR") == 168
    assert protocol.runtime_hours("00000HOUR") == 0
    assert protocol.runtime_hours("garbage") is None
    assert protocol.runtime_hours(None) is None
