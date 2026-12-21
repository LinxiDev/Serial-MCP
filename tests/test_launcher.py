from __future__ import annotations

import json
import os

import launch


def _write_project_config(tmp_path, payload, filename="opencode.json") -> str:
    project_dir = tmp_path / "project"
    app_dir = project_dir / "串口MCP"
    app_dir.mkdir(parents=True)
    (project_dir / filename).write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    return str(app_dir / "launch.py")


def test_load_key_from_project_opencode_json(monkeypatch, tmp_path):
    fake_file = _write_project_config(
        tmp_path,
        {
            "mcp": {
                "servers": {
                    "SerialMCP": {
                        "type": "remote",
                        "url": "http://127.0.0.1:8765/mcp",
                        "oauth": False,
                        "headers": {"X-API-Key": "  test-key-123  "},
                    }
                }
            }
        },
    )
    monkeypatch.setattr(launch, "__file__", fake_file)
    assert launch._load_key_from_project_config() == "test-key-123"


def test_load_key_from_local_command_args(monkeypatch, tmp_path):
    fake_file = _write_project_config(
        tmp_path / "args_separate",
        {
            "mcp": {
                "servers": {
                    "SerialMCP": {
                        "type": "local",
                        "command": [
                            "uv",
                            "run",
                            "--directory",
                            "<project>",
                            "serial-mcp",
                            "--stdio",
                            "--api-key",
                            "command-key-123",
                        ],
                    }
                }
            }
        },
    )
    monkeypatch.setattr(launch, "__file__", fake_file)
    assert launch._load_key_from_project_config() == "command-key-123"

    fake_file_eq = _write_project_config(
        tmp_path / "args_equals",
        {
            "mcp": {
                "servers": {
                    "SerialMCP": {
                        "type": "local",
                        "command": ["serial-mcp", "--stdio", "--api-key=command-eq-456"],
                    }
                }
            }
        },
    )
    monkeypatch.setattr(launch, "__file__", fake_file_eq)
    assert launch._load_key_from_project_config() == "command-eq-456"


def test_load_key_from_local_environment_entry(monkeypatch, tmp_path):
    fake_file = _write_project_config(
        tmp_path,
        {
            "mcp": {
                "servers": {
                    "SerialMCP": {
                        "type": "local",
                        "command": ["python", "-m", "serial_mcp", "--stdio"],
                        "environment": {"SERIAL_MCP_API_KEY": "local-env-key-456"},
                    }
                }
            }
        },
    )
    monkeypatch.setattr(launch, "__file__", fake_file)
    assert launch._load_key_from_project_config() == "local-env-key-456"


def test_load_jsonc_config_with_comments_and_trailing_commas(monkeypatch, tmp_path):
    jsonc = (
        "{\n"
        "  // 项目级 SerialMCP 配置\n"
        "  \"mcp\": {\n"
        "    \"servers\": {\n"
        "      \"SerialMCP\": {\n"
        "        \"type\": \"local\", // 本地 stdio\n"
        "        \"environment\": {\n"
        "          \"SERIAL_MCP_API_KEY\": \"jsonc-key-789\",\n"
        "          \"SERIAL_MCP_HOST\": \"127.0.0.1\",\n"
        "          \"NOTE\": \"// 不是注释 /* 也不是 */\",\n"
        "        },\n"
        "      },\n"
        "    },\n"
        "  },\n"
        "}\n"
    )
    project_dir = tmp_path / "jsonc_project"
    app_dir = project_dir / "串口MCP"
    app_dir.mkdir(parents=True)
    (project_dir / "opencode.jsonc").write_text(jsonc, encoding="utf-8")
    monkeypatch.setattr(launch, "__file__", str(app_dir / "launch.py"))
    assert launch._load_key_from_project_config() == "jsonc-key-789"
    assert launch._load_entry()["environment"]["NOTE"] == "// 不是注释 /* 也不是 */"


