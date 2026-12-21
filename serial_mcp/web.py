"""FastAPI 应用：静态 Web 控制台 + WebSocket 终端 + REST API + MCP（Streamable HTTP）。"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlparse

from fastapi import FastAPI, File, Form, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .config import Settings
from .core import (
    MAX_BAUDRATE,
    MAX_BURST_FRAMES,
    MAX_BURST_INTERVAL_MS,
    MAX_CYCLE_REPEAT,
    MAX_CYCLE_STEPS,
    MAX_CYCLE_STEP_DELAY_MS,
    MAX_PERIODIC_COUNT,
    MAX_PERIODIC_INTERVAL_MS,
    MAX_READ_BYTES,
    MAX_WRITE_BYTES,
    SerialError,
    SerialManager,
)
from .event_log import SerialLogWriter
from .files import (
    MAX_FILE_READ_BYTES,
    FileStore,
    FileStoreError,
    TftpServer,
    normalize_client_ip,
    reset_current_client_ip,
    set_current_client_ip,
)
from .mcp_server import build_mcp_server
from .network import build_access_urls

logger = logging.getLogger("serial_mcp.web")

STATIC_DIR = Path(__file__).resolve().parent / "static"
WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_FORBIDDEN_ORIGIN = 4403


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


Parity = Literal["N", "E", "O", "M", "S"]
StopBits = Literal[1, 1.5, 2]
ByteSize = Literal[5, 6, 7, 8]
LineEnding = Literal["none", "lf", "crlf", "cr", "\n", "\r\n", "\r"]


class OpenRequest(_StrictModel):
    port: str = Field(min_length=1, max_length=256, description="串口名，例如 COM3 或 /dev/ttyUSB0")
    baudrate: int = Field(default=115200, ge=1, le=MAX_BAUDRATE)
    bytesize: ByteSize = 8
    parity: Parity = "N"
    stopbits: StopBits = 1
    xonxoff: bool = False
    rtscts: bool = False
    dsrdtr: bool = False
    dtr: bool | None = None
    rts: bool | None = None


class ConfigureRequest(_StrictModel):
    baudrate: int | None = Field(default=None, ge=1, le=MAX_BAUDRATE)
    bytesize: ByteSize | None = None
    parity: Parity | None = None
    stopbits: StopBits | None = None
    xonxoff: bool | None = None
    rtscts: bool | None = None
    dsrdtr: bool | None = None


class ControlRequest(_StrictModel):
    dtr: bool | None = None
    rts: bool | None = None


class WriteRequest(_StrictModel):
    data: str = Field(max_length=512 * 1024)
    format: Literal["text", "hex", "base64"] = "text"  # noqa: A003
    line_ending: LineEnding = "none"
    encoding: str = Field(default="utf-8", min_length=1, max_length=32)
    source: str | None = Field(default=None, max_length=32, description="调用来源标识，例如 web / periodic / sequence / rest")


class CycleStepRequest(_StrictModel):
    data: str = Field(max_length=512 * 1024)
    format: Literal["text", "hex", "base64"] = "text"  # noqa: A003
    line_ending: LineEnding = "none"
    encoding: str = Field(default="utf-8", min_length=1, max_length=32)
    delay_ms: float = Field(
        default=0.0,
        ge=0,
        le=MAX_CYCLE_STEP_DELAY_MS,
        description="该步骤发送后等待多久再执行下一步（毫秒）；最后一步的延时在周期指令中不生效",
    )


class WriteCycleRequest(_StrictModel):
    steps: list[CycleStepRequest] = Field(min_length=1, max_length=MAX_CYCLE_STEPS)
    repeat: int = Field(
        default=1, ge=1, le=MAX_CYCLE_REPEAT, description="整组步骤循环次数（1 表示只执行一次）"
    )
    period_ms: float = Field(
        default=0.0,
        ge=0,
        le=MAX_BURST_INTERVAL_MS,
        description="相邻两组开始时间的间隔（毫秒）；0 表示上一组结束后立即开始下一组",
    )
    source: str | None = Field(default=None, max_length=32, description="调用来源标识，例如 sequence")


class WriteBurstRequest(_StrictModel):
    data: str = Field(default="", max_length=512 * 1024)
    frames: list[str] | None = Field(
        default=None,
        max_length=MAX_BURST_FRAMES,
        description="多帧数据列表（每帧使用相同的 format / line_ending / encoding），与 data 二选一",
    )
    format: Literal["text", "hex", "base64"] = "text"  # noqa: A003
    line_ending: LineEnding = "none"
    encoding: str = Field(default="utf-8", min_length=1, max_length=32)
    repeat: int = Field(default=1, ge=1, le=MAX_BURST_FRAMES, description="重复次数；提供 frames 时重复整个序列")
    interval_ms: float = Field(
        default=0.0,
        ge=0,
        le=MAX_BURST_INTERVAL_MS,
        description="每帧间隔毫秒；0 表示连续尽可能快发送，>0 时在服务端精确定时",
    )
    source: str | None = Field(default=None, max_length=32, description="调用来源标识，例如 rest / script")


class PeriodicRequest(_StrictModel):
    data: str = Field(max_length=512 * 1024)
    format: Literal["text", "hex", "base64"] = "text"  # noqa: A003
    line_ending: LineEnding = "none"
    encoding: str = Field(default="utf-8", min_length=1, max_length=32)
    count: int = Field(default=0, ge=0, le=MAX_PERIODIC_COUNT, description="发送次数；0 表示一直发送")
    period_ms: float = Field(default=1000.0, ge=1, le=MAX_PERIODIC_INTERVAL_MS)
    source: str | None = Field(default=None, max_length=32, description="发送来源标识，如 periodic / mcp")


class ReadRequest(_StrictModel):
    timeout: float = Field(default=1.0, ge=0, le=60)
    max_bytes: int = Field(default=4096, ge=1, le=MAX_READ_BYTES)
    since_offset: int | None = Field(default=None, ge=0)
    encoding: str = Field(default="utf-8", min_length=1, max_length=32)


class FlushRequest(_StrictModel):
    which: Literal["input", "output", "both"] = "both"


class FileDirRequest(_StrictModel):
    directory: str | None = Field(default=None, max_length=2048)
    upload_extensions: str | list[str] | None = Field(
        default=None,
        description="允许上传的文件扩展名，逗号/空格分隔或列表；* 允许所有文件；空值恢复默认",
    )


class FileWriteRequest(_StrictModel):
    filename: str = Field(min_length=1, max_length=512)
    data: str = Field(max_length=512 * 1024 * 1024)
    format: Literal["text", "base64"] = "text"  # noqa: A003
    encoding: str = Field(default="utf-8", min_length=1, max_length=32)
    source: str | None = Field(default=None, max_length=32)


# ---------------------------------------------------------------------------
# 鉴权与事件广播
# ---------------------------------------------------------------------------


def _secret_equal(candidate: str, expected: str) -> bool:
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def _extract_api_tokens(headers: Headers) -> list[str]:
    tokens: list[str] = []
    x_api_key = headers.get("x-api-key")
    if x_api_key and x_api_key.strip():
        tokens.append(x_api_key.strip())
    authorization = headers.get("authorization")
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            tokens.append(value.strip())
    return tokens


class ApiKeyMiddleware:
    """保护 /api/*（/api/health 除外）与 /mcp 的纯 ASGI 鉴权中间件。"""

    def __init__(self, app: ASGIApp, api_key: str | None = None) -> None:
        self.app = app
        self.api_key = api_key

    @staticmethod
    def _needs_auth(path: str) -> bool:
        if path == "/api/health":
            return False
        return path == "/mcp" or path.startswith("/mcp/") or path.startswith("/api/")

    def _authorized(self, headers: Headers) -> bool:
        assert self.api_key is not None
        tokens = _extract_api_tokens(headers)
        return any(_secret_equal(token, self.api_key) for token in tokens)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or not self.api_key
            or scope.get("method", "GET").upper() == "OPTIONS"
            or not self._needs_auth(scope.get("path", ""))
        ):
            await self.app(scope, receive, send)
            return

        headers = Headers(raw=scope.get("headers", []))
        if self._authorized(headers):
            await self.app(scope, receive, send)
            return

        body = json.dumps(
            {
                "ok": False,
                "error": "未授权：请提供有效的访问密钥（请求头 X-API-Key 或 Authorization: Bearer）",
                "detail": "unauthorized",
            },
            ensure_ascii=False,
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"www-authenticate", b'Bearer realm="serial-mcp"'),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class EventHub:
    """把线程中的串口事件安全地扇出到所有 WebSocket 连接。"""

    def __init__(self, queue_size: int = 512) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: dict[WebSocket, asyncio.Queue[str]] = {}
        self._queue_size = queue_size

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def unbind_loop(self) -> None:
        self._loop = None
        self._clients.clear()

    def register(self, websocket: WebSocket) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self._queue_size)
        self._clients[websocket] = queue
        return queue

    def unregister(self, websocket: WebSocket) -> None:
        self._clients.pop(websocket, None)

    def client_count(self) -> int:
        return len(self._clients)

    def publish(self, event: dict[str, Any]) -> None:
        """可在任意线程调用。"""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._fanout, event)
        except RuntimeError:
            pass

    def _fanout(self, event: dict[str, Any]) -> None:
        if not self._clients:
            return
        try:
            payload = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            logger.exception("无法序列化串口事件")
            return
        for queue in list(self._clients.values()):
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                # 慢客户端：丢弃队列最旧的一条，保证最新数据能送达
                try:
                    queue.get_nowait()
                    queue.put_nowait(payload)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass


def _origin_allowed(websocket: WebSocket, cors_origins: tuple[str, ...]) -> bool:
    """浏览器跨站 WebSocket 防护：允许同源、无 Origin 的非浏览器客户端以及显式放行的来源。"""
    origin = websocket.headers.get("origin")
    if not origin:
        return True
    if "*" in cors_origins:
        return True
    normalized_origin = origin.rstrip("/")
    if normalized_origin in cors_origins:
        return True
    parsed = urlparse(normalized_origin)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    host = (websocket.headers.get("host") or "").strip().lower()
    return bool(host) and parsed.netloc.lower() == host


async def _close_ws(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code=code, reason=reason)
    except Exception:
        pass


def _consume_task_result(task: asyncio.Task[Any]) -> None:
    """在同步 finally 中回收已取消/已结束任务的异常，避免取消期间再次 await 造成竞态。"""
    if task.cancelled():
        return
    try:
        task.exception()
    except (asyncio.CancelledError, Exception):
        pass


def _request_client_ip(request: Request | WebSocket) -> str:
    client = getattr(request, "client", None)
    return normalize_client_ip(getattr(client, "host", "") if client else "")


class _ClientIpContextMiddleware:
    """为 MCP HTTP 应用记录当前请求的来源 IP，供文件工具写入传输记录。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        client = scope.get("client") or ()
        host = client[0] if client else ""
        token = set_current_client_ip(host)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_current_client_ip(token)


# ---------------------------------------------------------------------------
# 应用工厂
# ---------------------------------------------------------------------------


def create_app(
    settings: Settings | None = None,
    *,
    manager: SerialManager | None = None,
    mcp_server: MCPServer | None = None,
    file_store: FileStore | None = None,
    tftp_server: TftpServer | None = None,
) -> FastAPI:
    settings = settings or Settings()
    hub = EventHub()
    manager = manager or SerialManager()
    manager.add_listener(hub.publish)
    log_writer: SerialLogWriter | None = None
    if settings.log_file:
        try:
            log_writer = SerialLogWriter(settings.log_file)
            manager.add_listener(log_writer)
        except OSError:
            logger.exception("无法打开数据日志文件：%s", settings.log_file)
    store = file_store or FileStore(
        settings.file_dir,
        host=settings.host,
        port=settings.port,
    )
    tftp = tftp_server or TftpServer(
        store,
        host=settings.host,
        port=settings.tftp_port if settings.tftp_port is not None else settings.port,
        enabled=settings.tftp_enabled,
    )
    store.set_tftp_status_provider(tftp.status)
    store.add_listener(hub.publish)
    mcp = mcp_server or build_mcp_server(manager, transport_source="mcp-http", files=store)

    mcp_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        hub.bind_loop(asyncio.get_running_loop())
        tftp.start()
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            tftp.stop()
            try:
                manager.close()
            except Exception:
                logger.exception("关闭串口时出错")
            if log_writer is not None:
                log_writer.close()
            hub.unbind_loop()

    app = FastAPI(
        title="串口 MCP API",
        description="串口 MCP 服务的 REST / WebSocket 接口；MCP 端点为 /mcp（Streamable HTTP）。",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if settings.enable_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.enable_docs else None,
    )
    app.state.settings = settings
    app.state.manager = manager
    app.state.mcp = mcp
    app.state.hub = hub
    app.state.files = store
    app.state.tftp = tftp

    # 先加鉴权，再加 CORS：Starlette 中后添加的中间件位于更外层，OPTIONS 预检由 CORS 处理。
    app.add_middleware(ApiKeyMiddleware, api_key=settings.api_key)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.exception_handler(SerialError)
    async def _serial_error_handler(_request: Request, exc: SerialError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"ok": False, "error": exc.message, "detail": exc.message},
        )

    @app.exception_handler(FileStoreError)
    async def _file_error_handler(_request: Request, exc: FileStoreError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"ok": False, "error": exc.message, "detail": exc.message},
        )

    # ------------------------------------------------------------------ REST
    @app.get("/api/health", tags=["系统"], summary="健康检查（无需密钥）")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "name": "serial-mcp",
            "version": __version__,
            "auth_required": bool(settings.api_key),
        }

    @app.get("/api/info", tags=["系统"], summary="服务信息与局域网访问地址")
    def info() -> dict[str, Any]:
        urls = build_access_urls(settings.host, settings.port)
        endpoints = {
            "web": "/",
            "api": "/api",
            "mcp": "/mcp",
            "websocket": "/ws/terminal",
            "files": "/api/files",
            "files_upload": "/api/files/upload",
            "files_config": "/api/files/config",
            "openapi": "/openapi.json" if settings.enable_docs else None,
            "docs": "/docs" if settings.enable_docs else None,
        }
        return {
            "name": "serial-mcp",
            "version": __version__,
            "host": settings.host,
            "port": settings.port,
            "auth_required": bool(settings.api_key),
            "cors_origins": list(settings.cors_origins),
            "local_url": urls["local"],
            "lan_urls": urls["lan"],
            "urls": urls["all"],
            "mcp_urls": [f"{url}/mcp" for url in urls["all"]],
            "endpoints": endpoints,
            "mcp": {
                "transport": "streamable-http",
                "path": "/mcp",
                "stateless": True,
                "auth_header": "X-API-Key",
            },
            "files": store.config_payload(),
        }

    # ------------------------------------------------------------------ 文件 / 固件
    @app.get("/api/files", tags=["文件"], summary="列出固件文件与下载地址")
    def api_files_list() -> dict[str, Any]:
        return store.list_files()

    @app.get("/api/files/config", tags=["文件"], summary="获取文件目录与地址配置")
    def api_files_config() -> dict[str, Any]:
        return store.config_payload()

    @app.post("/api/files/config", tags=["文件"], summary="切换文件目录或允许上传的文件类型（留空恢复默认）")
    def api_files_set_config(body: FileDirRequest) -> dict[str, Any]:
        fields = body.model_fields_set
        if "directory" in fields:
            store.set_directory(body.directory)
        if "upload_extensions" in fields:
            store.set_upload_extensions(body.upload_extensions)
        return store.list_files()

    @app.post("/api/files/upload", tags=["文件"], summary="通过 HTTP 上传文件到当前目录")
    def api_files_upload(
        request: Request,
        file: UploadFile = File(...),
        transfer_id: str | None = Form(default=None),
    ) -> dict[str, Any]:
        total_size = getattr(file, "size", None)
        try:
            entry = store.save_upload(
                file.filename or "",
                file.file,
                total_size=total_size,
                source="web",
                transfer_id=transfer_id,
                client_ip=_request_client_ip(request),
            )
        finally:
            try:
                file.file.close()
            except Exception:
                pass
        return {"ok": True, "file": entry, **store.config_payload()}

    @app.post("/api/files/write", tags=["文件"], summary="通过文本或 Base64 写入文件（MCP / REST）")
    def api_files_write(request: Request, body: FileWriteRequest) -> dict[str, Any]:
        result = store.upload_file(
            body.filename,
            body.data,
            format=body.format,
            encoding=body.encoding,
            source=body.source or "rest",
            client_ip=_request_client_ip(request),
        )
        return {**result, **store.config_payload()}

    @app.get("/api/files/info/{filename}", tags=["文件"], summary="获取单个文件信息与下载地址")
    def api_files_info(filename: str) -> dict[str, Any]:
        return store.file_info(filename)

    @app.get("/api/files/read/{filename}", tags=["文件"], summary="读取文件内容（Base64，MCP / REST）")
    def api_files_read(
        request: Request,
        filename: str,
        max_bytes: int = Query(default=MAX_FILE_READ_BYTES, ge=1, le=MAX_FILE_READ_BYTES),
        source: str = Query(default="rest", max_length=24),
    ) -> dict[str, Any]:
        return store.download_file(
            filename,
            max_bytes=max_bytes,
            source=source or "rest",
            client_ip=_request_client_ip(request),
        )

    @app.get("/api/files/download/{filename}", tags=["文件"], summary="通过 HTTP 下载文件（带进度事件）")
    def api_files_download(
        request: Request,
        filename: str,
        source: str = Query(default="http", max_length=24),
        transfer_id: str | None = Query(default=None, max_length=80),
    ) -> StreamingResponse:
        path = store.resolve_file(filename)
        size = path.stat().st_size
        transfer_id = store.start_transfer(
            "download",
            path.name,
            size,
            source=source or "http",
            transfer_id=transfer_id,
            client_ip=_request_client_ip(request),
        )

        def iter_file():
            sent = 0
            last_emit = 0.0
            finished = False
            try:
                with open(path, "rb") as handle:
                    while True:
                        chunk = handle.read(256 * 1024)
                        if not chunk:
                            break
                        sent += len(chunk)
                        yield chunk
                        now = time.monotonic()
                        if now - last_emit >= 0.15:
                            store.update_transfer(
                                transfer_id,
                                bytes_done=sent,
                                bytes_total=size,
                                emit=True,
                            )
                            last_emit = now
                store.finish_transfer(
                    transfer_id, status="completed", bytes_done=sent
                )
                finished = True
            except Exception as exc:
                if not finished:
                    store.finish_transfer(
                        transfer_id,
                        status="failed",
                        bytes_done=sent,
                        error=str(exc) or exc.__class__.__name__,
                    )
                    finished = True
                raise
            finally:
                if not finished:
                    store.finish_transfer(
                        transfer_id, status="cancelled", bytes_done=sent
                    )

        # 让浏览器保存时的文件名兼容中文
        ascii_name = path.name.encode("ascii", "ignore").decode("ascii").replace('"', "")
        if not ascii_name:
            ascii_name = "download"
        disposition = (
            f'attachment; filename="{ascii_name}"; '
            f"filename*=UTF-8''{quote(path.name)}"
        )
        return StreamingResponse(
            iter_file(),
            media_type="application/octet-stream",
            headers={
                "Content-Length": str(size),
                "Content-Disposition": disposition,
                "Cache-Control": "no-store",
            },
        )

    @app.delete("/api/files/{filename}", tags=["文件"], summary="删除文件")
    def api_files_delete(filename: str) -> dict[str, Any]:
        return store.delete_file(filename)

    @app.get("/api/ports", tags=["串口"], summary="列出本机串口")
    def api_ports() -> dict[str, Any]:
        ports = manager.list_ports()
        status = manager.status()
        return {
            "count": len(ports),
            "active_port": status["port"] if status["connected"] else None,
            "ports": ports,
        }

    @app.get("/api/serial/status", tags=["串口"], summary="获取串口状态")
    def api_status() -> dict[str, Any]:
        return manager.status()

    @app.post("/api/serial/open", tags=["串口"], summary="打开串口")
    def api_open(body: OpenRequest) -> dict[str, Any]:
        return manager.open(**body.model_dump())

    @app.post("/api/serial/close", tags=["串口"], summary="关闭串口")
    def api_close() -> dict[str, Any]:
        return manager.close()

    @app.post("/api/serial/configure", tags=["串口"], summary="修改串口参数")
    def api_configure(body: ConfigureRequest) -> dict[str, Any]:
        return manager.configure(**body.model_dump(exclude_none=True))

    @app.post("/api/serial/control", tags=["串口"], summary="控制 DTR / RTS")
    def api_control(body: ControlRequest) -> dict[str, Any]:
        return manager.set_control(dtr=body.dtr, rts=body.rts)

    @app.post("/api/serial/flush", tags=["串口"], summary="清空输入/输出缓冲")
    def api_flush(body: FlushRequest) -> dict[str, Any]:
        return manager.flush(which=body.which)

    @app.post("/api/serial/write", tags=["串口"], summary="发送数据")
    def api_write(body: WriteRequest) -> dict[str, Any]:
        return manager.write(
            body.data,
            format=body.format,
            line_ending=body.line_ending,
            encoding=body.encoding,
            source=body.source or "rest",
        )

    @app.post("/api/serial/write_burst", tags=["串口"], summary="高频批量发送数据")
    def api_write_burst(body: WriteBurstRequest) -> dict[str, Any]:
        return manager.write_burst(
            body.data,
            frames=body.frames,
            format=body.format,
            line_ending=body.line_ending,
            encoding=body.encoding,
            repeat=body.repeat,
            interval_ms=body.interval_ms,
            source=body.source or "rest",
        )

    @app.post("/api/serial/write_cycle", tags=["串口"], summary="周期指令 / 周期序列发送")
    def api_write_cycle(body: WriteCycleRequest) -> dict[str, Any]:
        return manager.write_cycle(
            [step.model_dump() for step in body.steps],
            repeat=body.repeat,
            period_ms=body.period_ms,
            source=body.source or "rest",
        )

    @app.post("/api/serial/cycle/stop", tags=["串口"], summary="停止正在运行的周期指令")
    def api_stop_cycle() -> dict[str, Any]:
        return manager.stop_cycle()

    @app.post("/api/serial/periodic", tags=["串口"], summary="开始后台周期发送（count=0 一直发送）")
    def api_start_periodic(body: PeriodicRequest) -> dict[str, Any]:
        return manager.start_periodic(
            body.data,
            format=body.format,
            line_ending=body.line_ending,
            encoding=body.encoding,
            count=body.count,
            period_ms=body.period_ms,
            source=body.source or "rest",
        )

    @app.post("/api/serial/periodic/stop", tags=["串口"], summary="停止后台周期发送")
    def api_stop_periodic() -> dict[str, Any]:
        return manager.stop_periodic()

    @app.post("/api/serial/read", tags=["串口"], summary="读取数据（长轮询）")
    def api_read(body: ReadRequest) -> dict[str, Any]:
        return manager.read(
            timeout=body.timeout,
            max_bytes=body.max_bytes,
            since_offset=body.since_offset,
            encoding=body.encoding,
        )

    @app.get("/api/serial/history", tags=["串口"], summary="获取收发历史")
    def api_history(
        after_id: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> dict[str, Any]:
        events = manager.history(after_id=after_id, limit=limit)
        return {
            "events": events,
            "count": len(events),
            "last_id": events[-1]["id"] if events else after_id,
        }

    @app.post("/api/serial/history/clear", tags=["串口"], summary="清空服务端收发历史（同步所有终端）")
    def api_clear_history() -> dict[str, Any]:
        return manager.clear_history()

    # ------------------------------------------------------------------ WebSocket
    @app.websocket("/ws/terminal")
    async def ws_terminal(websocket: WebSocket, after_id: int = Query(default=0, ge=0)) -> None:
        await websocket.accept()

        if not _origin_allowed(websocket, settings.cors_origins):
            await _close_ws(websocket, WS_CLOSE_FORBIDDEN_ORIGIN, "origin not allowed")
            return

        if settings.api_key:
            try:
                raw = await asyncio.wait_for(websocket.receive_text(), timeout=5.0)
            except asyncio.TimeoutError:
                await _close_ws(websocket, WS_CLOSE_UNAUTHORIZED, "auth timeout")
                return
            except WebSocketDisconnect:
                return
            except Exception:
                await _close_ws(websocket, WS_CLOSE_UNAUTHORIZED, "unauthorized")
                return

            token: Any = None
            try:
                message = json.loads(raw)
                if isinstance(message, dict) and message.get("type") == "auth":
                    token = message.get("token")
            except (ValueError, TypeError):
                message = None
            if not isinstance(token, str) or not _secret_equal(token.strip(), settings.api_key):
                await _close_ws(websocket, WS_CLOSE_UNAUTHORIZED, "unauthorized")
                return

        queue = hub.register(websocket)
        ws_client_ip = _request_client_ip(websocket)
        send_task: asyncio.Task[None] | None = None
        recv_task: asyncio.Task[None] | None = None
        try:
            snapshot = {
                "type": "snapshot",
                "events": manager.history(after_id=max(0, after_id), limit=500 if after_id > 0 else 300),
                "status": manager.status(),
                "server": {"version": __version__, "auth_required": bool(settings.api_key)},
            }
            try:
                await websocket.send_json(snapshot)
            except (WebSocketDisconnect, RuntimeError, ConnectionError):
                return

            async def sender() -> None:
                while True:
                    try:
                        payload = await asyncio.wait_for(queue.get(), timeout=20.0)
                    except asyncio.TimeoutError:
                        payload = json.dumps({"type": "ping", "ts": time.time()})
                    await websocket.send_text(payload)

            async def receiver() -> None:
                while True:
                    raw_message = await websocket.receive_text()
                    try:
                        message = json.loads(raw_message)
                    except (TypeError, ValueError):
                        continue
                    if (
                        isinstance(message, dict)
                        and message.get("type") == "file_transfer_report"
                    ):
                        store.report_transfer(message.get("transfer"), client_ip=ws_client_ip)

            send_task = asyncio.create_task(sender())
            recv_task = asyncio.create_task(receiver())
            done, pending = await asyncio.wait(
                {send_task, recv_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                try:
                    task.result()
                except (WebSocketDisconnect, asyncio.CancelledError, RuntimeError, ConnectionError):
                    pass
                except Exception:
                    logger.debug("终端 WebSocket 任务异常", exc_info=True)
        finally:
            hub.unregister(websocket)
            # Web 端发起的后台周期发送，在所有 Web 标签页 / 设备断开后自动停止，避免发起端掉线后无限发送
            if hub.client_count() == 0:
                periodic = manager.periodic_status()
                if periodic.get("running") and periodic.get("source") == "web":
                    try:
                        manager.stop_periodic(join_timeout=0.3)
                    except Exception:
                        logger.debug("停止 Web 周期发送失败", exc_info=True)
            # 这里不做 await：客户端立即断开时外层任务可能正被取消，同步取消并回收任务更稳妥
            for task in (send_task, recv_task):
                if task is not None:
                    if not task.done():
                        task.cancel()
                    task.add_done_callback(_consume_task_result)

    # ------------------------------------------------------------------ 静态页面
    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html; charset=utf-8")

    @app.get("/favicon.ico", include_in_schema=False)
    @app.get("/favicon.svg", include_in_schema=False)
    def favicon() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "favicon.svg",
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-cache, max-age=0"},
        )

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    # 最后挂载 MCP 应用（/mcp），确保上面的 REST / 静态路由优先匹配
    app.mount("/", _ClientIpContextMiddleware(mcp_app), name="mcp")

    return app
