from __future__ import annotations

import concurrent.futures
import json
import re
import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from serial_mcp.config import Settings
from serial_mcp.core import SerialManager
from serial_mcp.web import _secret_equal, create_app

from .fakes import FakeSerialFactory, wait_for

@contextmanager
def ws_session(client, url, **kwargs):
    """?? TestClient.websocket_connect??? Starlette/anyio ???????????????"""
    manager = client.websocket_connect(url, **kwargs)
    ws = manager.__enter__()
    try:
        yield ws
    finally:
        try:
            manager.__exit__(None, None, None)
        except concurrent.futures.CancelledError:
            pass


PORTS = [
    {"device": "COM3", "description": "USB-SERIAL CH340", "hwid": "USB VID:PID=1A86:7523"},
    {"device": "COM4", "description": "Bluetooth Serial", "hwid": "BTHENUM"},
]


def build(api_key=None, cors_origins=(), ports=None, **settings_kwargs):
    factory = FakeSerialFactory()
    manager = SerialManager(serial_factory=factory, port_lister=lambda: list(PORTS if ports is None else ports))
    settings_kwargs.setdefault("tftp_enabled", False)
    settings = Settings(host="127.0.0.1", port=8765, api_key=api_key, cors_origins=tuple(cors_origins), **settings_kwargs)
    app = create_app(settings, manager=manager)
    return app, manager, factory


# ---------------------------------------------------------------------------
# REST
# ---------------------------------------------------------------------------


def test_health_info_and_ports():
    app, _, _ = build()
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json() == {
            "status": "ok",
            "name": "serial-mcp",
            "version": "0.1.0",
            "auth_required": False,
        }

        info = client.get("/api/info")
        assert info.status_code == 200
        payload = info.json()
        assert payload["name"] == "serial-mcp"
        assert payload["auth_required"] is False
        assert payload["endpoints"]["mcp"] == "/mcp"
        assert payload["mcp"]["transport"] == "streamable-http"
        assert payload["mcp_urls"] == ["http://127.0.0.1:8765/mcp"]
        assert payload["local_url"] == "http://127.0.0.1:8765"

        ports = client.get("/api/ports")
        assert ports.status_code == 200
        data = ports.json()
        assert data["count"] == 2
        assert data["active_port"] is None
        assert [p["device"] for p in data["ports"]] == ["COM3", "COM4"]

        status = client.get("/api/serial/status")
        assert status.status_code == 200
        assert status.json()["connected"] is False


def test_full_rest_serial_flow():
    app, _, factory = build()
    with TestClient(app) as client:
        opened = client.post("/api/serial/open", json={"port": "COM3", "baudrate": 115200, "parity": "N"})
        assert opened.status_code == 200
        status = opened.json()
        assert status["connected"] is True
        assert status["port"] == "COM3"
        assert status["config"]["baudrate"] == 115200
        assert status["dtr"] is True and status["rts"] is True
        fake = factory.last

        again = client.post("/api/serial/open", json={"port": "COM4"})
        assert again.status_code == 409
        assert again.json()["ok"] is False
        assert "已在连接中" in again.json()["error"]

        write = client.post(
            "/api/serial/write",
            json={"data": "AT", "format": "text", "line_ending": "crlf"},
        )
        assert write.status_code == 200
        assert write.json()["bytes_written"] == 4
        assert fake.write_chunks == [b"AT\r\n"]

        hex_write = client.post("/api/serial/write", json={"data": "01 0A ff", "format": "hex"})
        assert hex_write.status_code == 200
        assert fake.write_chunks[-1] == b"\x01\x0a\xff"

        fake.inject(b"OK\r\n")
        wait_for(lambda: client.get("/api/serial/status").json()["rx_bytes"] == 4)

        read = client.post("/api/serial/read", json={"timeout": 0.5, "max_bytes": 100})
        assert read.status_code == 200
        body = read.json()
        assert body["text"] == "OK\r\n"
        assert body["hex"] == "4F 4B 0D 0A"
        assert body["offset"] == 0 and body["next_offset"] == 4
        assert body["connected"] is True

        empty = client.post("/api/serial/read", json={"timeout": 0})
        assert empty.status_code == 200
        assert empty.json()["bytes"] == 0

        control = client.post("/api/serial/control", json={"dtr": False})
        assert control.status_code == 200
        assert control.json()["dtr"] is False
        assert control.json()["rts"] is True

        config = client.post("/api/serial/configure", json={"baudrate": 9600, "stopbits": 1.5})
        assert config.status_code == 200
        assert config.json()["config"]["baudrate"] == 9600
        assert config.json()["config"]["stopbits"] == 1.5
        assert fake.baudrate == 9600

        flush = client.post("/api/serial/flush", json={"which": "both"})
        assert flush.status_code == 200
        assert flush.json()["ok"] is True
        assert fake.reset_input_calls == 1
        assert fake.reset_output_calls == 1

        history = client.get("/api/serial/history", params={"limit": 100})
        assert history.status_code == 200
        events = history.json()["events"]
        assert [e["direction"] for e in events] == ["tx", "tx", "rx"]
        assert history.json()["last_id"] == events[-1]["id"]

        after = client.get("/api/serial/history", params={"after_id": events[0]["id"], "limit": 100})
        assert [e["id"] for e in after.json()["events"]] == [e["id"] for e in events[1:]]

        closed = client.post("/api/serial/close")
        assert closed.status_code == 200
        assert closed.json()["connected"] is False
        assert fake.closed is True

        write_closed = client.post("/api/serial/write", json={"data": "x"})
        assert write_closed.status_code == 409
        assert write_closed.json()["ok"] is False


