from __future__ import annotations

import base64
import threading
import time

import pytest
import serial

from serial_mcp.core import (
    MAX_BURST_FRAMES,
    MAX_BURST_INTERVAL_MS,
    MAX_CYCLE_REPEAT,
    MAX_PENDING_READS,
    MAX_PENDING_WRITES,
    MAX_READ_BYTES,
    MAX_WRITE_BYTES,
    READER_TIMEOUT,
    WRITE_TIMEOUT,
    SerialConfig,
    SerialError,
    SerialManager,
    decode_text,
    encode_payload,
    format_hex,
    normalize_line_ending,
    parse_hex,
)

from .fakes import FakeSerialFactory, wait_for


def make_manager(factory: FakeSerialFactory | None = None, **kwargs):
    factory = factory or FakeSerialFactory()
    events: list[dict] = []
    manager = SerialManager(
        on_event=events.append,
        serial_factory=factory,
        port_lister=kwargs.pop("port_lister", lambda: []),
        **kwargs,
    )
    return manager, factory, events


def wait_rx(manager: SerialManager, count: int) -> None:
    wait_for(lambda: manager.status()["rx_bytes"] >= count, message=f"未收到 {count} 字节")


# ---------------------------------------------------------------------------
# 编解码与配置校验
# ---------------------------------------------------------------------------


def test_encode_payload_text_and_line_endings():
    assert encode_payload("hello") == b"hello"
    assert encode_payload("你好") == "你好".encode("utf-8")
    assert encode_payload("hello", line_ending="lf") == b"hello\n"
    assert encode_payload("hello", line_ending="crlf") == b"hello\r\n"
    assert encode_payload("hello", line_ending="cr") == b"hello\r"
    assert encode_payload("hello", line_ending="\r\n") == b"hello\r\n"
    assert encode_payload("AT", line_ending="crlf", format="text") == b"AT\r\n"
    assert encode_payload("中文", encoding="gbk") == "中文".encode("gbk")


def test_encode_payload_hex_variants():
    assert parse_hex("48 65 6c 6C 6F") == b"Hello"
    assert parse_hex("48,65-6C:6C_6F") == b"Hello"
    assert parse_hex("0x48 0x65 0x6C") == b"Hel"
    assert parse_hex(r"\x48\x65\x6C") == b"Hel"
    assert parse_hex("  0a\nFF\t") == b"\x0a\xff"
    assert parse_hex("") == b""
    assert encode_payload("01 03 00 0A", format="hex", line_ending="crlf") == b"\x01\x03\x00\x0a\r\n"


def test_encode_payload_base64():
    assert encode_payload("aGVsbG8=", format="base64") == b"hello"
    assert encode_payload(" aGVs bG8 ", format="base64", line_ending="lf") == b"hello\n"
    # 缺少的 padding 会自动补齐
    assert encode_payload("aGVsbG8", format="base64") == b"hello"


@pytest.mark.parametrize(
    ("data", "kwargs"),
    [
        ("", {}),
        ("   ", {"format": "hex"}),
        ("1", {"format": "hex"}),
        ("zz", {"format": "hex"}),
        ("0x1", {"format": "hex"}),
        ("!!!", {"format": "base64"}),
        ("abc", {"format": "unknown"}),
        ("hello", {"line_ending": "newline"}),
        ("中文", {"encoding": "ascii"}),
        ("hello", {"encoding": "no-such-codec"}),
        ("A" * (MAX_WRITE_BYTES + 1), {}),
        ("00" * (MAX_WRITE_BYTES + 1), {"format": "hex"}),
    ],
)
def test_encode_payload_rejects_bad_input(data, kwargs):
    with pytest.raises(SerialError) as info:
        encode_payload(data, **kwargs)
    assert info.value.status_code == 400