def test_jsonc_takes_precedence_over_legacy_json(monkeypatch, tmp_path):
    fake_file = _write_project_config(
        tmp_path,
        {"mcp": {"servers": {"SerialMCP": {"environment": {"SERIAL_MCP_API_KEY": "legacy-key"}}}}},
        filename="opencode.json",
    )
    (tmp_path / "project" / "opencode.jsonc").write_text(
        json.dumps({"mcp": {"servers": {"SerialMCP": {"environment": {"SERIAL_MCP_API_KEY": "jsonc-key"}}}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(launch, "__file__", fake_file)
    assert launch._load_key_from_project_config() == "jsonc-key"


def test_load_key_ignores_missing_placeholder_or_invalid(monkeypatch, tmp_path):
    monkeypatch.setattr(launch, "__file__", str(tmp_path / "x" / "launch.py"))
    assert launch._load_key_from_project_config() == ""

    payload = {"mcp": {"servers": {"SerialMCP": {"headers": {"X-API-Key": "{env:MY_KEY}"}}}}}
    fake_file = _write_project_config(tmp_path / "env_case", payload)
    monkeypatch.setattr(launch, "__file__", fake_file)
    assert launch._load_key_from_project_config() == ""

    payload = {"mcp": {"servers": {"SerialMCP": {"headers": {"X-API-Key": ""}}}}}
    fake_file = _write_project_config(tmp_path / "empty_case", payload)
    monkeypatch.setattr(launch, "__file__", fake_file)
    assert launch._load_key_from_project_config() == ""

    project_dir = tmp_path / "broken_case" / "project"
    (project_dir / "串口MCP").mkdir(parents=True)
    (project_dir / "opencode.json").write_text("{not-json", encoding="utf-8")
    monkeypatch.setattr(launch, "__file__", str(project_dir / "串口MCP" / "launch.py"))
    assert launch._load_key_from_project_config() == ""


def test_run_injects_key_unless_explicit(monkeypatch, tmp_path):
    fake_file = _write_project_config(
        tmp_path,
        {"mcp": {"servers": {"SerialMCP": {"headers": {"X-API-Key": "project-key"}}}}},
    )
    monkeypatch.setattr(launch, "__file__", fake_file)
    monkeypatch.delenv("SERIAL_MCP_API_KEY", raising=False)

    captured: list[list[str]] = []
    monkeypatch.setattr(launch, "main", lambda args: captured.append(list(args)) or 0)

    assert launch.run(["--host", "127.0.0.1"]) == 0
    assert captured[-1] == ["--host", "127.0.0.1"]
    assert os.environ["SERIAL_MCP_API_KEY"] == "project-key"

    monkeypatch.delenv("SERIAL_MCP_API_KEY", raising=False)
    assert launch.run(["--api-key", "explicit-key"]) == 0
    assert "SERIAL_MCP_API_KEY" not in os.environ

    monkeypatch.setenv("SERIAL_MCP_API_KEY", "env-key")
    assert launch.run(["--open"]) == 0
    assert os.environ["SERIAL_MCP_API_KEY"] == "env-key"


def test_run_loads_runtime_env_from_project_config(monkeypatch, tmp_path):
    fake_file = _write_project_config(
        tmp_path,
        {
            "mcp": {
                "servers": {
                    "SerialMCP": {
                        "environment": {
                            "SERIAL_MCP_HOST": "0.0.0.0",
                            "SERIAL_MCP_PORT": "8765",
                            "SERIAL_MCP_LOG_FILE": r"C:\temp\serial.log",
                            "SERIAL_MCP_LOG_LEVEL": "warning",
                            "SERIAL_MCP_API_KEY": "{env:NOT_RESOLVED}",
                        }
                    }
                }
            }
        },
    )
    monkeypatch.setattr(launch, "__file__", fake_file)
    for name in (
        "SERIAL_MCP_HOST",
        "SERIAL_MCP_PORT",
        "SERIAL_MCP_LOG_FILE",
        "SERIAL_MCP_LOG_LEVEL",
        "SERIAL_MCP_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SERIAL_MCP_PORT", "9999")

    captured: list[list[str]] = []
    monkeypatch.setattr(launch, "main", lambda args: captured.append(list(args)) or 0)

    assert launch.run(["--open"]) == 0
    assert captured[-1] == ["--open"]
    assert os.environ["SERIAL_MCP_HOST"] == "0.0.0.0"
    assert os.environ["SERIAL_MCP_PORT"] == "9999"  # 显式环境变量优先
    assert os.environ["SERIAL_MCP_LOG_FILE"] == r"C:\temp\serial.log"
    assert os.environ["SERIAL_MCP_LOG_LEVEL"] == "warning"
    assert "SERIAL_MCP_API_KEY" not in os.environ  # 占位符不直接注入
