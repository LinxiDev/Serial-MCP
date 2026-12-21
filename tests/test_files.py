from __future__ import annotations

import io
import json
import socket
import time

import pytest
from fastapi.testclient import TestClient

from serial_mcp.config import Settings
from serial_mcp.core import SerialManager
from serial_mcp.files import (
    DEFAULT_UPLOAD_EXTENSIONS,
    FileStore,
    FileStoreError,
    TftpServer,
    default_download_dir,
    derive_transfer_method,
    normalize_client_ip,
)
from serial_mcp.web import create_app

from .fakes import FakeSerialFactory, wait_for


def _make_app(tmp_path, *, api_key=None, tftp_enabled=False, tftp_port=None):
    factory = FakeSerialFactory()
    manager = SerialManager(serial_factory=factory, port_lister=lambda: [])
    settings = Settings(
        host="127.0.0.1",
        port=8765,
        api_key=api_key,
        file_dir=str(tmp_path / "fw"),
        tftp_enabled=tftp_enabled,
        tftp_port=tftp_port,
    )
    app = create_app(settings, manager=manager)
    return app, manager, factory


def _tftp_rrq(filename: str, options: dict[str, str] | None = None) -> bytes:
    payload = filename.encode("utf-8") + b"\x00octet\x00"
    if options:
        for key, value in options.items():
            payload += key.encode("ascii") + b"\x00" + str(value).encode("ascii") + b"\x00"
    return b"\x00\x01" + payload


def _recv_packet(sock: socket.socket) -> tuple[int, bytes, int, bytes]:
    data, _addr = sock.recvfrom(70000)
    opcode = int.from_bytes(data[:2], "big")
    block = int.from_bytes(data[2:4], "big") if len(data) >= 4 else 0
    return opcode, data[:2], block, data[4:] if len(data) >= 4 else data[2:]


def test_file_store_upload_list_delete_and_directory(tmp_path):
    assert default_download_dir().name.lower() == "downloads"
    store = FileStore(
        tmp_path / "start",
        default_directory=tmp_path / "default",
        host="127.0.0.1",
        port=8765,
    )
    payload = store.list_files()
    assert payload["count"] == 0
    assert payload["directory"] == str((tmp_path / "start").resolve())
    assert payload["default_directory"] == str((tmp_path / "default").resolve())
    assert payload["http_bases"] == ["http://127.0.0.1:8765/api/files/download"]
    assert payload["tftp"]["running"] is False
    assert payload["tftp_bases"] == []

    events = []
    store.add_listener(events.append)
    saved = store.save_upload("../evil/fw.bin", io.BytesIO(b"\x01\x02firmware"))
    assert saved["name"] == "fw.bin"
    assert saved["size"] == 10
    assert (tmp_path / "start" / "fw.bin").read_bytes() == b"\x01\x02firmware"
    assert any(e.get("type") == "file_transfer" and e["transfer"]["status"] == "completed" for e in events)
    assert any(e.get("type") == "files_changed" for e in events)
    assert store.list_files()["transfers"]
    info = store.file_info("fw.bin")
    assert info["http_urls"] == ["http://127.0.0.1:8765/api/files/download/fw.bin"]
    listed = store.list_files()
    assert listed["count"] == 1 and listed["files"][0]["name"] == "fw.bin"
    assert store.resolve_file("fw.bin").name == "fw.bin"

    for bad in ("", ".", "..", "a/b.bin", "a\\b.bin"):
        with pytest.raises(FileStoreError):
            store.resolve_file(bad)
    with pytest.raises(FileStoreError):
        store.resolve_file("missing.bin")

    custom = tmp_path / "custom"
    config = store.set_directory(custom)
    assert config["directory"] == str(custom.resolve())
    assert custom.is_dir()
    with pytest.raises(FileStoreError):
        store.set_directory(str(tmp_path / "start" / "fw.bin"))
    reset = store.set_directory(None)
    assert reset["directory"] == str((tmp_path / "default").resolve())
    assert (tmp_path / "default").is_dir()

    store.set_directory(tmp_path / "start")
    deleted = store.delete_file("fw.bin")
    assert deleted == {"ok": True, "deleted": "fw.bin"}
    assert store.list_files()["count"] == 0