def test_encode_payload_limits_exact():
    payload = encode_payload("A" * MAX_WRITE_BYTES)
    assert len(payload) == MAX_WRITE_BYTES
    raw = bytes(range(256)) * (MAX_WRITE_BYTES // 256)
    assert encode_payload(raw.hex(), format="hex") == raw


def test_decode_and_helpers():
    assert format_hex(b"\x00\x0a\xff") == "00 0A FF"
    assert format_hex(b"") == ""
    assert decode_text("你好".encode("utf-8")) == "你好"
    assert decode_text(b"\xff\xfe") == "\ufffd\ufffd"
    assert decode_text("中文".encode("gbk"), "gbk") == "中文"
    assert normalize_line_ending("CRLF") == b"\r\n"
    with pytest.raises(SerialError):
        decode_text(b"x", "bad-codec")


def test_serial_config_validation():
    default = SerialConfig.from_dict({})
    assert default.to_dict() == {
        "baudrate": 115200,
        "bytesize": 8,
        "parity": "N",
        "stopbits": 1,
        "xonxoff": False,
        "rtscts": False,
        "dsrdtr": False,
    }
    cfg = SerialConfig.from_dict(
        {"baudrate": 9600, "bytesize": 7, "parity": "even", "stopbits": 1.5, "rtscts": True}
    )
    assert cfg.parity == "E"
    assert cfg.stopbits == 1.5
    assert cfg.rtscts is True
    assert cfg.to_pyserial_kwargs()["parity"] == serial.PARITY_EVEN
    assert SerialConfig.from_dict({"parity": "odd"}).parity == "O"
    assert SerialConfig.from_dict({"parity": "mark"}).parity == "M"
    assert SerialConfig.from_dict({"parity": "space"}).parity == "S"
    assert SerialConfig.from_dict({"stopbits": 2.0}).stopbits == 2

    bad_values = [
        {"baudrate": 0},
        {"baudrate": -1},
        {"baudrate": True},
        {"baudrate": "115200"},
        {"baudrate": 12_000_001},
        {"bytesize": 4},
        {"bytesize": 9},
        {"bytesize": True},
        {"parity": "X"},
        {"parity": 1},
        {"stopbits": 0},
        {"stopbits": 3},
        {"stopbits": True},
        {"xonxoff": 1},
        {"rtscts": "yes"},
        {"dsrdtr": None},
        {"unknown": 1},
    ]
    for bad in bad_values:
        with pytest.raises(SerialError) as info:
            SerialConfig.from_dict(bad)
        assert info.value.status_code == 400


def test_manager_list_ports_natural_sort():
    manager, _, _ = make_manager(
        port_lister=lambda: [
            {"device": "COM10"},
            {"device": "COM3"},
            {"device": "COM2"},
        ]
    )
    # 注入的 lister 不排序，由 list_serial_ports 排序；这里验证转发
    assert [p["device"] for p in manager.list_ports()] == ["COM10", "COM3", "COM2"]


def test_manager_list_ports_failure():
    def broken():
        raise RuntimeError("registry unavailable")

    manager, _, _ = make_manager(port_lister=broken)
    with pytest.raises(SerialError) as info:
        manager.list_ports()
    assert info.value.status_code == 500
    assert "registry unavailable" in str(info.value)


def test_list_serial_ports_returns_dicts(monkeypatch):
    class Info:
        def __init__(self, device):
            self.device = device
            self.name = device
            self.description = "USB Serial"
            self.hwid = "USB VID:PID=1234:5678"
            self.vid = 0x1234
            self.pid = 0x5678
            self.serial_number = "ABC"
            self.manufacturer = "ACME"
            self.product = "UART"
            self.location = "1-2"

    from serial_mcp import core

    monkeypatch.setattr(core._serial_list_ports, "comports", lambda: [Info("COM10"), Info("COM3"), Info("COM2")])
    ports = core.list_serial_ports()
    assert [p["device"] for p in ports] == ["COM2", "COM3", "COM10"]
    assert ports[0]["vid"] == 0x1234
    assert ports[0]["description"] == "USB Serial"


# ---------------------------------------------------------------------------
# 打开 / 关闭 / 收发
# ---------------------------------------------------------------------------


def test_open_write_read_and_status():
    manager, factory, events = make_manager()
    assert manager.status()["connected"] is False

    status = manager.open(port="COM3", baudrate=115200, parity="e", dtr=True, rts=False)
    fake = factory.last
    assert status["connected"] is True
    assert status["port"] == "COM3"
    assert status["config"]["parity"] == "E"
    assert status["dtr"] is True
    assert status["rts"] is False
    assert fake.port == "COM3"
    assert fake.baudrate == 115200
    assert fake.parity == serial.PARITY_EVEN
    assert fake.timeout == READER_TIMEOUT
    assert fake.write_timeout == WRITE_TIMEOUT

    result = manager.write("hello", line_ending="crlf")
    assert result["ok"] is True
    assert result["bytes_written"] == 7
    assert result["hex"] == "68 65 6C 6C 6F 0D 0A"
    assert result["base64"] == base64.b64encode(b"hello\r\n").decode()
    assert fake.write_chunks == [b"hello\r\n"]
    assert manager.status()["tx_bytes"] == 7

    fake.inject(b"world")
    wait_rx(manager, 5)
    data = manager.read(timeout=0.2)
    assert data["text"] == "world"
    assert data["hex"] == "77 6F 72 6C 64"
    assert data["bytes"] == 5
    assert data["offset"] == 0
    assert data["next_offset"] == 5
    assert data["dropped"] == 0
    assert data["truncated"] is False
    assert data["connected"] is True
    assert data["port"] == "COM3"

    empty = manager.read(timeout=0.03)
    assert empty["bytes"] == 0
    assert empty["hex"] == ""
    assert empty["offset"] == 5
    assert empty["next_offset"] == 5
    assert empty["connected"] is True

    data_events = [e for e in events if e["type"] == "data"]
    assert [(e["direction"], e["text"]) for e in data_events] == [("tx", "hello\r\n"), ("rx", "world")]
    assert all(e["id"] > 0 for e in data_events)
    assert events[0]["type"] == "status"
    assert events[0]["status"]["connected"] is True


def test_open_errors():
    manager, factory, events = make_manager()

    with pytest.raises(SerialError) as info:
        manager.open(port="   ")
    assert info.value.status_code == 400

    with pytest.raises(SerialError) as info:
        manager.open(port="COM3", baudrate=0)
    assert info.value.status_code == 400
    assert factory.instances == []

    factory.open_error = serial.SerialException("could not open port 'COM9': FileNotFoundError(2)")
    with pytest.raises(SerialError) as info:
        manager.open(port="COM9")
    assert info.value.status_code == 409
    assert "无法打开串口 COM9" in str(info.value)
    assert manager.status()["connected"] is False
    assert manager.status()["last_error"] is not None
    assert events[-1]["type"] == "status"

    # 后续成功打开会清理 last_error
    factory.open_error = None
    status = manager.open(port="COM3")
    assert status["connected"] is True
    assert status["last_error"] is None
    assert status["dtr"] is True
    assert status["rts"] is True

    # 已打开时再次打开
    with pytest.raises(SerialError) as info:
        manager.open(port="COM4")
    assert info.value.status_code == 409
    assert "已在连接中" in str(info.value)
    assert len(factory.instances) == 1


def test_open_rejects_bad_pin_types():
    manager, factory, _ = make_manager()
    with pytest.raises(SerialError):
        manager.open(port="COM3", dtr="yes")  # type: ignore[arg-type]
    with pytest.raises(SerialError):
        manager.open(port="COM3", rts=1)  # type: ignore[arg-type]
    assert factory.instances == []
    assert manager.status()["connected"] is False


def test_open_dtr_setter_failure_closes_port():
    manager, factory, _ = make_manager()
    factory.reject_on_open.add("dtr")
    with pytest.raises(SerialError) as info:
        manager.open(port="COM3", dtr=False)
    assert "dtr is not supported" in str(info.value)
    assert factory.last.closed is True
    assert manager.status()["connected"] is False


def test_read_offsets_and_shared_cursor():
    manager, factory, _ = make_manager()
    manager.open(port="COM3")
    fake = factory.last
    fake.inject(b"abcdef")
    wait_rx(manager, 6)

    first = manager.read(since_offset=0, max_bytes=2, timeout=0.05)
    assert (first["text"], first["offset"], first["next_offset"]) == ("ab", 0, 2)
    assert first["truncated"] is True
    # 显式 since_offset 不推进共享游标
    assert manager.status()["read_cursor"] == 0

    second = manager.read(since_offset=first["next_offset"], max_bytes=2, timeout=0.05)
    assert (second["text"], second["offset"], second["next_offset"]) == ("cd", 2, 4)
    assert second["truncated"] is True

    implicit = manager.read(max_bytes=2, timeout=0.05)
    assert (implicit["text"], implicit["offset"], implicit["next_offset"]) == ("ab", 0, 2)
    assert manager.status()["read_cursor"] == 2

    rest = manager.read(max_bytes=10, timeout=0.05)
    assert (rest["text"], rest["offset"], rest["next_offset"]) == ("cdef", 2, 6)
    assert rest["truncated"] is False
    assert manager.status()["read_cursor"] == 6

    again = manager.read(since_offset=0, max_bytes=100, timeout=0.05)
    assert again["text"] == "abcdef"

    nothing = manager.read(timeout=0.02)
    assert nothing["bytes"] == 0
    assert nothing["offset"] == 6


def test_read_validation():
    manager, factory, _ = make_manager()
    with pytest.raises(SerialError) as info:
        manager.read()
    assert info.value.status_code == 409

    manager.open(port="COM3")
    for kwargs in (
        {"timeout": -0.1},
        {"timeout": 61},
        {"timeout": True},
        {"timeout": "1"},
        {"max_bytes": 0},
        {"max_bytes": MAX_READ_BYTES + 1},
        {"max_bytes": 1.5},
        {"max_bytes": True},
        {"since_offset": -1},
        {"since_offset": 1.2},
        {"since_offset": True},
        {"encoding": "bad-codec"},
    ):
        with pytest.raises(SerialError) as info:
            manager.read(**kwargs)
        assert info.value.status_code == 400, kwargs
    with pytest.raises(SerialError) as info:
        manager.read(encoding="")
    assert info.value.status_code == 400
    assert factory.last.closed is False


def test_read_waits_for_new_data_and_wakes_immediately():
    manager, factory, _ = make_manager()
    manager.open(port="COM3")
    fake = factory.last

    results: list[dict] = []
    errors: list[BaseException] = []

    def reader():
        try:
            results.append(manager.read(timeout=2.0))
        except BaseException as exc:  # pragma: no cover - 失败时记录
            errors.append(exc)

    thread = threading.Thread(target=reader)
    started = time.monotonic()
    thread.start()
    time.sleep(0.08)
    assert thread.is_alive()
    fake.inject(b"late")
    thread.join(timeout=1.5)
    elapsed = time.monotonic() - started
    assert not errors
    assert results[0]["text"] == "late"
    assert elapsed < 1.0


def test_read_returns_buffered_data_after_unexpected_disconnect_then_errors():
    manager, factory, events = make_manager()
    manager.open(port="COM3")
    fake = factory.last
    fake.inject(b"last")
    wait_rx(manager, 4)

    fake.unplug(serial.SerialException("设备已拔出"))
    wait_for(lambda: manager.status()["connected"] is False)
    status = manager.status()
    assert "连接中断" in status["last_error"]
    assert "设备已拔出" in status["last_error"]
    assert any(e["type"] == "status" and not e["status"]["connected"] for e in events)

    drained = manager.read(timeout=0.05)
    assert drained["text"] == "last"
    assert drained["connected"] is False
    assert "设备已拔出" in drained["last_error"]

    with pytest.raises(SerialError) as info:
        manager.read(timeout=0.05)
    assert info.value.status_code == 409
    assert "连接已断开" in str(info.value)


def test_read_wakes_and_raises_when_unplugged_without_data():
    manager, factory, _ = make_manager()
    manager.open(port="COM3")
    fake = factory.last
    errors: list[BaseException] = []

    def reader():
        try:
            manager.read(timeout=2.0)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=reader)
    thread.start()
    time.sleep(0.05)
    start = time.monotonic()
    fake.unplug(serial.SerialException("USB 断开"))
    thread.join(timeout=1.5)
    assert not thread.is_alive()
    assert time.monotonic() - start < 1.0
    assert len(errors) == 1 and isinstance(errors[0], SerialError)
    assert "连接已断开" in str(errors[0])


