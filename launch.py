"""start.bat 的辅助启动器。

默认从上一级项目的 opencode.jsonc（兼容旧版 opencode.json）中读取 SerialMCP 的访问密钥
（优先 headers.X-API-Key，其次 environment.SERIAL_MCP_API_KEY，再次 command 里的 --api-key 参数），
通过 SERIAL_MCP_API_KEY 传给服务，保证 OpenCode MCP 配置与 Web/REST 鉴权一致。
显式传入 --api-key 或已设置 SERIAL_MCP_API_KEY 时以显式配置为准。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from serial_mcp.cli import main

CONFIG_FILENAMES = ("opencode.jsonc", "opencode.json")


def _strip_jsonc_comments(text: str) -> str:
    """去掉 // 与 /* */ 注释，保留字符串内部内容。"""
    out: list[str] = []
    index = 0
    length = len(text)
    in_string = False
    escaped = False
    while index < length:
        ch = text[index]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            index += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            index += 1
            continue
        if ch == "/" and index + 1 < length and text[index + 1] == "/":
            index += 2
            while index < length and text[index] not in "\r\n":
                index += 1
            continue
        if ch == "/" and index + 1 < length and text[index + 1] == "*":
            index += 2
            while index + 1 < length and not (text[index] == "*" and text[index + 1] == "/"):
                index += 1
            index += 2 if index + 1 < length else 1
            continue
        out.append(ch)
        index += 1
    return "".join(out)


def _strip_trailing_commas(text: str) -> str:
    """去掉对象/数组末尾多余逗号（JSONC 特性），保留字符串内部内容。"""
    out: list[str] = []
    index = 0
    length = len(text)
    in_string = False
    escaped = False
    while index < length:
        ch = text[index]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            index += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            index += 1
            continue
        if ch == ",":
            probe = index + 1
            while probe < length and text[probe] in " \t\r\n":
                probe += 1
            if probe < length and text[probe] in "}]":
                index += 1
                continue
        out.append(ch)
        index += 1
    return "".join(out)


def _load_jsonc(text: str) -> object:
    cleaned = _strip_trailing_commas(_strip_jsonc_comments(text))
    return json.loads(cleaned)


def _config_path() -> Path | None:
    project_root = Path(__file__).resolve().parent.parent
    for name in CONFIG_FILENAMES:
        candidate = project_root / name
        if candidate.is_file():
            return candidate
    return None


def _load_entry() -> dict:
    config_path = _config_path()
    if config_path is None:
        return {}
    try:
        data = _load_jsonc(config_path.read_text(encoding="utf-8"))
        servers = data.get("mcp", {}).get("servers", {}) if isinstance(data, dict) else {}
        entry = servers.get("SerialMCP", {}) if isinstance(servers, dict) else {}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}
    return entry if isinstance(entry, dict) else {}


def _usable_value(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    # 类似 {env:NAME} 的写法交给 OpenCode 解析，启动器无法直接使用
    if not text or text.startswith("{env:"):
        return ""
    return text


def _load_key_from_command(command: object) -> object:
    if not isinstance(command, list):
        return ""
    for index, item in enumerate(command):
        if not isinstance(item, str):
            continue
        if item == "--api-key":
            return command[index + 1] if index + 1 < len(command) else ""
        if item.startswith("--api-key="):
            return item.split("=", 1)[1]
    return ""


def _load_key_from_project_config() -> str:
    entry = _load_entry()
    headers = entry.get("headers", {})
    environment = entry.get("environment", {})
    key = headers.get("X-API-Key", "") if isinstance(headers, dict) else ""
    if not key and isinstance(environment, dict):
        key = environment.get("SERIAL_MCP_API_KEY", "")
    if not key:
        key = _load_key_from_command(entry.get("command"))
    return _usable_value(key)


def _load_runtime_env_from_project_config() -> None:
    """让独立启动模式（start.bat）也复用 opencode.jsonc / opencode.json 的 host/port/日志配置。"""
    environment = _load_entry().get("environment", {})
    if not isinstance(environment, dict):
        return
    for name in (
        "SERIAL_MCP_HOST",
        "SERIAL_MCP_PORT",
        "SERIAL_MCP_LOG_FILE",
        "SERIAL_MCP_LOG_LEVEL",
    ):
        if os.getenv(name):
            continue
        value = _usable_value(environment.get(name))
        if value:
            os.environ[name] = value


def run(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    _load_runtime_env_from_project_config()
    has_explicit_key = any(
        arg == "--api-key" or arg.startswith("--api-key=") for arg in args
    )
    if not has_explicit_key and not os.getenv("SERIAL_MCP_API_KEY"):
        key = _load_key_from_project_config()
        if key:
            os.environ["SERIAL_MCP_API_KEY"] = key
    return main(args)


if __name__ == "__main__":
    raise SystemExit(run())