def test_http_file_upload_list_download_delete_config_and_auth(tmp_path):
    app, _, _ = _make_app(tmp_path)
    with TestClient(app) as client:
        listed = client.get("/api/files")
        assert listed.status_code == 200
        body = listed.json()
        assert body["count"] == 0
        assert body["tftp"]["enabled"] is False
        assert "http_bases" in body and "tftp_bases" in body
        info = client.get("/api/info").json()
        assert info["endpoints"]["files"] == "/api/files"
        assert info["files"]["directory"] == body["directory"]

        uploaded = client.post(
            "/api/files/upload",
            files={"file": ("firmware.bin", b"FIRMWARE-DATA", "application/octet-stream")},
        )
        assert uploaded.status_code == 200, uploaded.text
        up = uploaded.json()
        assert up["ok"] is True and up["file"]["name"] == "firmware.bin"
        assert up["file"]["size"] == 13

        listed = client.get("/api/files").json()
        assert listed["count"] == 1
        assert listed["files"][0]["name"] == "firmware.bin"
        assert listed["upload_extensions"] == listed["default_upload_extensions"]
        assert "bin" in listed["upload_extensions"] and ".bin" in listed["upload_accept"]

        rejected = client.post(
            "/api/files/upload",
            files={"file": ("notes.txt", b"NOT-FIRMWARE", "text/plain")},
        )
        assert rejected.status_code == 400
        assert "不允许上传该文件类型" in rejected.json()["error"]
        assert client.get("/api/files").json()["count"] == 1
        filtered = client.post("/api/files/config", json={"upload_extensions": ".bin, .hex"})
        assert filtered.status_code == 200
        assert filtered.json()["upload_extensions"] == ["bin", "hex"]
        assert filtered.json()["directory"] == body["directory"]
        rejected_img = client.post(
            "/api/files/upload",
            files={"file": ("image.img", b"IMG", "application/octet-stream")},
        )
        assert rejected_img.status_code == 400
        allow_all = client.post("/api/files/config", json={"upload_extensions": "*"})
        assert allow_all.status_code == 200 and allow_all.json()["upload_extensions"] == ["*"]
        allowed_txt = client.post(
            "/api/files/upload",
            files={"file": ("notes.txt", b"TEXT", "text/plain")},
        )
        assert allowed_txt.status_code == 200
        assert client.delete("/api/files/notes.txt").status_code == 200
        reset_filter = client.post("/api/files/config", json={"upload_extensions": ""})
        assert reset_filter.status_code == 200
        assert reset_filter.json()["upload_extensions"] == list(DEFAULT_UPLOAD_EXTENSIONS)
        assert reset_filter.json()["directory"] == body["directory"]

        upload_transfers = [
            t for t in listed["transfers"] if t["direction"] == "upload" and t["status"] == "completed"
        ]
        assert upload_transfers
        assert upload_transfers[-1]["method"] == "http"
        assert upload_transfers[-1]["client_ip"] == "testclient"
        entry = client.get("/api/files/info/firmware.bin").json()
        assert entry["http_urls"][0].endswith("/api/files/download/firmware.bin")
        assert entry["tftp_urls"] == []

        downloaded = client.get("/api/files/download/firmware.bin")
        assert downloaded.status_code == 200
        assert downloaded.content == b"FIRMWARE-DATA"
        assert downloaded.headers["content-type"].startswith("application/octet-stream")
        transfers = client.get("/api/files").json()["transfers"]
        http_downloads = [
            t for t in transfers if t["direction"] == "download" and t["status"] == "completed" and t["method"] == "http"
        ]
        assert http_downloads
        assert http_downloads[-1]["client_ip"] == "testclient"

        written = client.post(
            "/api/files/write",
            json={"filename": "json.bin", "data": "QUJD", "format": "base64"},
        )
        assert written.status_code == 200 and written.json()["file"]["size"] == 3
        write_transfers = client.get("/api/files").json()["transfers"]
        rest_written = next(
            t for t in write_transfers
            if t["filename"] == "json.bin" and t["direction"] == "upload"
        )
        assert rest_written["method"] == "rest" and rest_written["client_ip"] == "testclient"
        read_back = client.get("/api/files/read/json.bin").json()
        assert read_back["content_base64"] == "QUJD"
        rest_read = next(
            t for t in client.get("/api/files").json()["transfers"]
            if t["filename"] == "json.bin" and t["direction"] == "download"
        )
        assert rest_read["method"] == "rest" and rest_read["client_ip"] == "testclient"
        assert client.delete("/api/files/json.bin").status_code == 200

        custom = tmp_path / "other"
        switched = client.post("/api/files/config", json={"directory": str(custom)})
        assert switched.status_code == 200
        assert switched.json()["directory"] == str(custom.resolve())
        assert switched.json()["count"] == 0
        uploaded_elsewhere = client.post(
            "/api/files/upload",
            files={"file": ("fw2.bin", b"SECOND", "application/octet-stream")},
        )
        assert uploaded_elsewhere.status_code == 200
        assert (custom / "fw2.bin").read_bytes() == b"SECOND"

        deleted = client.delete("/api/files/fw2.bin")
        assert deleted.status_code == 200 and deleted.json()["deleted"] == "fw2.bin"
        assert client.delete("/api/files/fw2.bin").status_code == 404
        assert client.get("/api/files/download/fw2.bin").status_code == 404

        original = client.post("/api/files/config", json={"directory": ""}).json()
        assert original["directory"] == original["default_directory"]

    secured, _, _ = _make_app(tmp_path, api_key="file-key")
    with TestClient(secured) as client:
        assert client.get("/api/files").status_code == 401
        assert client.post(
            "/api/files/upload",
            files={"file": ("x.bin", b"x", "application/octet-stream")},
        ).status_code == 401
        headers = {"X-API-Key": "file-key"}
        assert client.get("/api/files", headers=headers).status_code == 200
        uploaded = client.post(
            "/api/files/upload",
            headers=headers,
            files={"file": ("secure.bin", b"OK", "application/octet-stream")},
        )
        assert uploaded.status_code == 200
        assert client.get("/api/files/download/secure.bin", headers=headers).content == b"OK"