def test_rx_buffer_overflow_sets_dropped_and_offset():
    manager, factory, _ = make_manager(rx_buffer_limit=64 * 1024)
    manager.open(port="COM3")
    fake = factory.last
    payload = bytes((i % 251) for i in range(70_000))
    # 分块注入，避免单事件过大
    for offset in range(0, len(payload), 5000):
        fake.inject(payload[offset : offset + 5000])
    wait_rx(manager, len(payload))

    status = manager.status()
    assert status["rx_total"] == len(payload)
    assert status["rx_buffer_start"] == len(payload) - 64 * 1024
    expected_start = len(payload) - 64 * 1024

    chunk = manager.read(since_offset=0, max_bytes=100, timeout=0.05)
    assert chunk["bytes"] == 100
    assert chunk["offset"] == expected_start
    assert chunk["dropped"] == expected_start
    assert chunk["next_offset"] == expected_start + 100
    assert bytes.fromhex(chunk["hex"]) == payload[expected_start : expected_start + 100]
    assert chunk["truncated"] is True

    tail = manager.read(since_offset=expected_start, max_bytes=64 * 1024, timeout=0.05)
    assert tail["dropped"] == 0
    assert tail["bytes"] == 64 * 1024
    assert tail["truncated"] is False
    assert bytes.fromhex(tail["hex"]) == payload[expected_start:]


