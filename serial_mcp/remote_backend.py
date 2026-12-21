"""stdio → 已运行 HTTP 服务的代理后端与探测工具。

当 OpenCode 通过本地 stdio 启动时：
- 若 8765 端口空闲：stdio 进程自己启动内嵌 Web/LAN 服务，直接共享 SerialManager；
- 若 8765 端口已有运行中的串口 MCP 服务：改用 RemoteSerialBackend 把 stdio 工具
  调用代理到该服务，保证本机 stdio 与 Web / 局域网调用始终操作同一个串口连接。
"""

from __future__ import annotations

import threading
from typing import Any
from urllib.parse import quote

import httpx

from .core import SerialError


def loopback_base_url(host: str, port: int) -> str:
    """把监听地址转换为本机可访问的 base URL（0.0.0.0 / :: 转为回环地址）。"""
    value = (host or "").strip().strip("[]")
    if value in ("", "0.0.0.0", "::"):
        value = "127.0.0.1"
    if ":" in value and not value.startswith("["):
        value = f"[{value}]"
    return f"http://{value}:{port}"


def probe_serial_service(base_url: str, timeout: float = 1.5) -> bool:
    """探测指定地址是否是本串口 MCP 服务（不校验访问密钥，仅看 /api/health）。"""
    try:
        with httpx.Client(base_url=base_url, timeout=timeout, trust_env=False) as client:
            response = client.get("/api/health")
            if response.status_code != 200:
                return False
            data = response.json()
    except Exception:
        return False
    return isinstance(data, dict) and data.get("name") == "serial-mcp"