def test_tftp_server_read_only_download_and_options(tmp_path):
    store = FileStore(tmp_path, host="127.0.0.1", port=8765)
    data = (b"0123456789ABCDEF" * 60)  # 960 bytes
    store.save_upload("fw.bin", io.BytesIO(data))
    server = TftpServer(store, host="127.0.0.1", port=0, enabled=True)
    server.start()
    try:
        status = server.status()
        assert status["running"] is True and status["port"] > 0
        port = status["port"]
        store.set_tftp_status_provider(server.status)
        store_payload = store.list_files()
        assert store_payload["tftp"]["running"] is True
        assert store_payload["tftp_bases"] == [f"tftp://127.0.0.1:{port}"]

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(3.0)
            # 默认 512 字节分块
            client.sendto(_tftp_rrq("fw.bin"), ("127.0.0.1", port))
            raw, transfer_addr = client.recvfrom(70000)
            assert int.from_bytes(raw[:2], "big") == 3 and int.from_bytes(raw[2:4], "big") == 1
            assert raw[4:] == data[:512]
            client.sendto(b"\x00\x04\x00\x01", transfer_addr)
            raw, transfer_addr2 = client.recvfrom(70000)
            assert transfer_addr2 == transfer_addr
            assert int.from_bytes(raw[:2], "big") == 3 and int.from_bytes(raw[2:4], "big") == 2
            assert raw[4:] == data[512:]
            client.sendto(b"\x00\x04\x00\x02", transfer_addr)
        wait_for(
            lambda: any(
                t["source"] == "tftp" and t["status"] == "completed"
                for t in store.transfers_snapshot()
            )
        )
        tftp_transfers = [t for t in store.transfers_snapshot() if t["source"] == "tftp"]
        assert tftp_transfers and tftp_transfers[0]["status"] == "completed"
        assert tftp_transfers[0]["bytes_done"] == len(data)
        assert tftp_transfers[0]["method"] == "tftp"
        assert tftp_transfers[0]["client_ip"] == "127.0.0.1"

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(3.0)
            # OACK：协商 blksize / tsize
            client.sendto(
                _tftp_rrq("fw.bin", {"blksize": "1024", "tsize": "0"}),
                ("127.0.0.1", port),
            )
            raw, transfer_addr = client.recvfrom(70000)
            assert int.from_bytes(raw[:2], "big") == 6
            oack = raw[2:].split(b"\x00")
            assert b"blksize" in oack and b"1024" in oack and b"tsize" in oack and b"960" in oack
            client.sendto(b"\x00\x04\x00\x00", transfer_addr)
            raw, transfer_addr = client.recvfrom(70000)
            assert int.from_bytes(raw[:2], "big") == 3 and int.from_bytes(raw[2:4], "big") == 1
            assert raw[4:] == data
            client.sendto(b"\x00\x04\x00\x01", transfer_addr)

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(3.0)
            client.sendto(_tftp_rrq("missing.bin"), ("127.0.0.1", port))
            raw, _addr = client.recvfrom(2048)
            assert int.from_bytes(raw[:2], "big") == 5
            assert int.from_bytes(raw[2:4], "big") == 1

            wrq = b"\x00\x02new.bin\x00octet\x00"
            client.sendto(wrq, ("127.0.0.1", port))
            raw, _addr = client.recvfrom(2048)
            assert int.from_bytes(raw[:2], "big") == 5
            assert int.from_bytes(raw[2:4], "big") == 2
            assert not (tmp_path / "new.bin").exists()
    finally:
        server.stop()
    assert server.status()["running"] is False