def test_flush_input_discards_buffer_and_reports_dropped():
    manager, factory, _ = make_manager()
    manager.open(port="COM3")
    fake = factory.last
    fake.inject(b"stale")
    wait_rx(manager, 5)

    result = manager.flush("input")
    assert result == {
        "ok": True,
        "flushed": "input",
        "rx_total": 5,
        "rx_buffer_start": 5,
        "read_cursor": 0,
    }
    assert fake.reset_input_calls == 1
    assert fake.reset_output_calls == 0

    nothing = manager.read(since_offset=0, timeout=0.02)
    assert nothing["bytes"] == 0
    assert nothing["dropped"] == 5
    assert nothing["offset"] == 5
    assert nothing["next_offset"] == 5

    fake.inject(b"new")
    wait_rx(manager, 8)
    fresh = manager.read(since_offset=0, timeout=0.2)
    assert fresh["text"] == "new"
    assert fresh["offset"] == 5
    assert fresh["next_offset"] == 8
    assert fresh["dropped"] == 5

    manager.flush("output")
    assert fake.reset_output_calls == 1
    manager.flush("both")
    assert fake.reset_input_calls == 2
    assert fake.reset_output_calls == 2
    with pytest.raises(SerialError) as info:
        manager.flush("bad")
    assert info.value.status_code == 400


def test_unexpected_read_error_during_wait_returns_buffered_data():
    manager, factory, _ = make_manager()
    manager.open(port="COM3")
    fake = factory.last
    fake.inject(b"abc")
    wait_rx(manager, 3)

    fake.unplug()
    wait_for(lambda: manager.status()["connected"] is False)
    # 即使连接已断开，尚未读取的缓冲数据仍可取出一次
    result = manager.read(since_offset=0, timeout=0.02)
    assert result["text"] == "abc"
    assert result["connected"] is False


# ---------------------------------------------------------------------------
# 写入失败 / 配置 / 控制线
# ---------------------------------------------------------------------------


def test_write_errors():
    manager, factory, _ = make_manager()
    with pytest.raises(SerialError) as info:
        manager.write("hello")
    assert info.value.status_code == 409

    manager.open(port="COM3")
    fake = factory.last

    fake.write_error = serial.SerialTimeoutException("Write timeout")
    with pytest.raises(SerialError) as info:
        manager.write("hello")
    assert "写入超时" in str(info.value)
    assert manager.status()["connected"] is True
    assert fake.write_chunks == []

    fake.write_error = None
    # 写入路径不再自动调用 pyserial 的阻塞式 flush（Windows 下会 50ms 轮询 out_waiting）
    fake.flush_error = serial.SerialException("flush should not be called")
    written = manager.write("ok")
    assert written["bytes_written"] == 2
    assert fake.flush_error is not None
    assert manager.status()["connected"] is True
    fake.flush_error = None

    fake.write_error = serial.SerialException("ClearCommError failed")
    with pytest.raises(SerialError) as info:
        manager.write("hello")
    assert "写入串口失败" in str(info.value)
    assert manager.status()["connected"] is False
    assert "连接中断" in manager.status()["last_error"]

    with pytest.raises(SerialError) as info:
        manager.write("hello")
    assert "未打开" in str(info.value)


def test_write_uses_format_and_encoding():
    manager, factory, _ = make_manager()
    manager.open(port="COM3")
    fake = factory.last

    manager.write("01 0A FF", format="hex")
    manager.write("aGVsbG8=", format="base64", line_ending="lf")
    manager.write("中文", format="text", encoding="gbk")
    manager.write("AT", line_ending="crlf")
    assert fake.write_chunks == [
        b"\x01\x0a\xff",
        b"hello\n",
        "中文".encode("gbk"),
        b"AT\r\n",
    ]
    assert manager.status()["tx_bytes"] == sum(len(c) for c in fake.write_chunks)


def test_write_burst_zero_interval_combines_and_repeats():
    manager, factory, events = make_manager()
    manager.open(port="COM3")
    result = manager.write_burst("01 02", format="hex", repeat=3, source="mcp-stdio")
    assert result["ok"] is True
    assert result["frames_sent"] == 3
    assert result["bytes_written"] == 6
    assert result["source"] == "mcp-stdio"
    assert result["elapsed_ms"] >= 0
    fake = factory.last
    assert bytes(fake.written) == b"\x01\x02" * 3
    assert len(fake.write_chunks) == 1  # interval_ms=0 时合并为连续块写入
    tx_events = [e for e in events if e.get("type") == "data" and e.get("direction") == "tx"]
    assert len(tx_events) == 1
    assert tx_events[0]["hex"] == "01 02 01 02 01 02"
    assert tx_events[0]["source"] == "mcp-stdio"
    assert manager.status()["tx_bytes"] == 6


