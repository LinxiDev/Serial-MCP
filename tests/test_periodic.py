from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from serial_mcp.config import Settings
from serial_mcp.core import MAX_PERIODIC_INTERVAL_MS, SerialError, SerialManager
from serial_mcp.web import create_app

from .fakes import FakeSerialFactory, wait_for


def _manager():
    factory = FakeSerialFactory()
    manager = SerialManager(
        serial_factory=factory,
        port_lister=lambda: [{"device": "COM3", "description": "Fake UART"}],
    )
    return manager, factory


def test_start_periodic_finite_count_completes_with_periodic_source():
    manager, factory = _manager()
    notifications = []
    manager.add_listener(notifications.append)
    manager.open(port="COM3", baudrate=115200)
    fake = factory.last
    started = manager.start_periodic(
        "AT", line_ending="cr", count=4, period_ms=15, source="periodic"
    )
    assert started["ok"] is True
    assert started["periodic"]["limit"] == 4
    assert started["periodic"]["period_ms"] == 15.0
    wait_for(lambda: manager.periodic_status()["completed"], timeout=3.0)
    status = manager.periodic_status()
    assert status["running"] is False
    assert status["sent"] == 4
    assert status["bytes_written"] == 12
    assert status["cancelled"] is False
    assert status["last_error"] is None
    assert bytes(fake.written) == b"AT\r" * 4
    events = [e for e in manager.history(limit=20) if e["direction"] == "tx"]
    assert len(events) == 4
    assert all(e["source"] == "periodic" for e in events)
    assert manager.status()["periodic"]["sent"] == 4
    assert any(
        e.get("type") == "status" and e["status"]["periodic"]["running"]
        for e in notifications
    )
    assert any(e.get("type") == "periodic" and e["periodic"]["running"] for e in notifications)
    assert any(
        e.get("type") == "status" and e["status"]["periodic"]["completed"]
        for e in notifications
    )
    manager.close()


def test_start_periodic_infinite_runs_until_stopped_and_close_cancels():
    manager, factory = _manager()
    manager.open(port="COM3", baudrate=115200)
    fake = factory.last
    started = manager.start_periodic("X", count=0, period_ms=15)
    assert started["periodic"]["limit"] == 0
    wait_for(lambda: manager.periodic_status()["sent"] >= 3, timeout=3.0)
    assert manager.periodic_status()["running"] is True
    stopped = manager.stop_periodic()
    assert stopped["ok"] is True
    assert stopped["stopping"] is False
    assert stopped["periodic"]["running"] is False
    assert stopped["periodic"]["cancelled"] is True
    count_after_stop = len(fake.written)
    time.sleep(0.06)
    assert len(fake.written) == count_after_stop
    idle = manager.stop_periodic()
    assert idle == {
        "ok": True,
        "stopping": False,
        "periodic": manager.periodic_status(),
    }

    # 断开串口也会自动停止后台周期发送
    manager.start_periodic("Y", count=0, period_ms=10)
    wait_for(lambda: manager.periodic_status()["sent"] >= 1, timeout=2.0)
    manager.close()
    wait_for(lambda: not manager.periodic_status()["running"], timeout=2.0)
    final = manager.periodic_status()
    assert final["cancelled"] is True
    assert final["completed"] is False


def test_start_periodic_validation_and_conflicts():
    manager, _ = _manager()
    with pytest.raises(SerialError) as exc:
        manager.start_periodic("AT")
    assert exc.value.status_code == 409

    manager.open(port="COM3", baudrate=115200)
    for data, line_ending, kwargs in (
        ("", "none", {}),
        ("AT", "none", {"count": -1}),
        ("AT", "none", {"count": 1_000_001}),
        ("AT", "none", {"count": True}),
        ("AT", "none", {"period_ms": 0}),
        ("AT", "none", {"period_ms": None}),
        ("AT", "none", {"period_ms": ""}),
        ("AT", "none", {"period_ms": -5}),
        ("AT", "none", {"period_ms": MAX_PERIODIC_INTERVAL_MS + 1}),
        ("AT", "none", {"period_ms": float("nan")}),
        ("AT", "none", {"period_ms": float("inf")}),
    ):
        with pytest.raises(SerialError) as exc:
            manager.start_periodic(data, line_ending=line_ending, **kwargs)
        assert exc.value.status_code == 400
    assert manager.periodic_status()["running"] is False

    # MCP / REST 请求模型也会拒绝无周期 / 0 周期请求
    assert manager.start_periodic("Z", count=0, period_ms=25)["ok"] is True
    with pytest.raises(SerialError) as exc:
        manager.start_periodic("Q", count=0, period_ms=25)
    assert exc.value.status_code == 409
    with pytest.raises(SerialError) as exc:
        manager.write_cycle([{"data": "A"}], repeat=1, period_ms=0)
    assert exc.value.status_code == 409
    manager.stop_periodic()
    manager.close()


def _build_app(tmp_path):
    factory = FakeSerialFactory()
    manager = SerialManager(
        serial_factory=factory,
        port_lister=lambda: [{"device": "COM3", "description": "Fake UART"}],
    )
    settings = Settings(
        host="127.0.0.1",
        port=8765,
        tftp_enabled=False,
        file_dir=str(tmp_path / "fw"),
    )
    app = create_app(settings, manager=manager)
    return app, manager, factory


