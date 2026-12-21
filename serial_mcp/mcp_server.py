"""MCP 工具定义：把 SerialManager 的能力暴露为 MCP tools / resources。"""

from __future__ import annotations

import json
from typing import Annotated, Any, Callable, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from . import __version__
from .files import MAX_FILE_READ_BYTES, FileStore, FileStoreError, get_current_client_ip
from .core import (
    MAX_BAUDRATE,
    MAX_BURST_FRAMES,
    MAX_BURST_INTERVAL_MS,
    MAX_CYCLE_REPEAT,
    MAX_CYCLE_STEP_DELAY_MS,
    MAX_PERIODIC_COUNT,
    MAX_PERIODIC_INTERVAL_MS,
    MAX_READ_BYTES,
    MAX_WRITE_BYTES,
    SerialError,
)

PortArg = Annotated[str, Field(description="串口名，例如 COM3、COM10 或 /dev/ttyUSB0；可先调用 serial_list_ports 获取")]
BaudrateArg = Annotated[int, Field(description="波特率，默认 115200", ge=1, le=MAX_BAUDRATE)]
BytesizeArg = Annotated[Literal[5, 6, 7, 8], Field(description="数据位，可选 5 / 6 / 7 / 8，默认 8")]
ParityArg = Annotated[
    Literal["N", "E", "O", "M", "S"],
    Field(description="校验位：N 无校验、E 偶校验、O 奇校验、M Mark、S Space，默认 N"),
]
StopbitsArg = Annotated[Literal[1, 1.5, 2], Field(description="停止位，可选 1 / 1.5 / 2，默认 1")]
FlowArg = Annotated[bool, Field(description="是否启用该流控，默认 false")]


class CycleStepArg(BaseModel):
    data: str = Field(description="步骤发送内容（文本 / HEX / Base64 字符串）")
    format: Literal["text", "hex", "base64"] = Field(
        default="text", description="该步骤数据格式：text（默认）/ hex / base64"
    )
    line_ending: Literal["none", "lf", "crlf", "cr", "\n", "\r\n", "\r"] = Field(
        default="none", description="该步骤追加的行尾：none（默认）/ lf / crlf / cr"
    )
    delay_ms: float = Field(
        default=0.0,
        ge=0,
        le=MAX_CYCLE_STEP_DELAY_MS,
        description="该步骤发送后等待多久再执行下一步（毫秒，0=立即）；最后一步的延时在周期指令中不生效",
    )

INSTRUCTIONS = """你正在通过 MCP 操作服务器上的真实串口设备。

推荐流程：
1. serial_list_ports 查看可用串口；
2. serial_open 打开串口（如无特殊要求：115200、8 数据位、无校验、1 停止位）；
3. serial_write 发送单帧数据；文本用 format="text"（默认不追加换行，需要时设置 line_ending="lf" 或 "crlf"），
   二进制/HEX 协议用 format="hex"，例如 "01 03 00 00 00 0A C5 CD"；
   需要在极短时间内高频连续发送多帧时，使用 serial_write_burst（frames 列表或 data + repeat，interval_ms 由服务端
   精确控制帧间隔，0 表示连续尽可能快发送）。不要用循环多次调用 serial_write 来实现高频发送，MCP 往返延迟会造成帧间空隙；
   需要周期性重复一组多步指令（例如 tpl+回车、slp+回车、tpl+回车、Ctrl+C+回车 每 55ms 一组、重复 24 次）时，使用
   serial_write_cycle（steps 列表 + repeat + period_ms，由服务端按毫秒级单调时钟定时执行；Ctrl+C 可用 format="hex", data="03"）；
   需要把同一条内容按周期一直发送（或指定发送次数）时，使用 serial_write_periodic（count=0 表示一直发送，period_ms 为毫秒），
   并用 serial_stop_periodic 停止；serial_status 的 periodic 字段可查看当前周期发送状态；
4. serial_read 读取返回数据。默认只返回“上次读取之后的新数据”，超时前没有数据会返回 bytes=0。
   二进制协议请优先解析返回的 hex 字段，text 字段只是按 encoding 解码的参考；
5. 必要时用 serial_status 查看状态、serial_configure 修改波特率等参数、serial_set_control 控制 DTR/RTS、
   serial_flush 清空缓冲区；完成后可 serial_close 释放串口。
6. 刷写固件时可使用文件工具：files_list 查看当前固件目录、文件列表、HTTP / TFTP 下载地址前缀与 TFTP 服务状态（含端口），
   files_info 查看单个文件信息，files_upload 上传文件（文本或 Base64，受允许上传类型过滤限制），files_download 读取文件内容（Base64，最多 16 MB，
   更大的固件用 HTTP / TFTP 地址），files_delete 删除文件，files_set_directory 切换目录（默认本机下载目录），
   files_set_upload_filter 设置允许上传的文件扩展名（默认固件常用扩展名；* 允许所有文件；留空恢复默认）。
   网页端可通过 HTTP 上传文件；设备可通过 HTTP GET /api/files/download/<文件名> 或只读 TFTP 下载固件；
   TFTP 默认复用当前 HTTP 端口号（例如 UDP 8765），实际可用地址以 files_list 返回的 tftp_bases / files_info 的 tftp_urls 为准。
   MCP 资源 files://list 也可直接读取当前固件目录、文件列表与 TFTP 状态；文件变化与传输进度会实时同步到 Web 弹窗。

注意事项：
- 同一时间只允许一个连接占用串口；如果提示已在连接中，请先 serial_close 或复用当前连接。
- 串口读取偏移在每次 serial_open 后从 0 重新计数；返回值 next_offset 可作为下一次 since_offset。
- Web 页面与 MCP 共用同一个串口连接，页面会实时显示 MCP 收发的数据。
"""