def test_write_burst_frames_sequence_chunking_and_events():
    manager, factory, events = make_manager()
    manager.open(port="COM3")
    result = manager.write_burst(
        frames=["AT", "AT+GMR"],
        format="text",
        line_ending="crlf",
        repeat=2,
        source="rest",
    )
    assert result["frames_sent"] == 4
    expected = (b"AT\r\n" + b"AT+GMR\r\n") * 2
    assert result["bytes_written"] == len(expected)
    fake = factory.last
    assert bytes(fake.written) == expected
    assert len(fake.write_chunks) == 1

    # 超过 4KB 时自动分块连续写入，每块记录一条 TX 事件
    before_events = len([e for e in events if e.get("type") == "data"])
    big = manager.write_burst(frames=["A" * 100], repeat=100, source="sequence")
    assert big["frames_sent"] == 100
    assert big["bytes_written"] == 10_000
    assert len(fake.write_chunks) >= 3
    assert max(len(chunk) for chunk in fake.write_chunks) <= 4096 + 100
    assert bytes(fake.written) == expected + b"A" * 10_000
    new_events = [e for e in events if e.get("type") == "data"][before_events:]
    assert len(new_events) == len(fake.write_chunks) - 1  # 除去前面 AT 序列占用的 1 个块
    assert all(e["source"] == "sequence" for e in new_events)


def test_write_burst_interval_sends_frames_with_server_timing():
    manager, factory, events = make_manager()
    manager.open(port="COM3")
    result = manager.write_burst(
        frames=["A", "B", "C"], interval_ms=5.0, source="sequence"
    )
    assert result["frames_sent"] == 3
    assert result["bytes_written"] == 3
    fake = factory.last
    assert fake.write_chunks == [b"A", b"B", b"C"]
    # 2 个 5ms 间隔（允许少量调度误差，但必须确实做了服务端等待）
    assert result["elapsed_ms"] >= 7.0
    assert result["average_interval_ms"] >= 3.5
    tx_events = [e for e in events if e.get("type") == "data" and e.get("direction") == "tx"]
    assert len(tx_events) == 1
    assert tx_events[0]["text"] == "ABC"
    assert tx_events[0]["source"] == "sequence"


def test_write_burst_validation_and_limits():
    manager, factory, _ = make_manager()
    manager.open(port="COM3", baudrate=300)
    fake = factory.last

    with pytest.raises(SerialError) as info:
        manager.write_burst(frames=[])
    assert info.value.status_code == 400
    with pytest.raises(SerialError) as info:
        manager.write_burst("AT", frames=["AT"])
    assert "二选一" in str(info.value)
    with pytest.raises(SerialError) as info:
        manager.write_burst("AT", repeat=0)
    assert info.value.status_code == 400
    with pytest.raises(SerialError) as info:
        manager.write_burst("AT", repeat=MAX_BURST_FRAMES + 1)
    assert "总帧数" in str(info.value)
    with pytest.raises(SerialError) as info:
        manager.write_burst("AT", interval_ms=-1)
    assert info.value.status_code == 400
    with pytest.raises(SerialError) as info:
        manager.write_burst("AT", interval_ms=MAX_BURST_INTERVAL_MS + 1)
    assert info.value.status_code == 400
    with pytest.raises(SerialError) as info:
        manager.write_burst(frames=["A", "B", "C"], interval_ms=40_000)
    assert "超过上限" in str(info.value)
    with pytest.raises(SerialError) as info:
        manager.write_burst("zz", format="hex")
    assert "HEX" in str(info.value)
    # 300 波特率下 2000 字节至少需要 60 秒以上，应提前拒绝而不是长时间占用串口
    with pytest.raises(SerialError) as info:
        manager.write_burst(frames=["x" * 500], repeat=4)
    assert "至少需要" in str(info.value)
    assert fake.write_chunks == []
    assert manager.status()["connected"] is True
    assert fake.flush_error is None


def test_write_cycle_sends_group_immediately_and_repeats_with_period():
    manager, factory, events = make_manager()
    manager.open(port="COM3", baudrate=115200)
    steps = [
        {"data": "tpl", "format": "text", "line_ending": "cr", "delay_ms": 0},
        {"data": "slp", "format": "text", "line_ending": "cr", "delay_ms": 0},
        {"data": "tpl", "format": "text", "line_ending": "cr", "delay_ms": 0},
        {"data": "03", "format": "hex", "line_ending": "cr", "delay_ms": 0},
    ]
    group = b"tpl\rslp\rtpl\r\x03\r"
    result = manager.write_cycle(steps, repeat=4, period_ms=15, source="sequence")
    assert result["ok"] is True
    assert result["cycles_completed"] == 4
    assert result["cycles_planned"] == 4
    assert result["steps_per_cycle"] == 4
    assert result["frames_sent"] == 16
    assert result["bytes_written"] == len(group) * 4
    assert result["cancelled"] is False
    assert result["source"] == "sequence"
    # 3 个 15ms 组周期，首组立即发送
    assert result["elapsed_ms"] >= 35.0
    assert result["average_period_ms"] >= 10.0
    fake = factory.last
    assert bytes(fake.written) == group * 4
    assert fake.write_chunks == [group] * 4  # 每组无步骤延时时合并为一次连续写入
    tx_events = [e for e in events if e.get("type") == "data" and e.get("direction") == "tx"]
    assert len(tx_events) == 4
    assert tx_events[0]["hex"] == "74 70 6C 0D 73 6C 70 0D 74 70 6C 0D 03 0D"
    assert all(e["source"] == "sequence" for e in tx_events)