def test_app_tftp_lifespan_and_mcp_file_tools(tmp_path):
    app, _, _ = _make_app(tmp_path, tftp_enabled=True, tftp_port=0)
    with TestClient(app) as client:
        payload = client.get("/api/files").json()
        tftp = payload["tftp"]
        assert tftp["running"] is True and tftp["port"] > 0
        assert payload["tftp_bases"][0].startswith("tftp://127.0.0.1:")
        assert app.state.tftp.status()["running"] is True

        # MCP HTTP 工具列表与文件工具调用
        headers = {"Accept": "application/json, text/event-stream"}
        listed = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers=headers,
        )
        names = [tool["name"] for tool in listed.json()["result"]["tools"]]
        assert {
            "files_list",
            "files_info",
            "files_delete",
            "files_set_directory",
            "files_upload",
            "files_download",
        } <= set(names)

        uploaded = client.post(
            "/api/files/upload",
            files={"file": ("mcp.bin", b"MCPFILE", "application/octet-stream")},
        )
        assert uploaded.status_code == 200
        headers_json = {**headers, "Content-Type": "application/json"}

        def call(name, arguments=None):
            response = client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments or {}},
                },
                headers=headers_json,
            )
            assert response.status_code == 200, response.text
            result = response.json()["result"]
            assert result["isError"] is False, result
            return json.loads(result["content"][0]["text"])

        listed_files = call("files_list")
        assert listed_files["count"] == 1
        assert listed_files["files"][0]["name"] == "mcp.bin"
        file_info = call("files_info", {"filename": "mcp.bin"})
        assert file_info["tftp_urls"][0].endswith("/mcp.bin")
        uploaded_b64 = call(
            "files_upload",
            {"filename": "b64.bin", "data": "AAECAwQ=", "format": "base64"},
        )
        assert uploaded_b64["file"]["name"] == "b64.bin" and uploaded_b64["file"]["size"] == 5
        mcp_upload = next(
            t for t in client.get("/api/files").json()["transfers"]
            if t["filename"] == "b64.bin" and t["direction"] == "upload"
        )
        assert mcp_upload["method"] == "mcp"
        assert mcp_upload["client_ip"] == "testclient"
        assert mcp_upload["source"] == "mcp-http"
        read_back = call("files_download", {"filename": "b64.bin"})
        assert read_back["content_base64"] == "AAECAwQ="
        mcp_download = next(
            t for t in client.get("/api/files").json()["transfers"]
            if t["filename"] == "b64.bin" and t["direction"] == "download"
        )
        assert mcp_download["method"] == "mcp"
        assert mcp_download["client_ip"] == "testclient"
        assert mcp_download["source"] == "mcp-http"
        filtered = call("files_set_upload_filter", {"extensions": "bin, hex"})
        assert filtered["upload_extensions"] == ["bin", "hex"]
        assert filtered["default_upload_extensions"] == list(DEFAULT_UPLOAD_EXTENSIONS)
        reset_filter = call("files_set_upload_filter", {"extensions": ""})
        assert reset_filter["upload_extensions"] == list(DEFAULT_UPLOAD_EXTENSIONS)
        deleted = call("files_delete", {"filename": "mcp.bin"})
        assert deleted["deleted"] == "mcp.bin"
        assert call("files_delete", {"filename": "b64.bin"})["deleted"] == "b64.bin"
        assert call("files_list")["count"] == 0
        custom = tmp_path / "mcp-custom"
        switched = call("files_set_directory", {"directory": str(custom)})
        assert switched["directory"] == str(custom.resolve())
        assert call("files_list")["count"] == 0
    assert app.state.tftp.status()["running"] is False


