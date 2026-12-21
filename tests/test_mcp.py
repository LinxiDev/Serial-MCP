from __future__ import annotations

import contextlib
import json
import socket
import threading
import time
from typing import Iterator

import anyio
import httpx2
import uvicorn

from serial_mcp.config import Settings
from serial_mcp.core import SerialManager
from serial_mcp.web import create_app

from .fakes import FakeSerialFactory


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextlib.contextmanager
def live_server(
    *, api_key: str | None = None, **settings_kwargs
) -> Iterator[tuple[str, FakeSerialFactory]]:
    factory = FakeSerialFactory()
    manager = SerialManager(
        serial_factory=factory,
        port_lister=lambda: [{"device": "COM3", "description": "USB UART"}, {"device": "COM4", "description": "Fake 2"}],
    )
    settings_kwargs.setdefault("tftp_enabled", False)
    settings = Settings(host="127.0.0.1", port=8765, api_key=api_key, **settings_kwargs)
    app = create_app(settings, manager=manager)
    port = _free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("测试服务器启动失败")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}", factory
    finally:
        server.should_exit = True
        thread.join(timeout=8)
        assert not thread.is_alive(), "测试服务器未能正常停止"


def _payload(result) -> dict:
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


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


def test_mcp_streamable_http_end_to_end():
    with live_server() as (base_url, factory):
        async def scenario() -> None:
            from mcp.client import Client

            async with Client(f"{base_url}/mcp") as client:
                tools = await client.list_tools()
                assert [tool.name for tool in tools.tools] == EXPECTED_TOOLS
                by_name = {tool.name: tool for tool in tools.tools}
                assert by_name["serial_open"].title == "打开串口"
                assert "port" in by_name["serial_open"].input_schema["properties"]
                assert by_name["serial_list_ports"].annotations.read_only_hint is True
                assert by_name["serial_write"].input_schema["required"] == ["data"]
                assert "frames" in by_name["serial_write_burst"].input_schema["properties"]
                assert "repeat" in by_name["serial_write_burst"].input_schema["properties"]
                assert "interval_ms" in by_name["serial_write_burst"].input_schema["properties"]
                cycle_schema = by_name["serial_write_cycle"].input_schema["properties"]
                assert set(cycle_schema) >= {"steps", "repeat", "period_ms"}
                assert by_name["serial_write_cycle"].input_schema["required"] == ["steps"]

                result = await client.call_tool("serial_list_ports", {})
                assert result.is_error is False
                ports = _payload(result)
                assert ports["count"] == 2
                assert ports["active_port"] is None

                result = await client.call_tool(
                    "serial_open",
                    {"port": "COM3", "baudrate": 9600, "parity": "E", "dtr": False, "rts": True},
                )
                assert result.is_error is False, result.content[0].text
                status = _payload(result)
                assert status["connected"] is True
                assert status["port"] == "COM3"
                assert status["config"]["baudrate"] == 9600
                assert status["config"]["parity"] == "E"
                assert status["dtr"] is False and status["rts"] is True
                fake = factory.last
                assert fake.baudrate == 9600
                assert fake.parity == "E"

                listed = _payload(await client.call_tool("serial_list_ports", {}))
                assert listed["active_port"] == "COM3"

                written = await client.call_tool(
                    "serial_write", {"data": "AT", "line_ending": "crlf"}
                )
                assert written.is_error is False
                assert _payload(written)["bytes_written"] == 4
                assert _payload(written)["hex"] == "41 54 0D 0A"
                assert fake.write_chunks[-1] == b"AT\r\n"

                hex_written = await client.call_tool(
                    "serial_write", {"data": "01 0A ff", "format": "hex"}
                )
                assert hex_written.is_error is False
                assert fake.write_chunks[-1] == b"\x01\x0a\xff"

                burst = await client.call_tool(
                    "serial_write_burst",
                    {"frames": ["AA", "55"], "format": "hex", "repeat": 2, "interval_ms": 0},
                )
                assert burst.is_error is False, burst.content[0].text
                burst_payload = _payload(burst)
                assert burst_payload["frames_sent"] == 4
                assert burst_payload["bytes_written"] == 4
                assert burst_payload["source"] == "mcp-http"
                assert bytes(fake.written).endswith(b"\xaa\x55\xaa\x55")

                timed = await client.call_tool(
                    "serial_write_burst",
                    {"data": "A", "repeat": 2, "interval_ms": 3},
                )
                assert timed.is_error is False, timed.content[0].text
                timed_payload = _payload(timed)
                assert timed_payload["frames_sent"] == 2
                assert fake.write_chunks[-2:] == [b"A", b"A"]

                bad_burst = await client.call_tool(
                    "serial_write_burst", {"data": "x", "frames": ["x"]}
                )
                assert bad_burst.is_error is True
                assert "二选一" in bad_burst.content[0].text

                cycle = await client.call_tool(
                    "serial_write_cycle",
                    {
                        "steps": [
                            {"data": "tpl", "line_ending": "cr"},
                            {"data": "slp", "line_ending": "cr"},
                            {"data": "tpl", "line_ending": "cr"},
                            {"data": "03", "format": "hex", "line_ending": "cr"},
                        ],
                        "repeat": 2,
                        "period_ms": 5,
                    },
                )
                assert cycle.is_error is False, cycle.content[0].text
                cycle_payload = _payload(cycle)
                assert cycle_payload["cycles_completed"] == 2
                assert cycle_payload["frames_sent"] == 8
                assert cycle_payload["bytes_written"] == 28
                assert cycle_payload["source"] == "mcp-http"
                assert cycle_payload["average_period_ms"] >= 3.0
                group = b"tpl\rslp\rtpl\r\x03\r"
                assert fake.write_chunks[-2:] == [group, group]

                fake.inject(b"\x01\x02OK\r\n")
                first = await client.call_tool(
                    "serial_read", {"timeout": 1.0, "max_bytes": 2}
                )
                assert first.is_error is False
                first_data = _payload(first)
                assert first_data["bytes"] == 2
                assert first_data["hex"] == "01 02"
                assert first_data["offset"] == 0
                assert first_data["next_offset"] == 2
                assert first_data["truncated"] is True
                assert first_data["connected"] is True

                second = _payload(await client.call_tool("serial_read", {"timeout": 1.0}))
                assert second["text"] == "OK\r\n"
                assert second["hex"] == "4F 4B 0D 0A"
                assert second["offset"] == 2
                assert second["next_offset"] == 6
                assert second["truncated"] is False

                replay = _payload(
                    await client.call_tool(
                        "serial_read", {"timeout": 0.05, "since_offset": 0, "max_bytes": 100}
                    )
                )
                assert replay["bytes"] == 6
                assert replay["hex"] == "01 02 4F 4B 0D 0A"
                assert replay["offset"] == 0 and replay["next_offset"] == 6

                empty = _payload(await client.call_tool("serial_read", {"timeout": 0.03}))
                assert empty["bytes"] == 0
                assert empty["offset"] == 6

                configured = _payload(
                    await client.call_tool(
                        "serial_configure", {"baudrate": 115200, "parity": "N", "rtscts": True}
                    )
                )
                assert configured["config"]["baudrate"] == 115200
                assert configured["config"]["parity"] == "N"
                assert configured["config"]["rtscts"] is True
                assert fake.rtscts is True

                controlled = _payload(
                    await client.call_tool("serial_set_control", {"dtr": True, "rts": False})
                )
                assert controlled["dtr"] is True and controlled["rts"] is False

                flushed = _payload(await client.call_tool("serial_flush", {"which": "both"}))
                assert flushed["ok"] is True
                assert fake.reset_input_calls == 1 and fake.reset_output_calls == 1

                # 重复打开：MCP 工具错误应带回可读的中文原因
                duplicate = await client.call_tool("serial_open", {"port": "COM4"})
                assert duplicate.is_error is True
                error_text = duplicate.content[0].text
                assert "serial_open" in error_text
                assert "已在连接中" in error_text

                # 参数校验错误同样返回 isError
                bad_write = await client.call_tool("serial_write", {"data": "zz", "format": "hex"})
                assert bad_write.is_error is True
                assert "HEX" in bad_write.content[0].text

                status_result = _payload(await client.call_tool("serial_status", {}))
                assert status_result["connected"] is True

                resources = await client.list_resources()
                assert {str(resource.uri) for resource in resources.resources} == {
                    "serial://status",
                    "serial://ports",
                    "files://list",
                }
                status_resource = await client.read_resource("serial://status")
                assert json.loads(status_resource.contents[0].text)["port"] == "COM3"
                ports_resource = await client.read_resource("serial://ports")
                parsed_ports = json.loads(ports_resource.contents[0].text)
                assert {p["device"] for p in parsed_ports} == {"COM3", "COM4"}
                files_resource = await client.read_resource("files://list")
                files_payload = json.loads(files_resource.contents[0].text)
                assert "files" in files_payload
                assert "tftp" in files_payload and "tftp_bases" in files_payload

                closed = _payload(await client.call_tool("serial_close", {}))
                assert closed["connected"] is False
                assert fake.closed is True

                after_close = await client.call_tool("serial_read", {"timeout": 0.01})
                assert after_close.is_error is True
                assert "未打开" in after_close.content[0].text

        anyio.run(scenario)