def test_write_cycle_step_delays_and_stop_cancellation():
    manager, factory, _ = make_manager()
    manager.open(port="COM3", baudrate=115200)
    result = manager.write_cycle(
        [
            {"data": "A", "line_ending": "cr", "delay_ms": 5},
            {"data": "B", "line_ending": "none", "delay_ms": 0},
        ]
    )
    assert result["cycles_completed"] == 1
    assert result["frames_sent"] == 2
    assert result["bytes_written"] == 3
    assert result["elapsed_ms"] >= 3.5
    fake = factory.last
    assert fake.write_chunks == [b"A\r", b"B"]

    # 运行中可从外部请求停止
    cancel_result: dict = {}
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            cancel_result.update(
                manager.write_cycle([{"data": "X"}], repeat=100, period_ms=20, source="sequence")
            )
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    wait_for(lambda: manager._active_cycle_cancel is not None, timeout=2.0)
    time.sleep(0.06)
    stopped = manager.stop_cycle()
    assert stopped == {"ok": True, "stopping": True}
    thread.join(timeout=3.0)
    assert not thread.is_alive()
    assert not errors
    assert cancel_result["cancelled"] is True
    assert 0 < cancel_result["cycles_completed"] < 100
    assert cancel_result["elapsed_ms"] < 1000.0
    assert manager.stop_cycle() == {"ok": True, "stopping": False}


def test_write_cycle_validation_and_limits():
    manager, factory, _ = make_manager()
    manager.open(port="COM3", baudrate=115200)
    fake = factory.last

    with pytest.raises(SerialError) as info:
        manager.write_cycle([])
    assert info.value.status_code == 400
    with pytest.raises(SerialError) as info:
        manager.write_cycle([{"data": "x"}] * 31)
    assert "步骤数量" in str(info.value)
    with pytest.raises(SerialError) as info:
        manager.write_cycle([{"format": "text"}])
    assert "data" in str(info.value)
    with pytest.raises(SerialError) as info:
        manager.write_cycle([{"data": "x", "delay_ms": -1}])
    assert info.value.status_code == 400
    with pytest.raises(SerialError) as info:
        manager.write_cycle([{"data": "x"}], repeat=0)
    assert info.value.status_code == 400
    with pytest.raises(SerialError) as info:
        manager.write_cycle([{"data": "x"}], repeat=MAX_CYCLE_REPEAT + 1)
    assert info.value.status_code == 400
    with pytest.raises(SerialError) as info:
        manager.write_cycle([{"data": "x"}], period_ms=-1)
    assert info.value.status_code == 400
    with pytest.raises(SerialError) as info:
        manager.write_cycle([{"data": "x"}], repeat=4, period_ms=30_000)
    assert "超过上限" in str(info.value)
    with pytest.raises(SerialError) as info:
        manager.write_cycle(
            [{"data": "x", "delay_ms": 300_000}, {"data": "y"}], repeat=2
        )
    assert "步骤延时累计" in str(info.value)
    with pytest.raises(SerialError) as info:
        manager.write_cycle([{"data": "zz", "format": "hex"}])
    assert "HEX" in str(info.value)
    assert fake.write_chunks == []
    assert manager.status()["connected"] is True

    # 低波特率下按线速估算超过 60 秒时提前拒绝
    manager.close()
    manager.open(port="COM3", baudrate=300)
    fake = factory.last
    with pytest.raises(SerialError) as info:
        manager.write_cycle([{"data": "x" * 500}], repeat=4)
    assert "至少需要" in str(info.value)
    assert fake.write_chunks == []


def test_concurrent_writes_do_not_interleave():
    manager, factory, _ = make_manager()
    manager.open(port="COM3")
    fake = factory.last
    fake.write_delay = 0.005

    threads = [threading.Thread(target=manager.write, args=(f"msg-{i}",)) for i in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=2.0)
    assert sorted(fake.write_chunks) == sorted(f"msg-{i}".encode() for i in range(10))
    assert manager.status()["tx_bytes"] == sum(len(c) for c in fake.write_chunks)


def test_write_queue_is_bounded_under_backpressure():
    manager, factory, _ = make_manager()
    manager.open(port="COM3")
    fake = factory.last
    fake.write_delay = 0.03

    total = MAX_PENDING_WRITES + 6
    barrier = threading.Barrier(total)
    results: list[dict] = []
    errors: list[SerialError] = []
    guard = threading.Lock()

    def worker(index: int) -> None:
        barrier.wait()
        try:
            result = manager.write(f"m{index}")
            with guard:
                results.append(result)
        except SerialError as exc:
            with guard:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(total)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5.0)
    assert not any(thread.is_alive() for thread in threads)

    assert len(results) == MAX_PENDING_WRITES
    assert len(errors) == total - MAX_PENDING_WRITES
    assert all(exc.status_code == 429 for exc in errors)
    assert "发送队列繁忙" in str(errors[0])
    assert manager.status()["tx_bytes"] == sum(r["bytes_written"] for r in results)

    # 拒绝请求后计数必须恢复，后续发送正常
    fake.write_delay = 0
    assert manager.write("after")["bytes_written"] == 5
    assert len(fake.write_chunks) == MAX_PENDING_WRITES + 1


