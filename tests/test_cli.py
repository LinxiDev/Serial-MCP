from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import anyio
import httpx

from .test_mcp import live_server

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TOOLS = [
    "serial_list_ports",
    "serial_open",
    "serial_close",
    "serial_status",
    "serial_configure",
    "serial_set_control",
    "serial_write",
    "serial_write_burst",
    "serial_write_cycle",
    "serial_stop_cycle",
    "serial_write_periodic",
    "serial_stop_periodic",
    "serial_read",
    "serial_flush",
    "files_list",
    "files_info",
    "files_delete",
    "files_set_directory",
    "files_set_upload_filter",
    "files_upload",
    "files_download",
]


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _run_cli(args: list[str], timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "serial_mcp", *args],
        cwd=str(ROOT),
        env=_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_cli_version_help_and_invalid_options():
    version = _run_cli(["--version"])
    assert version.returncode == 0
    assert "serial-mcp 0.1.0" in (version.stdout + version.stderr)

    help_result = _run_cli(["--help"])
    assert help_result.returncode == 0
    for text in ("--host", "--port", "--api-key", "--cors-origin", "--stdio", "--no-web", "--open", "--no-docs", "--log-file"):
        assert text in help_result.stdout

    bad_port = _run_cli(["--port", "99999"])
    assert bad_port.returncode == 2
    assert "65535" in bad_port.stderr

    bad_level = _run_cli(["--log-level", "verbose"])
    assert bad_level.returncode == 2


def test_cli_stdio_no_web_mode_with_mcp_client():
    async def scenario() -> None:
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        env = _env()
        env["SERIAL_MCP_LOG_LEVEL"] = "warning"
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "serial_mcp", "--stdio", "--no-web"],
            cwd=str(ROOT),
            env=env,
        )
        with anyio.fail_after(25):
            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    init = await session.initialize()
                    assert init.server_info.name == "serial-mcp"
                    tools = await session.list_tools()
                    assert [tool.name for tool in tools.tools] == EXPECTED_TOOLS

                    status = await session.call_tool("serial_status", {})
                    assert status.is_error is False
                    assert status.structured_content["connected"] is False

                    ports = await session.call_tool("serial_list_ports", {})
                    assert ports.is_error is False
                    assert isinstance(ports.structured_content["ports"], list)
                    assert ports.structured_content["active_port"] is None

                    # 未打开时调用串口操作：错误应作为 isError 返回并带中文说明
                    read = await session.call_tool("serial_read", {"timeout": 0.01})
                    assert read.is_error is True
                    assert "未打开" in read.content[0].text

    anyio.run(scenario)


def test_process_alive_recognizes_current_and_exited_processes():
    from serial_mcp.cli import _process_alive

    assert _process_alive(os.getpid()) is True
    assert _process_alive(0) is False
    assert _process_alive(-1) is False

    child = subprocess.Popen(
        [sys.executable, "-c", "pass"],
        cwd=str(ROOT),
        env=_env(),
    )
    child.wait(timeout=15)
    assert _process_alive(child.pid) is False


