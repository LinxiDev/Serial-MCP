"""固件文件目录、HTTP 文件列表信息与只读 TFTP 服务。"""

from __future__ import annotations

import base64
import binascii
import contextvars
import io
import logging
import os
import re
import socket
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Callable
from urllib.parse import quote

from .network import build_access_urls

logger = logging.getLogger("serial_mcp.files")

MAX_UPLOAD_BYTES = 256 * 1024 * 1024
MAX_FILE_READ_BYTES = 16 * 1024 * 1024
DEFAULT_TFTP_PORT = 69
TFTP_BLOCK_SIZE = 512
TFTP_RRQ = 1
TFTP_WRQ = 2
TFTP_DATA = 3
TFTP_ACK = 4
TFTP_ERROR = 5
TFTP_OACK = 6
LOCAL_CLIENT_IP = "local"
DEFAULT_UPLOAD_EXTENSIONS: tuple[str, ...] = (
    "bin",
    "hex",
    "img",
    "elf",
    "uf2",
    "fw",
    "rom",
    "axf",
    "srec",
    "zip",
    "gz",
    "tar",
    "tgz",
    "xz",
)
MAX_UPLOAD_EXTENSIONS = 64
TRANSFER_HISTORY_LIMIT = 200
_UPLOAD_EXTENSION_RE = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,31}$")

_current_client_ip: contextvars.ContextVar[str] = contextvars.ContextVar(
    "serial_mcp_client_ip", default=""
)