def test_read_waiters_are_bounded_under_backpressure():
    manager, _, _ = make_manager()
    manager.open(port="COM3")
    total = MAX_PENDING_READS + 5
    barrier = threading.Barrier(total)
    results: list[dict] = []
    errors: list[SerialError] = []
    guard = threading.Lock()

    def worker() -> None:
        barrier.wait()
        try:
            result = manager.read(timeout=0.2)
            with guard:
                results.append(result)
        except SerialError as exc:
            with guard:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(total)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3.0)
    assert not any(thread.is_alive() for thread in threads)
    assert len(results) == MAX_PENDING_READS
    assert all(r["bytes"] == 0 for r in results)
    assert len(errors) == total - MAX_PENDING_READS
    assert all(exc.status_code == 429 for exc in errors)
    assert "读取队列繁忙" in str(errors[0])
    # 释放名额后可以继续读取
    assert manager.read(timeout=0.01)["bytes"] == 0


def test_concurrent_writes_emit_events_in_id_order():
    manager, factory, events = make_manager()
    manager.open(port="COM3")
    fake = factory.last
    fake.write_delay = 0.002
    threads = [threading.Thread(target=manager.write, args=(f"x{i}",)) for i in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3.0)
    tx_events = [e for e in events if e["type"] == "data" and e["direction"] == "tx"]
    assert len(tx_events) == 12
    assert [e["id"] for e in tx_events] == sorted(e["id"] for e in tx_events)


def test_configure_updates_and_reports():
    manager, factory, events = make_manager()
    with pytest.raises(SerialError) as info:
        manager.configure(baudrate=9600)
    assert info.value.status_code == 409

    manager.open(port="COM3", baudrate=115200)
    fake = factory.last
    status = manager.configure(baudrate=9600, parity="odd", stopbits=1.5, bytesize=7, rtscts=True)
    assert fake.baudrate == 9600
    assert fake.parity == serial.PARITY_ODD
    assert fake.stopbits == 1.5
    assert fake.bytesize == 7
    assert fake.rtscts is True
    assert status["config"]["baudrate"] == 9600
    assert status["config"]["parity"] == "O"
    assert status["config"]["stopbits"] == 1.5
    assert status["config"]["rtscts"] is True
    assert status["connected"] is True
    assert events[-1] == {"type": "status", "status": status}

    # 不传任何字段时直接返回当前状态
    before = len(events)
    same = manager.configure()
    assert same["config"]["baudrate"] == 9600
    assert len(events) == before

    with pytest.raises(SerialError) as info:
        manager.configure(parity="X")
    assert info.value.status_code == 400
    assert manager.status()["config"]["parity"] == "O"


def test_configure_rolls_back_on_failure():
    manager, factory, _ = make_manager()
    manager.open(port="COM3", baudrate=115200, parity="N")
    fake = factory.last
    fake.reject_attrs.add("dsrdtr")

    with pytest.raises(SerialError) as info:
        manager.configure(baudrate=57600, parity="E", dsrdtr=True)
    assert "应用串口配置失败" in str(info.value)
    # 已成功的字段回滚
    assert fake.baudrate == 115200
    assert fake.parity == serial.PARITY_NONE
    assert fake.dsrdtr is False
    status = manager.status()
    assert status["config"]["baudrate"] == 115200
    assert status["config"]["parity"] == "N"
    assert status["config"]["dsrdtr"] is False


def test_set_control():
    manager, factory, events = make_manager()
    with pytest.raises(SerialError) as info:
        manager.set_control(dtr=True)
    assert info.value.status_code == 409

    manager.open(port="COM3")
    fake = factory.last
    status = manager.set_control(dtr=False)
    assert fake.dtr is False
    assert fake.rts is True
    assert status["dtr"] is False
    assert status["rts"] is True

    status = manager.set_control(rts=False, dtr=True)
    assert status["dtr"] is True and status["rts"] is False
    assert events[-1]["type"] == "status"

    with pytest.raises(SerialError) as info:
        manager.set_control()
    assert info.value.status_code == 400

    fake.reject_attrs.add("rts")
    with pytest.raises(SerialError) as info:
        manager.set_control(rts=True)
    assert "控制 DTR/RTS 失败" in str(info.value)
    assert manager.status()["connected"] is True


# ---------------------------------------------------------------------------
# 历史与关闭
# ---------------------------------------------------------------------------


def test_history_filters_and_limits():
    manager, factory, _ = make_manager(history_limit=10)
    manager.open(port="COM3")
    fake = factory.last
    for i in range(12):
        manager.write(f"m{i}")

    history = manager.history(limit=100)
    assert len(history) == 10
    assert [e["text"] for e in history] == [f"m{i}" for i in range(2, 12)]
    ids = [e["id"] for e in history]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)

    after = manager.history(after_id=ids[5], limit=100)
    assert [e["id"] for e in after] == ids[6:]
    limited = manager.history(after_id=0, limit=3)
    assert [e["id"] for e in limited] == ids[-3:]

    fake.inject(b"x")
    wait_rx(manager, 1)
    rx = [e for e in manager.history(limit=100) if e["direction"] == "rx"]
    assert len(rx) == 1 and rx[0]["hex"] == "78"


def test_history_respects_byte_limit():
    manager, factory, _ = make_manager(history_limit=1000, history_bytes_limit=64 * 1024)
    manager.open(port="COM3")
    for _ in range(20):
        manager.write("A" * 5000)
    history = manager.history(limit=1000)
    assert sum(e["size"] for e in history) <= 64 * 1024
    assert len(history) >= 13
    assert history[-1]["size"] == 5000