class RemoteSerialBackend:
    """与 SerialManager 方法签名一致的 HTTP 代理后端，供 stdio MCP 转发工具调用。"""

    def __init__(self, base_url: str, api_key: str | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._client_lock = threading.Lock()
        self._client: httpx.Client | None = None

    def _headers(self) -> dict[str, str]:
        return {"X-API-Key": self.api_key} if self.api_key else {}

    def _get_client(self) -> httpx.Client:
        """复用长连接客户端，避免每次工具调用重新建立 TCP 连接。"""
        with self._client_lock:
            if self._client is None or self._client.is_closed:
                self._client = httpx.Client(
                    base_url=self.base_url,
                    timeout=15.0,
                    trust_env=False,
                    # 服务器（uvicorn）空闲 keep-alive 默认 5 秒，客户端提前回收避免复用已被关闭的连接
                    limits=httpx.Limits(
                        max_keepalive_connections=8,
                        max_connections=16,
                        keepalive_expiry=2.0,
                    ),
                )
            return self._client

    def close(self) -> None:
        with self._client_lock:
            client, self._client = self._client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        client = self._get_client()
        try:
            response = client.request(
                method,
                path,
                json=body,
                params=params,
                headers=self._headers(),
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise SerialError(f"无法连接串口服务（{self.base_url}）：{exc}", 503) from exc

        payload: Any = None
        try:
            payload = response.json()
        except ValueError:
            payload = None

        if response.status_code >= 400:
            message = None
            if isinstance(payload, dict):
                raw = payload.get("error") or payload.get("detail")
                if isinstance(raw, str) and raw.strip():
                    message = raw
            status = (
                response.status_code
                if response.status_code in (400, 401, 409, 422, 429, 503)
                else 502
            )
            raise SerialError(message or f"串口服务返回错误（HTTP {response.status_code}）", status)

        if not isinstance(payload, dict):
            raise SerialError("串口服务返回了无法解析的响应", 502)
        if payload.get("ok") is False:
            raise SerialError(str(payload.get("error") or "串口服务返回失败"), 409)
        return payload

    def list_ports(self) -> list[dict[str, Any]]:
        return list(self._request("GET", "/api/ports").get("ports") or [])

    def status(self) -> dict[str, Any]:
        return self._request("GET", "/api/serial/status")

    def open(self, **kwargs: Any) -> dict[str, Any]:
        return self._request("POST", "/api/serial/open", body=kwargs)

    def close(self) -> dict[str, Any]:
        return self._request("POST", "/api/serial/close")

    def configure(self, **kwargs: Any) -> dict[str, Any]:
        body = {key: value for key, value in kwargs.items() if value is not None}
        return self._request("POST", "/api/serial/configure", body=body)

    def set_control(self, *, dtr: bool | None = None, rts: bool | None = None) -> dict[str, Any]:
        return self._request("POST", "/api/serial/control", body={"dtr": dtr, "rts": rts})

    def write(
        self,
        data: str,
        *,
        format: str = "text",  # noqa: A002
        line_ending: str = "none",
        encoding: str = "utf-8",
        source: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "data": data,
            "format": format,
            "line_ending": line_ending,
            "encoding": encoding,
        }
        if source:
            body["source"] = source
        return self._request("POST", "/api/serial/write", body=body)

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
        source: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "format": format,
            "line_ending": line_ending,
            "encoding": encoding,
            "repeat": repeat,
            "interval_ms": interval_ms,
        }
        if frames is not None:
            body["frames"] = list(frames)
        else:
            body["data"] = data
        if source:
            body["source"] = source
        # 突发发送最长约 60 秒，代理请求超时需覆盖整个发送过程
        return self._request("POST", "/api/serial/write_burst", body=body, timeout=120.0)

    def write_cycle(
        self,
        steps: list[dict[str, Any]],
        *,
        repeat: int = 1,
        period_ms: float = 0.0,
        source: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "steps": steps,
            "repeat": repeat,
            "period_ms": period_ms,
        }
        if source:
            body["source"] = source
        return self._request("POST", "/api/serial/write_cycle", body=body, timeout=120.0)

    def stop_cycle(self) -> dict[str, Any]:
        return self._request("POST", "/api/serial/cycle/stop", body={})

    def start_periodic(
        self,
        data: str,
        *,
        format: str = "text",  # noqa: A002
        line_ending: str = "none",
        encoding: str = "utf-8",
        count: int = 0,
        period_ms: float = 1000.0,
        source: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "data": data,
            "format": format,
            "line_ending": line_ending,
            "encoding": encoding,
            "count": count,
            "period_ms": period_ms,
        }
        if source:
            body["source"] = source
        return self._request("POST", "/api/serial/periodic", body=body)

    def stop_periodic(self) -> dict[str, Any]:
        return self._request("POST", "/api/serial/periodic/stop", body={})

    def read(
        self,
        *,
        timeout: float = 1.0,
        max_bytes: int = 4096,
        since_offset: int | None = None,
        encoding: str = "utf-8",
    ) -> dict[str, Any]:
        http_timeout = max(15.0, float(timeout) + 10.0)
        return self._request(
            "POST",
            "/api/serial/read",
            body={
                "timeout": timeout,
                "max_bytes": max_bytes,
                "since_offset": since_offset,
                "encoding": encoding,
            },
            timeout=http_timeout,
        )

    def flush(self, which: str = "both") -> dict[str, Any]:
        return self._request("POST", "/api/serial/flush", body={"which": which})

    # ------------------------------------------------------------------ 固件文件
    def list_files(self) -> dict[str, Any]:
        return self._request("GET", "/api/files")

    def upload_file(
        self,
        filename: str,
        data: str,
        *,
        format: str = "text",  # noqa: A002
        encoding: str = "utf-8",
        source: str | None = None,
        client_ip: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "filename": filename,
            "data": data,
            "format": format,
            "encoding": encoding,
        }
        # 来源 IP 由 HTTP 服务端按实际连接记录，不信任代理端传来的值
        _ = client_ip
        if source:
            body["source"] = source
        return self._request("POST", "/api/files/write", body=body, timeout=120.0)

    def download_file(
        self,
        filename: str,
        *,
        max_bytes: int | None = None,
        source: str | None = None,
        client_ip: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if max_bytes is not None:
            params["max_bytes"] = int(max_bytes)
        if source:
            params["source"] = source
        _ = client_ip
        return self._request(
            "GET",
            f"/api/files/read/{quote(str(filename), safe='')}",
            params=params or None,
            timeout=120.0,
        )

    def file_info(self, filename: str) -> dict[str, Any]:
        return self._request("GET", f"/api/files/info/{quote(str(filename), safe='')}")

    def delete_file(self, filename: str) -> dict[str, Any]:
        return self._request("DELETE", f"/api/files/{quote(str(filename), safe='')}")

    def set_directory(self, directory: str | None = None) -> dict[str, Any]:
        return self._request("POST", "/api/files/config", body={"directory": directory})

    def set_upload_extensions(
        self,
        extensions: str | list[str] | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/files/config",
            body={"upload_extensions": extensions},
        )