def test_stdio_parent_watchdog_runs_cleanup_and_exits(tmp_path):
    marker = tmp_path / "cleaned.txt"
    script = (
        "import time\n"
        "from serial_mcp import cli\n"
        f"marker = {str(marker)!r}\n"
        "def cleanup():\n"
        "    with open(marker, 'w', encoding='utf-8') as handle:\n"
        "        handle.write('cleaned')\n"
        "cli._start_parent_watchdog(cleanup, interval=0.05, is_alive=lambda pid: False)\n"
        "time.sleep(10)\n"
        "raise SystemExit(3)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT),
        env=_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert marker.read_text(encoding="utf-8") == "cleaned"


def test_cli_stdio_cleans_up_when_parent_process_dies(tmp_path):
    """模拟 OpenCode 被强制结束：stdio 子进程应自动退出，内嵌 HTTP 端口必须释放。"""
    from serial_mcp.cli import _process_alive

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    pid_file = tmp_path / "server.pid"
    helper = tmp_path / "parent_helper.py"
    helper.write_text(
        "import os, pathlib, subprocess, sys, time\n"
        "pid_file = pathlib.Path(sys.argv[1])\n"
        "env = os.environ.copy()\n"
        "proc = subprocess.Popen(\n"
        "    [env['TEST_SERVER_PYTHON'], '-m', 'serial_mcp', '--stdio'],\n"
        "    cwd=env['TEST_SERVER_CWD'],\n"
        "    env=env,\n"
        "    stdin=subprocess.PIPE,\n"
        "    stdout=subprocess.DEVNULL,\n"
        "    stderr=subprocess.DEVNULL,\n"
        ")\n"
        "pid_file.write_text(str(proc.pid), encoding='utf-8')\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )
    env = _env()
    env.update(
        {
            "SERIAL_MCP_HOST": "127.0.0.1",
            "SERIAL_MCP_PORT": str(port),
            "SERIAL_MCP_LOG_LEVEL": "warning",
            "TEST_SERVER_PYTHON": sys.executable,
            "TEST_SERVER_CWD": str(ROOT),
        }
    )
    # Windows 虚拟环境 python.exe 是转发启动器，会额外派生子进程；
    # 辅助父进程使用基础解释器，确保 kill() 直接结束持有 stdin 管道的父进程。
    helper_python = getattr(sys, "_base_executable", "") or sys.executable
    if not Path(helper_python).exists():
        helper_python = sys.executable

    parent = subprocess.Popen(
        [helper_python, str(helper), str(pid_file)],
        cwd=str(ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    child_pid: int | None = None
    try:
        healthy = False
        with httpx.Client(timeout=0.5, trust_env=False) as client:
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                if parent.poll() is not None:
                    break
                if child_pid is None and pid_file.exists():
                    try:
                        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
                    except ValueError:
                        pass
                try:
                    response = client.get(f"{base}/api/health")
                    if response.status_code == 200:
                        healthy = True
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.15)
        assert healthy, "父进程存活时内嵌 HTTP 服务应正常启动"
        assert child_pid is not None and child_pid > 0

        # 强杀父进程，不发送任何 MCP 关闭消息
        parent.kill()
        parent.wait(timeout=5)

        released = False
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                with httpx.Client(timeout=0.3, trust_env=False) as client:
                    client.get(f"{base}/api/health")
            except httpx.HTTPError:
                released = True
                break
            time.sleep(0.1)
        assert released, "父进程退出后内嵌 HTTP 端口仍被占用"

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and _process_alive(child_pid):
            time.sleep(0.1)
        assert _process_alive(child_pid) is False, "父进程退出后 stdio 子进程仍残留"
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=5)
        if child_pid is not None and _process_alive(child_pid):
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(child_pid), "/T", "/F"],
                    capture_output=True,
                )
            else:
                try:
                    os.kill(child_pid, 9)
                except OSError:
                    pass