def test_rest_write_burst_endpoint():
    app, _, factory = build()
    with TestClient(app) as client:
        assert client.post("/api/serial/open", json={"port": "COM3"}).status_code == 200
        res = client.post(
            "/api/serial/write_burst",
            json={"data": "01 02", "format": "hex", "repeat": 5, "source": "script"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["frames_sent"] == 5
        assert body["bytes_written"] == 10
        assert body["source"] == "script"
        fake = factory.last
        assert bytes(fake.written) == b"\x01\x02" * 5

        seq = client.post(
            "/api/serial/write_burst",
            json={"frames": ["AT", "OK"], "line_ending": "crlf", "repeat": 2},
        )
        assert seq.status_code == 200
        seq_body = seq.json()
        assert seq_body["frames_sent"] == 4
        assert seq_body["bytes_written"] == 16
        assert bytes(fake.written).endswith((b"AT\r\n" + b"OK\r\n") * 2)

        timed = client.post(
            "/api/serial/write_burst",
            json={"frames": ["A", "B"], "interval_ms": 5},
        )
        assert timed.status_code == 200
        assert timed.json()["frames_sent"] == 2
        assert timed.json()["elapsed_ms"] >= 3.0
        assert fake.write_chunks[-2:] == [b"A", b"B"]

        events = client.get("/api/serial/history", params={"limit": 100}).json()["events"]
        assert [e["source"] for e in events] == ["script", "rest", "rest"]
        assert all(e["direction"] == "tx" for e in events)

        bad = client.post("/api/serial/write_burst", json={"data": "x", "frames": ["x"]})
        assert bad.status_code == 400
        assert "二选一" in bad.json()["error"]
        too_long = client.post(
            "/api/serial/write_burst",
            json={"frames": ["A", "B", "C"], "interval_ms": 40_000},
        )
        assert too_long.status_code == 400
        assert "超过上限" in too_long.json()["error"]
        bad_schema = client.post("/api/serial/write_burst", json={"repeat": 0})
        assert bad_schema.status_code == 422


def test_rest_write_cycle_and_stop_endpoint():
    app, _, factory = build()
    with TestClient(app) as client:
        assert client.post("/api/serial/open", json={"port": "COM3"}).status_code == 200
        steps = [
            {"data": "tpl", "format": "text", "line_ending": "cr", "delay_ms": 0},
            {"data": "slp", "format": "text", "line_ending": "cr", "delay_ms": 0},
            {"data": "tpl", "format": "text", "line_ending": "cr", "delay_ms": 0},
            {"data": "03", "format": "hex", "line_ending": "cr", "delay_ms": 0},
        ]
        res = client.post(
            "/api/serial/write_cycle",
            json={"steps": steps, "repeat": 3, "period_ms": 10, "source": "sequence"},
        )
        assert res.status_code == 200
        body = res.json()
        group = b"tpl\rslp\rtpl\r\x03\r"
        assert body["cycles_completed"] == 3
        assert body["cycles_planned"] == 3
        assert body["frames_sent"] == 12
        assert body["bytes_written"] == len(group) * 3
        assert body["cancelled"] is False
        assert body["source"] == "sequence"
        assert body["elapsed_ms"] >= 15.0
        fake = factory.last
        assert bytes(fake.written) == group * 3
        assert fake.write_chunks == [group] * 3

        events = client.get("/api/serial/history", params={"limit": 100}).json()["events"]
        assert len(events) == 3
        assert all(e["direction"] == "tx" and e["source"] == "sequence" for e in events)
        assert events[0]["hex"] == "74 70 6C 0D 73 6C 70 0D 74 70 6C 0D 03 0D"

        idle_stop = client.post("/api/serial/cycle/stop")
        assert idle_stop.status_code == 200
        assert idle_stop.json() == {"ok": True, "stopping": False}

        too_long = client.post(
            "/api/serial/write_cycle",
            json={"steps": steps, "repeat": 4, "period_ms": 30_000},
        )
        assert too_long.status_code == 400
        assert "超过上限" in too_long.json()["error"]
        schema_error = client.post("/api/serial/write_cycle", json={"steps": [], "repeat": 1})
        assert schema_error.status_code == 422
        bad_step = client.post(
            "/api/serial/write_cycle",
            json={"steps": [{"data": "x", "delay_ms": -1}]},
        )
        assert bad_step.status_code == 422


def test_rest_validation_and_business_errors():
    app, _, _ = build()
    with TestClient(app) as client:
        # 字段类型由 Pydantic 校验
        assert client.post("/api/serial/open", json={}).status_code == 422
        assert client.post("/api/serial/open", json={"port": "COM3", "extra": 1}).status_code == 422
        assert client.post("/api/serial/open", json={"port": "COM3", "parity": "X"}).status_code == 422
        assert client.post("/api/serial/open", json={"port": "COM3", "stopbits": 3}).status_code == 422
        assert client.post("/api/serial/open", json={"port": "COM3", "baudrate": 0}).status_code == 422
        assert client.get("/api/serial/history", params={"limit": 0}).status_code == 422

        # 未打开时操作 -> 409
        write = client.post("/api/serial/write", json={"data": "x"})
        assert write.status_code == 409
        assert "未打开" in write.json()["error"]
        assert client.post("/api/serial/flush", json={}).status_code == 409
        assert client.post("/api/serial/control", json={"dtr": True}).status_code == 409

        # 打开后业务参数错误 -> 400
        assert client.post("/api/serial/open", json={"port": "COM3"}).status_code == 200
        bad_hex = client.post("/api/serial/write", json={"data": "0G", "format": "hex"})
        assert bad_hex.status_code == 400
        assert bad_hex.json()["ok"] is False
        assert "HEX" in bad_hex.json()["error"]

        bad_encoding = client.post("/api/serial/write", json={"data": "x", "encoding": "no-codec"})
        assert bad_encoding.status_code == 400

        bad_control = client.post("/api/serial/control", json={})
        assert bad_control.status_code == 400

        # 已打开后修改为非法参数 -> 400，配置保持不变
        bad_cfg = client.post("/api/serial/configure", json={"parity": "E", "baudrate": 0})
        assert bad_cfg.status_code == 422
        assert client.get("/api/serial/status").json()["config"]["parity"] == "N"

        closed = client.post("/api/serial/close")
        assert closed.status_code == 200
        # 重复关闭是幂等的
        assert client.post("/api/serial/close").status_code == 200


def test_open_failure_returns_409_and_updates_status():
    app, _, factory = build()
    import serial

    factory.open_error = serial.SerialException("could not open port 'COM3'")
    with TestClient(app) as client:
        res = client.post("/api/serial/open", json={"port": "COM3"})
        assert res.status_code == 409
        assert "无法打开串口 COM3" in res.json()["error"]
        status = client.get("/api/serial/status").json()
        assert status["connected"] is False
        assert "could not open port" in status["last_error"]


def test_auth_required_for_api_and_formats():
    app, _, _ = build(api_key="s3cret-key-123")
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["auth_required"] is True

        missing = client.get("/api/info")
        assert missing.status_code == 401
        assert missing.json()["ok"] is False
        assert "未授权" in missing.json()["error"]
        assert "Bearer" in missing.headers["www-authenticate"]
        assert client.get("/api/ports").status_code == 401
        assert client.post("/api/serial/open", json={"port": "COM3"}).status_code == 401

        wrong = client.get("/api/info", headers={"X-API-Key": "wrong"})
        assert wrong.status_code == 401
        wrong_bearer = client.get("/api/info", headers={"Authorization": "Bearer nope"})
        assert wrong_bearer.status_code == 401
        bad_scheme = client.get("/api/info", headers={"Authorization": "Basic s3cret-key-123"})
        assert bad_scheme.status_code == 401

        with_x = client.get("/api/info", headers={"X-API-Key": "s3cret-key-123"})
        assert with_x.status_code == 200
        assert with_x.json()["auth_required"] is True

        with_bearer = client.get(
            "/api/serial/status", headers={"Authorization": "Bearer s3cret-key-123"}
        )
        assert with_bearer.status_code == 200

        opened = client.post(
            "/api/serial/open",
            json={"port": "COM3"},
            headers={"X-API-Key": "s3cret-key-123"},
        )
        assert opened.status_code == 200
        assert opened.json()["connected"] is True


def test_secret_equal_supports_unicode():
    assert _secret_equal("密钥-abc", "密钥-abc") is True
    assert _secret_equal("密钥-abc", "密钥-abd") is False


def test_cors_disabled_by_default_and_configurable():
    app, _, _ = build(api_key="key-1")
    with TestClient(app) as client:
        preflight = client.options(
            "/api/ports",
            headers={
                "Origin": "http://dashboard.example",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "x-api-key",
            },
        )
        # 未启用 CORS：预检不会通过鉴权中间件（OPTIONS 放行后由 FastAPI 返回 405/404）
        assert "access-control-allow-origin" not in {k.lower() for k in preflight.headers}
        get = client.get("/api/health", headers={"Origin": "http://dashboard.example"})
        assert "access-control-allow-origin" not in {k.lower() for k in get.headers}

    app2, _, _ = build(api_key="key-1", cors_origins=("http://dashboard.example",))
    with TestClient(app2) as client:
        preflight = client.options(
            "/api/serial/status",
            headers={
                "Origin": "http://dashboard.example",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "x-api-key",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == "http://dashboard.example"

        ok = client.get(
            "/api/info",
            headers={"Origin": "http://dashboard.example", "X-API-Key": "key-1"},
        )
        assert ok.status_code == 200
        assert ok.headers["access-control-allow-origin"] == "http://dashboard.example"

        denied = client.get("/api/info", headers={"Origin": "http://dashboard.example"})
        assert denied.status_code == 401
        assert denied.headers["access-control-allow-origin"] == "http://dashboard.example"


def test_mcp_requires_api_key():
    app, _, _ = build(api_key="key-mcp")
    with TestClient(app) as client:
        res = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={"Accept": "application/json, text/event-stream", "Content-Type": "application/json"},
        )
        assert res.status_code == 401
        assert res.json()["detail"] == "unauthorized"


def test_docs_can_be_disabled():
    app, _, _ = build(enable_docs=False)
    with TestClient(app) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
        assert client.get("/api/health").status_code == 200


def test_static_frontend_is_served_and_public_with_auth():
    app, _, _ = build(api_key="static-key")
    with TestClient(app) as client:
        index = client.get("/")
        assert index.status_code == 200
        assert "text/html" in index.headers["content-type"]
        assert "<title>Serial MCP</title>" in index.text
        assert "<h1>Serial MCP</h1>" in index.text
        assert "/static/styles.css" in index.text
        assert "/static/app.js" in index.text
        # 新版界面：主题切换、指南标签页；MCP 地址只保留在接入指南中，主界面不再有右侧栏
        assert 'id="themeBtn"' in index.text
        assert 'id="mcpChip"' not in index.text
        assert 'id="mcpUrlCodeGuide"' not in index.text
        assert '<select id="mcpUrlSelect" class="url-select mono" aria-label="选择 MCP 访问地址"></select>' in index.text
        assert 'class="copy-field"' not in index.text
        assert 'id="emptyTitle">请先连接串口<' in index.text
        assert 'id="guideTabTips"' in index.text
        assert 'data-tab="auth"' not in index.text and 'id="guideTabAuth"' not in index.text
        assert 'id="guideAuthForm"' not in index.text and 'id="guideAuthInput"' not in index.text
        assert 'id="mcpSnippetCode"' in index.text and 'id="guideStdioConfig"' in index.text
        assert 'id="mcpModeSelect"' in index.text
        assert '<option value="http" selected>Streamable HTTP 模式</option>' in index.text
        assert '<option value="stdio">STDIO 模式</option>' in index.text
        assert 'data-tab="stdio"' not in index.text and 'id="guideTabStdio"' not in index.text
        assert 'id="guideMcpCurl"' in index.text and 'id="authBadge"' not in index.text
        assert '端点信息' not in index.text
        assert 'MCP 资源说明' in index.text and '推荐调用流程' in index.text
        assert 'class="col-aside"' not in index.text
        # 控制线与计数已并入实时收发标题栏，不再使用单独的右侧卡片
        assert 'class="panel signal-panel"' not in index.text
        assert 'id="dtrToggle"' in index.text and 'id="rtsToggle"' in index.text
        assert 'id="portInput"' in index.text and 'readonly' in index.text
        assert 'class="terminal-head-main"' in index.text and 'class="terminal-signals"' in index.text
        assert 'id="quickCount"' in index.text and 'id="quickInterval"' in index.text
        assert not re.search(r'id="quickInterval"[^>]*value="1000"', index.text)
        assert 'id="quickInterval" type="number" class="mono quick-num quick-period-num" min="1" max="3600000" step="1" placeholder="周期 ms"' in index.text
        # 快捷指令结尾符号与高级发送解耦，不再提供「跟随当前」
        assert '结尾跟随当前' not in index.text
        assert '<option value="none" selected>不追加</option>' in index.text
        assert 'id="automationModal"' not in index.text and 'id="automationBtn"' not in index.text
        assert 'id="fileOpenBtn"' in index.text and 'id="fileModal"' in index.text
        assert 'id="fileDirResetBtn"' not in index.text and 'id="filePanel"' not in index.text
        assert 'id="autoTabSequence"' not in index.text and 'id="sequenceList"' not in index.text
        assert 'LF 换行 (\\n)' in index.text and 'CRLF 回车换行 (\\r\\n)' in index.text
        # 校验位下拉选项采用「代码-中文」格式
        for parity_label in ('N-无', 'E-偶', 'O-奇', 'M-Mark', 'S-Space'):
            assert f'>{parity_label}</option>' in index.text
        assert '>无 N</option>' not in index.text and '>偶 E</option>' not in index.text
        assert 'favicon.svg?v=2026' in index.text
        assert 'file-transfers-hint' in index.text and '来源 IP · 传输方式' in index.text
        assert 'id="fileAllowAllToggle"' in index.text and 'id="fileExtResetBtn"' in index.text
        assert 'id="fileExtTags"' in index.text and 'id="fileFilterCard"' in index.text
        assert 'id="fileTransferLogBtn"' in index.text and 'id="transferLogModal"' in index.text

        for path, content_type in (
            ("/static/styles.css", "text/css"),
            ("/static/app.js", "javascript"),
            ("/static/favicon.svg", "image/svg+xml"),
            ("/favicon.ico", "image/svg+xml"),
        ):
            res = client.get(path)
            assert res.status_code == 200, path
            assert content_type in res.headers["content-type"], path
            assert len(res.content) > 100, path
            if path == "/static/styles.css":
                assert '[data-theme="light"]' in res.text
                # 参考 VS Code 2026 Dark / Light 配色
                assert "--bg: #121314" in res.text and "--panel-bg: #191a1b" in res.text
                assert "--bg: #fafafd" in res.text and "--primary-bg: #0069cc" in res.text
            if path == "/static/app.js":
                assert "prefers-color-scheme: light" in res.text
                assert "data-theme" in res.text
                # 内置 TPLink 中断周期指令快捷指令（默认文本转义显示，实际发送字节不变）
                assert "TPLink中断" in res.text
                assert "74 70 6C 0D 73 6C 70 0D 74 70 6C 0D 03 0D" in res.text
                assert "text: 'tpl\\\\rslp\\\\rtpl\\\\r\\\\x03\\\\r'" in res.text
                assert "format: 'text'" in res.text
                assert "escaped: true" in res.text
                assert "intervalMs: 55" in res.text and "count: 24" in res.text
                assert "isLegacyTplinkPreset" in res.text
                # 快捷指令在文本 / HEX 间切换时自动转换内容显示
                assert "handleQuickFormatChange" in res.text
                assert "quickFormatSelect" in res.text
                assert "decodeQuickTextEscapes" in res.text
                assert "quickCommandRequest" in res.text
                # 鼠标悬停显示快捷指令详情卡片
                assert "quickTooltip" in res.text
                assert "handleQuickChipsMouseOver" in res.text
                assert "renderQuickTooltip" in res.text
                # 传输进度标识来源 IP 与上传 / 下载方式，完成后进入传输日志
                assert "transferMethodLabel" in res.text
                assert "transferClientIpLabel" in res.text
                assert "transfer-method" in res.text and "transfer-ip" in res.text
                assert "'IP 未知'" in res.text and "'本机'" in res.text
                assert "renderTransferLog" in res.text and "openTransferLog" in res.text
                # 上传类型过滤默认值、可点击标签编辑 / + 新建 / 清空删除 / 允许所有及前端校验
                assert "uploadFileAllowed" in res.text and "saveUploadExtensions" in res.text
                assert "renderUploadFilterControls" in res.text and "startNewUploadExtension" in res.text
                assert "startEditUploadExtension" in res.text and "commitUploadExtensionEdit" in res.text
                assert "fileExtNewBtn" in res.text and "fileExtEditor" in res.text
                assert "toggleAllowAllUploads" in res.text and "resetUploadExtensions" in res.text
                assert "upload_extensions" in res.text
                # RX / TX 小圆点在数据变化时闪动
                assert "flashStatLed" in res.text and "flashEventDirection" in res.text
                # 新增快捷指令时次数与周期默认留空：两者留空为单次指令，填写周期为周期指令
                assert "单次指令" in res.text and "rawInterval === 0" in res.text
                assert "$('quickInterval').value = '';" in res.text
                assert "填写发送次数时请同时填写周期" in res.text
                assert "if (periodEnabled)" in res.text
                # 快捷指令发送 / 周期发送直接使用自身结尾符号，不读取高级发送的结尾选择
                assert "结尾符号已与高级发送解耦" in res.text
                assert "结尾跟随当前" not in res.text
                # 快捷指令标签不显示结尾符号徽标（悬停详情展示），内置预设与用户指令走同一渲染逻辑
                assert "quick-badge-ending" not in res.text
                assert "command.note" not in res.text
                # 格式只展示「文本」或「HEX」，不展示「文本（转义）」
                assert "文本（转义）" not in res.text
                # 悬停卡片按指令格式决定展示顺序
                assert "if (command.format === 'hex') {" in res.text
                assert "appendHexBlock();" in res.text and "appendTextBlock();" in res.text
            if path == "/static/styles.css":
                assert "--transfer-upload" in res.text and "--transfer-download" in res.text
                assert "--transfer-completed" in res.text and "--transfer-failed" in res.text
                assert "transfer-log-body" in res.text
                assert "ledDataBlink" in res.text and "is-blinking" in res.text
                # 快捷指令输入框在 PC 上限制宽度，不占满整行
                assert "flex: 0 1 240px" in res.text and "width: 240px" in res.text
                assert "quick-badge-ending" not in res.text

        # 页面公开不暴露串口数据，但所有控制/查询接口仍需密钥
        assert client.get("/api/ports").status_code == 401
        assert client.get("/api/info").status_code == 401


def test_wildcard_cors_origin_allows_ws_origin():
    app, _, _ = build(cors_origins=("*",))
    with TestClient(app) as client:
        with ws_session(client, "/ws/terminal", headers={"Origin": "http://any.example"}) as ws:
            assert ws.receive_json()["type"] == "snapshot"


def test_rest_write_source_and_log_file(tmp_path):
    log_path = tmp_path / "logs" / "session.jsonl"
    app, _, factory = build(log_file=str(log_path))
    with TestClient(app) as client:
        assert client.post("/api/serial/open", json={"port": "COM3"}).status_code == 200
        first = client.post("/api/serial/write", json={"data": "one"})
        assert first.status_code == 200
        assert first.json()["source"] == "rest"
        second = client.post("/api/serial/write", json={"data": "two", "source": "sequence"})
        assert second.status_code == 200
        assert second.json()["source"] == "sequence"

        factory.last.inject(b"rx-data")
        deadline = time.monotonic() + 3
        events = []
        while time.monotonic() < deadline:
            events = client.get("/api/serial/history", params={"limit": 50}).json()["events"]
            if len(events) >= 3:
                break
            time.sleep(0.02)
        assert [(e["direction"], e["source"]) for e in events] == [
            ("tx", "rest"),
            ("tx", "sequence"),
            ("rx", None),
        ]
        assert all(e["port"] == "COM3" for e in events)

    # 退出应用上下文会关闭日志写入器并等待队列落盘
    records = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(records) == 3
    assert [(r["direction"], r["source"]) for r in records] == [
        ("tx", "rest"),
        ("tx", "sequence"),
        ("rx", None),
    ]
    assert records[0]["port"] == "COM3"
    assert records[0]["hex"] == "6F 6E 65"
    assert records[2]["hex"] == "72 78 2D 64 61 74 61"


def test_history_clear_endpoint_syncs_all_websockets_and_keeps_serial():
    app, _, _ = build()
    with TestClient(app) as client:
        assert client.post("/api/serial/open", json={"port": "COM3"}).status_code == 200
        assert client.post("/api/serial/write", json={"data": "one"}).status_code == 200
        assert client.post("/api/serial/write", json={"data": "two"}).status_code == 200

        with ws_session(client, "/ws/terminal") as ws1, ws_session(client, "/ws/terminal") as ws2:
            snap1 = ws1.receive_json()
            snap2 = ws2.receive_json()
            assert len(snap1["events"]) == 2 and len(snap2["events"]) == 2
            last_id = snap1["events"][-1]["id"]

            cleared = client.post("/api/serial/history/clear")
            assert cleared.status_code == 200
            body = cleared.json()
            assert body["ok"] is True
            assert body["cleared"] == 2
            assert body["last_id"] == last_id

            for ws in (ws1, ws2):
                message = ws.receive_json()
                assert message["type"] == "history_cleared"
                assert message["last_id"] == last_id

            assert client.get("/api/serial/history").json()["events"] == []
            status = client.get("/api/serial/status").json()
            assert status["connected"] is True

            assert client.post("/api/serial/write", json={"data": "three"}).status_code == 200
            event = ws1.receive_json()
            assert event["type"] == "data"
            assert event["text"] == "three"
            assert event["id"] > last_id
            assert event["source"] == "rest"
            history = client.get("/api/serial/history").json()["events"]
            assert [e["text"] for e in history] == ["three"]


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------


def test_websocket_snapshot_and_live_events():
    app, _, factory = build()
    with TestClient(app) as client:
        with ws_session(client, "/ws/terminal") as ws:
            snapshot = ws.receive_json()
            assert snapshot["type"] == "snapshot"
            assert snapshot["status"]["connected"] is False
            assert snapshot["events"] == []
            assert snapshot["server"]["version"] == "0.1.0"

            opened = client.post("/api/serial/open", json={"port": "COM3"})
            assert opened.status_code == 200
            message = ws.receive_json()
            assert message["type"] == "status"
            assert message["status"]["connected"] is True
            assert message["status"]["port"] == "COM3"

            factory.last.inject(b"ping")
            rx = ws.receive_json()
            assert rx["type"] == "data"
            assert rx["direction"] == "rx"
            assert rx["text"] == "ping"
            assert rx["hex"] == "70 69 6E 67"
            assert rx["size"] == 4
            assert rx["id"] == 1

            sent = client.post("/api/serial/write", json={"data": "pong", "line_ending": "lf"})
            assert sent.status_code == 200
            tx = ws.receive_json()
            assert tx["type"] == "data"
            assert tx["direction"] == "tx"
            assert tx["text"] == "pong\n"
            assert tx["id"] == 2

            ws.send_json({"type": "ignored"})  # 客户端消息被安全忽略
            control = client.post("/api/serial/control", json={"rts": False})
            assert control.status_code == 200
            status = ws.receive_json()
            assert status["type"] == "status"
            assert status["status"]["rts"] is False

    # 退出应用上下文后服务关闭，串口被释放
    assert factory.last.closed is True


def test_websocket_history_and_after_id_replay():
    app, _, _ = build()
    with TestClient(app) as client:
        client.post("/api/serial/open", json={"port": "COM3"})
        for text in ("one", "two", "three"):
            assert client.post("/api/serial/write", json={"data": text}).status_code == 200

        with ws_session(client, "/ws/terminal") as ws:
            snapshot = ws.receive_json()
            ids = [e["id"] for e in snapshot["events"]]
            assert [e["text"] for e in snapshot["events"]] == ["one", "two", "three"]
            assert snapshot["status"]["connected"] is True

        with ws_session(client, f"/ws/terminal?after_id={ids[0]}") as ws:
            snapshot = ws.receive_json()
            assert [e["id"] for e in snapshot["events"]] == ids[1:]


def test_websocket_auth_success_and_failure():
    app, _, _ = build(api_key="ws-secret-123")
    headers = {"X-API-Key": "ws-secret-123"}
    with TestClient(app) as client:
        # 正确密钥：首条消息发送 auth
        with ws_session(client, "/ws/terminal") as ws:
            ws.send_json({"type": "auth", "token": "ws-secret-123"})
            snapshot = ws.receive_json()
            assert snapshot["type"] == "snapshot"
            assert snapshot["server"]["auth_required"] is True

            opened = client.post("/api/serial/open", json={"port": "COM3"}, headers=headers)
            assert opened.status_code == 200
            msg = ws.receive_json()
            assert msg["type"] == "status" and msg["status"]["connected"] is True

        # 错误密钥 -> 4401
        with ws_session(client, "/ws/terminal") as ws:
            ws.send_json({"type": "auth", "token": "wrong"})
            with pytest.raises(WebSocketDisconnect) as info:
                ws.receive_json()
            assert info.value.code == 4401

        # 非 auth 消息 -> 4401
        with ws_session(client, "/ws/terminal") as ws:
            ws.send_json({"type": "hello", "token": "ws-secret-123"})
            with pytest.raises(WebSocketDisconnect) as info:
                ws.receive_json()
            assert info.value.code == 4401


def test_websocket_origin_protection():
    app, _, _ = build(api_key=None, cors_origins=("http://trusted.example",))
    with TestClient(app) as client:
        # 同源（Host: testserver -> Origin: http://testserver）允许
        with ws_session(client, "/ws/terminal", headers={"Origin": "http://testserver"}) as ws:
            assert ws.receive_json()["type"] == "snapshot"

        # 显式放行的来源允许
        with ws_session(client, "/ws/terminal", headers={"Origin": "http://trusted.example"}) as ws:
            assert ws.receive_json()["type"] == "snapshot"

        # 其他来源拒绝
        with ws_session(client, "/ws/terminal", headers={"Origin": "http://evil.example"}) as ws:
            with pytest.raises(WebSocketDisconnect) as info:
                ws.receive_json()
            assert info.value.code == 4403
