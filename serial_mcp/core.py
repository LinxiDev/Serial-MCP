"""串口核心：端口枚举、连接管理、后台读取、收发缓冲与协议编解码。

这一层不依赖 FastAPI / MCP，Web、REST 与 MCP 三种入口共用同一个 SerialManager。
"""

from __future__ import annotations

import base64
import binascii
import codecs
import math
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping

import serial
from serial.tools import list_ports as _serial_list_ports

READER_TIMEOUT = 0.05
WRITE_TIMEOUT = 2.0
MAX_BAUDRATE = 12_000_000
MAX_WRITE_BYTES = 64 * 1024
MAX_PENDING_WRITES = 64
MAX_PENDING_READS = 16
MAX_BURST_FRAMES = 100_000
MAX_BURST_BYTES = 4 * 1024 * 1024
MAX_BURST_INTERVAL_MS = 60_000.0
MAX_BURST_DURATION_SECONDS = 60.0
MAX_CYCLE_STEPS = 30
MAX_CYCLE_REPEAT = 100_000
MAX_CYCLE_STEP_DELAY_MS = 600_000.0
MAX_PERIODIC_COUNT = 1_000_000
MAX_PERIODIC_INTERVAL_MS = 3_600_000.0
BURST_WRITE_CHUNK_BYTES = 4096
BURST_EVENT_CHUNK_BYTES = 1024
BURST_EVENT_INTERVAL_SECONDS = 0.1
MAX_READ_BYTES = 1024 * 1024
DEFAULT_READ_TIMEOUT = 1.0
DEFAULT_RX_BUFFER_BYTES = 2 * 1024 * 1024
DEFAULT_HISTORY_EVENTS = 1000
DEFAULT_HISTORY_BYTES = 2 * 1024 * 1024
READER_CHUNK_BYTES = 4096

PARITY_CHOICES = ("N", "E", "O", "M", "S")
PARITY_MAP = {
    "N": serial.PARITY_NONE,
    "E": serial.PARITY_EVEN,
    "O": serial.PARITY_ODD,
    "M": serial.PARITY_MARK,
    "S": serial.PARITY_SPACE,
}
_PARITY_ALIASES = {
    "N": "N",
    "NONE": "N",
    "E": "E",
    "EVEN": "E",
    "O": "O",
    "ODD": "O",
    "M": "M",
    "MARK": "M",
    "S": "S",
    "SPACE": "S",
}
_LINE_ENDINGS: dict[str, bytes] = {
    "none": b"",
    "lf": b"\n",
    "\n": b"\n",
    "crlf": b"\r\n",
    "\r\n": b"\r\n",
    "cr": b"\r",
    "\r": b"\r",
}