def test_cli_stdio_mode_starts_embedded_web_and_remote_mcp():
    """OpenCode 的本地 stdio 入口应同时拉起 Web / 局域网 HTTP 服务，退出时释放端口。"""
    port = _free_port()
    api_key = "hybrid-key-123"
    base = f"http://127.0.0.1:{port}"

    async def scenario() -> None:
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        env = _env()
        env.update(
            {
                "SERIAL_MCP_HOST": "127.0.0.1",
                "SERIAL_MCP_PORT": str(port),
                "SERIAL_MCP_API_KEY": api_key,
                "SERIAL_MCP_LOG_LEVEL": "warning",
            }
        )
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "serial_mcp", "--stdio"],
            cwd=str(ROOT),
            env=env,
        )
        with anyio.fail_after(40):
            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    init = await session.initialize()
                    assert init.server_info.name == "serial-mcp"

                    async with httpx.AsyncClient(base_url=base, timeout=5.0, trust_env=False) as client:
                        health = await client.get("/api/health")
                        assert health.status_code == 200
                        assert health.json()["auth_required"] is True

                        page = await client.get("/")
                        assert page.status_code == 200
                        assert "<title>Serial MCP</title>" in page.text
                        assert "<h1>Serial MCP</h1>" in page.text
                        assert (await client.get("/static/app.js")).status_code == 200
                        assert (await client.get("/api/info")).status_code == 401

                        auth_headers = {"X-API-Key": api_key}
                        info = await client.get("/api/info", headers=auth_headers)
                        assert info.status_code == 200
                        assert info.json()["mcp_urls"] == [f"{base}/mcp"]

                        # 局域网远程 MCP 端点可用
                        mcp_headers = {
                            "Accept": "application/json, text/event-stream",
                            "X-API-Key": api_key,
                        }
                        listed = await client.post(
                            "/mcp",
                            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                            headers=mcp_headers,
                        )
                        assert listed.status_code == 200
                        names = [tool["name"] for tool in listed.json()["result"]["tools"]]
                        assert names == EXPECTED_TOOLS

                        # stdio 与内嵌 HTTP 服务共用同一个 SerialManager
                        stdio_ports = await session.call_tool("serial_list_ports", {})
                        assert stdio_ports.is_error is False
                        remote_ports = await client.post(
                            "/mcp",
                            json={
                                "jsonrpc": "2.0",
                                "id": 2,
                                "method": "tools/call",
                                "params": {"name": "serial_list_ports", "arguments": {}},
                            },
                            headers=mcp_headers,
                        )
                        assert remote_ports.status_code == 200
                        remote_result = remote_ports.json()["result"]
                        assert remote_result["isError"] is False
                        remote_payload = json.loads(remote_result["content"][0]["text"])
                        assert [p["device"] for p in remote_payload["ports"]] == [
                            p["device"] for p in stdio_ports.structured_content["ports"]
                        ]

            # stdio 客户端关闭后，内嵌 HTTP 服务应随进程退出并释放端口
            deadline = time.monotonic() + 10
            still_up = True
            while time.monotonic() < deadline:
                try:
                    async with httpx.AsyncClient(timeout=0.5, trust_env=False) as client:
                        response = await client.get(f"{base}/api/health")
                        if response.status_code != 200:
                            still_up = False
                            break
                except httpx.HTTPError:
                    still_up = False
                    break
                await anyio.sleep(0.1)
            assert still_up is False, "stdio 进程退出后内嵌 HTTP 端口仍被占用"

    anyio.run(scenario)


def test_cli_stdio_proxies_to_existing_http_service():
    """端口上已有串口 MCP 服务时，stdio 入口应代理到它，保持同一串口连接。"""
    api_key = "proxy-key-123"

    async def scenario() -> None:
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        with live_server(api_key=api_key) as (base_url, factory):
            port = urlsplit(base_url).port
            assert port is not None
            env = _env()
            env.update(
                {
                    "SERIAL_MCP_HOST": "127.0.0.1",
                    "SERIAL_MCP_PORT": str(port),
                    "SERIAL_MCP_API_KEY": api_key,
                    "SERIAL_MCP_LOG_LEVEL": "warning",
                }
            )
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "serial_mcp", "--stdio"],
                cwd=str(ROOT),
                env=env,
            )
            with anyio.fail_after(30):
                async with stdio_client(params) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        opened = await session.call_tool("serial_open", {"port": "COM3"})
                        assert opened.is_error is False, opened.content[0].text
                        assert opened.structured_content["connected"] is True
                        assert factory.last.port == "COM3"
                        burst = await session.call_tool(
                            "serial_write_burst",
                            {"data": "01 02", "format": "hex", "repeat": 3},
                        )
                        assert burst.is_error is False, burst.content[0].text
                        assert burst.structured_content["frames_sent"] == 3
                        assert burst.structured_content["bytes_written"] == 6
                        assert burst.structured_content["source"] == "mcp-stdio"
                        cycle = await session.call_tool(
                            "serial_write_cycle",
                            {
                                "steps": [{"data": "A", "line_ending": "cr"}],
                                "repeat": 2,
                                "period_ms": 5,
                            },
                        )
                        assert cycle.is_error is False, cycle.content[0].text
                        assert cycle.structured_content["cycles_completed"] == 2
                        assert cycle.structured_content["source"] == "mcp-stdio"
                        assert cycle.structured_content["bytes_written"] == 4
                        wrote = await session.call_tool("serial_write", {"data": "ping"})
                        assert wrote.is_error is False
                        assert wrote.structured_content["source"] == "mcp-stdio"
                        assert bytes(factory.last.written) == b"\x01\x02" * 3 + b"A\rA\r" + b"ping"

                        # 通过原有 HTTP 服务查状态与历史：stdio 调用作用在同一个 SerialManager 上且带来源标记
                        async with httpx.AsyncClient(base_url=base_url, timeout=5.0, trust_env=False) as client:
                            status = await client.get(
                                "/api/serial/status", headers={"X-API-Key": api_key}
                            )
                            assert status.status_code == 200
                            assert status.json()["connected"] is True
                            assert status.json()["port"] == "COM3"
                            history = await client.get(
                                "/api/serial/history",
                                params={"limit": 20},
                                headers={"X-API-Key": api_key},
                            )
                            events = history.json()["events"]
                            assert events[-1]["direction"] == "tx"
                            assert events[-1]["source"] == "mcp-stdio"
                            assert events[-1]["text"] == "ping"

                        closed = await session.call_tool("serial_close", {})
                        assert closed.is_error is False
                        assert closed.structured_content["connected"] is False

            # 代理 stdio 退出不应关闭原有的 HTTP 服务
            async with httpx.AsyncClient(base_url=base_url, timeout=5.0, trust_env=False) as client:
                health = await client.get("/api/health")
                assert health.status_code == 200

    anyio.run(scenario)