def test_mcp_with_api_key_over_http():
    with live_server(api_key="mcp-secret-key") as (base_url, _factory):
        async def scenario() -> None:
            from mcp.client.session import ClientSession
            from mcp.client.streamable_http import streamable_http_client

            url = f"{base_url}/mcp"
            async with httpx2.AsyncClient(headers={"X-API-Key": "mcp-secret-key"}) as http_client:
                async with streamable_http_client(url, http_client=http_client) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        init = await session.initialize()
                        assert init.server_info.name == "serial-mcp"
                        tools = await session.list_tools()
                        assert [tool.name for tool in tools.tools] == EXPECTED_TOOLS
                        opened = await session.call_tool("serial_open", {"port": "COM3"})
                        assert opened.is_error is False
                        assert opened.structured_content["connected"] is True

            # Authorization: Bearer 同样有效
            async with httpx2.AsyncClient(headers={"Authorization": "Bearer mcp-secret-key"}) as http_client:
                async with streamable_http_client(url, http_client=http_client) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        status = await session.call_tool("serial_status", {})
                        assert status.is_error is False
                        assert status.structured_content["connected"] is True

            # 错误密钥 / 无密钥被拒绝
            for headers in ({}, {"X-API-Key": "wrong-key"}, {"Authorization": "Bearer wrong-key"}):
                async with httpx2.AsyncClient(headers=headers) as http_client:
                    response = await http_client.post(
                        url,
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                        headers={"Accept": "application/json, text/event-stream"},
                    )
                    assert response.status_code == 401, headers
                    assert response.json()["detail"] == "unauthorized"

        anyio.run(scenario)


def test_mcp_lan_host_header_is_not_rejected():
    """模拟局域网客户端携带 192.168.x.x 的 Host 头访问 /mcp（默认 SDK 仅允许 localhost）。"""
    from fastapi.testclient import TestClient

    factory = FakeSerialFactory()
    manager = SerialManager(serial_factory=factory, port_lister=lambda: [])
    app = create_app(Settings(host="0.0.0.0", port=8765, tftp_enabled=False), manager=manager)
    with TestClient(app, base_url="http://192.168.1.50:8765") as client:
        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "Origin": "http://192.168.1.50:8765",
            },
        )
        assert response.status_code == 200
        names = [tool["name"] for tool in response.json()["result"]["tools"]]
        assert names == EXPECTED_TOOLS