class SerialError(Exception):
    """可预期的业务错误，带 HTTP 状态码，MCP 层会把它转换成 ToolError。"""

    def __init__(self, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _friendly_exc(exc: BaseException) -> str:
    text = str(exc).strip()
    return text or exc.__class__.__name__


def _iso_time(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="milliseconds")


def _natural_key(value: str) -> list[tuple[int, Any]]:
    return [
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in re.split(r"(\d+)", value or "")
    ]


def format_hex(data: bytes) -> str:
    """字节转大写空格分隔的十六进制，例如 ``48 65 6C 6C 6F``。"""
    return " ".join(f"{byte:02X}" for byte in data)


def parse_hex(text: str) -> bytes:
    """解析宽松格式的十六进制字符串，支持空格、逗号、连字符、0x / \\x 前缀。"""
    if not isinstance(text, str):
        raise SerialError("HEX 数据必须是字符串", 400)
    cleaned = re.sub(r"(?i)0x|\\x", "", text)
    cleaned = re.sub(r"[\s,;:_\-]+", "", cleaned)
    if not cleaned:
        return b""
    if not re.fullmatch(r"[0-9a-fA-F]+", cleaned):
        raise SerialError("HEX 数据包含非法字符（只允许 0-9、A-F 及分隔符）", 400)
    if len(cleaned) % 2 != 0:
        raise SerialError("HEX 数据长度必须为偶数（每个字节两位十六进制）", 400)
    return bytes.fromhex(cleaned)


def decode_text(data: bytes, encoding: str = "utf-8") -> str:
    """把字节解码为文本；无法解码的字节用替换符表示，十六进制结果始终是准确的。"""
    _validate_encoding(encoding)
    return data.decode(encoding, errors="replace")


def _validate_encoding(encoding: str) -> str:
    if not isinstance(encoding, str) or not encoding.strip():
        raise SerialError("encoding 必须是非空字符串，例如 utf-8、gbk、ascii", 400)
    name = encoding.strip()
    try:
        codecs.lookup(name)
    except LookupError as exc:
        raise SerialError(f"不支持的字符编码：{encoding}", 400) from exc
    return name


def normalize_line_ending(line_ending: str) -> bytes:
    if not isinstance(line_ending, str):
        raise SerialError("line_ending 必须是字符串：none / lf / crlf / cr", 400)
    key = line_ending.lower()
    if key not in _LINE_ENDINGS:
        key = line_ending.strip().lower()
    if key not in _LINE_ENDINGS:
        raise SerialError(
            f"不支持的换行符：{line_ending!r}（可选 none、lf、crlf、cr）", 400
        )
    return _LINE_ENDINGS[key]


def encode_payload(
    data: str,
    *,
    format: str = "text",  # noqa: A002 - 对外 API 字段名
    line_ending: str = "none",
    encoding: str = "utf-8",
) -> bytes:
    """把发送内容编码成字节：文本 / HEX / Base64，并可附加行尾。"""
    if not isinstance(data, str):
        raise SerialError("data 必须是字符串", 400)
    fmt = str(format).strip().lower()
    normalized_encoding = _validate_encoding(encoding)
    suffix = normalize_line_ending(line_ending)

    if fmt == "text":
        try:
            body = data.encode(normalized_encoding)
        except UnicodeEncodeError as exc:
            raise SerialError(
                f"文本无法用 {normalized_encoding} 编码：{exc.reason}", 400
            ) from exc
    elif fmt == "hex":
        body = parse_hex(data)
    elif fmt == "base64":
        compact = re.sub(r"\s+", "", data)
        if not compact:
            body = b""
        else:
            compact += "=" * (-len(compact) % 4)
            try:
                body = base64.b64decode(compact, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise SerialError("Base64 数据格式无效", 400) from exc
    else:
        raise SerialError(f"不支持的发送格式：{format!r}（可选 text、hex、base64）", 400)

    payload = body + suffix
    if not payload:
        raise SerialError("发送内容为空", 400)
    if len(payload) > MAX_WRITE_BYTES:
        raise SerialError(
            f"单次发送不能超过 {MAX_WRITE_BYTES} 字节（当前 {len(payload)} 字节）", 400
        )
    return payload


@dataclass(frozen=True)
class SerialConfig:
    """串口参数，字段名与 pyserial 保持一致。"""

    baudrate: int = 115200
    bytesize: int = 8
    parity: str = "N"
    stopbits: int | float = 1
    xonxoff: bool = False
    rtscts: bool = False
    dsrdtr: bool = False

    @classmethod
    def from_dict(cls, values: Mapping[str, Any]) -> "SerialConfig":
        allowed = set(cls.__dataclass_fields__)
        unknown = sorted(set(values) - allowed)
        if unknown:
            raise SerialError(f"未知的串口配置项：{', '.join(unknown)}", 400)

        baudrate = values.get("baudrate", 115200)
        if isinstance(baudrate, bool) or not isinstance(baudrate, int):
            raise SerialError("baudrate 必须是正整数", 400)
        if not 1 <= baudrate <= MAX_BAUDRATE:
            raise SerialError(f"baudrate 超出范围（1 ~ {MAX_BAUDRATE}）", 400)

        bytesize = values.get("bytesize", 8)
        if isinstance(bytesize, bool) or not isinstance(bytesize, int) or bytesize not in (5, 6, 7, 8):
            raise SerialError("bytesize 必须是 5、6、7 或 8", 400)

        parity_raw = values.get("parity", "N")
        if not isinstance(parity_raw, str):
            raise SerialError("parity 必须是 N、E、O、M、S 之一", 400)
        parity = _PARITY_ALIASES.get(parity_raw.strip().upper())
        if parity is None:
            raise SerialError("parity 必须是 N（无校验）、E（偶校验）、O（奇校验）、M（Mark）或 S（Space）", 400)

        stopbits = values.get("stopbits", 1)
        if isinstance(stopbits, bool) or not isinstance(stopbits, (int, float)):
            raise SerialError("stopbits 必须是 1、1.5 或 2", 400)
        if stopbits not in (1, 1.5, 2):
            raise SerialError("stopbits 必须是 1、1.5 或 2", 400)
        stopbits = 1.5 if stopbits == 1.5 else int(stopbits)

        flow: dict[str, bool] = {}
        for key in ("xonxoff", "rtscts", "dsrdtr"):
            value = values.get(key, False)
            if not isinstance(value, bool):
                raise SerialError(f"{key} 必须是布尔值 true/false", 400)
            flow[key] = value

        return cls(
            baudrate=baudrate,
            bytesize=bytesize,
            parity=parity,
            stopbits=stopbits,
            xonxoff=flow["xonxoff"],
            rtscts=flow["rtscts"],
            dsrdtr=flow["dsrdtr"],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "baudrate": self.baudrate,
            "bytesize": self.bytesize,
            "parity": self.parity,
            "stopbits": self.stopbits,
            "xonxoff": self.xonxoff,
            "rtscts": self.rtscts,
            "dsrdtr": self.dsrdtr,
        }

    def to_pyserial_kwargs(self) -> dict[str, Any]:
        return {
            "baudrate": self.baudrate,
            "bytesize": self.bytesize,
            "parity": self.parity,
            "stopbits": self.stopbits,
            "xonxoff": self.xonxoff,
            "rtscts": self.rtscts,
            "dsrdtr": self.dsrdtr,
        }


def list_serial_ports() -> list[dict[str, Any]]:
    """枚举本机串口，按 COM 编号 / 设备名自然排序。"""
    ports: list[dict[str, Any]] = []
    for info in _serial_list_ports.comports():
        ports.append(
            {
                "device": info.device,
                "name": info.name,
                "description": info.description,
                "hwid": info.hwid,
                "vid": info.vid,
                "pid": info.pid,
                "serial_number": info.serial_number,
                "manufacturer": info.manufacturer,
                "product": info.product,
                "location": info.location,
            }
        )
    ports.sort(key=lambda item: _natural_key(item["device"]))
    return ports


# ---------------------------------------------------------------------------
# 内部事件
# ---------------------------------------------------------------------------


def normalize_source(source: Any) -> str:
    """把调用来源规范化为短标识（只保留字母、数字、下划线和连字符）。"""
    if not isinstance(source, str):
        return "api"
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", source.strip())[:24]
    return cleaned or "api"


@dataclass(frozen=True)
class _SerialEvent:
    id: int
    ts: float
    direction: str
    data: bytes
    source: str | None = None
    port: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": "data",
            "id": self.id,
            "ts": self.ts,
            "direction": self.direction,
            "text": self.data.decode("utf-8", errors="replace"),
            "hex": format_hex(self.data),
            "size": len(self.data),
            "source": self.source,
            "port": self.port,
        }


def _get_pin(ser: Any, name: str) -> bool | None:
    try:
        value = getattr(ser, name)
    except Exception:
        return None
    return bool(value) if value is not None else None


class SerialManager:
    """单活动连接的串口管理器（线程安全）。

    设计要点：
    - 后台读线程持续消费串口数据，写入与读取互不阻塞；
    - RX 数据保存在带绝对偏移的环形字节缓冲中，支持等待新数据、任意 since_offset 续读；
    - 所有收发记录另外保存在事件环形队列中，供 WebSocket 与历史接口读取；
    - 同一时间只允许打开一个串口，关闭后保留最后一次的端口与配置信息。
    """

    def __init__(
        self,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        serial_factory: Callable[..., Any] = serial.Serial,
        port_lister: Callable[[], list[dict[str, Any]]] = list_serial_ports,
        rx_buffer_limit: int = DEFAULT_RX_BUFFER_BYTES,
        history_limit: int = DEFAULT_HISTORY_EVENTS,
        history_bytes_limit: int = DEFAULT_HISTORY_BYTES,
    ) -> None:
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        if on_event is not None:
            self._listeners.append(on_event)
        self._serial_factory = serial_factory
        self._port_lister = port_lister
        self._rx_buffer_limit = max(64 * 1024, int(rx_buffer_limit))
        self._history_limit = max(10, int(history_limit))
        self._history_bytes_limit = max(64 * 1024, int(history_bytes_limit))

        self._op_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._write_gate = threading.Lock()
        self._pending_writes = 0
        self._cycle_lock = threading.Lock()
        self._active_cycle_cancel: threading.Event | None = None
        self._periodic_lock = threading.Lock()
        self._periodic_cancel: threading.Event | None = None
        self._periodic_thread: threading.Thread | None = None
        self._periodic_token = 0
        self._periodic_state: dict[str, Any] = {
            "running": False,
            "sent": 0,
            "limit": 0,
            "period_ms": 0.0,
            "payload_bytes": 0,
            "bytes_written": 0,
            "source": None,
            "port": None,
            "started_at": None,
            "finished_at": None,
            "cancelled": False,
            "completed": False,
            "last_error": None,
        }
        self._read_gate = threading.Lock()
        self._pending_reads = 0
        self._lock = threading.RLock()
        self._rx_cond = threading.Condition(self._lock)

        self._ser: Any | None = None
        self._reader_thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None

        self._port: str | None = None
        self._config: SerialConfig | None = None
        self._connected_at: float | None = None
        self._last_error: str | None = None
        self._disconnected_error: str | None = None
        self._dtr: bool | None = None
        self._rts: bool | None = None

        # 以“本次打开端口以来收到的总字节数”为绝对偏移：buffer[0] 对应 rx_base。
        self._rx_buffer = bytearray()
        self._rx_base = 0
        self._rx_total = 0
        self._read_cursor = 0
        self._rx_bytes = 0
        self._tx_bytes = 0
        self._last_rx_ts: float | None = None
        self._last_tx_ts: float | None = None

        self._events: deque[_SerialEvent] = deque()
        self._events_bytes = 0
        self._next_event_id = 1

    # ------------------------------------------------------------------ 事件
    def set_event_callback(self, callback: Callable[[dict[str, Any]], None] | None) -> None:
        """替换全部事件监听器（保留该接口用于兼容旧调用）。"""
        self._listeners = [callback] if callback is not None else []

    def add_listener(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """追加事件监听器（WebSocket 广播、JSONL 日志等可同时监听）。"""
        if callback not in self._listeners:
            self._listeners.append(callback)

    def _emit(self, event: dict[str, Any]) -> None:
        for callback in tuple(self._listeners):
            try:
                callback(event)
            except Exception:  # 回调失败不能影响串口线程
                pass

    def _emit_status(self) -> dict[str, Any]:
        status = self.status()
        self._emit({"type": "status", "status": status})
        return status

    # ------------------------------------------------------------------ 查询
    def list_ports(self) -> list[dict[str, Any]]:
        try:
            ports = self._port_lister()
        except Exception as exc:
            raise SerialError(f"枚举串口失败：{_friendly_exc(exc)}", 500) from exc
        return list(ports)

    def status(self) -> dict[str, Any]:
        periodic = self.periodic_status()
        with self._rx_cond:
            connected = self._ser is not None
            dtr: bool | None = None
            rts: bool | None = None
            if connected and self._ser is not None:
                dtr = _get_pin(self._ser, "dtr")
                rts = _get_pin(self._ser, "rts")
                dtr = self._dtr if dtr is None else dtr
                rts = self._rts if rts is None else rts
            config = self._config.to_dict() if self._config is not None else None
            return {
                "connected": connected,
                "port": self._port,
                "config": config,
                "dtr": dtr,
                "rts": rts,
                "rx_bytes": self._rx_bytes,
                "tx_bytes": self._tx_bytes,
                "rx_total": self._rx_total,
                "rx_buffer_start": self._rx_base,
                "read_cursor": self._read_cursor,
                "connected_at": _iso_time(self._connected_at) if connected else None,
                "last_rx_at": _iso_time(self._last_rx_ts),
                "last_tx_at": _iso_time(self._last_tx_ts),
                "last_error": self._last_error,
                "periodic": periodic,
            }

    def history(self, *, after_id: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), self._history_limit))
        with self._lock:
            if after_id > 0:
                events = [event for event in self._events if event.id > after_id]
            else:
                events = list(self._events)
        return [event.to_dict() for event in events[-limit:]]

    def clear_history(self) -> dict[str, Any]:
        """清空服务端收发历史并通知所有 WebSocket 客户端；不影响串口连接与读取缓冲。"""
        with self._lock:
            cleared = len(self._events)
            self._events.clear()
            self._events_bytes = 0
            last_id = self._next_event_id - 1
            ts = time.time()
        self._emit({"type": "history_cleared", "last_id": last_id, "cleared": cleared, "ts": ts})
        return {
            "ok": True,
            "cleared": cleared,
            "last_id": last_id,
            "timestamp": _iso_time(ts),
        }

    # ------------------------------------------------------------------ 连接
    def open(
        self,
        *,
        port: str,
        baudrate: int = 115200,
        bytesize: int = 8,
        parity: str = "N",
        stopbits: int | float = 1,
        xonxoff: bool = False,
        rtscts: bool = False,
        dsrdtr: bool = False,
        dtr: bool | None = None,
        rts: bool | None = None,
    ) -> dict[str, Any]:
        if not isinstance(port, str) or not port.strip():
            raise SerialError("port 不能为空，例如 COM3 或 /dev/ttyUSB0", 400)
        port = port.strip()
        if len(port) > 256:
            raise SerialError("port 名称过长", 400)
        for pin_name, pin_value in (("dtr", dtr), ("rts", rts)):
            if pin_value is not None and not isinstance(pin_value, bool):
                raise SerialError(f"{pin_name} 必须是布尔值或省略", 400)

        config = SerialConfig.from_dict(
            {
                "baudrate": baudrate,
                "bytesize": bytesize,
                "parity": parity,
                "stopbits": stopbits,
                "xonxoff": xonxoff,
                "rtscts": rtscts,
                "dsrdtr": dsrdtr,
            }
        )

        with self._op_lock:
            with self._lock:
                if self._ser is not None:
                    raise SerialError(
                        f"串口 {self._port} 已在连接中，请先断开或调用 serial_close", 409
                    )

            ser: Any | None = None
            failure: BaseException | None = None
            try:
                ser = self._serial_factory(
                    port=port,
                    timeout=READER_TIMEOUT,
                    write_timeout=WRITE_TIMEOUT,
                    **config.to_pyserial_kwargs(),
                )
                if dtr is not None:
                    ser.dtr = dtr
                if rts is not None:
                    ser.rts = rts
                actual_dtr = _get_pin(ser, "dtr")
                actual_rts = _get_pin(ser, "rts")
                if actual_dtr is None and dtr is not None:
                    actual_dtr = dtr
                if actual_rts is None and rts is not None:
                    actual_rts = rts
            except (
                serial.SerialException,
                OSError,
                ValueError,
                TypeError,
                NotImplementedError,
            ) as exc:
                failure = exc
                if ser is not None:
                    try:
                        ser.close()
                    except Exception:
                        pass

            if failure is not None or ser is None:
                message = f"无法打开串口 {port}：{_friendly_exc(failure or RuntimeError('未知错误'))}"
                with self._rx_cond:
                    self._last_error = message
                    # 本次打开失败不应让后续 read 误以为还处于“意外断开但可排空旧缓冲”的状态
                    self._disconnected_error = None
                    self._rx_cond.notify_all()
                self._emit_status()
                raise SerialError(message, 409) from failure

            stop_event = threading.Event()
            with self._rx_cond:
                # 二次检查：避免极端并发下覆盖已有连接
                if self._ser is not None:
                    try:
                        ser.close()
                    except Exception:
                        pass
                    raise SerialError(
                        f"串口 {self._port} 已在连接中，请先断开或调用 serial_close", 409
                    )
                self._ser = ser
                self._port = port
                self._config = config
                self._connected_at = time.time()
                self._last_error = None
                self._disconnected_error = None
                self._dtr = actual_dtr
                self._rts = actual_rts
                self._stop_event = stop_event
                self._rx_buffer.clear()
                self._rx_base = 0
                self._rx_total = 0
                self._read_cursor = 0
                self._rx_bytes = 0
                self._tx_bytes = 0
                self._last_rx_ts = None
                self._last_tx_ts = None
                thread = threading.Thread(
                    target=self._reader_loop,
                    args=(ser, stop_event),
                    name=f"serial-reader-{port}",
                    daemon=True,
                )
                self._reader_thread = thread
                thread.start()
                self._rx_cond.notify_all()

            return self._emit_status()

    def close(self) -> dict[str, Any]:
        ser: Any | None = None
        thread: threading.Thread | None = None
        was_connected = False
        # 关闭串口时先请求正在运行的周期指令 / 周期发送停止，避免等待整个周期结束
        with self._cycle_lock:
            active_cycle = self._active_cycle_cancel
        if active_cycle is not None:
            active_cycle.set()
        self._cancel_periodic()
        with self._op_lock:
            with self._write_lock:
                with self._rx_cond:
                    ser = self._ser
                    thread = self._reader_thread
                    was_connected = ser is not None
                    if was_connected:
                        self._ser = None
                        if self._stop_event is not None:
                            self._stop_event.set()
                        self._stop_event = None
                        self._reader_thread = None
                        self._dtr = None
                        self._rts = None
                        self._connected_at = None
                        self._last_error = None
                        self._disconnected_error = None
                        self._rx_cond.notify_all()

                if was_connected:
                    try:
                        ser.close()
                    except Exception:
                        pass
                    if thread is not None and thread is not threading.current_thread():
                        thread.join(timeout=1.5)
                elif thread is not None and thread is not threading.current_thread() and thread.is_alive():
                    # 读线程因异常刚刚退出时，顺便回收
                    thread.join(timeout=0.3)
                    with self._lock:
                        if self._reader_thread is thread:
                            self._reader_thread = None

                status = self.status()

        if was_connected:
            self._emit({"type": "status", "status": status})
        return status

    def configure(
        self,
        *,
        baudrate: int | None = None,
        bytesize: int | None = None,
        parity: str | None = None,
        stopbits: int | float | None = None,
        xonxoff: bool | None = None,
        rtscts: bool | None = None,
        dsrdtr: bool | None = None,
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {
            "baudrate": baudrate,
            "bytesize": bytesize,
            "parity": parity,
            "stopbits": stopbits,
            "xonxoff": xonxoff,
            "rtscts": rtscts,
            "dsrdtr": dsrdtr,
        }
        updates = {key: value for key, value in updates.items() if value is not None}

        with self._op_lock:
            with self._lock:
                ser = self._ser
                if ser is None:
                    raise SerialError("串口未打开，无法修改配置", 409)
                old_config = self._config
                if old_config is None:
                    raise SerialError("串口配置缺失，请重新打开串口", 409)
            if not updates:
                return self.status()

            new_config = SerialConfig.from_dict({**old_config.to_dict(), **updates})

            changed: list[tuple[str, Any]] = []
            try:
                for attr in ("baudrate", "bytesize", "parity", "stopbits", "xonxoff", "rtscts", "dsrdtr"):
                    old_value = getattr(old_config, attr)
                    new_value = getattr(new_config, attr)
                    if old_value == new_value:
                        continue
                    old_py = PARITY_MAP[old_value] if attr == "parity" else old_value
                    new_py = PARITY_MAP[new_value] if attr == "parity" else new_value
                    setattr(ser, attr, new_py)
                    changed.append((attr, old_py))
            except (serial.SerialException, OSError, ValueError, TypeError, NotImplementedError) as exc:
                for attr, old_py in reversed(changed):
                    try:
                        setattr(ser, attr, old_py)
                    except Exception:
                        pass
                raise SerialError(f"应用串口配置失败：{_friendly_exc(exc)}", 409) from exc

            with self._rx_cond:
                if self._ser is not ser:
                    raise SerialError("串口连接已断开，配置未生效", 409)
                self._config = new_config
                actual_dtr = _get_pin(ser, "dtr")
                actual_rts = _get_pin(ser, "rts")
                if actual_dtr is not None:
                    self._dtr = actual_dtr
                if actual_rts is not None:
                    self._rts = actual_rts
                status = self.status()

        self._emit({"type": "status", "status": status})
        return status

    def set_control(
        self,
        *,
        dtr: bool | None = None,
        rts: bool | None = None,
    ) -> dict[str, Any]:
        if dtr is None and rts is None:
            raise SerialError("至少需要指定 dtr 或 rts 之一", 400)
        for name, value in (("dtr", dtr), ("rts", rts)):
            if value is not None and not isinstance(value, bool):
                raise SerialError(f"{name} 必须是布尔值", 400)

        with self._op_lock:
            with self._lock:
                ser = self._ser
                if ser is None:
                    raise SerialError("串口未打开，无法控制 DTR/RTS", 409)
                port = self._port
            try:
                if dtr is not None:
                    ser.dtr = dtr
                if rts is not None:
                    ser.rts = rts
                actual_dtr = _get_pin(ser, "dtr") if dtr is not None else None
                actual_rts = _get_pin(ser, "rts") if rts is not None else None
            except (serial.SerialException, OSError, ValueError, TypeError, NotImplementedError) as exc:
                raise SerialError(f"控制 DTR/RTS 失败：{_friendly_exc(exc)}", 409) from exc

            with self._rx_cond:
                if self._ser is not ser:
                    raise SerialError(f"串口 {port} 连接已断开，控制指令可能未生效", 409)
                if dtr is not None:
                    self._dtr = dtr if actual_dtr is None else actual_dtr
                if rts is not None:
                    self._rts = rts if actual_rts is None else actual_rts
                status = self.status()

        self._emit({"type": "status", "status": status})
        return status

    def flush(self, which: str = "both") -> dict[str, Any]:
        which = str(which).strip().lower()
        if which not in ("input", "output", "both"):
            raise SerialError("which 必须是 input、output 或 both", 400)

        with self._op_lock:
            with self._write_lock:
                with self._lock:
                    ser = self._ser
                    if ser is None:
                        raise SerialError("串口未打开，无法清空缓冲区", 409)
                try:
                    if which in ("input", "both"):
                        ser.reset_input_buffer()
                    if which in ("output", "both"):
                        ser.reset_output_buffer()
                except (serial.SerialException, OSError, ValueError, NotImplementedError) as exc:
                    message = f"清空串口缓冲区失败：{_friendly_exc(exc)}"
                    self._handle_io_failure(ser, exc)
                    raise SerialError(message, 409) from exc

                with self._rx_cond:
                    if which in ("input", "both"):
                        self._rx_base = self._rx_total
                        self._rx_buffer.clear()
                        self._rx_cond.notify_all()
                    result = {
                        "ok": True,
                        "flushed": which,
                        "rx_total": self._rx_total,
                        "rx_buffer_start": self._rx_base,
                        "read_cursor": self._read_cursor,
                    }
        return result

    # ------------------------------------------------------------------ 收发
    def _enter_write_gate(self) -> None:
        # 有界写队列：避免慢设备 / 大帧并发时大量请求线程堆积在写锁上，拖慢状态查询甚至耗尽线程池
        with self._write_gate:
            if self._pending_writes >= MAX_PENDING_WRITES:
                raise SerialError(
                    f"发送队列繁忙（最多同时处理 {MAX_PENDING_WRITES} 个发送请求），请稍后重试",
                    429,
                )
            self._pending_writes += 1

    def _leave_write_gate(self) -> None:
        with self._write_gate:
            self._pending_writes -= 1

    def write(
        self,
        data: str,
        *,
        format: str = "text",  # noqa: A002
        line_ending: str = "none",
        encoding: str = "utf-8",
        source: str = "api",
    ) -> dict[str, Any]:
        payload = encode_payload(
            data, format=format, line_ending=line_ending, encoding=encoding
        )
        normalized_source = normalize_source(source)
        self._enter_write_gate()
        try:
            return self._write_payload(payload, normalized_source)
        finally:
            self._leave_write_gate()

    def _write_serial_chunk(self, ser: Any, payload: bytes) -> None:
        try:
            written = ser.write(payload)
            if written is not None and written != len(payload):
                raise SerialError(
                    f"写入不完整：仅发送 {written}/{len(payload)} 字节", 409
                )
            # 不自动调用 ser.flush()：Windows 下 pyserial 的 flush 会以 50ms 间隔
            # 轮询 out_waiting，每次发送都会额外阻塞至少约 50ms，严重拖慢高频发送。
            # 写入成功即表示已交给系统串口发送缓冲，由驱动按波特率连续发送。
        except SerialError:
            raise
        except serial.SerialTimeoutException as exc:
            raise SerialError(
                "写入超时：设备未及时接收数据，请检查流控设置（RTS/CTS、XON/XOFF）或降低发送速率",
                409,
            ) from exc
        except (
            serial.SerialException,
            OSError,
            ValueError,
            TypeError,
            NotImplementedError,
        ) as exc:
            message = f"写入串口失败：{_friendly_exc(exc)}"
            self._handle_io_failure(ser, exc)
            raise SerialError(message, 409) from exc

    def _record_tx_event(self, payload: bytes, source: str) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            self._tx_bytes += len(payload)
            self._last_tx_ts = now
            event = self._append_event_locked("tx", payload, now, source=source)
        # 在持有写锁时发布事件，保证并发写入时 TX 事件按 ID 顺序到达 WebSocket 订阅者
        self._emit(event)
        return event

    def _write_payload(self, payload: bytes, source: str) -> dict[str, Any]:
        with self._write_lock:
            with self._lock:
                ser = self._ser
                port = self._port
                if ser is None:
                    raise SerialError("串口未打开，无法发送数据", 409)

            self._write_serial_chunk(ser, payload)
            event = self._record_tx_event(payload, source)

        return {
            "ok": True,
            "port": port,
            "bytes_written": len(payload),
            "hex": format_hex(payload),
            "text": payload.decode("utf-8", errors="replace"),
            "base64": base64.b64encode(payload).decode("ascii"),
            "timestamp": _iso_time(event.get("ts")),
            "source": source,
        }

    @staticmethod
    def _wait_until(
        deadline: float, cancel_event: threading.Event | None = None
    ) -> None:
        """等待到指定 perf_counter 时间点；最后 0.5ms 忙等以提高短间隔精度。"""
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return
            if remaining > 0.0005:
                wait = min(remaining - 0.0005, 0.01)
                if cancel_event is not None:
                    cancel_event.wait(wait)
                else:
                    time.sleep(wait)

    def write_burst(
        self,
        data: str = "",
        *,
        frames: list[str] | None = None,
        format: str = "text",  # noqa: A002
        line_ending: str = "none",
        encoding: str = "utf-8",
        repeat: int = 1,
        interval_ms: float = 0.0,
        source: str = "api",
    ) -> dict[str, Any]:
        """在服务端一次调用内高频发送多帧数据。

        - frames 提供多帧列表，或使用单帧 data + repeat；每帧使用相同的 format / line_ending / encoding；
        - interval_ms=0 时把多帧合并为较大的写入块，尽可能连续、低开销地写入串口缓冲；
        - interval_ms>0 时在服务端按单调时钟定时逐帧发送，避免 MCP / HTTP 往返延迟影响节奏。
        """
        if frames is not None:
            if not isinstance(frames, (list, tuple)) or not frames:
                raise SerialError("frames 必须是非空字符串列表", 400)
            if data:
                raise SerialError("data 与 frames 不能同时提供，请二选一", 400)
            raw_frames = list(frames)
            if len(raw_frames) > MAX_BURST_FRAMES:
                raise SerialError(
                    f"frames 数量不能超过 {MAX_BURST_FRAMES} 帧（当前 {len(raw_frames)} 帧）", 400
                )
            for index, frame in enumerate(raw_frames):
                if not isinstance(frame, str):
                    raise SerialError(f"frames[{index}] 必须是字符串", 400)
        else:
            raw_frames = [data]

        if isinstance(repeat, bool) or not isinstance(repeat, int) or repeat < 1:
            raise SerialError("repeat 必须是 ≥ 1 的整数", 400)
        total_frames = len(raw_frames) * repeat
        if total_frames > MAX_BURST_FRAMES:
            raise SerialError(
                f"突发发送总帧数不能超过 {MAX_BURST_FRAMES} 帧（当前 {total_frames} 帧）", 400
            )

        if isinstance(interval_ms, bool) or not isinstance(interval_ms, (int, float)):
            raise SerialError("interval_ms 必须是数字", 400)
        interval_value = float(interval_ms)
        if (
            not math.isfinite(interval_value)
            or interval_value < 0
            or interval_value > MAX_BURST_INTERVAL_MS
        ):
            raise SerialError(
                f"interval_ms 必须在 0 ~ {MAX_BURST_INTERVAL_MS:g} 之间", 400
            )
        span_seconds = max(0, total_frames - 1) * interval_value / 1000.0
        if span_seconds > MAX_BURST_DURATION_SECONDS:
            raise SerialError(
                f"突发发送总时长约 {span_seconds:.1f} 秒，超过上限 {MAX_BURST_DURATION_SECONDS:g} 秒；"
                "请缩短发送时间，长时间周期发送请使用指令序列或浏览器周期发送",
                400,
            )

        payloads = [
            encode_payload(frame, format=format, line_ending=line_ending, encoding=encoding)
            for frame in raw_frames
        ]
        total_bytes = sum(len(payload) for payload in payloads) * repeat
        if total_bytes > MAX_BURST_BYTES:
            raise SerialError(
                f"突发发送总字节数不能超过 {MAX_BURST_BYTES} 字节（当前 {total_bytes} 字节）", 400
            )
        normalized_source = normalize_source(source)
        self._enter_write_gate()
        try:
            return self._write_burst_payloads(
                payloads, repeat, interval_value, normalized_source
            )
        finally:
            self._leave_write_gate()

    def _write_burst_payloads(
        self,
        payloads: list[bytes],
        repeat: int,
        interval_ms: float,
        source: str,
    ) -> dict[str, Any]:
        cycle_len = len(payloads)
        total_frames = cycle_len * repeat
        total_bytes = sum(len(payload) for payload in payloads) * repeat

        with self._write_lock:
            with self._lock:
                ser = self._ser
                port = self._port
                config = self._config
                if ser is None:
                    raise SerialError("串口未打开，无法发送数据", 409)

            if config is not None:
                bits_per_byte = (
                    1
                    + config.bytesize
                    + (0 if config.parity == "N" else 1)
                    + float(config.stopbits)
                )
                wire_seconds = total_bytes * bits_per_byte / max(1, config.baudrate)
                if wire_seconds > MAX_BURST_DURATION_SECONDS:
                    raise SerialError(
                        f"按当前串口参数，这批数据至少需要约 {wire_seconds:.1f} 秒才能发完，"
                        f"超过上限 {MAX_BURST_DURATION_SECONDS:g} 秒；请减少数据量或提高波特率",
                        400,
                    )

            start = time.perf_counter()
            frames_sent = 0
            bytes_sent = 0
            pending_event = bytearray()
            try:
                if interval_ms <= 0:
                    # 连续发送：合并成较大的块写入串口，消除逐帧 Python / 驱动调用间隙
                    chunk = bytearray()
                    chunk_frames = 0
                    for _ in range(repeat):
                        for payload in payloads:
                            chunk.extend(payload)
                            chunk_frames += 1
                            if len(chunk) >= BURST_WRITE_CHUNK_BYTES:
                                data = bytes(chunk)
                                self._write_serial_chunk(ser, data)
                                bytes_sent += len(data)
                                frames_sent += chunk_frames
                                self._record_tx_event(data, source)
                                chunk.clear()
                                chunk_frames = 0
                    if chunk:
                        data = bytes(chunk)
                        self._write_serial_chunk(ser, data)
                        bytes_sent += len(data)
                        frames_sent += chunk_frames
                        self._record_tx_event(data, source)
                else:
                    # 精确定时发送：在服务端按单调时钟逐帧写入，不受 MCP / HTTP 往返影响
                    interval_s = interval_ms / 1000.0
                    deadline = start
                    last_emit = start
                    for frame_index in range(total_frames):
                        if frame_index > 0:
                            deadline += interval_s
                            self._wait_until(deadline)
                        payload = payloads[frame_index % cycle_len]
                        self._write_serial_chunk(ser, payload)
                        frames_sent += 1
                        bytes_sent += len(payload)
                        pending_event.extend(payload)
                        now = time.perf_counter()
                        if (
                            len(pending_event) >= BURST_EVENT_CHUNK_BYTES
                            or (now - last_emit) >= BURST_EVENT_INTERVAL_SECONDS
                        ):
                            self._record_tx_event(bytes(pending_event), source)
                            pending_event.clear()
                            last_emit = now
                    if pending_event:
                        self._record_tx_event(bytes(pending_event), source)
                        pending_event.clear()
            except BaseException:
                # 已经写入驱动的数据仍要计入统计与历史，再向上抛出错误
                if pending_event:
                    try:
                        self._record_tx_event(bytes(pending_event), source)
                    except Exception:
                        pass
                    pending_event.clear()
                raise

            elapsed = time.perf_counter() - start
            average_interval_ms = (
                elapsed * 1000.0 / (frames_sent - 1) if frames_sent > 1 else 0.0
            )
            return {
                "ok": True,
                "port": port,
                "frames_sent": frames_sent,
                "bytes_written": bytes_sent,
                "elapsed_ms": round(elapsed * 1000.0, 3),
                "interval_ms": interval_ms,
                "average_interval_ms": round(average_interval_ms, 3),
                "frames_per_second": round(frames_sent / elapsed, 2) if elapsed > 0 else 0.0,
                "source": source,
                "timestamp": _iso_time(time.time()),
            }

    # ------------------------------------------------------------------ 后台周期发送
    def _cancel_periodic(self) -> None:
        with self._periodic_lock:
            event = self._periodic_cancel
        if event is not None:
            event.set()

    def periodic_status(self) -> dict[str, Any]:
        with self._periodic_lock:
            state = dict(self._periodic_state)
            thread = self._periodic_thread
            state["running"] = bool(
                state.get("running") and thread is not None and thread.is_alive()
            )
            return state

    def stop_periodic(self, *, join_timeout: float = 0.5) -> dict[str, Any]:
        """停止后台周期发送（serial_write_periodic / start_periodic）。"""
        with self._periodic_lock:
            event = self._periodic_cancel
            thread = self._periodic_thread
        if event is None or thread is None or not thread.is_alive():
            return {"ok": True, "stopping": False, "periodic": self.periodic_status()}
        event.set()
        if join_timeout > 0 and thread is not threading.current_thread():
            thread.join(timeout=join_timeout)
        return {
            "ok": True,
            "stopping": bool(thread.is_alive()),
            "periodic": self.periodic_status(),
        }

    def start_periodic(
        self,
        data: str,
        *,
        format: str = "text",  # noqa: A002
        line_ending: str = "none",
        encoding: str = "utf-8",
        count: int = 0,
        period_ms: float = 1000.0,
        source: str = "periodic",
    ) -> dict[str, Any]:
        """在后台线程按固定周期重复发送同一内容。

        - count=0 表示一直发送，直到 stop_periodic() 或串口断开；
        - count>0 表示发送指定次数后自动完成；
        - period_ms 为相邻两次开始之间的间隔（1 ~ 3600000 ms），首次立即发送。
        """
        payload = encode_payload(data, format=format, line_ending=line_ending, encoding=encoding)
        if not payload:
            raise SerialError("周期发送内容为空", 400)
        if len(payload) > MAX_WRITE_BYTES:
            raise SerialError(f"周期发送内容不能超过 {MAX_WRITE_BYTES} 字节", 400)
        if isinstance(count, bool) or not isinstance(count, int) or count < 0 or count > MAX_PERIODIC_COUNT:
            raise SerialError(f"count 必须是 0 ~ {MAX_PERIODIC_COUNT} 之间的整数（0=一直发送）", 400)
        if isinstance(period_ms, bool) or not isinstance(period_ms, (int, float)):
            raise SerialError("period_ms 必须是数字", 400)
        period_value = float(period_ms)
        if (
            not math.isfinite(period_value)
            or period_value < 1
            or period_value > MAX_PERIODIC_INTERVAL_MS
        ):
            raise SerialError(
                f"period_ms 必须在 1 ~ {MAX_PERIODIC_INTERVAL_MS:g} 之间", 400
            )
        normalized_source = normalize_source(source)
        with self._lock:
            connected = self._ser is not None
            port = self._port
        if not connected:
            raise SerialError("串口未打开，无法开始周期发送", 409)
        with self._cycle_lock:
            cycle_active = self._active_cycle_cancel is not None
        if cycle_active:
            raise SerialError("已有周期指令正在执行，请等待结束或先停止后再试", 409)
        with self._periodic_lock:
            if self._periodic_state.get("running") or (
                self._periodic_thread is not None and self._periodic_thread.is_alive()
            ):
                raise SerialError("已有周期发送正在运行，请先停止后再试", 409)
            cancel_event = threading.Event()
            self._periodic_token += 1
            token = self._periodic_token
            self._periodic_cancel = cancel_event
            started_at = _iso_time(time.time())
            self._periodic_state = {
                "running": True,
                "sent": 0,
                "limit": count,
                "period_ms": period_value,
                "payload_bytes": len(payload),
                "bytes_written": 0,
                "source": normalized_source,
                "port": port,
                "started_at": started_at,
                "finished_at": None,
                "cancelled": False,
                "completed": False,
                "last_error": None,
            }
            thread = threading.Thread(
                target=self._periodic_loop,
                args=(token, payload, period_value, count, normalized_source, cancel_event),
                name="serial-mcp-periodic",
                daemon=True,
            )
            self._periodic_thread = thread
            thread.start()
        self._emit_status()
        return {"ok": True, "message": "周期发送已开始", "periodic": self.periodic_status()}

    def _periodic_loop(
        self,
        token: int,
        payload: bytes,
        period_ms: float,
        limit: int,
        source: str,
        cancel_event: threading.Event,
    ) -> None:
        sent = 0
        bytes_sent = 0
        cancelled = False
        completed = False
        error: str | None = None
        anchor = time.perf_counter()
        period_s = period_ms / 1000.0
        last_emit = 0.0
        try:
            while True:
                if cancel_event.is_set():
                    cancelled = True
                    break
                if limit > 0 and sent >= limit:
                    completed = True
                    break
                if sent > 0:
                    target = anchor + sent * period_s
                    if target <= time.perf_counter():
                        anchor = time.perf_counter()
                    else:
                        self._wait_until(target, cancel_event)
                    if cancel_event.is_set():
                        cancelled = True
                        break
                    if limit > 0 and sent >= limit:
                        completed = True
                        break
                self._enter_write_gate()
                try:
                    with self._write_lock:
                        with self._lock:
                            ser = self._ser
                            if ser is None:
                                raise SerialError("串口未连接，周期发送已停止", 409)
                        self._write_serial_chunk(ser, payload)
                    # 周期发送的 TX 记录统一标记为 periodic（任务来源保留在 periodic.source 中）
                    self._record_tx_event(payload, "periodic")
                finally:
                    self._leave_write_gate()
                sent += 1
                bytes_sent += len(payload)
                with self._periodic_lock:
                    if self._periodic_token == token:
                        self._periodic_state["sent"] = sent
                        self._periodic_state["bytes_written"] = bytes_sent
                now = time.monotonic()
                if now - last_emit >= 0.2:
                    self._emit({"type": "periodic", "periodic": self.periodic_status()})
                    last_emit = now
                if limit > 0 and sent >= limit:
                    completed = True
                    break
        except Exception as exc:
            error = exc.message if isinstance(exc, SerialError) else _friendly_exc(exc)
        finally:
            with self._periodic_lock:
                if self._periodic_token == token:
                    self._periodic_state.update(
                        {
                            "running": False,
                            "sent": sent,
                            "bytes_written": bytes_sent,
                            "finished_at": _iso_time(time.time()),
                            "cancelled": cancelled,
                            "completed": completed,
                            "last_error": error,
                        }
                    )
                    self._periodic_cancel = None
                    self._periodic_thread = None
            self._emit_status()

    def stop_cycle(self) -> dict[str, Any]:
        """请求停止当前正在执行的周期指令（write_cycle）。"""
        with self._cycle_lock:
            event = self._active_cycle_cancel
        if event is None:
            return {"ok": True, "stopping": False}
        event.set()
        return {"ok": True, "stopping": True}

    def write_cycle(
        self,
        steps: list[dict[str, Any]],
        *,
        repeat: int = 1,
        period_ms: float = 0.0,
        source: str = "api",
    ) -> dict[str, Any]:
        """在服务端按组循环发送多步指令（周期指令 / 周期序列）。

        - 每个步骤包含 data、format、line_ending、encoding、delay_ms；
        - delay_ms 是该步骤发送后、下一步骤开始前的等待（最后一步的 delay 不生效）；
        - 每组步骤立即连续发送（步骤延时为 0 时合并为一次写串口，避免帧间空隙）；
        - period_ms 为相邻两组开始时间的间隔（毫秒）；0 表示上一组结束后立即开始下一组；
        - repeat 为循环组数；可通过 stop_cycle() 在组间 / 步间安全停止。
        """
        if not isinstance(steps, (list, tuple)) or not steps:
            raise SerialError("steps 必须是非空步骤列表", 400)
        if len(steps) > MAX_CYCLE_STEPS:
            raise SerialError(
                f"步骤数量不能超过 {MAX_CYCLE_STEPS} 步（当前 {len(steps)} 步）", 400
            )
        payloads: list[bytes] = []
        delays: list[float] = []
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                raise SerialError(f"steps[{index}] 必须是对象", 400)
            data = step.get("data")
            if not isinstance(data, str):
                raise SerialError(f"steps[{index}].data 必须是字符串", 400)
            fmt = step.get("format", "text")
            if not isinstance(fmt, str):
                raise SerialError(f"steps[{index}].format 必须是字符串", 400)
            line_ending = step.get("line_ending", "none")
            encoding = step.get("encoding", "utf-8")
            delay_raw = step.get("delay_ms", 0)
            if isinstance(delay_raw, bool) or not isinstance(delay_raw, (int, float)):
                raise SerialError(f"steps[{index}].delay_ms 必须是数字", 400)
            delay_value = float(delay_raw)
            if (
                not math.isfinite(delay_value)
                or delay_value < 0
                or delay_value > MAX_CYCLE_STEP_DELAY_MS
            ):
                raise SerialError(
                    f"steps[{index}].delay_ms 必须在 0 ~ {MAX_CYCLE_STEP_DELAY_MS:g} 之间", 400
                )
            payloads.append(
                encode_payload(
                    data, format=fmt, line_ending=line_ending, encoding=encoding
                )
            )
            delays.append(delay_value)

        if isinstance(repeat, bool) or not isinstance(repeat, int) or repeat < 1 or repeat > MAX_CYCLE_REPEAT:
            raise SerialError(f"repeat 必须是 1 ~ {MAX_CYCLE_REPEAT} 之间的整数", 400)
        total_steps = len(payloads) * repeat
        if total_steps > MAX_BURST_FRAMES:
            raise SerialError(
                f"周期指令总步数不能超过 {MAX_BURST_FRAMES} 步（当前 {total_steps} 步）", 400
            )
        if isinstance(period_ms, bool) or not isinstance(period_ms, (int, float)):
            raise SerialError("period_ms 必须是数字", 400)
        period_value = float(period_ms)
        if (
            not math.isfinite(period_value)
            or period_value < 0
            or period_value > MAX_BURST_INTERVAL_MS
        ):
            raise SerialError(
                f"period_ms 必须在 0 ~ {MAX_BURST_INTERVAL_MS:g} 之间", 400
            )
        total_bytes = sum(len(payload) for payload in payloads) * repeat
        if total_bytes > MAX_BURST_BYTES:
            raise SerialError(
                f"周期指令总字节数不能超过 {MAX_BURST_BYTES} 字节（当前 {total_bytes} 字节）", 400
            )
        period_span = max(0, repeat - 1) * period_value / 1000.0
        if period_span > MAX_BURST_DURATION_SECONDS:
            raise SerialError(
                f"周期指令计划总时长约 {period_span:.1f} 秒，超过上限 {MAX_BURST_DURATION_SECONDS:g} 秒；"
                "请减少重复次数或组周期",
                400,
            )
        step_delay_sum = sum(delays[:-1]) if len(delays) > 1 else 0.0
        delay_span = step_delay_sum * repeat / 1000.0
        if delay_span > MAX_BURST_DURATION_SECONDS:
            raise SerialError(
                f"周期指令步骤延时累计约 {delay_span:.1f} 秒，超过上限 {MAX_BURST_DURATION_SECONDS:g} 秒",
                400,
            )
        normalized_source = normalize_source(source)
        self._enter_write_gate()
        try:
            if self.periodic_status().get("running"):
                raise SerialError("已有周期发送正在运行，请先停止后再试", 409)
            with self._cycle_lock:
                if self._active_cycle_cancel is not None:
                    raise SerialError("已有周期指令正在运行，请先停止后再试", 409)
                cancel_event = threading.Event()
                self._active_cycle_cancel = cancel_event
            try:
                return self._write_cycle_payloads(
                    payloads,
                    delays,
                    repeat,
                    period_value,
                    normalized_source,
                    cancel_event,
                )
            finally:
                with self._cycle_lock:
                    if self._active_cycle_cancel is cancel_event:
                        self._active_cycle_cancel = None
        finally:
            self._leave_write_gate()

    def _write_cycle_payloads(
        self,
        payloads: list[bytes],
        delays: list[float],
        repeat: int,
        period_ms: float,
        source: str,
        cancel_event: threading.Event,
    ) -> dict[str, Any]:
        total_bytes = sum(len(payload) for payload in payloads) * repeat
        with self._write_lock:
            with self._lock:
                ser = self._ser
                port = self._port
                config = self._config
                if ser is None:
                    raise SerialError("串口未打开，无法发送数据", 409)

            if config is not None:
                bits_per_byte = (
                    1
                    + config.bytesize
                    + (0 if config.parity == "N" else 1)
                    + float(config.stopbits)
                )
                wire_seconds = total_bytes * bits_per_byte / max(1, config.baudrate)
                if wire_seconds > MAX_BURST_DURATION_SECONDS:
                    raise SerialError(
                        f"按当前串口参数，这批周期指令至少需要约 {wire_seconds:.1f} 秒才能发完，"
                        f"超过上限 {MAX_BURST_DURATION_SECONDS:g} 秒；请减少数据量、重复次数或提高波特率",
                        400,
                    )

            start = time.perf_counter()
            anchor = start
            period_s = period_ms / 1000.0
            fast_group = all(delay <= 0 for delay in delays)
            group_total_bytes = sum(len(payload) for payload in payloads)
            combined_group = (
                b"".join(payloads)
                if fast_group and group_total_bytes <= MAX_WRITE_BYTES
                else None
            )
            frames_sent = 0
            bytes_sent = 0
            cycles_completed = 0
            cancelled = False

            for cycle_index in range(repeat):
                if cycle_index > 0 and period_s > 0:
                    self._wait_until(anchor + cycle_index * period_s, cancel_event)
                if cancel_event.is_set():
                    cancelled = True
                    break

                group_sent = bytearray()
                try:
                    if combined_group is not None:
                        self._write_serial_chunk(ser, combined_group)
                        group_sent.extend(combined_group)
                        bytes_sent += len(combined_group)
                        frames_sent += len(payloads)
                    else:
                        for index, payload in enumerate(payloads):
                            if cancel_event.is_set():
                                cancelled = True
                                break
                            self._write_serial_chunk(ser, payload)
                            group_sent.extend(payload)
                            bytes_sent += len(payload)
                            frames_sent += 1
                            if index < len(payloads) - 1 and delays[index] > 0:
                                self._wait_until(
                                    time.perf_counter() + delays[index] / 1000.0,
                                    cancel_event,
                                )
                                if cancel_event.is_set():
                                    cancelled = True
                                    break
                    if group_sent:
                        self._record_tx_event(bytes(group_sent), source)
                    if cancelled:
                        break
                    cycles_completed += 1
                except BaseException:
                    if group_sent:
                        try:
                            self._record_tx_event(bytes(group_sent), source)
                        except Exception:
                            pass
                    raise

            elapsed = time.perf_counter() - start
            average_period_ms = (
                elapsed * 1000.0 / (cycles_completed - 1)
                if cycles_completed > 1
                else 0.0
            )
            return {
                "ok": True,
                "port": port,
                "cycles_completed": cycles_completed,
                "cycles_planned": repeat,
                "steps_per_cycle": len(payloads),
                "frames_sent": frames_sent,
                "bytes_written": bytes_sent,
                "elapsed_ms": round(elapsed * 1000.0, 3),
                "period_ms": period_ms,
                "average_period_ms": round(average_period_ms, 3),
                "cancelled": cancelled,
                "source": source,
                "timestamp": _iso_time(time.time()),
            }

    def read(
        self,
        *,
        timeout: float = DEFAULT_READ_TIMEOUT,
        max_bytes: int = 4096,
        since_offset: int | None = None,
        encoding: str = "utf-8",
    ) -> dict[str, Any]:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise SerialError("timeout 必须是 0 ~ 60 之间的数字", 400)
        if not 0 <= float(timeout) <= 60:
            raise SerialError("timeout 超出范围（0 ~ 60 秒）", 400)
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int):
            raise SerialError("max_bytes 必须是整数", 400)
        if not 1 <= max_bytes <= MAX_READ_BYTES:
            raise SerialError(f"max_bytes 超出范围（1 ~ {MAX_READ_BYTES}）", 400)
        if since_offset is not None:
            if isinstance(since_offset, bool) or not isinstance(since_offset, int):
                raise SerialError("since_offset 必须是非负整数", 400)
            if since_offset < 0:
                raise SerialError("since_offset 不能为负数", 400)
        normalized_encoding = _validate_encoding(encoding)

        # 有界读取等待：避免大量长轮询 read 占满线程池，导致状态查询 / 写入 / 断开操作无法及时响应
        with self._read_gate:
            if self._pending_reads >= MAX_PENDING_READS:
                raise SerialError(
                    f"读取队列繁忙（最多同时等待 {MAX_PENDING_READS} 个读取请求），请稍后重试",
                    429,
                )
            self._pending_reads += 1
        try:
            return self._read_wait(
                timeout=float(timeout),
                max_bytes=max_bytes,
                since_offset=since_offset,
                encoding=normalized_encoding,
            )
        finally:
            with self._read_gate:
                self._pending_reads -= 1

    def _read_wait(
        self,
        *,
        timeout: float,
        max_bytes: int,
        since_offset: int | None,
        encoding: str,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        with self._rx_cond:
            if self._ser is None and self._disconnected_error is None:
                raise SerialError("串口未打开，无法读取", 409)

            implicit_cursor = since_offset is None
            cursor = self._read_cursor if implicit_cursor else int(since_offset)
            dropped = 0

            while True:
                if cursor < self._rx_base:
                    dropped += self._rx_base - cursor
                    cursor = self._rx_base
                available = self._rx_total - cursor
                if available > 0:
                    break
                if self._ser is None:
                    raise SerialError(
                        f"串口连接已断开：{self._disconnected_error or '未知原因'}", 409
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._rx_cond.wait(remaining)

            available = max(0, self._rx_total - cursor)
            if available > 0:
                take = min(available, max_bytes)
                start = cursor - self._rx_base
                chunk = bytes(self._rx_buffer[start : start + take])
                truncated = available > take
                next_cursor = cursor + take
            else:
                chunk = b""
                truncated = False
                next_cursor = cursor

            if implicit_cursor:
                self._read_cursor = next_cursor

            connected = self._ser is not None
            port = self._port
            last_error = self._last_error

        return {
            "port": port,
            "bytes": len(chunk),
            "text": decode_text(chunk, encoding),
            "hex": format_hex(chunk),
            "base64": base64.b64encode(chunk).decode("ascii"),
            "offset": cursor,
            "next_offset": next_cursor,
            "dropped": dropped,
            "truncated": truncated,
            "connected": connected,
            "last_error": last_error,
            "timestamp": _iso_time(time.time()),
        }

    # ------------------------------------------------------------------ 读线程
    def _reader_loop(self, ser: Any, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                try:
                    waiting = int(getattr(ser, "in_waiting", 0) or 0)
                except (serial.SerialException, OSError, ValueError):
                    waiting = 0

                if waiting > 0:
                    chunk = ser.read(min(waiting, READER_CHUNK_BYTES))
                else:
                    chunk = ser.read(1)
            except (
                serial.SerialException,
                OSError,
                ValueError,
                TypeError,
            ) as exc:
                if not stop_event.is_set():
                    self._handle_io_failure(ser, exc)
                return
            except Exception as exc:  # 未知异常也按连接中断处理，避免线程静默死亡
                if not stop_event.is_set():
                    self._handle_io_failure(ser, exc)
                return

            if not chunk:
                continue
            if stop_event.is_set():
                return
            if not self._ingest_rx(ser, bytes(chunk)):
                return

    def _ingest_rx(self, ser: Any, chunk: bytes) -> bool:
        event: dict[str, Any] | None = None
        with self._rx_cond:
            if self._ser is not ser:
                return False
            self._rx_buffer.extend(chunk)
            overflow = len(self._rx_buffer) - self._rx_buffer_limit
            if overflow > 0:
                del self._rx_buffer[:overflow]
                self._rx_base += overflow
            self._rx_total += len(chunk)
            self._rx_bytes += len(chunk)
            now = time.time()
            self._last_rx_ts = now
            event = self._append_event_locked("rx", chunk, now)
            self._rx_cond.notify_all()
        if event is not None:
            self._emit(event)
        return True

    def _append_event_locked(
        self,
        direction: str,
        data: bytes,
        ts: float,
        *,
        source: str | None = None,
    ) -> dict[str, Any]:
        event = _SerialEvent(
            id=self._next_event_id,
            ts=ts,
            direction=direction,
            data=bytes(data),
            source=source,
            port=self._port,
        )
        self._next_event_id += 1
        self._events.append(event)
        self._events_bytes += len(event.data)
        while len(self._events) > self._history_limit or (
            self._events_bytes > self._history_bytes_limit and len(self._events) > 1
        ):
            removed = self._events.popleft()
            self._events_bytes -= len(removed.data)
        return event.to_dict()

    def _handle_io_failure(self, ser: Any, exc: BaseException) -> None:
        with self._rx_cond:
            if self._ser is not ser:
                return
            port = self._port
            message = f"串口 {port} 连接中断：{_friendly_exc(exc)}"
            self._ser = None
            if self._stop_event is not None:
                self._stop_event.set()
            self._stop_event = None
            self._last_error = message
            self._disconnected_error = message
            self._dtr = None
            self._rts = None
            self._connected_at = None
            self._rx_cond.notify_all()
        self._cancel_periodic()
        try:
            ser.close()
        except Exception:
            pass
        self._emit_status()
