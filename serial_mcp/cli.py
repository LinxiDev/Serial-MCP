"""命令行入口。

- 默认模式：前台启动 Web 控制台 + 局域网 MCP / REST 服务。
- --stdio 模式（OpenCode 本地集成推荐）：stdio MCP + 内嵌 Web / 局域网服务；
  若端口已有运行中的串口 MCP 服务，则自动改为代理到该服务，保证数据同步。
- --stdio --no-web：只运行纯 stdio MCP，不启动任何 HTTP 服务。
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import sys
import threading
import time
import webbrowser
from typing import Any, Callable, Sequence

from . import __version__
from .config import DEFAULT_HOST, DEFAULT_PORT, Settings
from .core import SerialManager
from .files import FileStore
from .mcp_server import build_mcp_server
from .network import build_access_urls

LOG_LEVELS = ("critical", "error", "warning", "info", "debug")
logger = logging.getLogger("serial_mcp.cli")


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return value if value not in (None, "") else default


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="serial-mcp",
        description="串口 MCP：Web 串口终端 + 局域网 MCP（Streamable HTTP）/ REST 服务",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--host",
        default=_env("SERIAL_MCP_HOST", DEFAULT_HOST),
        help=f"监听地址，默认 {DEFAULT_HOST}（局域网可访问）；仅本机使用可设为 127.0.0.1",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=_env("SERIAL_MCP_PORT", str(DEFAULT_PORT)),
        help=f"监听端口，默认 {DEFAULT_PORT}",
    )
    parser.add_argument(
        "--api-key",
        default=_env("SERIAL_MCP_API_KEY"),
        help="访问密钥（环境变量 SERIAL_MCP_API_KEY）；启用后 REST、MCP 与 Web 终端都需要校验",
    )
    parser.add_argument(
        "--cors-origin",
        action="append",
        dest="cors_origins",
        default=None,
        metavar="ORIGIN",
        help="允许跨域访问的页面来源，例如 http://192.168.1.10:3000，可重复指定（环境变量 SERIAL_MCP_CORS_ORIGINS 逗号分隔）",
    )
    parser.add_argument(
        "--log-level",
        default=_env("SERIAL_MCP_LOG_LEVEL", "info"),
        help="日志级别：critical / error / warning / info / debug",
    )
    parser.add_argument(
        "--stdio",
        action="store_true",
        help="以 stdio 传输运行 MCP，同时内嵌启动 Web / 局域网 HTTP 服务（OpenCode 本地模式自动拉起）",
    )
    parser.add_argument(
        "--no-web",
        action="store_true",
        help="仅与 --stdio 搭配：不启动内嵌 Web / 局域网 HTTP 服务，只提供纯 stdio MCP",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="启动后自动在默认浏览器中打开 Web 控制台（仅服务模式）",
    )
    parser.add_argument(
        "--no-docs",
        action="store_true",
        help="禁用 /docs 与 /openapi.json（仍然保留 /mcp 与 /api）",
    )
    parser.add_argument(
        "--log-file",
        default=_env("SERIAL_MCP_LOG_FILE"),
        metavar="PATH",
        help="将 TX/RX 数据追加写入 JSONL 日志文件（自动轮转；环境变量 SERIAL_MCP_LOG_FILE）",
    )
    parser.add_argument(
        "--file-dir",
        default=_env("SERIAL_MCP_FILE_DIR"),
        metavar="PATH",
        help="固件文件目录（HTTP 上传 / 下载与 TFTP 下载共用），默认当前用户的下载文件夹；环境变量 SERIAL_MCP_FILE_DIR",
    )
    parser.add_argument(
        "--tftp-port",
        type=int,
        default=_env("SERIAL_MCP_TFTP_PORT"),
        metavar="PORT",
        help="只读 TFTP 服务 UDP 端口，默认复用 HTTP 端口号（仅需开放一个端口号）；设为 69 可兼容只支持标准 TFTP 端口的设备；环境变量 SERIAL_MCP_TFTP_PORT",
    )
    parser.add_argument(
        "--no-tftp",
        action="store_true",
        help="关闭只读 TFTP 文件下载服务（HTTP 文件上传 / 下载仍可用）",
    )
    return parser


def _process_alive(pid: int) -> bool:
    """跨平台检查进程是否仍存活（用于 stdio 模式下防止父进程退出后留下孤儿服务）。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes.wintypes as wt

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # 显式声明 64 位句柄与指针类型，避免默认 c_int 截断 HANDLE
        kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel32.OpenProcess.restype = wt.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        kernel32.GetExitCodeProcess.restype = wt.BOOL
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        kernel32.CloseHandle.restype = wt.BOOL

        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
        )
        if not handle:
            # ERROR_ACCESS_DENIED 说明进程存在但无权查询（例如更高权限的父进程），保守视为存活；其余错误（如参数无效）说明进程不存在
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            code = wt.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _start_parent_watchdog(
    on_parent_gone: Callable[[], None],
    interval: float = 2.0,
    *,
    is_alive: Callable[[int], bool] | None = None,
) -> None:
    """stdio 模式由父进程（如 OpenCode）拉起；父进程异常消失时主动清理并退出。

    正常情况下父进程关闭时 stdin 会 EOF，MCP 服务自行优雅退出；
    该看门狗用于兜底「父进程被强杀 / 进程树未完整回收」导致内嵌 HTTP 服务或串口句柄残留的情况。
    """
    parent_pid = os.getppid()
    if parent_pid <= 1:
        return
    if is_alive is None:
        if os.name == "nt":
            is_alive = _process_alive
        else:
            is_alive = lambda _pid: os.getppid() == parent_pid

    def watch() -> None:
        while True:
            time.sleep(interval)
            try:
                alive = bool(is_alive(parent_pid))
            except Exception:
                # 查询父进程状态偶发失败时保守认为仍存活，避免误退出
                alive = True
            if alive:
                continue
            try:
                logger.warning("检测到父进程 %s 已退出，正在清理并关闭服务", parent_pid)
            except Exception:
                pass
            try:
                on_parent_gone()
            except Exception:
                pass
            finally:
                os._exit(0)

    thread = threading.Thread(target=watch, name="serial-mcp-parent-watchdog", daemon=True)
    thread.start()