def normalize_client_ip(value: Any) -> str:
    """规范化记录用的来源 IP（保留本机标记 local / 测试客户端名称）。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if "%" in text:
        text = text.split("%", 1)[0]
    if text.lower().startswith("::ffff:") and "." in text:
        text = text[7:]
    return text[:80]


def get_current_client_ip() -> str:
    try:
        return _current_client_ip.get()
    except LookupError:
        return ""


def set_current_client_ip(value: Any) -> contextvars.Token[str]:
    return _current_client_ip.set(normalize_client_ip(value))


def reset_current_client_ip(token: contextvars.Token[str]) -> None:
    _current_client_ip.reset(token)


def derive_transfer_method(source: Any, method: Any = None) -> str:
    """根据来源推导传输方式：http / tftp / mcp / rest。"""
    explicit = str(method or "").strip().lower()
    if explicit in ("http", "tftp", "mcp", "rest"):
        return explicit
    key = str(source or "").strip().lower()
    if key == "tftp":
        return "tftp"
    if key == "rest":
        return "rest"
    if key == "mcp" or key.startswith("mcp-"):
        return "mcp"
    return "http"


def parse_upload_extensions(
    value: str | list[str] | tuple[str, ...] | None,
) -> list[str]:
    """解析允许上传的扩展名；留空恢复默认，* 表示允许所有文件。"""
    if value is None:
        return list(DEFAULT_UPLOAD_EXTENSIONS)
    explicit_list = isinstance(value, (list, tuple))
    if isinstance(value, str):
        if not value.strip():
            return list(DEFAULT_UPLOAD_EXTENSIONS)
        raw_items = re.split(r"[,;，；、\s]+", value.strip())
    elif explicit_list:
        raw_items = []
        for item in value:
            raw_items.extend(re.split(r"[,;，；、\s]+", str(item or "").strip()))
    else:
        raise FileStoreError("upload_extensions 必须是字符串或字符串列表", 400)
    tokens: list[str] = []
    for item in raw_items:
        token = str(item or "").strip().lower()
        if not token:
            continue
        while token.startswith("."):
            token = token[1:]
        if not token:
            continue
        if token == "*":
            return ["*"]
        if ".." in token or "/" in token or "\\" in token or not _UPLOAD_EXTENSION_RE.match(token):
            raise FileStoreError(
                f"允许上传的扩展名无效：{item}（仅支持字母、数字、点、下划线、加号和连字符）",
                400,
            )
        if token not in tokens:
            tokens.append(token)
        if len(tokens) > MAX_UPLOAD_EXTENSIONS:
            raise FileStoreError(f"允许上传的扩展名最多 {MAX_UPLOAD_EXTENSIONS} 个", 400)
    if not tokens:
        return [] if explicit_list else list(DEFAULT_UPLOAD_EXTENSIONS)
    return tokens


def format_upload_extensions(extensions: list[str]) -> str:
    if list(extensions) == ["*"]:
        return "*"
    if not extensions:
        return ""
    return ", ".join(f".{ext}" for ext in extensions)


def upload_accept_value(extensions: list[str]) -> str:
    if not extensions or list(extensions) == ["*"]:
        return ""
    return ",".join(f".{ext}" for ext in extensions)


class FileStoreError(Exception):
    """文件操作业务错误，带 HTTP 状态码。"""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _friendly_exc(exc: BaseException) -> str:
    text = str(exc).strip()
    return text or exc.__class__.__name__


def default_download_dir() -> Path:
    """默认文件目录：当前用户的本机下载文件夹。"""
    return (Path.home() / "Downloads").resolve()


class FileStore:
    """管理固件文件目录并提供文件列表 / 保存 / 删除 / 目录切换。"""

    def __init__(
        self,
        directory: str | Path | None = None,
        *,
        default_directory: str | Path | None = None,
        host: str = "0.0.0.0",
        port: int = 8765,
        tftp_status_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.default_directory = (
            Path(default_directory).expanduser().resolve()
            if default_directory is not None
            else default_download_dir()
        )
        self._host = host or "0.0.0.0"
        self._port = int(port)
        self._tftp_status_provider = tftp_status_provider
        self.default_upload_extensions = list(DEFAULT_UPLOAD_EXTENSIONS)
        self._upload_extensions = list(self.default_upload_extensions)
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        self._transfer_lock = threading.RLock()
        self._transfers: dict[str, dict[str, Any]] = {}
        self._transfer_order: list[str] = []
        initial = self._normalize_path(directory) if directory else self.default_directory
        self._directory = self._ensure_directory(initial)

    # ------------------------------------------------------------------ 事件 / 传输入口
    def add_listener(self, callback: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def _emit_event(self, event: dict[str, Any]) -> None:
        with self._lock:
            listeners = tuple(self._listeners)
        for callback in listeners:
            try:
                callback(event)
            except Exception:
                logger.debug("文件事件回调失败", exc_info=True)

    def _emit_files_changed(self, source: str | None = None) -> None:
        try:
            payload = self.list_files()
        except FileStoreError:
            payload = None
        self._emit_event({"type": "files_changed", "payload": payload, "source": source})

    def _prune_transfers_locked(self) -> None:
        keep: list[str] = []
        history = 0
        for tid in reversed(self._transfer_order):
            record = self._transfers.get(tid)
            if record is None:
                continue
            if record.get("status") == "active":
                keep.append(tid)
            elif history < TRANSFER_HISTORY_LIMIT:
                keep.append(tid)
                history += 1
        self._transfer_order = list(reversed(keep))
        allowed = set(self._transfer_order)
        for tid in list(self._transfers):
            if tid not in allowed:
                del self._transfers[tid]

    @staticmethod
    def _transfer_public(record: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in record.items() if not key.startswith("_")}

    def _notify_transfer(self, tid: str) -> None:
        with self._transfer_lock:
            self._prune_transfers_locked()
            record = self._transfers.get(tid)
            public = self._transfer_public(record) if record is not None else None
        if public is not None:
            self._emit_event({"type": "file_transfer", "transfer": public})

    def transfers_snapshot(self) -> list[dict[str, Any]]:
        with self._transfer_lock:
            self._prune_transfers_locked()
            return [
                self._transfer_public(self._transfers[tid])
                for tid in reversed(self._transfer_order)
                if tid in self._transfers
            ]

    def start_transfer(
        self,
        direction: str,
        filename: str,
        bytes_total: int = 0,
        *,
        source: str = "http",
        transfer_id: str | None = None,
        client_ip: str | None = None,
        method: str | None = None,
    ) -> str:
        clean_name = self._safe_name(filename, allow_paths=True)
        direction = "download" if direction == "download" else "upload"
        total = max(0, int(bytes_total or 0))
        normalized_source = str(source or "http").strip()[:24] or "http"
        resolved_method = derive_transfer_method(normalized_source, method)
        resolved_ip = (
            get_current_client_ip()
            if client_ip is None
            else normalize_client_ip(client_ip)
        )
        if not resolved_ip and normalized_source.lower() == "mcp-stdio":
            resolved_ip = LOCAL_CLIENT_IP
        now = time.time()
        with self._transfer_lock:
            tid = str(transfer_id).strip()[:80] if transfer_id else uuid.uuid4().hex[:12]
            if not tid:
                tid = uuid.uuid4().hex[:12]
            existing = self._transfers.get(tid)
            if existing is not None and existing.get("status") == "active":
                update: dict[str, Any] = {
                    "direction": direction,
                    "filename": clean_name,
                    "bytes_total": total,
                    "source": normalized_source,
                    "method": resolved_method,
                    "updated_at": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
                    "_updated_ts": now,
                    "error": None,
                }
                if resolved_ip or "client_ip" not in existing:
                    update["client_ip"] = resolved_ip
                existing.update(update)
            else:
                self._transfers[tid] = {
                    "id": tid,
                    "direction": direction,
                    "filename": clean_name,
                    "bytes_total": total,
                    "bytes_done": 0,
                    "status": "active",
                    "source": normalized_source,
                    "method": resolved_method,
                    "client_ip": resolved_ip,
                    "started_at": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
                    "updated_at": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
                    "error": None,
                    "_updated_ts": now,
                }
                self._transfer_order.append(tid)
            self._transfer_order = [item for item in self._transfer_order if item in self._transfers]
        self._notify_transfer(tid)
        return tid

    def update_transfer(
        self,
        transfer_id: str,
        *,
        bytes_done: int | None = None,
        bytes_total: int | None = None,
        status: str | None = None,
        error: str | None = None,
        emit: bool = True,
    ) -> dict[str, Any] | None:
        with self._transfer_lock:
            record = self._transfers.get(str(transfer_id))
            if record is None:
                return None
            if bytes_done is not None:
                record["bytes_done"] = max(0, int(bytes_done))
            if bytes_total is not None:
                record["bytes_total"] = max(0, int(bytes_total))
            if status is not None:
                record["status"] = status
            if error is not None:
                record["error"] = error
            now = time.time()
            record["updated_at"] = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
            record["_updated_ts"] = now
            public = self._transfer_public(record)
        if emit:
            self._emit_event({"type": "file_transfer", "transfer": public})
        return public

    def finish_transfer(
        self,
        transfer_id: str,
        *,
        status: str = "completed",
        bytes_done: int | None = None,
        error: str | None = None,
    ) -> dict[str, Any] | None:
        return self.update_transfer(
            transfer_id,
            bytes_done=bytes_done,
            status=status,
            error=error,
            emit=True,
        )

    def report_transfer(
        self,
        data: dict[str, Any],
        *,
        client_ip: str | None = None,
    ) -> dict[str, Any] | None:
        """接收 Web 客户端上报的上传/下载进度，并广播到所有 Web 客户端。"""
        if not isinstance(data, dict):
            return None
        tid = str(data.get("id") or "").strip()[:80]
        if not tid:
            return None
        direction = "download" if data.get("direction") == "download" else "upload"
        status = str(data.get("status") or "active")
        if status not in ("active", "completed", "failed", "cancelled"):
            status = "active"
        try:
            total = max(0, int(data.get("bytes_total") or 0))
            done = max(0, int(data.get("bytes_done") or 0))
        except (TypeError, ValueError):
            total, done = 0, 0
        reported_ip = normalize_client_ip(client_ip) if client_ip is not None else ""
        now = time.time()
        with self._transfer_lock:
            record = self._transfers.get(tid)
            if record is None:
                try:
                    filename = self._safe_name(str(data.get("filename") or "file"), allow_paths=True)
                except FileStoreError:
                    return None
                source_value = str(data.get("source") or "web").strip()[:24] or "web"
                record = {
                    "id": tid,
                    "direction": direction,
                    "filename": filename,
                    "bytes_total": total,
                    "bytes_done": done,
                    "status": status,
                    "source": source_value,
                    "method": derive_transfer_method(source_value),
                    "client_ip": reported_ip,
                    "started_at": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
                    "updated_at": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
                    "error": str(data.get("error") or "")[:200] or None,
                    "_updated_ts": now,
                }
                self._transfers[tid] = record
                self._transfer_order.append(tid)
            else:
                if "filename" in data:
                    try:
                        record["filename"] = self._safe_name(str(data.get("filename") or ""), allow_paths=True)
                    except FileStoreError:
                        pass
                if data.get("direction") in ("upload", "download"):
                    record["direction"] = data["direction"]
                record["bytes_total"] = total if total else record.get("bytes_total", 0)
                record["bytes_done"] = done
                record["status"] = status
                if not record.get("method"):
                    record["method"] = derive_transfer_method(record.get("source") or "web")
                if reported_ip and not str(record.get("client_ip") or "").strip():
                    record["client_ip"] = reported_ip
                if data.get("error"):
                    record["error"] = str(data.get("error"))[:200]
                elif status == "active":
                    record["error"] = None
                now = time.time()
                record["updated_at"] = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
                record["_updated_ts"] = now
            public = self._transfer_public(record)
        self._emit_event({"type": "file_transfer", "transfer": public})
        return public

    # ------------------------------------------------------------------ 目录
    def _normalize_path(self, raw: str | Path) -> Path:
        text = str(raw).strip()
        if not text:
            raise FileStoreError("目录不能为空", 400)
        expanded = os.path.expandvars(text)
        path = Path(expanded).expanduser()
        if not path.is_absolute():
            path = Path.home() / path
        try:
            return path.resolve()
        except OSError as exc:
            raise FileStoreError(f"目录路径无效：{_friendly_exc(exc)}", 400) from exc

    def _ensure_directory(self, path: Path) -> Path:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise FileStoreError(f"无法创建或访问目录 {path}：{_friendly_exc(exc)}", 400) from exc
        if not path.is_dir():
            raise FileStoreError(f"路径不是目录：{path}", 400)
        return path

    @property
    def directory(self) -> Path:
        with self._lock:
            return self._directory

    def set_tftp_status_provider(self, provider: Callable[[], dict[str, Any]] | None) -> None:
        with self._lock:
            self._tftp_status_provider = provider

    def _tftp_status(self) -> dict[str, Any]:
        provider = self._tftp_status_provider
        if callable(provider):
            try:
                status = provider()
                if isinstance(status, dict):
                    return status
            except Exception:
                logger.debug("获取 TFTP 状态失败", exc_info=True)
        return {
            "enabled": False,
            "running": False,
            "host": self._host,
            "port": None,
            "error": None,
        }

    def _url_bases(self, tftp_status: dict[str, Any]) -> tuple[list[str], list[str]]:
        urls = build_access_urls(self._host, self._port)
        all_urls = list(urls["all"])
        http_bases = [f"{url}/api/files/download" for url in all_urls]
        tftp_bases: list[str] = []
        tftp_port = tftp_status.get("port")
        if tftp_status.get("running") and tftp_port:
            for url in all_urls:
                rest = url.split("://", 1)[-1]
                host_only = rest.rsplit(":", 1)[0] if ":" in rest else rest
                tftp_bases.append(f"tftp://{host_only}:{tftp_port}")
        return http_bases, tftp_bases

    def config_payload(self) -> dict[str, Any]:
        with self._lock:
            directory = str(self._directory)
            default_directory = str(self.default_directory)
            upload_extensions = list(self._upload_extensions)
            default_upload_extensions = list(self.default_upload_extensions)
        tftp_status = self._tftp_status()
        http_bases, tftp_bases = self._url_bases(tftp_status)
        return {
            "ok": True,
            "directory": directory,
            "default_directory": default_directory,
            "upload_extensions": upload_extensions,
            "default_upload_extensions": default_upload_extensions,
            "upload_extensions_text": format_upload_extensions(upload_extensions),
            "upload_accept": upload_accept_value(upload_extensions),
            "http_bases": http_bases,
            "tftp_bases": tftp_bases,
            "tftp": tftp_status,
        }

    def set_directory(self, directory: str | Path | None = None) -> dict[str, Any]:
        with self._lock:
            if directory is None or str(directory).strip() == "":
                target = self.default_directory
            else:
                target = self._normalize_path(directory)
            self._directory = self._ensure_directory(target)
            payload = self.config_payload()
        self._emit_files_changed("config")
        return payload

    def set_upload_extensions(
        self,
        extensions: str | list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        parsed = parse_upload_extensions(extensions)
        with self._lock:
            self._upload_extensions = parsed
            payload = self.config_payload()
        self._emit_files_changed("config")
        return payload

    @staticmethod
    def _upload_allowed(name: str, extensions: list[str]) -> bool:
        if "*" in extensions:
            return True
        lowered = name.lower()
        return any(lowered.endswith(f".{ext}") for ext in extensions)

    def _ensure_upload_allowed(self, name: str, extensions: list[str]) -> None:
        if self._upload_allowed(name, extensions):
            return
        if not extensions:
            reason = "当前未允许任何类型"
        else:
            reason = f"当前仅允许：{format_upload_extensions(extensions)}"
        raise FileStoreError(
            f"不允许上传该文件类型：{name}（{reason}）",
            400,
        )

    # ------------------------------------------------------------------ 文件
    def _safe_name(self, filename: str, *, allow_paths: bool = False) -> str:
        raw = str(filename or "").strip()
        if not raw or "\x00" in raw:
            raise FileStoreError("文件名无效", 400)
        if allow_paths:
            raw = raw.replace("\\", "/").split("/")[-1].strip()
        if not raw or raw in (".", "..") or "/" in raw or "\\" in raw:
            raise FileStoreError("文件名无效", 400)
        return raw

    def resolve_file(self, filename: str) -> Path:
        name = self._safe_name(filename)
        with self._lock:
            base = self._directory
            candidate = (base / name).resolve()
            try:
                candidate.relative_to(base.resolve())
            except ValueError as exc:
                raise FileStoreError("文件名无效", 400) from exc
            if not candidate.is_file():
                raise FileStoreError(f"文件不存在：{name}", 404)
            return candidate

    def _entry(self, path: Path) -> dict[str, Any]:
        try:
            stat = path.stat()
        except OSError as exc:
            raise FileStoreError(f"无法读取文件信息：{_friendly_exc(exc)}", 500) from exc
        modified = stat.st_mtime
        return {
            "name": path.name,
            "size": stat.st_size,
            "modified": modified,
            "modified_ms": int(modified * 1000),
            "modified_text": datetime.fromtimestamp(modified).strftime("%Y-%m-%d %H:%M:%S"),
        }

    def list_files(self) -> dict[str, Any]:
        base = self.directory
        entries: list[dict[str, Any]] = []
        try:
            for child in base.iterdir():
                if child.is_file():
                    try:
                        entries.append(self._entry(child))
                    except FileStoreError:
                        continue
        except OSError as exc:
            raise FileStoreError(f"读取目录失败：{_friendly_exc(exc)}", 500) from exc
        entries.sort(key=lambda item: item["name"].casefold())
        payload = self.config_payload()
        payload.update(
            {
                "count": len(entries),
                "files": entries,
                "transfers": self.transfers_snapshot(),
            }
        )
        return payload

    def file_info(self, filename: str) -> dict[str, Any]:
        path = self.resolve_file(filename)
        entry = self._entry(path)
        payload = self.config_payload()
        encoded = quote(entry["name"])
        entry["http_urls"] = [f"{base}/{encoded}" for base in payload["http_bases"]]
        entry["tftp_urls"] = [f"{base}/{encoded}" for base in payload["tftp_bases"]]
        entry["directory"] = payload["directory"]
        entry["tftp"] = payload["tftp"]
        return entry

    def save_upload(
        self,
        filename: str,
        stream: BinaryIO,
        *,
        total_size: int | None = None,
        source: str = "web",
        transfer_id: str | None = None,
        client_ip: str | None = None,
        method: str | None = None,
    ) -> dict[str, Any]:
        name = self._safe_name(filename, allow_paths=True)
        with self._lock:
            directory = self._directory
            allowed_extensions = list(self._upload_extensions)
        self._ensure_upload_allowed(name, allowed_extensions)
        target = directory / name
        if target.exists() and target.is_dir():
            raise FileStoreError(f"同名目录已存在：{name}", 400)
        temp = directory / f".{name}.{uuid.uuid4().hex}.uploading"
        initial_total = int(total_size or 0)
        tid = self.start_transfer(
            "upload",
            name,
            initial_total,
            source=source,
            transfer_id=transfer_id,
            client_ip=client_ip,
            method=method,
        )
        total = 0
        try:
            with open(temp, "wb") as output:
                while True:
                    chunk = stream.read(512 * 1024)
                    if not chunk:
                        break
                    if isinstance(chunk, str):
                        chunk = chunk.encode("utf-8")
                    total += len(chunk)
                    if total > MAX_UPLOAD_BYTES:
                        raise FileStoreError(
                            f"文件超过上限 {MAX_UPLOAD_BYTES // (1024 * 1024)} MB", 413
                        )
                    output.write(chunk)
                    self.update_transfer(
                        tid,
                        bytes_done=total,
                        bytes_total=initial_total or total,
                        emit=True,
                    )
            os.replace(temp, target)
        except FileStoreError as exc:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            self.finish_transfer(tid, status="failed", bytes_done=total, error=exc.message)
            raise
        except OSError as exc:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            message = f"保存文件失败：{_friendly_exc(exc)}"
            self.finish_transfer(tid, status="failed", bytes_done=total, error=message)
            raise FileStoreError(message, 500) from exc
        self.update_transfer(
            tid,
            bytes_done=total,
            bytes_total=initial_total or total,
            emit=False,
        )
        self.finish_transfer(tid, status="completed", bytes_done=total)
        self._emit_files_changed(source)
        return self.file_info(name)

    def upload_file(
        self,
        filename: str,
        data: str,
        *,
        format: str = "text",  # noqa: A002
        encoding: str = "utf-8",
        source: str = "mcp",
        transfer_id: str | None = None,
        client_ip: str | None = None,
        method: str | None = None,
    ) -> dict[str, Any]:
        """通过文本或 Base64 内容写入文件（供 MCP / REST 调用）。"""
        raw_format = str(format or "text").strip().lower()
        if raw_format == "base64":
            try:
                payload = base64.b64decode(data.encode("ascii"), validate=True)
            except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
                raise FileStoreError("Base64 内容格式有误", 400) from exc
        elif raw_format == "text":
            try:
                payload = str(data).encode(encoding)
            except (LookupError, UnicodeEncodeError) as exc:
                raise FileStoreError(f"文本编码失败：{_friendly_exc(exc)}", 400) from exc
        else:
            raise FileStoreError("format 必须是 text 或 base64", 400)
        if len(payload) > MAX_UPLOAD_BYTES:
            raise FileStoreError(
                f"文件超过上限 {MAX_UPLOAD_BYTES // (1024 * 1024)} MB", 413
            )
        entry = self.save_upload(
            filename,
            io.BytesIO(payload),
            total_size=len(payload),
            source=source,
            transfer_id=transfer_id,
            client_ip=client_ip,
            method=method,
        )
        return {"ok": True, "file": entry}

    def download_file(
        self,
        filename: str,
        *,
        max_bytes: int | None = MAX_FILE_READ_BYTES,
        source: str = "mcp",
        client_ip: str | None = None,
        method: str | None = None,
    ) -> dict[str, Any]:
        """读取文件内容并返回 Base64（供 MCP / REST 调用）。"""
        path = self.resolve_file(filename)
        size = path.stat().st_size
        limit = MAX_FILE_READ_BYTES if max_bytes is None else int(max_bytes)
        if limit > 0 and size > limit:
            raise FileStoreError(
                f"文件过大（{size} 字节），超过 MCP 单次读取上限 {limit // (1024 * 1024)} MB；"
                "请使用 HTTP 或 TFTP 下载地址",
                413,
            )
        tid = self.start_transfer(
            "download",
            path.name,
            size,
            source=source,
            client_ip=client_ip,
            method=method,
        )
        done = 0
        chunks: list[bytes] = []
        try:
            with open(path, "rb") as handle:
                while True:
                    chunk = handle.read(256 * 1024)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    done += len(chunk)
                    self.update_transfer(tid, bytes_done=done, emit=True)
        except OSError as exc:
            message = f"读取文件失败：{_friendly_exc(exc)}"
            self.finish_transfer(tid, status="failed", bytes_done=done, error=message)
            raise FileStoreError(message, 500) from exc
        self.finish_transfer(tid, status="completed", bytes_done=done)
        payload = b"".join(chunks)
        info = self.file_info(path.name)
        info["content_base64"] = base64.b64encode(payload).decode("ascii")
        info["format"] = "base64"
        return info

    def delete_file(self, filename: str) -> dict[str, Any]:
        path = self.resolve_file(filename)
        try:
            path.unlink()
        except OSError as exc:
            raise FileStoreError(f"删除文件失败：{_friendly_exc(exc)}", 500) from exc
        self._emit_files_changed("delete")
        return {"ok": True, "deleted": path.name}


class TftpServer:
    """极简只读 TFTP（RFC 1350 RRQ）服务，供设备通过 TFTP 下载固件。"""

    def __init__(
        self,
        store: FileStore,
        *,
        host: str = "0.0.0.0",
        port: int = DEFAULT_TFTP_PORT,
        enabled: bool = True,
    ) -> None:
        self.store = store
        self.host = host or "0.0.0.0"
        self.port = int(port)
        self.enabled = bool(enabled)
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._running = False
        self._bound_port: int | None = None
        self._error: str | None = None

    def start(self) -> None:
        with self._lock:
            if not self.enabled or self._running:
                return
            self._stop_event.clear()
            self._error = None
            bind_host = self.host
            if ":" in bind_host:
                bind_host = "0.0.0.0"
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.settimeout(0.5)
                sock.bind((bind_host, self.port))
            except OSError as exc:
                sock.close()
                self._error = f"TFTP 启动失败（{bind_host}:{self.port}）：{_friendly_exc(exc)}"
                self._running = False
                self._bound_port = None
                logger.warning(self._error)
                return
            self._sock = sock
            self._bound_port = int(sock.getsockname()[1])
            self._running = True
            thread = threading.Thread(target=self._serve_loop, name="serial-mcp-tftp", daemon=True)
            self._thread = thread
            thread.start()
            logger.info("TFTP 服务已启动：%s:%s（只读下载）", bind_host, self._bound_port)

    def stop(self) -> None:
        with self._lock:
            sock = self._sock
            self._sock = None
            thread = self._thread
            self._thread = None
            self._running = False
            self._stop_event.set()
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)

    def status(self) -> dict[str, Any]:
        if not self.enabled:
            return {
                "enabled": False,
                "running": False,
                "host": self.host,
                "port": None,
                "error": None,
            }
        return {
            "enabled": True,
            "running": self._running,
            "host": self.host,
            "port": self._bound_port if self._running else (self.port if self.port else None),
            "error": self._error,
        }

    # ------------------------------------------------------------------ 服务循环
    def _serve_loop(self) -> None:
        sock = self._sock
        if sock is None:
            return
        while not self._stop_event.is_set():
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) < 4:
                continue
            opcode = int.from_bytes(data[:2], "big")
            if opcode == TFTP_RRQ:
                parsed = self._parse_rrq(data)
                if parsed is None:
                    self._send_error(sock, addr, 4, "Illegal TFTP operation")
                    continue
                filename, mode, options = parsed
                if mode not in ("octet", "netascii", "binary"):
                    self._send_error(sock, addr, 4, f"Unsupported mode: {mode}")
                    continue
                try:
                    path = self.store.resolve_file(filename)
                except FileStoreError as exc:
                    code = 1 if exc.status_code == 404 else 2
                    self._send_error(sock, addr, code, exc.message)
                    continue
                threading.Thread(
                    target=self._serve_rrq,
                    args=(path, addr, options),
                    name="serial-mcp-tftp-transfer",
                    daemon=True,
                ).start()
            elif opcode == TFTP_WRQ:
                self._send_error(sock, addr, 2, "TFTP is read-only; upload files via HTTP")
            elif opcode == TFTP_ERROR:
                continue

    @staticmethod
    def _parse_rrq(data: bytes) -> tuple[str, str, dict[str, str]] | None:
        parts = data[2:].split(b"\x00")
        if len(parts) < 3:
            return None

        def decode(raw: bytes) -> str:
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError:
                return raw.decode("latin-1", "replace")

        filename = decode(parts[0])
        mode = decode(parts[1]).strip().lower()
        options: dict[str, str] = {}
        index = 2
        while index + 1 < len(parts):
            key = parts[index].decode("ascii", "ignore").strip().lower()
            value = parts[index + 1].decode("ascii", "ignore").strip()
            if key:
                options[key] = value
            index += 2
        return filename, mode, options

    @staticmethod
    def _send_error(sock: socket.socket, addr: tuple[str, int], code: int, message: str) -> None:
        payload = message.encode("utf-8", "replace")[:240]
        packet = b"\x00\x05" + code.to_bytes(2, "big") + payload + b"\x00"
        try:
            sock.sendto(packet, addr)
        except OSError:
            pass

    @staticmethod
    def _send_and_wait_ack(
        sock: socket.socket,
        addr: tuple[str, int],
        packet: bytes,
        expected_block: int,
        *,
        timeout: float = 3.0,
        retries: int = 5,
    ) -> bool:
        for _ in range(retries):
            try:
                sock.sendto(packet, addr)
            except OSError:
                return False
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                sock.settimeout(max(0.02, remaining))
                try:
                    data, source = sock.recvfrom(2048)
                except socket.timeout:
                    break
                except OSError:
                    return False
                if source != addr or len(data) < 4:
                    continue
                opcode = int.from_bytes(data[:2], "big")
                if opcode == TFTP_ERROR:
                    return False
                if opcode == TFTP_ACK and int.from_bytes(data[2:4], "big") == expected_block:
                    return True
        return False

    def _serve_rrq(
        self,
        path: Path,
        client_addr: tuple[str, int],
        options: dict[str, str],
    ) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        transfer_host = self.host
        if transfer_host in ("", "0.0.0.0") or ":" in transfer_host:
            transfer_host = "0.0.0.0"
        transfer_id: str | None = None
        bytes_sent = 0
        try:
            total_size = path.stat().st_size
        except OSError:
            total_size = 0
        try:
            sock.bind((transfer_host, 0))
            sock.settimeout(1.0)
            transfer_id = self.store.start_transfer(
                "download",
                path.name,
                total_size,
                source="tftp",
                client_ip=client_addr[0],
            )
            block_size = TFTP_BLOCK_SIZE
            accepted: dict[str, str] = {}
            if options:
                if "blksize" in options:
                    try:
                        requested = int(options["blksize"])
                    except ValueError:
                        requested = 0
                    if requested >= 8:
                        block_size = min(requested, 65464)
                        accepted["blksize"] = str(block_size)
                if "timeout" in options:
                    try:
                        timeout = int(options["timeout"])
                    except ValueError:
                        timeout = 0
                    if 1 <= timeout <= 255:
                        accepted["timeout"] = str(timeout)
                if "tsize" in options:
                    try:
                        accepted["tsize"] = str(path.stat().st_size)
                    except OSError:
                        accepted["tsize"] = "0"
            if accepted:
                oack = b"\x00\x06" + b"".join(
                    key.encode("ascii") + b"\x00" + value.encode("ascii") + b"\x00"
                    for key, value in accepted.items()
                )
                if not self._send_and_wait_ack(sock, client_addr, oack, 0):
                    return
            last_emit = 0.0
            completed = False
            with open(path, "rb") as handle:
                block = 1
                while True:
                    chunk = handle.read(block_size)
                    packet = b"\x00\x03" + block.to_bytes(2, "big") + chunk
                    if not self._send_and_wait_ack(sock, client_addr, packet, block):
                        return
                    bytes_sent += len(chunk)
                    now = time.monotonic()
                    if transfer_id and now - last_emit >= 0.15:
                        self.store.update_transfer(
                            transfer_id,
                            bytes_done=bytes_sent,
                            bytes_total=total_size,
                            emit=True,
                        )
                        last_emit = now
                    if len(chunk) < block_size:
                        completed = True
                        break
                    block = (block + 1) & 0xFFFF
            if transfer_id:
                self.store.finish_transfer(
                    transfer_id,
                    status="completed" if completed else "cancelled",
                    bytes_done=bytes_sent,
                )
                transfer_id = None
        except OSError as exc:
            logger.debug("TFTP 传输失败 %s：%s", path.name, exc)
            if transfer_id:
                self.store.finish_transfer(
                    transfer_id,
                    status="failed",
                    bytes_done=bytes_sent,
                    error=_friendly_exc(exc),
                )
                transfer_id = None
        finally:
            if transfer_id:
                self.store.finish_transfer(
                    transfer_id,
                    status="cancelled",
                    bytes_done=bytes_sent,
                )
            try:
                sock.close()
            except OSError:
                pass