def test_rest_and_mcp_periodic_endpoints(tmp_path):
    app, manager, factory = _build_app(tmp_path)
    with TestClient(app) as client:
        assert client.post("/api/serial/open", json={"port": "COM3"}).status_code == 200
        started = client.post(
            "/api/serial/periodic",
            json={"data": "AT", "line_ending": "cr", "count": 0, "period_ms": 10},
        )
        assert started.status_code == 200, started.text
        assert started.json()["periodic"]["running"] is True
        wait_for(lambda: client.get("/api/serial/status").json()["periodic"]["sent"] >= 2)
        current = client.get("/api/serial/status").json()["periodic"]
        assert current["running"] is True and current["limit"] == 0

        stopped = client.post("/api/serial/periodic/stop")
        assert stopped.status_code == 200
        assert stopped.json()["periodic"]["running"] is False
        idle = client.post("/api/serial/periodic/stop").json()
        assert idle["stopping"] is False

        finite = client.post(
            "/api/serial/periodic",
            json={"data": "OK", "count": 2, "period_ms": 10, "source": "rest"},
        )
        assert finite.status_code == 200
        wait_for(lambda: client.get("/api/serial/status").json()["periodic"]["completed"])
        p = client.get("/api/serial/status").json()["periodic"]
        assert p["sent"] == 2 and p["completed"] is True

        invalid = client.post(
            "/api/serial/periodic",
            json={"data": "OK", "count": 1, "period_ms": 0},
        )
        assert invalid.status_code == 422

        # HTTP MCP：工具列表与周期工具调用
        mcp_headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        listed = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={"Accept": "application/json, text/event-stream"},
        )
        names = [tool["name"] for tool in listed.json()["result"]["tools"]]
        assert {"serial_write_periodic", "serial_stop_periodic", "serial_stop_cycle"} <= set(names)

        def call(name, arguments=None):
            response = client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments or {}},
                },
                headers=mcp_headers,
            )
            assert response.status_code == 200, response.text
            result = response.json()["result"]
            assert result["isError"] is False, result
            return json.loads(result["content"][0]["text"])

        result = call(
            "serial_write_periodic",
            {"data": "M", "line_ending": "cr", "count": 0, "period_ms": 10},
        )
        assert result["ok"] is True and result["periodic"]["source"] == "mcp-http"
        wait_for(lambda: call("serial_status")["periodic"]["sent"] >= 2)
        stopped_mcp = call("serial_stop_periodic")
        assert stopped_mcp["ok"] is True
        assert stopped_mcp["periodic"]["running"] is False

        finite_mcp = call(
            "serial_write_periodic",
            {"data": "N", "count": 2, "period_ms": 10},
        )
        assert finite_mcp["ok"] is True
        wait_for(lambda: call("serial_status")["periodic"]["completed"])
        assert call("serial_status")["periodic"]["sent"] == 2
        assert bytes(factory.last.written).count(b"M\r") >= 2
        periodic_tx = [
            e for e in manager.history(limit=200) if e["direction"] == "tx" and e["source"] == "periodic"
        ]
        assert any(e["text"] == "M\r" for e in periodic_tx)
        assert any(e["text"] == "N" for e in periodic_tx)


def test_web_periodic_stops_when_last_websocket_disconnects(tmp_path):
    from contextlib import contextmanager

    @contextmanager
    def ws_session(client, url):
        manager = client.websocket_connect(url)
        ws = manager.__enter__()
        try:
            yield ws
        finally:
            try:
                manager.__exit__(None, None, None)
            except Exception:
                pass

    app, _, _ = _build_app(tmp_path)
    with TestClient(app) as client:
        assert client.post("/api/serial/open", json={"port": "COM3"}).status_code == 200
        with ws_session(client, "/ws/terminal") as ws:
            snapshot = ws.receive_json()
            assert snapshot["type"] == "snapshot"
            started = client.post(
                "/api/serial/periodic",
                json={"data": "W", "count": 0, "period_ms": 15, "source": "web"},
            )
            assert started.status_code == 200
            wait_for(
                lambda: client.get("/api/serial/status").json()["periodic"]["running"]
            )
            # 仍有 WebSocket 连接时任务继续运行
            time.sleep(0.05)
            assert client.get("/api/serial/status").json()["periodic"]["running"] is True
        wait_for(
            lambda: not client.get("/api/serial/status").json()["periodic"]["running"]
        )
        state = client.get("/api/serial/status").json()["periodic"]
        assert state["cancelled"] is True

        # 非 Web 来源（MCP / REST）的任务不随 WebSocket 断开而停止
        with ws_session(client, "/ws/terminal") as ws:
            ws.receive_json()
            started = client.post(
                "/api/serial/periodic",
                json={"data": "R", "count": 0, "period_ms": 30, "source": "rest"},
            )
            assert started.status_code == 200
            wait_for(
                lambda: client.get("/api/serial/status").json()["periodic"]["running"]
            )
        time.sleep(0.1)
        assert client.get("/api/serial/status").json()["periodic"]["running"] is True
        stopped = client.post("/api/serial/periodic/stop")
        assert stopped.status_code == 200
        wait_for(
            lambda: not client.get("/api/serial/status").json()["periodic"]["running"]
        )