def _invoke(fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """把业务错误转换成 MCP ToolError（MCPServer 只向客户端展示 ToolError 的文本）。"""
    try:
        return fn(*args, **kwargs)
    except (SerialError, FileStoreError) as exc:
        raise ToolError(str(exc)) from exc


def build_mcp_server(
    manager: Any,
    *,
    transport_source: str = "mcp",
    files: Any = None,
) -> MCPServer:
    """构建 MCP 服务。

    manager 可以是 SerialManager（stdio 直连 / 内嵌 HTTP 共享），也可以是方法签名一致的
    RemoteSerialBackend（stdio 代理到已运行的 HTTP 服务）。
    files 提供文件列表 / 信息 / 删除 / 目录切换能力，默认使用本机 Downloads 目录。
    transport_source 用于给该服务发出的 TX 事件打来源标记（如 mcp-stdio / mcp-http）。
    """
    source = transport_source
    file_api = files if files is not None else FileStore()
    server = MCPServer(
        name="serial-mcp",
        title="串口 MCP",
        description="通过 Web 页面或 MCP 客户端操作服务器上的真实串口设备。",
        instructions=INSTRUCTIONS,
        version=__version__,
    )

    @server.tool(
        name="serial_list_ports",
        title="列出串口",
        description="列出服务器上检测到的串口设备（设备名、描述、VID/PID、序列号等），并返回当前已连接的端口。",
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def serial_list_ports() -> dict[str, Any]:
        ports = _invoke(manager.list_ports)
        status = manager.status()
        return {
            "count": len(ports),
            "active_port": status["port"] if status["connected"] else None,
            "ports": ports,
        }

    @server.tool(
        name="serial_open",
        title="打开串口",
        description=(
            "打开指定串口并开始后台接收数据。串口参数使用 pyserial 命名：baudrate、bytesize、parity、stopbits、"
            "xonxoff、rtscts、dsrdtr。同一时间只能打开一个串口；打开成功后返回当前串口状态。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
    )
    def serial_open(
        port: PortArg,
        baudrate: BaudrateArg = 115200,
        bytesize: BytesizeArg = 8,
        parity: ParityArg = "N",
        stopbits: StopbitsArg = 1,
        xonxoff: Annotated[bool, Field(description="软件流控 XON/XOFF，默认 false")] = False,
        rtscts: Annotated[bool, Field(description="硬件流控 RTS/CTS，默认 false")] = False,
        dsrdtr: Annotated[bool, Field(description="硬件流控 DSR/DTR，默认 false")] = False,
        dtr: Annotated[bool | None, Field(description="打开后是否置位 DTR；不传则保持驱动默认")] = None,
        rts: Annotated[bool | None, Field(description="打开后是否置位 RTS；不传则保持驱动默认")] = None,
    ) -> dict[str, Any]:
        return _invoke(
            manager.open,
            port=port,
            baudrate=baudrate,
            bytesize=bytesize,
            parity=parity,
            stopbits=stopbits,
            xonxoff=xonxoff,
            rtscts=rtscts,
            dsrdtr=dsrdtr,
            dtr=dtr,
            rts=rts,
        )

    @server.tool(
        name="serial_close",
        title="关闭串口",
        description="关闭当前已打开的串口并停止后台读取，释放端口。未连接时调用也会安全返回当前状态。",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def serial_close() -> dict[str, Any]:
        return _invoke(manager.close)

    @server.tool(
        name="serial_status",
        title="串口状态",
        description=(
            "获取当前串口连接状态：是否已连接、端口、参数、DTR/RTS、本次会话收发的字节数、"
            "读取偏移（read_cursor）以及最近一次错误。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def serial_status() -> dict[str, Any]:
        return _invoke(manager.status)

    @server.tool(
        name="serial_configure",
        title="修改串口参数",
        description=(
            "在串口保持打开的情况下修改波特率、数据位、校验位、停止位或流控参数；只修改传入的字段。"
            "部分驱动/USB 转串口设备可能不支持热修改，失败时会自动回滚并报错。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def serial_configure(
        baudrate: Annotated[BaudrateArg | None, Field(description="新的波特率；不传则不修改")] = None,
        bytesize: Annotated[BytesizeArg | None, Field(description="新的数据位；不传则不修改")] = None,
        parity: Annotated[ParityArg | None, Field(description="新的校验位；不传则不修改")] = None,
        stopbits: Annotated[StopbitsArg | None, Field(description="新的停止位；不传则不修改")] = None,
        xonxoff: Annotated[bool | None, Field(description="XON/XOFF 软件流控；不传则不修改")] = None,
        rtscts: Annotated[bool | None, Field(description="RTS/CTS 硬件流控；不传则不修改")] = None,
        dsrdtr: Annotated[bool | None, Field(description="DSR/DTR 硬件流控；不传则不修改")] = None,
    ) -> dict[str, Any]:
        return _invoke(
            manager.configure,
            baudrate=baudrate,
            bytesize=bytesize,
            parity=parity,
            stopbits=stopbits,
            xonxoff=xonxoff,
            rtscts=rtscts,
            dsrdtr=dsrdtr,
        )

    @server.tool(
        name="serial_set_control",
        title="控制 DTR/RTS",
        description=(
            "手动置位或复位 DTR / RTS 信号线，至少指定 dtr、rts 之一。"
            "一些开发板用 DTR/RTS 实现复位或进入下载模式，操作前请确认硬件连接。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
    )
    def serial_set_control(
        dtr: Annotated[bool | None, Field(description="DTR：true 置位，false 复位；不传则不修改")] = None,
        rts: Annotated[bool | None, Field(description="RTS：true 置位，false 复位；不传则不修改")] = None,
    ) -> dict[str, Any]:
        return _invoke(manager.set_control, dtr=dtr, rts=rts)

    @server.tool(
        name="serial_write",
        title="发送串口数据",
        description=(
            "向串口写入数据，单次最多 64 KiB。\n"
            "- format=\"text\"：按 encoding（默认 utf-8）编码文本；\n"
            "- format=\"hex\"：十六进制字节流，支持空格/逗号/连字符/0x 前缀，例如 \"48 65 6C 6C 6F\"；\n"
            "- format=\"base64\"：标准 Base64 字节流；\n"
            "line_ending 指定是否追加行尾（none / lf / crlf / cr，默认 none），对三种格式都生效。"
            "发送成功后 Web 页面会同步显示 TX 数据。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True),
    )
    def serial_write(
        data: Annotated[str, Field(description="要发送的内容（文本、HEX 字符串或 Base64 字符串）")],
        format: Annotated[  # noqa: A002
            Literal["text", "hex", "base64"],
            Field(description="数据格式：text（默认）/ hex / base64"),
        ] = "text",
        line_ending: Annotated[
            Literal["none", "lf", "crlf", "cr", "\n", "\r\n", "\r"],
            Field(description="追加的行尾：none（默认）/ lf / crlf / cr"),
        ] = "none",
        encoding: Annotated[str, Field(description="format=text 时使用的字符编码，默认 utf-8")] = "utf-8",
    ) -> dict[str, Any]:
        return _invoke(
            manager.write,
            data,
            format=format,
            line_ending=line_ending,
            encoding=encoding,
            source=source,
        )

    @server.tool(
        name="serial_write_burst",
        title="高频批量发送",
        description=(
            "在服务端一次调用内高频连续发送多帧数据，避免多次 MCP 往返延迟和逐帧等待发送完成的间隙，"
            "适合极短时间内的突发/高频脉冲、连续采样或批量指令。\n"
            "- 单帧重复：传 data + repeat（例如 repeat=1000）；\n"
            "- 多帧序列：传 frames: [\"...\", \"...\"]（可配合 repeat 重复整个序列），与 data 二选一；\n"
            "- 所有帧共用 format / line_ending / encoding，规则与 serial_write 相同；\n"
            "- interval_ms=0（默认）时自动合并为较大块连续写入；interval_ms>0 时在服务端按高精度时钟逐帧定时，"
            "不受网络 / MCP 往返影响；\n"
            "- 返回 frames_sent、bytes_written、elapsed_ms、平均间隔与帧率等摘要。"
            "总帧数上限 100000、总时长上限 60 秒；长时间周期发送请使用浏览器「周期发送」。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True),
    )
    def serial_write_burst(
        data: Annotated[str, Field(description="单帧数据（与 frames 二选一）；格式由 format 指定")] = "",
        frames: Annotated[
            list[str] | None,
            Field(description="多帧数据列表（使用相同 format / line_ending / encoding），与 data 二选一"),
        ] = None,
        format: Annotated[  # noqa: A002
            Literal["text", "hex", "base64"],
            Field(description="数据格式：text（默认）/ hex / base64"),
        ] = "text",
        line_ending: Annotated[
            Literal["none", "lf", "crlf", "cr", "\n", "\r\n", "\r"],
            Field(description="每帧追加的行尾：none（默认）/ lf / crlf / cr"),
        ] = "none",
        encoding: Annotated[str, Field(description="format=text 时使用的字符编码，默认 utf-8")] = "utf-8",
        repeat: Annotated[
            int,
            Field(description="重复次数（默认 1）；提供 frames 时重复整个序列", ge=1, le=MAX_BURST_FRAMES),
        ] = 1,
        interval_ms: Annotated[
            float,
            Field(
                description="相邻帧间隔毫秒（默认 0=连续尽可能快发送；>0 时由服务端高精度定时，不受 MCP 往返影响）",
                ge=0,
                le=MAX_BURST_INTERVAL_MS,
            ),
        ] = 0.0,
    ) -> dict[str, Any]:
        return _invoke(
            manager.write_burst,
            data,
            frames=frames,
            format=format,
            line_ending=line_ending,
            encoding=encoding,
            repeat=repeat,
            interval_ms=interval_ms,
            source=source,
        )

    @server.tool(
        name="serial_write_cycle",
        title="周期指令发送",
        description=(
            "在服务端按组循环发送多步指令（周期指令 / 周期序列），支持毫秒级组周期，不受 MCP / HTTP 往返延迟影响。\n"
            "- steps：按顺序执行的步骤，每步可单独设置 data / format / line_ending / delay_ms（步骤间延时，0=立即）；\n"
            "- repeat：整组循环次数（1 ~ 100000）；\n"
            "- period_ms：相邻两组开始时间之间的间隔（0 ~ 60000，0 表示上一组结束后立即开始下一组）；\n"
            "- 示例：steps=[\n"
            "    {data:\"tpl\", line_ending:\"cr\"},\n"
            "    {data:\"slp\", line_ending:\"cr\"},\n"
            "    {data:\"tpl\", line_ending:\"cr\"},\n"
            "    {data:\"03\", format:\"hex\", line_ending:\"cr\"}  // Ctrl+C + 回车\n"
            "  ]，repeat=24，period_ms=55，即立刻发送第一组，之后约每 55ms 重复一组，共 24 组。\n"
            "- 返回 cycles_completed、frames_sent、bytes_written、elapsed_ms、average_period_ms、cancelled 等摘要；"
            "总时长上限 60 秒。运行中可通过 serial_stop_cycle 或 REST POST /api/serial/cycle/stop 停止。\n"
            "- 若需要一直发送同一内容或让周期发送在后台持续运行，请使用 serial_write_periodic / serial_stop_periodic。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True),
    )
    def serial_write_cycle(
        steps: Annotated[
            list[CycleStepArg],
            Field(description="按顺序执行的步骤列表（1 ~ 30 步）；每步包含 data、format、line_ending、delay_ms"),
        ],
        repeat: Annotated[
            int,
            Field(description="整组循环次数（默认 1）", ge=1, le=MAX_CYCLE_REPEAT),
        ] = 1,
        period_ms: Annotated[
            float,
            Field(
                description="相邻两组开始时间的间隔毫秒数（默认 0=上组结束后立即开始下一组；支持几毫秒周期）",
                ge=0,
                le=MAX_BURST_INTERVAL_MS,
            ),
        ] = 0.0,
    ) -> dict[str, Any]:
        return _invoke(
            manager.write_cycle,
            [step.model_dump() for step in steps],
            repeat=repeat,
            period_ms=period_ms,
            source=source,
        )

    @server.tool(
        name="serial_stop_cycle",
        title="停止周期指令",
        description="请求停止正在执行的 serial_write_cycle 多步周期指令，返回 stopping 状态。",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def serial_stop_cycle() -> dict[str, Any]:
        return _invoke(manager.stop_cycle)

    @server.tool(
        name="serial_write_periodic",
        title="周期发送（后台）",
        description=(
            "在服务端后台按固定周期重复发送同一条内容，立即返回；首次立即发送，之后每隔 period_ms 发送一次。\n"
            "- count=0（默认）表示一直发送，直到调用 serial_stop_periodic 或串口断开；\n"
            "- count>0 表示发送指定次数后自动完成（最多 1000000 次）；\n"
            "- period_ms 为相邻两次发送开始时间间隔（1 ~ 3600000 毫秒，默认 1000）；\n"
            "- 返回 periodic 状态（running / sent / limit / period_ms 等）；可用 serial_status 的 periodic 字段查看进度，"
            "用 serial_stop_periodic 停止。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True),
    )
    def serial_write_periodic(
        data: Annotated[str, Field(description="周期发送内容（文本 / HEX / Base64 字符串）")],
        format: Annotated[
            Literal["text", "hex", "base64"],
            Field(description="数据格式：text（默认）/ hex / base64"),
        ] = "text",
        line_ending: Annotated[
            Literal["none", "lf", "crlf", "cr", "\n", "\r\n", "\r"],
            Field(description="每帧结尾符号：none（不追加）/ lf / crlf / cr"),
        ] = "none",
        encoding: Annotated[str, Field(description="text 格式使用的编码，默认 utf-8")] = "utf-8",
        count: Annotated[
            int,
            Field(
                description="发送次数；0（默认）表示一直发送直到停止或断开串口",
                ge=0,
                le=MAX_PERIODIC_COUNT,
            ),
        ] = 0,
        period_ms: Annotated[
            float,
            Field(
                description="周期毫秒数（相邻两次开始间隔），1 ~ 3600000，默认 1000",
                ge=1,
                le=MAX_PERIODIC_INTERVAL_MS,
            ),
        ] = 1000.0,
    ) -> dict[str, Any]:
        return _invoke(
            manager.start_periodic,
            data,
            format=format,
            line_ending=line_ending,
            encoding=encoding,
            count=count,
            period_ms=period_ms,
            source=source,
        )

    @server.tool(
        name="serial_stop_periodic",
        title="停止周期发送",
        description="停止由 serial_write_periodic 启动的后台周期发送，返回当前 periodic 状态。",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def serial_stop_periodic() -> dict[str, Any]:
        return _invoke(manager.stop_periodic)

    @server.tool(
        name="serial_read",
        title="读取串口数据",
        description=(
            "读取串口接收到的数据，最多等待 timeout 秒直到有数据。\n"
            "- 不传 since_offset：读取“上次 serial_read 之后的新数据”（首次读取为打开端口后的全部数据），"
            "并推进共享读游标；\n"
            "- 传入 since_offset：精确读取该绝对偏移之后的数据，不修改共享读游标（可把返回的 next_offset "
            "作为下一次的 since_offset 持续轮询）。\n"
            "若没有新数据会等待至超时并返回 bytes=0。hex 字段是准确的字节十六进制，text 字段按 encoding 解码"
            "（不可解码字节用替换符）。单次最多返回 max_bytes 字节，truncated=true 表示还有未返回的缓冲数据。"
            "若接收缓冲被覆盖或清空，dropped 表示被跳过的字节数。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=True),
    )
    def serial_read(
        timeout: Annotated[float, Field(description="最长等待秒数，0 ~ 60，默认 1.0", ge=0, le=60)] = 1.0,
        max_bytes: Annotated[
            int, Field(description="单次最多返回的字节数，默认 4096，最大 1 MiB", ge=1, le=MAX_READ_BYTES)
        ] = 4096,
        since_offset: Annotated[
            int | None, Field(description="可选：从这个绝对字节偏移开始读取；不传则使用共享读游标", ge=0)
        ] = None,
        encoding: Annotated[str, Field(description="text 字段使用的字符编码，默认 utf-8")] = "utf-8",
    ) -> dict[str, Any]:
        return _invoke(
            manager.read,
            timeout=timeout,
            max_bytes=max_bytes,
            since_offset=since_offset,
            encoding=encoding,
        )

    @server.tool(
        name="serial_flush",
        title="清空串口缓冲区",
        description=(
            "清空串口输入/输出缓冲区：input 对应 reset_input_buffer（同时丢弃服务器中尚未读取的接收缓冲），"
            "output 对应 reset_output_buffer，both 同时清空两者。常用于发送新命令前丢弃陈旧数据。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
    )
    def serial_flush(
        which: Annotated[
            Literal["input", "output", "both"],
            Field(description="清空方向：input / output / both，默认 both"),
        ] = "both",
    ) -> dict[str, Any]:
        return _invoke(manager.flush, which=which)

    @server.tool(
        name="files_list",
        title="列出固件文件",
        description=(
            "列出当前固件目录中的文件（名称、大小、修改时间），并返回当前目录、本机默认下载目录、"
            "HTTP 下载地址前缀、TFTP 地址以及 TFTP 服务状态。网页端可通过 HTTP 上传文件。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def files_list() -> dict[str, Any]:
        return _invoke(file_api.list_files)

    @server.tool(
        name="files_info",
        title="查看文件信息",
        description="查看当前固件目录中指定文件的详细信息，包括 HTTP 与 TFTP 下载地址。",
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def files_info(
        filename: Annotated[str, Field(description="文件名（不含路径），例如 firmware.bin", min_length=1)],
    ) -> dict[str, Any]:
        return _invoke(file_api.file_info, filename)

    @server.tool(
        name="files_delete",
        title="删除固件文件",
        description="删除当前固件目录中的指定文件。",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
    )
    def files_delete(
        filename: Annotated[str, Field(description="要删除的文件名（不含路径）", min_length=1)],
    ) -> dict[str, Any]:
        return _invoke(file_api.delete_file, filename)

    @server.tool(
        name="files_set_directory",
        title="切换文件目录",
        description=(
            "切换固件文件目录，供 HTTP 上传 / 下载与 TFTP 下载使用。默认目录为本机下载文件夹；"
            "传入空字符串或 null 可恢复默认目录。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def files_set_directory(
        directory: Annotated[
            str | None,
            Field(description="新的目录路径（支持绝对路径与 ~）；不传或留空恢复默认下载目录", max_length=2048),
        ] = None,
    ) -> dict[str, Any]:
        return _invoke(file_api.set_directory, directory)

    @server.tool(
        name="files_set_upload_filter",
        title="设置上传文件过滤",
        description=(
            "设置允许上传的文件扩展名（对网页 HTTP 上传、REST 写入与 MCP files_upload 均生效）。"
            "默认允许 .bin .hex .img .elf .uf2 .fw .rom .axf .srec .zip .gz .tar .tgz .xz；"
            "传入扩展名字符串（逗号 / 空格分隔，可带或不带点）或字符串列表可修改；"
            "传入 \"*\" 允许所有文件；显式传入空列表 [] 表示不允许任何类型；不传、留空字符串或 null 恢复默认。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def files_set_upload_filter(
        extensions: Annotated[
            str | list[str] | None,
            Field(description="允许的扩展名（如 \".bin, .hex\" 或 [\"bin\", \"hex\"]）；* 允许所有；空值恢复默认"),
        ] = None,
    ) -> dict[str, Any]:
        return _invoke(file_api.set_upload_extensions, extensions)

    @server.tool(
        name="files_upload",
        title="上传固件文件",
        description=(
            "向当前固件目录写入 / 覆盖一个文件（MCP 上传），支持文本或 Base64 内容；单文件上限 256 MB。"
            "写入过程会向 Web 端推送传输进度与文件列表变化，网页弹窗可实时查看。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
    )
    def files_upload(
        filename: Annotated[str, Field(description="文件名（不含路径），例如 firmware.bin", min_length=1, max_length=512)],
        data: Annotated[str, Field(description="文件内容：文本，或 Base64 字符串（format=\"base64\"）")],
        format: Annotated[
            Literal["text", "base64"],
            Field(description="内容格式：text（默认，按 encoding 编码）/ base64（用于二进制固件）"),
        ] = "text",
        encoding: Annotated[str, Field(description="text 格式使用的编码，默认 utf-8")] = "utf-8",
    ) -> dict[str, Any]:
        return _invoke(
            file_api.upload_file,
            filename,
            data,
            format=format,
            encoding=encoding,
            source=source,
            client_ip=get_current_client_ip(),
        )

    @server.tool(
        name="files_download",
        title="读取 / 下载固件文件",
        description=(
            "读取当前固件目录中的文件并以 Base64 返回内容与文件信息（单次最多 16 MB；更大的固件请使用 "
            "files_info 返回的 HTTP / TFTP 下载地址）。下载过程会向 Web 端推送传输进度。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def files_download(
        filename: Annotated[str, Field(description="文件名（不含路径）", min_length=1, max_length=512)],
        max_bytes: Annotated[
            int,
            Field(description="单次读取最大字节数（默认 16 MB）", ge=1, le=MAX_FILE_READ_BYTES),
        ] = MAX_FILE_READ_BYTES,
    ) -> dict[str, Any]:
        return _invoke(
            file_api.download_file,
            filename,
            max_bytes=max_bytes,
            source=source,
            client_ip=get_current_client_ip(),
        )

    @server.resource(
        "serial://status",
        name="serial-status",
        title="串口连接状态",
        description="当前串口连接状态的 JSON 快照。",
        mime_type="application/json",
    )
    def serial_status_resource() -> str:
        return json.dumps(manager.status(), ensure_ascii=False, indent=2)

    @server.resource(
        "serial://ports",
        name="serial-ports",
        title="可用串口列表",
        description="服务器上检测到的串口设备列表（JSON）。",
        mime_type="application/json",
    )
    def serial_ports_resource() -> str:
        try:
            ports = manager.list_ports()
        except SerialError as exc:
            raise ToolError(str(exc)) from exc
        return json.dumps(ports, ensure_ascii=False, indent=2)

    @server.resource(
        "files://list",
        name="files-list",
        title="固件文件列表与 TFTP 状态",
        description="当前固件目录、文件列表、HTTP / TFTP 下载地址前缀与 TFTP 服务状态（JSON）。",
        mime_type="application/json",
    )
    def files_list_resource() -> str:
        try:
            payload = file_api.list_files()
        except (SerialError, FileStoreError) as exc:
            raise ToolError(str(exc)) from exc
        return json.dumps(payload, ensure_ascii=False, indent=2)

    return server
