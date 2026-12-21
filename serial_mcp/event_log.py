"""可选的服务端 JSONL 数据日志：把 TX/RX 事件异步追加写入文件，并按大小轮转。

磁盘写入放在独立后台线程中执行，串口读线程 / 写线程只做一次非阻塞入队，
即使日志磁盘变慢也不会阻塞串口收发或导致串口驱动缓冲溢出丢数据。
"""

from __future__ import annotations

import json
import os
import queue
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_MAX_BYTES = 20 * 1024 * 1024
DEFAULT_BACKUPS = 3
DEFAULT_QUEUE_SIZE = 4096


def _iso_time(ts: float | None) -> str | None:
    if not isinstance(ts, (int, float)):
        return None
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="milliseconds")


class SerialLogWriter:
    """可调用对象：作为 SerialManager 的事件监听器使用。

    每条 TX/RX 记录为一行 JSON，包含时间、方向、来源、端口、字节数、HEX 与文本。
    单个文件超过 ``max_bytes`` 时轮转为 ``<name>.1``、``<name>.2`` ...，保留 ``backups`` 份。
    日志队列有界；极端情况下队列满时丢弃新日志并累计到 ``dropped``，绝不阻塞串口线程。
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        backups: int = DEFAULT_BACKUPS,
        queue_size: int = DEFAULT_QUEUE_SIZE,
    ) -> None:
        self.path = Path(path).expanduser()
        self.max_bytes = max(1024, int(max_bytes))
        self.backups = max(0, int(backups))
        self._file_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._file: Any = None
        self._size = 0
        self._closed = False
        self.dropped = 0
        self._queue: queue.Queue[str] = queue.Queue(maxsize=max(16, int(queue_size)))
        self._open_append()
        self._worker = threading.Thread(
            target=self._run, name="serial-log-writer", daemon=True
        )
        self._worker.start()

    def _open_append(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.path.open("a", encoding="utf-8", newline="\n")
        try:
            self._size = self.path.stat().st_size
        except OSError:
            self._size = 0

    def _backup_path(self, index: int) -> Path:
        return self.path.with_name(f"{self.path.name}.{index}")

    def _rotate(self) -> None:
        if self._file is not None:
            try:
                self._file.close()
            except Exception:
                pass
            self._file = None

        if self.backups <= 0:
            self._file = self.path.open("w", encoding="utf-8", newline="\n")
            self._size = 0
            return

        for index in range(self.backups, 0, -1):
            source = self._backup_path(index - 1) if index > 1 else self.path
            target = self._backup_path(index)
            if not source.exists():
                continue
            try:
                if target.exists():
                    target.unlink()
                os.replace(source, target)
            except OSError:
                pass
        self._file = self.path.open("a", encoding="utf-8", newline="\n")
        self._size = 0

    def _write_line(self, line: str, encoded_size: int) -> None:
        with self._file_lock:
            if self._file is None:
                return
            if self._size > 0 and self._size + encoded_size > self.max_bytes:
                self._rotate()
            if self._file is not None:
                self._file.write(line)
                self._file.flush()
                self._size += encoded_size

    def _run(self) -> None:
        while True:
            try:
                item = self._queue.get(timeout=0.1)
            except queue.Empty:
                if self._closed and self._queue.empty():
                    break
                continue
            try:
                line, encoded_size = item
                try:
                    self._write_line(line, encoded_size)
                except Exception:
                    # 磁盘写入失败不能影响串口线程，也不能让日志线程退出
                    pass
            finally:
                self._queue.task_done()

    def __call__(self, event: dict[str, Any]) -> None:
        if not isinstance(event, dict) or event.get("type") != "data":
            return
        if self._closed:
            return
        record = {
            "timestamp": _iso_time(event.get("ts")),
            "epoch": event.get("ts"),
            "port": event.get("port"),
            "direction": event.get("direction"),
            "source": event.get("source"),
            "size": event.get("size"),
            "hex": event.get("hex"),
            "text": event.get("text"),
        }
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        encoded_size = len(line.encode("utf-8"))
        try:
            self._queue.put_nowait((line, encoded_size))
        except queue.Full:
            self.dropped += 1

    def flush(self, timeout: float = 3.0) -> bool:
        """等待队列中的日志写完（主要用于测试或优雅退出前的检查）。"""
        deadline = time.monotonic() + max(0.0, timeout)
        while self._queue.unfinished_tasks > 0:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
        return True

    def close(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
        # 先让后台线程把队列中已有的日志按顺序写完，再关闭文件
        self._worker.join(timeout=5.0)
        with self._file_lock:
            if self._file is not None:
                try:
                    self._file.close()
                except Exception:
                    pass
                self._file = None