def test_close_is_idempotent_and_cleans_up():
    manager, factory, events = make_manager()
    manager.open(port="COM3")
    fake = factory.last
    fake.inject(b"x")
    wait_rx(manager, 1)

    closed = manager.close()
    assert closed["connected"] is False
    assert closed["port"] == "COM3"
    assert closed["config"]["baudrate"] == 115200
    assert closed["dtr"] is None and closed["rts"] is None
    assert closed["connected_at"] is None
    assert closed["last_error"] is None
    assert fake.closed is True
    assert events[-1] == {"type": "status", "status": closed}

    count_events = len(events)
    again = manager.close()
    assert again["connected"] is False
    assert len(events) == count_events

    with pytest.raises(SerialError) as info:
        manager.write("x")
    assert info.value.status_code == 409
    with pytest.raises(SerialError) as info:
        manager.read()
    assert "未打开" in str(info.value)

    # 断开后可重新打开（包括另一个端口）
    manager.open(port="COM4", baudrate=9600)
    assert manager.status()["connected"] is True
    assert manager.status()["port"] == "COM4"
    assert manager.status()["config"]["baudrate"] == 9600
    assert len(factory.instances) == 2


def test_reopen_resets_session_offsets_and_counts():
    manager, factory, _ = make_manager()
    manager.open(port="COM3")
    fake = factory.last
    fake.inject(b"abc")
    wait_rx(manager, 3)
    manager.read(timeout=0.1)
    manager.write("z")
    manager.close()

    manager.open(port="COM3")
    status = manager.status()
    assert status["rx_bytes"] == 0
    assert status["tx_bytes"] == 0
    assert status["rx_total"] == 0
    assert status["read_cursor"] == 0
    assert status["rx_buffer_start"] == 0

    factory.last.inject(b"new")
    wait_rx(manager, 3)
    result = manager.read(timeout=0.2)
    assert (result["text"], result["offset"], result["next_offset"]) == ("new", 0, 3)
    # 历史事件仍保留跨会话记录
    history = manager.history(limit=100)
    assert [e["text"] for e in history] == ["abc", "z", "new"]


def test_event_callback_errors_do_not_break_serial():
    def bad_callback(event):
        raise RuntimeError("listener boom")

    factory = FakeSerialFactory()
    manager = SerialManager(on_event=bad_callback, serial_factory=factory, port_lister=lambda: [])
    assert manager.open(port="COM3")["connected"] is True
    assert manager.write("ok")["bytes_written"] == 2
    factory.last.inject(b"in")
    wait_rx(manager, 2)
    assert manager.read(timeout=0.2)["text"] == "in"
    assert manager.close()["connected"] is False


def test_failed_reopen_clears_stale_disconnected_state():
    manager, factory, _ = make_manager()
    manager.open(port="COM3")
    factory.last.inject(b"old")
    wait_rx(manager, 3)
    factory.last.unplug()
    wait_for(lambda: manager.status()["connected"] is False)

    factory.open_error = serial.SerialException("no such port")
    with pytest.raises(SerialError):
        manager.open(port="COM4")
    factory.open_error = None
    # 上次意外断开后 buffer 里还有旧数据，但新的打开尝试失败后不应再被当作“可排空的断开连接”
    with pytest.raises(SerialError) as info:
        manager.read(timeout=0.01)
    assert "未打开" in str(info.value)
    assert manager.status()["connected"] is False


def test_write_source_and_multiple_event_listeners():
    manager, factory, events = make_manager()
    extra: list[dict] = []
    manager.add_listener(extra.append)
    manager.open(port="COM3")

    result = manager.write("AT", source="periodic")
    assert result["source"] == "periodic"
    assert events[-1]["type"] == "data"
    assert events[-1]["source"] == "periodic"
    assert events[-1]["port"] == "COM3"
    assert extra[-1]["source"] == "periodic"

    manager.write("x", source="bad source!!")
    assert events[-1]["source"] == "badsource"
    manager.write("y")
    assert events[-1]["source"] == "api"

    factory.last.inject(b"rx")
    wait_rx(manager, 1)
    assert events[-1]["direction"] == "rx"
    assert events[-1]["source"] is None
    assert events[-1]["port"] == "COM3"


def test_clear_history_notifies_listeners_and_keeps_connection():
    manager, factory, events = make_manager()
    manager.open(port="COM3")
    manager.write("one")
    manager.write("two")
    old_ids = [e["id"] for e in manager.history(limit=10)]
    assert len(old_ids) == 2

    result = manager.clear_history()
    assert result["ok"] is True
    assert result["cleared"] == 2
    assert result["last_id"] == old_ids[-1]
    assert manager.history(limit=10) == []
    assert events[-1]["type"] == "history_cleared"
    assert events[-1]["last_id"] == old_ids[-1]
    assert manager.status()["connected"] is True

    manager.write("three")
    after = manager.history(limit=10)
    assert [e["text"] for e in after] == ["three"]
    assert after[0]["id"] == old_ids[-1] + 1
    assert factory.last.closed is False


def test_old_reader_thread_cannot_pollute_new_connection():
    manager, factory, _ = make_manager()
    manager.open(port="COM3")
    old_fake = factory.last
    old_fake.inject(b"old")
    wait_rx(manager, 3)
    old_fake.unplug()
    wait_for(lambda: manager.status()["connected"] is False)

    manager.open(port="COM4")
    new_fake = factory.last
    new_fake.inject(b"new")
    wait_rx(manager, 3)
    result = manager.read(timeout=0.2)
    assert result["text"] == "new"
    assert result["port"] == "COM4"
    time.sleep(0.1)
    assert manager.status()["rx_bytes"] == 3
    assert manager.status()["port"] == "COM4"