def test_upload_extension_filter_defaults_changes_and_validation(tmp_path):
    store = FileStore(tmp_path / "fw")
    config = store.config_payload()
    assert config["upload_extensions"] == list(DEFAULT_UPLOAD_EXTENSIONS)
    assert config["default_upload_extensions"] == list(DEFAULT_UPLOAD_EXTENSIONS)
    assert config["upload_extensions_text"].startswith(".bin, .hex")
    assert "tar.gz" not in config["upload_extensions"] and "tgz" in config["upload_extensions"]

    with pytest.raises(FileStoreError) as rejected:
        store.save_upload("notes.txt", io.BytesIO(b"no"))
    assert rejected.value.status_code == 400
    assert "不允许上传该文件类型" in rejected.value.message
    assert not (tmp_path / "fw" / "notes.txt").exists()
    with pytest.raises(FileStoreError):
        store.upload_file("document.docx", "data", source="mcp")
    assert not (tmp_path / "fw" / "document.docx").exists()

    changed = store.set_upload_extensions(".BIN, .Hex; tar.gz")
    assert changed["upload_extensions"] == ["bin", "hex", "tar.gz"]
    assert changed["upload_extensions_text"] == ".bin, .hex, .tar.gz"
    assert changed["upload_accept"] == ".bin,.hex,.tar.gz"
    assert store.save_upload("FIRMWARE.BIN", io.BytesIO(b"fw"))["name"] == "FIRMWARE.BIN"
    assert store.save_upload("bundle.tar.gz", io.BytesIO(b"gz"))["name"] == "bundle.tar.gz"
    with pytest.raises(FileStoreError):
        store.save_upload("image.img", io.BytesIO(b"img"))

    wildcard = store.set_upload_extensions("*")
    assert wildcard["upload_extensions"] == ["*"]
    assert wildcard["upload_extensions_text"] == "*"
    assert wildcard["upload_accept"] == ""
    assert store.save_upload("anything.txt", io.BytesIO(b"text"))["name"] == "anything.txt"

    with pytest.raises(FileStoreError):
        store.set_upload_extensions("../exe")
    with pytest.raises(FileStoreError):
        store.set_upload_extensions("bin, bad/ext")

    # 显式空列表表示不允许任何类型（可由 UI 删除最后一个标签得到）；空字符串 / None 恢复默认
    none_allowed = store.set_upload_extensions([])
    assert none_allowed["upload_extensions"] == []
    assert none_allowed["upload_extensions_text"] == ""
    assert none_allowed["upload_accept"] == ""
    with pytest.raises(FileStoreError):
        store.save_upload("fw.bin", io.BytesIO(b"fw"))
    reset = store.set_upload_extensions("")
    assert reset["upload_extensions"] == list(DEFAULT_UPLOAD_EXTENSIONS)
    reset_none = store.set_upload_extensions(None)
    assert reset_none["upload_extensions"] == list(DEFAULT_UPLOAD_EXTENSIONS)


