"""测试用假串口：模拟 pyserial 的 Serial 行为，支持注入数据与故障。"""

from __future__ import annotations

import queue
import threading
import time
from typing import Any

import serial


class FakeSerial:
    def __init__(
        self,
        *,
        port: str,
        baudrate: int = 9600,
        bytesize: int = 8,
        parity: str = serial.PARITY_NONE,
        stopbits: int | float = 1,
        timeout: float | None = None,
        write_timeout: float | None = None,
        xonxoff: bool = False,
        rtscts: bool = False,
        dsrdtr: bool = False,
        **kwargs: Any,
    ) -> None:
        self.port = port
        self.timeout = timeout
        self.write_timeout = write_timeout
        self.extra_kwargs = kwargs
        self._baudrate = baudrate
        self._bytesize = bytesize
        self._parity = parity
        self._stopbits = stopbits
        self._xonxoff = xonxoff
        self._rtscts = rtscts
        self._dsrdtr = dsrdtr
        self._dtr = True
        self._rts = True
        self.is_open = True
        self._closed = threading.Event()
        self._rx: queue.Queue[Any] = queue.Queue()

        self.io_error: BaseException | None = None
        self.write_error: BaseException | None = None
        self.flush_error: BaseException | None = None
        self.reject_attrs: set[str] = set()

        self.written = bytearray()
        self.write_chunks: list[bytes] = []
        self.reset_input_calls = 0
        self.reset_output_calls = 0
        self.write_delay = 0.0
        self.closed = False

    # ------------------------------------------------------------- 配置属性
    def _check_open(self) -> None:
        if self._closed.is_set():
            raise serial.SerialException("ClearCommError failed (Port is closed)")
        if self.io_error is not None:
            raise self.io_error

    def _get(self, name: str) -> Any:
        self._check_open()
        return getattr(self, f"_{name}")

    def _set(self, name: str, value: Any) -> None:
        self._check_open()
        if name in self.reject_attrs:
            raise ValueError(f"{name} is not supported by this device")
        setattr(self, f"_{name}", value)

    baudrate = property(lambda self: self._get("baudrate"), lambda self, v: self._set("baudrate", v))
    bytesize = property(lambda self: self._get("bytesize"), lambda self, v: self._set("bytesize", v))
    parity = property(lambda self: self._get("parity"), lambda self, v: self._set("parity", v))
    stopbits = property(lambda self: self._get("stopbits"), lambda self, v: self._set("stopbits", v))
    xonxoff = property(lambda self: self._get("xonxoff"), lambda self, v: self._set("xonxoff", v))
    rtscts = property(lambda self: self._get("rtscts"), lambda self, v: self._set("rtscts", v))
    dsrdtr = property(lambda self: self._get("dsrdtr"), lambda self, v: self._set("dsrdtr", v))
    dtr = property(lambda self: self._get("dtr"), lambda self, v: self._set("dtr", v))
    rts = property(lambda self: self._get("rts"), lambda self, v: self._set("rts", v))

    # ------------------------------------------------------------- 数据接口
    @property
    def in_waiting(self) -> int:
        self._check_open()
        if self._rx.empty():
            return 0
        return 1

    def read(self, size: int = 1) -> bytes:
        self._check_open()
        try:
            item = self._rx.get(timeout=self.timeout if self.timeout is not None else 0.05)
        except queue.Empty:
            return b""
        if item is None:
            raise serial.SerialException("ClearCommError failed (Port is closed)")
        if isinstance(item, BaseException):
            raise item
        return bytes(item)

    def inject(self, data: bytes) -> None:
        self._rx.put(bytes(data))

    def unplug(self, error: BaseException | None = None) -> None:
        self.io_error = error or serial.SerialException("ClearCommError failed (设备已拔出)")
        self._rx.put(self.io_error)

    def write(self, data: bytes) -> int:
        self._check_open()
        if self.write_delay:
            time.sleep(self.write_delay)
        self._check_open()
        if self.write_error is not None:
            raise self.write_error
        payload = bytes(data)
        self.written.extend(payload)
        self.write_chunks.append(payload)
        return len(payload)

    def flush(self) -> None:
        self._check_open()
        if self.flush_error is not None:
            raise self.flush_error

    def reset_input_buffer(self) -> None:
        self._check_open()
        self.reset_input_calls += 1
        while True:
            try:
                self._rx.get_nowait()
            except queue.Empty:
                break

    def reset_output_buffer(self) -> None:
        self._check_open()
        self.reset_output_calls += 1

    def close(self) -> None:
        if self._closed.is_set():
            return
        self.closed = True
        self.is_open = False
        self._closed.set()
        self._rx.put(None)


class FakeSerialFactory:
    def __init__(self) -> None:
        self.instances: list[FakeSerial] = []
        self.open_error: BaseException | None = None
        self.reject_on_open: set[str] = set()

    def __call__(self, **kwargs: Any) -> FakeSerial:
        if self.open_error is not None:
            raise self.open_error
        instance = FakeSerial(**kwargs)
        instance.reject_attrs.update(self.reject_on_open)
        self.instances.append(instance)
        return instance

    @property
    def last(self) -> FakeSerial:
        assert self.instances, "尚未创建任何 FakeSerial"
        return self.instances[-1]


def wait_for(predicate, timeout: float = 2.0, interval: float = 0.005, message: str = "条件未在超时内满足") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(message)