def _run_stdio(settings: Settings, *, serve_web: bool = True) -> int:
    """运行 stdio MCP。

    serve_web=True 时优先由当前进程内嵌启动 HTTP 服务（与 stdio 共享同一个 SerialManager）；
    如果端口上已有运行中的串口 MCP 服务，则改用 RemoteSerialBackend 代理到该服务。
    无论哪种模式都会监听父进程生命周期，父进程消失时自动退出，避免留下孤儿服务。
    """
    if not serve_web:
        from .event_log import SerialLogWriter

        manager = SerialManager()
        log_writer: SerialLogWriter | None = None
        if settings.log_file:
            try:
                log_writer = SerialLogWriter(settings.log_file)
                manager.add_listener(log_writer)
            except OSError:
                logger.exception("无法打开数据日志文件：%s", settings.log_file)
        file_store = FileStore(settings.file_dir, host=settings.host, port=settings.port)
        server = build_mcp_server(manager, transport_source="mcp-stdio", files=file_store)

        def _cleanup_abandoned() -> None:
            try:
                manager.close()
            except Exception:
                pass
            if log_writer is not None:
                log_writer.close()

        _start_parent_watchdog(_cleanup_abandoned)
        try:
            server.run(transport="stdio")
        finally:
            try:
                manager.close()
            except Exception:
                pass
            if log_writer is not None:
                log_writer.close()
        return 0

    import uvicorn

    from .remote_backend import RemoteSerialBackend, loopback_base_url, probe_serial_service
    from .web import create_app

    base_url = loopback_base_url(settings.host, settings.port)
    manager: SerialManager | None = None
    http_server: uvicorn.Server | None = None
    http_thread: threading.Thread | None = None
    backend: Any
    files_backend: Any

    if probe_serial_service(base_url):
        logger.warning("检测到已有串口 MCP 服务运行在 %s，stdio 将代理到该服务", base_url)
        backend = RemoteSerialBackend(base_url, settings.api_key)
        files_backend = backend
    else:
        manager = SerialManager()
        app = create_app(settings, manager=manager)
        config = uvicorn.Config(
            app,
            host=settings.host,
            port=settings.port,
            log_level="warning",
            access_log=False,
            log_config=None,
        )
        http_server = uvicorn.Server(config)
        http_thread = threading.Thread(target=http_server.run, name="serial-mcp-http", daemon=True)
        http_thread.start()

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if http_server.started:
                break
            if not http_thread.is_alive():
                break
            time.sleep(0.05)

        if http_server.started:
            backend = manager
            files_backend = app.state.files
            logger.info("stdio 模式已内嵌启动 Web / 局域网服务：%s", base_url)
        else:
            if http_thread.is_alive():
                http_server.should_exit = True
                http_thread.join(timeout=2.0)
                http_thread = None
                http_server = None

            if probe_serial_service(base_url):
                logger.warning("端口已被运行中的串口 MCP 服务占用，stdio 将代理到 %s", base_url)
                backend = RemoteSerialBackend(base_url, settings.api_key)
                files_backend = backend
                try:
                    manager.close()
                except Exception:
                    pass
                manager = None
            else:
                logger.warning(
                    "内嵌 Web / 局域网服务启动失败（%s:%s 可能被其它程序占用），stdio MCP 继续可用，但 Web / 局域网访问不可用",
                    settings.host,
                    settings.port,
                )
                backend = manager
                files_backend = FileStore(settings.file_dir, host=settings.host, port=settings.port)
                http_server = None
                http_thread = None

    server = build_mcp_server(backend, transport_source="mcp-stdio", files=files_backend)

    def _close_proxy_client() -> None:
        if manager is None:
            close = getattr(backend, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    def _cleanup_abandoned() -> None:
        if http_server is not None:
            http_server.should_exit = True
        if http_thread is not None and http_thread.is_alive():
            http_thread.join(timeout=3.0)
        if manager is not None:
            try:
                manager.close()
            except Exception:
                pass
        _close_proxy_client()

    _start_parent_watchdog(_cleanup_abandoned)
    try:
        server.run(transport="stdio")
    finally:
        if http_server is not None:
            http_server.should_exit = True
        if http_thread is not None and http_thread.is_alive():
            http_thread.join(timeout=8.0)
        if manager is not None:
            try:
                manager.close()
            except Exception:
                pass
        _close_proxy_client()
    return 0


def _print_banner(
    settings: Settings,
    urls: dict[str, object],
    file_dir: object | None = None,
) -> None:
    local = str(urls["local"])
    lan_urls = list(urls["lan"])  # type: ignore[arg-type]
    lines = [
        "=" * 64,
        f"  串口 MCP 服务已启动  v{__version__}",
        "=" * 64,
        f"  Web 控制台 : {local}",
    ]
    for url in lan_urls:
        lines.append(f"  局域网页面 : {url}")
    lines.append(f"  MCP 端点   : {local}/mcp  (Streamable HTTP)")
    for url in lan_urls:
        lines.append(f"  局域网 MCP : {url}/mcp")
    if file_dir is not None:
        lines.append(f"  固件目录   : {file_dir}")
        if settings.tftp_enabled:
            tftp_port = settings.tftp_port if settings.tftp_port is not None else settings.port
            lines.append(f"  TFTP 下载  : {settings.host}:{tftp_port} (UDP, 只读，与 HTTP 同端口号)")
        else:
            lines.append("  TFTP 下载  : 已关闭（HTTP 上传 / 下载仍可用）")
    if settings.enable_docs:
        lines.append(f"  API 文档   : {local}/docs")
    if settings.log_file:
        lines.append(f"  数据日志   : {settings.log_file}")
    if settings.api_key:
        lines.append("  访问密钥   : 已启用（X-API-Key 或 Authorization: Bearer）")
    else:
        lines.append("  访问密钥   : 未启用（同一局域网内可直接访问）")
    if settings.cors_origins:
        lines.append("  CORS 来源  : " + ", ".join(settings.cors_origins))
    if not lan_urls and settings.host in ("127.0.0.1", "localhost", "::1"):
        lines.append("  提示       : 当前仅监听本机；使用 --host 0.0.0.0 可供局域网访问")
    lines.append("  按 Ctrl+C 停止服务")
    lines.append("=" * 64)
    print("\n".join(lines), flush=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    log_level = str(args.log_level).strip().lower()
    if log_level not in LOG_LEVELS:
        parser.error(f"--log-level 必须是 {' / '.join(LOG_LEVELS)} 之一")

    if args.cors_origins:
        cors_origins = list(args.cors_origins)
    else:
        env_cors = _env("SERIAL_MCP_CORS_ORIGINS", "") or ""
        cors_origins = [item.strip() for item in env_cors.split(",") if item.strip()]

    try:
        settings = Settings(
            host=str(args.host),
            port=args.port,
            api_key=args.api_key,
            cors_origins=tuple(cors_origins),
            log_level=log_level,
            enable_docs=not args.no_docs,
            log_file=args.log_file,
            file_dir=args.file_dir,
            tftp_enabled=not args.no_tftp,
            tftp_port=args.tftp_port,
        )
    except ValueError as exc:
        parser.error(str(exc))

    if args.stdio:
        # stdio 协议占用 stdout，日志必须全部写到 stderr
        logging.basicConfig(
            stream=sys.stderr,
            level=getattr(logging, settings.log_level.upper(), logging.WARNING),
            format="%(levelname)s %(name)s: %(message)s",
        )
        logging.getLogger("httpx").setLevel(logging.WARNING)
        return _run_stdio(settings, serve_web=not args.no_web)

    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    # 延迟导入，纯 stdio / --no-web 模式无需加载 Web 依赖栈
    import uvicorn

    from .remote_backend import loopback_base_url, probe_serial_service
    from .web import create_app

    urls = build_access_urls(settings.host, settings.port)
    base_url = loopback_base_url(settings.host, settings.port)
    if probe_serial_service(base_url):
        print(f"检测到串口 MCP 服务已在运行：{base_url}/ （无需重复启动）", flush=True)
        if args.open:
            webbrowser.open(str(urls["local"]))
        return 0

    manager = SerialManager()
    file_store = FileStore(settings.file_dir, host=settings.host, port=settings.port)
    app = create_app(settings, manager=manager, file_store=file_store)
    _print_banner(settings, urls, file_store.directory)

    if args.open:
        timer = threading.Timer(0.8, webbrowser.open, args=(str(urls["local"]),))
        timer.daemon = True
        timer.start()

    try:
        uvicorn.run(
            app,
            host=settings.host,
            port=settings.port,
            log_level=settings.log_level,
            access_log=True,
        )
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