def test_transfer_records_include_client_ip_and_method(tmp_path):
    assert normalize_client_ip("::ffff:192.168.1.50") == "192.168.1.50"
    assert normalize_client_ip("") == ""
    assert derive_transfer_method("web") == "http"
    assert derive_transfer_method("http") == "http"
    assert derive_transfer_method("tftp") == "tftp"
    assert derive_transfer_method("rest") == "rest"
    assert derive_transfer_method("mcp-http") == "mcp"
    assert derive_transfer_method("mcp-stdio") == "mcp"

    store = FileStore(tmp_path)
    events = []
    store.add_listener(events.append)
    store.start_transfer(
        "upload",
        "fw.bin",
        100,
        source="web",
        transfer_id="tid-1",
        client_ip="192.168.1.23",
    )
    store.report_transfer(
        {
            "id": "tid-1",
            "direction": "upload",
            "filename": "fw.bin",
            "bytes_done": 40,
            "bytes_total": 100,
            "source": "web",
            "client_ip": "6.6.6.6",
        },
        client_ip="192.168.1.99",
    )
    record = next(t for t in store.transfers_snapshot() if t["id"] == "tid-1")
    assert record["client_ip"] == "192.168.1.23"
    assert record["method"] == "http"
    assert record["bytes_done"] == 40

    # WebSocket 先上报、HTTP 后到达的场景：先用 WS IP，随后以实际 HTTP 请求 IP 为准
    store.report_transfer(
        {
            "id": "tid-2",
            "direction": "download",
            "filename": "b.bin",
            "bytes_done": 1,
            "bytes_total": 2,
            "source": "web",
        },
        client_ip="10.0.0.8",
    )
    reported = next(t for t in store.transfers_snapshot() if t["id"] == "tid-2")
    assert reported["client_ip"] == "10.0.0.8" and reported["method"] == "http"
    store.start_transfer(
        "download",
        "b.bin",
        2,
        source="web",
        transfer_id="tid-2",
        client_ip="10.0.0.9",
    )
    updated = next(t for t in store.transfers_snapshot() if t["id"] == "tid-2")
    assert updated["client_ip"] == "10.0.0.9" and updated["method"] == "http"

    # stdio MCP 直连（无 HTTP 请求）标记为本机
    store.upload_file("local.bin", "OK", source="mcp-stdio")
    local = next(
        t for t in store.transfers_snapshot()
        if t["filename"] == "local.bin" and t["direction"] == "upload"
    )
    assert local["client_ip"] == "local" and local["method"] == "mcp"
    assert any(
        e.get("type") == "file_transfer" and e["transfer"]["id"] == "tid-1"
        for e in events
    )


def test_tftp_reuses_http_port_number_by_default(tmp_path):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    factory = FakeSerialFactory()
    manager = SerialManager(serial_factory=factory, port_lister=lambda: [])
    settings = Settings(
        host="127.0.0.1",
        port=port,
        file_dir=str(tmp_path / "fw-shared"),
        tftp_enabled=True,
        tftp_port=None,
    )
    app = create_app(settings, manager=manager)
    with TestClient(app) as client:
        payload = client.get("/api/files").json()
        assert payload["tftp"]["running"] is True
        assert payload["tftp"]["port"] == port
        assert payload["tftp_bases"] == [f"tftp://127.0.0.1:{port}"]

    # 显式指定端口时使用指定值（兼容要求标准 69 端口的客户端）
    explicit = Settings(host="127.0.0.1", port=port, tftp_port=69, tftp_enabled=True)
    assert explicit.tftp_port == 69
