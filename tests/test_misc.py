from __future__ import annotations

import ipaddress
import json

import pytest

from serial_mcp import network
from serial_mcp.config import Settings
from serial_mcp.event_log import SerialLogWriter


def test_build_access_urls_for_all_interfaces(monkeypatch):
    monkeypatch.setattr(
        network,
        "get_local_ipv4_addresses",
        lambda: ["192.168.1.20", "10.0.0.5", "192.168.1.20"],
    )
    urls = network.build_access_urls("0.0.0.0", 8765)
    assert urls["local"] == "http://127.0.0.1:8765"
    assert urls["lan"] == ["http://192.168.1.20:8765", "http://10.0.0.5:8765"]
    assert urls["all"] == [
        "http://127.0.0.1:8765",
        "http://192.168.1.20:8765",
        "http://10.0.0.5:8765",
    ]


def test_build_access_urls_variants(monkeypatch):
    monkeypatch.setattr(network, "get_local_ipv4_addresses", lambda: ["172.16.0.8"])
    loopback = network.build_access_urls("127.0.0.1", 9000)
    assert loopback == {"local": "http://127.0.0.1:9000", "lan": [], "all": ["http://127.0.0.1:9000"]}

    v6_loopback = network.build_access_urls("::1", 9000)
    assert v6_loopback["local"] == "http://[::1]:9000"
    assert v6_loopback["lan"] == []

    specific = network.build_access_urls("192.168.5.9", 8765)
    assert specific["local"] == "http://192.168.5.9:8765"
    assert specific["lan"] == ["http://192.168.5.9:8765"]
    assert specific["all"] == ["http://192.168.5.9:8765"]

    hostname = network.build_access_urls("my-pc.local", 8765)
    assert hostname["lan"] == ["http://my-pc.local:8765"]
    assert hostname["all"] == ["http://my-pc.local:8765"]

    zero = network.build_access_urls("0.0.0.0", 8765)
    assert zero["lan"] == ["http://172.16.0.8:8765"]


def test_local_ipv4_addresses_are_usable():
    addresses = network.get_local_ipv4_addresses()
    assert isinstance(addresses, list)
    assert len(addresses) == len(set(addresses))
    for address in addresses:
        ip = ipaddress.IPv4Address(address)
        assert not ip.is_loopback
        assert not ip.is_unspecified
        assert not ip.is_link_local


def test_settings_validation_and_normalization():
    default = Settings()
    assert default.host == "0.0.0.0"
    assert default.port == 8765
    assert default.api_key is None
    assert default.file_dir is None
    assert default.tftp_enabled is True
    assert default.tftp_port is None

    normalized = Settings(
        host=" 0.0.0.0 ",
        port=9000,
        api_key="  secret  ",
        cors_origins=("http://a.example/", " http://b.example ", ""),
    )
    assert normalized.host == "0.0.0.0"
    assert normalized.api_key == "secret"
    assert normalized.cors_origins == ("http://a.example", "http://b.example")

    assert Settings(api_key="   ").api_key is None

    with pytest.raises(ValueError):
        Settings(host="  ")
    with pytest.raises(ValueError):
        Settings(port=0)
    with pytest.raises(ValueError):
        Settings(port=65536)
    assert Settings(log_file="  ").log_file is None
    assert Settings(log_file=" logs/serial.log ").log_file == "logs/serial.log"
    assert Settings(file_dir="  ").file_dir is None
    assert Settings(file_dir=" fw ").file_dir == "fw"
    assert Settings(tftp_port=0).tftp_port == 0
    assert Settings(tftp_port="").tftp_port is None
    with pytest.raises(ValueError):
        Settings(tftp_port=-1)
    with pytest.raises(ValueError):
        Settings(tftp_port=65536)


def test_log_writer_writes_jsonl_and_rotates(tmp_path):
    path = tmp_path / "logs" / "serial.log"
    writer = SerialLogWriter(path, max_bytes=2048, backups=4)
    for index in range(30):
        writer(
            {
                "type": "data",
                "ts": 1766000000.0 + index,
                "port": "COM5",
                "direction": "tx" if index % 2 else "rx",
                "source": "web" if index % 2 else None,
                "size": 4,
                "hex": "41 54 0D 0A",
                "text": "AT\r\n",
            }
        )
    writer({"type": "status", "status": {"connected": True}})  # 非数据事件不写入
    assert writer.flush(timeout=3.0) is True
    writer.close()
    writer.close()  # 幂等

    files = sorted(p.name for p in path.parent.iterdir())
    assert "serial.log" in files
    assert "serial.log.1" in files
    assert "serial.log.5" not in files

    total_lines = 0
    records = []
    for name in files:
        for line in (path.parent / name).read_text(encoding="utf-8").splitlines():
            total_lines += 1
            records.append(json.loads(line))
    assert total_lines == 30
    assert len(records) == 30
    assert {r["port"] for r in records} == {"COM5"}
    assert {r["direction"] for r in records} == {"rx", "tx"}
    assert any(r["source"] == "web" for r in records)
    assert any(r["source"] is None for r in records)
    assert records[0]["timestamp"]
    assert records[0]["hex"] == "41 54 0D 0A"

    # backups=0 时超限只保留当前文件
    truncate_path = tmp_path / "single" / "serial.log"
    writer2 = SerialLogWriter(truncate_path, max_bytes=1024, backups=0)
    for index in range(30):
        writer2(
            {
                "type": "data",
                "ts": 1766000000.0 + index,
                "port": "COM5",
                "direction": "tx",
                "source": "sequence",
                "size": 2,
                "hex": "4F 4B",
                "text": "OK",
            }
        )
    writer2.close()
    assert sorted(p.name for p in truncate_path.parent.iterdir()) == ["serial.log"]
    assert truncate_path.read_text(encoding="utf-8").strip()