def test_cli_server_mode_serves_web_rest_and_mcp():
    port = _free_port()
    api_key = "cli-test-key"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "serial_mcp",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--api-key",
            api_key,
            "--no-docs",
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT),
        env=_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 20
        healthy = False
        with httpx.Client(timeout=2.0) as client:
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                try:
                    response = client.get(f"{base}/api/health")
                    if response.status_code == 200:
                        healthy = True
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.15)
            if not healthy:
                process.terminate()
                output = process.communicate(timeout=10)[0]
                raise AssertionError(f"CLI 服务未能启动：\n{output}")

            with httpx.Client(base_url=base, timeout=5.0) as client:
                health = client.get("/api/health")
                assert health.status_code == 200
                assert health.json()["auth_required"] is True

                # Web 页面与静态资源
                page = client.get("/")
                assert page.status_code == 200
                assert "<title>Serial MCP</title>" in page.text
                assert "<h1>Serial MCP</h1>" in page.text
                assert client.get("/static/app.js").status_code == 200
                assert client.get("/static/styles.css").status_code == 200
                assert client.get("/static/favicon.svg").status_code == 200
                assert client.get("/docs").status_code == 404

                # REST 鉴权
                headers = {"X-API-Key": api_key}
                assert client.get("/api/ports").status_code == 401
                info = client.get("/api/info", headers=headers)
                assert info.status_code == 200
                assert info.json()["mcp_urls"] == [f"{base}/mcp"]

                # MCP Streamable HTTP（无状态 JSON-RPC）
                mcp_headers = {
                    "Accept": "application/json, text/event-stream",
                    "X-API-Key": api_key,
                }
                unauthorized = client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    headers={"Accept": "application/json, text/event-stream"},
                )
                assert unauthorized.status_code == 401

                listed = client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    headers=mcp_headers,
                )
                assert listed.status_code == 200
                names = [tool["name"] for tool in listed.json()["result"]["tools"]]
                assert names == EXPECTED_TOOLS

                called = client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "serial_status", "arguments": {}},
                    },
                    headers=mcp_headers,
                )
                assert called.status_code == 200
                result = called.json()["result"]
                assert result["isError"] is False
                assert json.loads(result["content"][0]["text"])["connected"] is False
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    output = process.stdout.read() if process.stdout is not None else ""
    if process.stdout is not None:
        process.stdout.close()
    assert "串口 MCP 服务已启动" in output, output
    assert f"MCP 端点   : {base}/mcp" in output, output
    assert "访问密钥   : 已启用" in output, output
