"""运行配置。"""

from __future__ import annotations

from dataclasses import dataclass, field

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8765


@dataclass(frozen=True)
class Settings:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    api_key: str | None = None
    cors_origins: tuple[str, ...] = field(default_factory=tuple)
    log_level: str = "info"
    enable_docs: bool = True
    title: str = "Serial MCP"
    log_file: str | None = None
    file_dir: str | None = None
    tftp_enabled: bool = True
    tftp_port: int | None = None

    def __post_init__(self) -> None:
        host = (self.host or "").strip()
        if not host:
            raise ValueError("host 不能为空")
        port = int(self.port)
        if not 1 <= port <= 65535:
            raise ValueError("port 必须在 1 ~ 65535 之间")
        api_key = self.api_key.strip() if isinstance(self.api_key, str) else self.api_key
        if api_key == "":
            api_key = None
        origins = tuple(
            origin.strip().rstrip("/")
            for origin in (self.cors_origins or ())
            if isinstance(origin, str) and origin.strip()
        )
        log_file = self.log_file.strip() if isinstance(self.log_file, str) else self.log_file
        if log_file == "":
            log_file = None
        file_dir = self.file_dir.strip() if isinstance(self.file_dir, str) else self.file_dir
        if file_dir == "":
            file_dir = None
        raw_tftp_port = self.tftp_port
        if raw_tftp_port is None or (isinstance(raw_tftp_port, str) and raw_tftp_port.strip() == ""):
            tftp_port = None
        else:
            tftp_port = int(raw_tftp_port)
            if not 0 <= tftp_port <= 65535:
                raise ValueError("tftp_port 必须在 0 ~ 65535 之间")
        object.__setattr__(self, "host", host)
        object.__setattr__(self, "port", port)
        object.__setattr__(self, "api_key", api_key)
        object.__setattr__(self, "cors_origins", origins)
        object.__setattr__(self, "log_file", log_file)
        object.__setattr__(self, "file_dir", file_dir)
        object.__setattr__(self, "tftp_enabled", bool(self.tftp_enabled))
        object.__setattr__(self, "tftp_port", tftp_port)
