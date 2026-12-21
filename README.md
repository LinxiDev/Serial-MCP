<div align="center">
  <img src="serial_mcp/static/favicon.svg" width="104" height="104" alt="Serial MCP Logo">
  <h1>Serial MCP</h1>
  <p><sub>Web 串口终端 · 标准 MCP（Streamable HTTP / stdio）· REST API · WebSocket</sub></p>
  <p>
    <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
    <img alt="uv" src="https://img.shields.io/badge/managed%20by-uv-DE5FE9">
    <img alt="License" src="https://img.shields.io/badge/License-MIT-green.svg">
  </p>
</div>

一个可直接在局域网使用的串口工具：**Web 串口终端 + 标准 MCP 服务（Streamable HTTP / 本机 stdio）+ REST API + WebSocket**，所有入口共用同一个串口连接与事件流。面向嵌入式开发、串口设备调试与 AI 工具调用场景，开箱即用，前端不依赖外部 CDN。

---

## 界面截图

![Serial MCP Web 控制台](docs/screenshots/main.png)

![接入指南 · MCP 客户端（Streamable HTTP 模式）](docs/screenshots/guide-mcp.png)

| 接入指南 · STDIO 模式 | 固件文件管理 |
| --- | --- |
| ![接入指南 · STDIO 模式](docs/screenshots/guide-stdio.png) | ![固件文件管理](docs/screenshots/files.png) |

---

## 目录

- [界面截图](#界面截图)
- [设计概览](#设计概览)
- [功能特性](#功能特性)
- [快速开始](#快速开始)
- [使用方法](#使用方法)
- [命令行参数与环境变量](#命令行参数与环境变量)
- [Web 控制台使用说明](#web-控制台使用说明)
- [MCP 接入](#mcp-接入)
- [REST API 与 WebSocket](#rest-api-与-websocket)
- [行为与边界](#行为与边界)
- [隐私与安全](#隐私与安全)
- [测试](#测试)
- [项目结构](#项目结构)
- [常见问题](#常见问题)
- [贡献](#贡献)
- [许可证](#许可证)

---

## 设计概览

```
浏览器 Web 控制台 ─┐
局域网 HTTP MCP   ─┤
本机 stdio MCP    ─┼──► SerialManager（单活动连接 / 后台读线程 / 环形缓冲）──► 真实串口
REST / 脚本调用   ─┤
WebSocket 实时流  ─┘
```

- **统一状态中心**：Web 页面、局域网 HTTP MCP、本机 stdio MCP、REST 与 WebSocket 全部接入同一个 `SerialManager`，共享单活动连接、收发历史、读取游标、控制线与状态。
- **单进程混合部署**：`--stdio` 在同一进程内同时运行 stdio MCP 与内嵌 Web / 局域网 HTTP 服务；若端口已有独立服务，则自动切换为 `RemoteSerialBackend` 代理，不重复占用串口；退出时自动停止内嵌服务、关闭串口并释放端口。
- **设备侧可靠性**：后台读线程以 50 ms 超时轮询串口并写入环形 RX 缓冲，整帧写入串行加锁；发送与长轮询读取均设并发背压上限；配置热修改失败自动回滚；设备异常自动断开并广播状态。写入路径不逐次等待物理发送完成，并提供服务端高频突发发送，减少 MCP 往返与 Windows 下 `pyserial.flush()` 的阻塞。
- **完整事件流**：TX / RX 事件带单调递增 ID、方向、端口与来源标识；WebSocket 支持历史回放和 `history_cleared` 多端同步清空；可选 JSONL 日志由独立线程异步落盘并轮转。
- **零构建 Web 控制台**：原生 HTML / CSS / JavaScript 单页应用；默认连续流交互终端，另提供日志 / HEX 视图；支持 VS Code 2026 深色 / 浅色主题、移动端折叠、动画帧批量渲染、终端搜索过滤、快捷指令周期发送、固件文件 HTTP 上传 / 下载与只读 TFTP 下载。

---

## 功能特性

### Web 串口终端

- **串口配置**：端口为自动扫描下拉选择（只读，每次展开自动后台刷新）；波特率支持常用值下拉与自定义输入（1 ~ 12000000）；支持数据位、校验位（`N-无` / `E-偶` / `O-奇` / `M-Mark` / `S-Space`）、停止位、RTS/CTS、XON/XOFF、DSR/DTR。
- **实时交互终端**：连接后点击终端区域即可直接键盘输入并实时发送，支持可打印字符、`Enter` / `Backspace` / `Tab` / `Esc` / 方向键 / Home / End / F1~F12、`Ctrl+A~Z`、`Alt+键` 与多行粘贴；设备回显自然显示。
- **三种视图**：默认「终端」连续流视图自动处理 CR / LF / CRLF、退格、Tab 与常见 ANSI 转义；「日志」按事件显示时间戳 / 方向 / 来源；「HEX」显示原始字节。
- **发送与快捷指令**：高级发送支持文本 / HEX、结尾符号（不追加 / LF / CRLF / CR）、字节数预览、`Enter` 发送、`Shift + Enter` 换行与发送历史；快捷指令支持独立格式 / 结尾符号、发送次数与周期，并支持悬停详情卡片与内置「TPLink中断」预设。
- **固件文件**：弹窗内切换目录（默认本机 Downloads）、HTTP 上传 / 下载 / 删除、上传类型过滤标签编辑、只读 TFTP 下载、实时传输进度与最近 200 条传输日志。
- **体验**：搜索同时匹配文本 / HEX、RX/TX 过滤、复制 / 导出当前筛选结果、回到底部、清空同步、DTR/RTS 控制、RX/TX 计数闪烁、移动端连接后自动折叠设置区、主题切换。

### 标准 MCP 服务

- `/mcp` 使用 Streamable HTTP 传输，无状态 JSON 响应；同时兼容 MCP `2026-07-28` 及 `2025` 系列客户端（官方 MCP Python SDK 2.x 实测通过）。
- **21 个工具**（14 个 `serial_*` + 7 个 `files_*`）与 **3 个资源**（`serial://status`、`serial://ports`、`files://list`）。
- 包含高频突发发送（`serial_write_burst`）、多步周期指令（`serial_write_cycle` / `serial_stop_cycle`）、后台周期发送（`serial_write_periodic` / `serial_stop_periodic`）与文件管理工具。
- 本机 `--stdio` 模式同时内嵌 Web / 局域网 HTTP 服务；端口已有服务时自动代理；退出时清理内嵌服务与串口句柄。

### 接入指南

Web 顶部「接入指南」集中展示接入信息，共三个标签页：

- **MCP 客户端**：MCP 端点地址下拉（多网卡切换）；「客户端配置」通过「使用模式」下拉在 `Streamable HTTP 模式`（默认）与 `STDIO 模式` 之间切换显示对应配置；下方提供 curl 验证示例与 MCP 资源说明（21 个工具 + 3 个资源）。
- **REST / WebSocket**：接口表与 curl 示例。
- **使用提示**：同步说明、读取规则、快捷键、搜索过滤、自动化、日志、主题说明与推荐调用流程。

### 安全与离线

- 可选访问密钥（`--api-key` / `SERIAL_MCP_API_KEY`）：统一保护 REST、MCP 与 WebSocket；Web 页面通过登录弹窗输入密钥，不在界面中修改密钥。
- 跨站 WebSocket Origin 校验；默认不开启 CORS，可按需通过 `--cors-origin` 放行。
- 前端零外部 CDN 依赖，内网无外网也可正常打开页面与接入指南。

---

## 快速开始

环境要求：Python 3.11+（推荐 3.12）、[uv](https://docs.astral.sh/uv/)。**依赖管理、运行与测试优先使用 `uv`**。

```bash
git clone https://github.com/LinxiDev/Serial-MCP.git
cd serial-mcp
uv sync
uv run serial-mcp
```

- `uv sync` 根据 `uv.lock` 创建 `.venv` 并安装锁定依赖；运行服务、测试与 MCP 均推荐 `uv run ...`，无需手动激活虚拟环境。Windows 的 `start.bat` 在缺少 `.venv` 时会自动执行 `uv sync`。
- 启动后访问：
  - 本机 Web 控制台：`http://127.0.0.1:8765`
  - 本机 MCP 端点：`http://127.0.0.1:8765/mcp`
  - 局域网 Web / MCP：终端启动横幅会列出 `http://<本机局域网IP>:8765` 与 `http://<本机局域网IP>:8765/mcp`
- 首次在局域网访问时，Windows 防火墙可能弹出提示，请允许 **专用网络** 访问（或手动放行 TCP 8765 端口）。
- **在 OpenCode 中使用（可选）**：在项目级 `opencode.jsonc` / `opencode.json` 中注册 `SerialMCP`（`local` + `--stdio`），打开项目后会自动拉起 stdio MCP 并内嵌启动 Web / 局域网 HTTP 服务；示例见 [OpenCode 配置示例](#opencode-配置示例可选)。
- **Windows 独立启动（可选）**：双击 `start.bat`（或运行 `uv run serial-mcp`）。`start.bat` 通过 `launch.py` 读取上一级目录可选的 `opencode.jsonc` / `opencode.json` 中 `SerialMCP` 的 host / port / 日志 / 密钥配置（显式环境变量或 `--api-key` 优先），检测到服务已运行时会直接打开浏览器。
- 仅当环境无法使用 `uv` 时才建议手动创建虚拟环境（不推荐）：`python -m venv .venv`，激活后 `pip install -e .`，再运行 `python -m serial_mcp`。

### 带访问密钥启动（推荐在共享局域网中使用）

```powershell
uv run serial-mcp --api-key "换成你自己的强密钥" --open
```

启用后：

- Web 页面首次打开或密钥失效时会弹出「需要访问密钥」，验证通过后密钥只保存在当前浏览器；
- REST / MCP 请求需携带请求头 `X-API-Key: <密钥>` 或 `Authorization: Bearer <密钥>`；
- WebSocket 连接后首条消息需发送 `{"type":"auth","token":"<密钥>"}`；
- `/api/health` 保持公开，只返回服务状态与是否需要密钥。

访问密钥在启动时通过 `--api-key` 或 `SERIAL_MCP_API_KEY` 指定；在 OpenCode 中直接在 `SerialMCP.command` 里指定 `--api-key`，修改配置后由 OpenCode 自动同步生效。页面不提供密钥修改功能。

---

## 使用方法

### 1. 在 OpenCode 中对话调用（推荐）

按 [OpenCode 配置示例](#opencode-配置示例可选) 注册 `SerialMCP` 后，打开 OpenCode 项目即自动启动本地 stdio MCP 与内嵌 Web 控制台。可直接在对话中描述需求，例如：

> 用 115200 波特率打开 COM3，发送 `AT+GMR`，读取 2 秒内的返回，然后关闭串口。

AI 会按需调用工具（典型顺序：`serial_list_ports` → `serial_open` → `serial_write` → `serial_read` → `serial_close`）。也可使用 `serial_write_burst`（高频多帧）、`serial_write_cycle`（多步周期指令）与 `serial_write_periodic`（后台周期发送）；AI 发送的数据会带 `stdio MCP` 来源标记并实时显示在网页终端。

### 2. 使用 Web 控制台

打开 `http://127.0.0.1:8765` → 选择串口与参数 → 点击「连接串口」→ 在终端查看数据、在底部发送区收发，或直接点击终端区域键盘输入。详细界面说明见 [Web 控制台使用说明](#web-控制台使用说明)。

### 3. 其他 MCP 客户端接入

- **局域网 / 远程客户端（Streamable HTTP）**：地址填 `http://<本机局域网IP>:8765/mcp`，启用密钥时加请求头 `X-API-Key: <密钥>`。
- **本机客户端（stdio）**：优先使用 `uv`：Command 填 `uv`，Args 为 `["run", "--directory", "<项目目录>", "serial-mcp", "--stdio", "--api-key", "<访问密钥>"]`；如客户端无法解析 `uv`，改用虚拟环境 Python 绝对路径（参数 `["-m", "serial_mcp", "--stdio", "--api-key", "<访问密钥>"]`）。
- 完整配置片段、curl 验证、工具表与资源说明见 [MCP 接入](#mcp-接入)。

### 4. REST / 脚本调用

```bash
BASE=http://127.0.0.1:8765
KEY=你的访问密钥

curl -X POST "$BASE/api/serial/open" -H "Content-Type: application/json" -H "X-API-Key: $KEY" \
  -d '{"port":"COM3","baudrate":115200}'
curl -X POST "$BASE/api/serial/write" -H "Content-Type: application/json" -H "X-API-Key: $KEY" \
  -d '{"data":"AT","line_ending":"crlf"}'
curl -X POST "$BASE/api/serial/read" -H "Content-Type: application/json" -H "X-API-Key: $KEY" \
  -d '{"timeout":2}'
```

完整接口表与 WebSocket 协议见 [REST API 与 WebSocket](#rest-api-与-websocket)。

### 5. 典型工作流：网页观察 + AI 调试

1. 浏览器打开 `http://127.0.0.1:8765` 并保持终端页面打开；
2. 在 OpenCode 中让 AI 调用 `serial_open` 打开同一个串口并发送指令；
3. 网页终端实时显示 AI 发出的 TX（来源 `stdio MCP`）与设备 RX，需要人工介入时可直接在网页发送或切换 DTR / RTS；
4. 调试完成后让 AI 调用 `serial_close`，或在网页点击「断开连接」。

> 网页和 MCP / REST 共用同一个活动连接，同一时间只支持打开一个串口；多标签页会同时收到同一份实时数据与清空通知。

---

## 命令行参数与环境变量

| 参数 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--host` | `SERIAL_MCP_HOST` | `0.0.0.0` | 监听地址；仅本机使用可设为 `127.0.0.1` |
| `--port` | `SERIAL_MCP_PORT` | `8765` | 监听端口 |
| `--api-key` | `SERIAL_MCP_API_KEY` | 不启用 | 访问密钥；启用后 REST / MCP / WebSocket 全部校验 |
| `--cors-origin ORIGIN` | `SERIAL_MCP_CORS_ORIGINS`（逗号分隔） | 不启用 | 允许跨域访问的页面来源，可重复指定，例如 `http://192.168.1.10:3000` |
| `--log-level` | `SERIAL_MCP_LOG_LEVEL` | `info` | `critical` / `error` / `warning` / `info` / `debug` |
| `--open` | - | 关闭 | 启动后自动打开默认浏览器（仅服务模式） |
| `--no-docs` | - | 关闭 | 禁用 `/docs`、`/openapi.json`（`/mcp` 与 `/api` 不受影响） |
| `--log-file PATH` | `SERIAL_MCP_LOG_FILE` | 不启用 | 把 TX/RX 记录以 JSONL 追加写入文件，约 20 MB 自动轮转（保留 3 份备份） |
| `--file-dir PATH` | `SERIAL_MCP_FILE_DIR` | 当前用户下载文件夹 | 固件文件目录（HTTP 上传 / 下载与 TFTP 下载共用），网页也可在运行时通过目录输入框切换 |
| `--tftp-port PORT` | `SERIAL_MCP_TFTP_PORT` | 与 HTTP 端口相同 | 只读 TFTP 服务 UDP 端口；HTTP 用 TCP、TFTP 用 UDP，默认共用同一端口号；`0` 表示系统分配临时端口，设为 `69` 可兼容只支持标准 TFTP 端口的设备 |
| `--no-tftp` | - | 关闭 | 关闭只读 TFTP 下载服务（HTTP 上传 / 下载仍可用） |
| `--stdio` | - | 关闭 | OpenCode 本地模式：运行 stdio MCP，同时内嵌启动 Web / 局域网 HTTP 服务（端口已被占用时自动代理到现有服务） |
| `--no-web` | - | 关闭 | 仅与 `--stdio` 搭配：不启动内嵌 Web / 局域网 HTTP 服务，只提供纯 stdio MCP |

示例：

```powershell
# 仅本机访问，修改端口
uv run serial-mcp --host 127.0.0.1 --port 9000

# 局域网共享 + 访问密钥 + 允许另一个前端跨域调用
uv run serial-mcp --api-key "my-secret" --cors-origin "http://192.168.1.10:3000"

# 本机 MCP 客户端通过 stdio 拉起，同时内嵌启动 Web / 局域网服务（OpenCode 本地模式）
uv run serial-mcp --stdio

# 只运行纯 stdio MCP，不启动任何 HTTP 服务
uv run serial-mcp --stdio --no-web
```

> 默认不设访问密钥是为了开箱即用，**只建议在可信局域网内这样使用**。不要把 8765 端口直接暴露到公网；如确有需要，请在前方加带 HTTPS 的反向代理，并务必启用访问密钥。

---

## Web 控制台使用说明

主界面采用上下紧凑布局：**上方是单行排列的串口设置，下方是占据整行主要空间的实时终端**。「实时收发」标题与 DTR / RTS 开关位于同一行右侧，RX / TX 字节计数在空间足够时同行显示、窄屏时自动折行；宽度 ≤760px 时连接成功后设置区自动折叠为一行摘要。顶部栏只保留主题切换、串口状态提示与「接入指南」入口，详细配置与文档统一收进接入指南弹窗。

### 1. 连接串口

- 「端口」为自动扫描下拉选择框（只读）：点击输入框或箭头（或按 `↓` / Enter）展开列表，展开时自动后台刷新一次扫描结果；真实 USB 转串口优先，蓝牙虚拟串口靠后；刷新失败静默保留当前列表。
- 波特率支持常用值下拉与自定义输入；数据位、校验位、停止位与流控按需设置；MCP / REST 打开串口或热修改参数时表单会自动同步。
- 连接期间参数输入锁定，需先断开再修改；同一时间只支持一个串口连接。

### 2. 查看数据

- **终端**（默认）：连续流交互终端，自动处理 `CR / LF / CRLF`、退格、Tab 与常见 ANSI 转义；其他来源 TX 带来源标签穿插显示。
- **日志**：逐条显示时间戳、方向、来源，适合协议分析。
- **HEX**：逐条显示原始十六进制字节；二进制协议请以此为准。
- 终端模式下点击终端区域直接键盘输入，按键实时发送；输入由设备回显，不重复显示逐键 TX 行。
- 搜索同时匹配文本与 HEX（如 `4F4B` 匹配 `4F 4B`）；可按 RX / TX 过滤；复制 / 导出按当前筛选结果输出。
- 手动上滚自动暂停跟随并显示「回到底部 · N 条新数据」；「暂停」期间新数据会计数，继续后一次性补上。
- 「清空」会调用 `POST /api/serial/history/clear` 清空服务端历史并同步所有标签页（不影响串口连接和接收缓冲）。

### 3. 发送与快捷指令

- 日常交互直接终端键盘输入即可；需要 HEX、多行或命令行式发送时，展开快捷指令行右侧「高级发送」（触屏默认展开）。
- 高级发送支持文本 / HEX（HEX 支持空格、逗号、连字符、`0x` / `\x` 前缀）、结尾符号（不追加 / LF / CRLF / CR）、实时字节数预览、`Enter` 发送、`Shift + Enter` 换行、`Ctrl + ↑/↓` 浏览最近 50 条历史；发送格式、结尾符号与历史保存在浏览器。
- 快捷指令点击「+ 添加」创建：每条可设置文本 / HEX、结尾符号（固定由指令自身管理，与高级发送独立）、发送次数与周期；文本支持 `\r`、`\n`、`\t`、`\xHH`、`\\` 转义，切换格式自动转换；HEX 保存前校验。
- **次数与周期都留空**保存为单次指令（点击发送一次，不显示时钟按钮）；**填写周期**（1 ~ 3600000 ms）保存为周期指令（支持点击发送一次，或点击时钟小按钮开始 / 停止周期发送）；只填次数不填周期会被拒绝保存；次数留空或 `0` 表示一直发送，正整数表示发送到指定次数自动完成。
- 快捷指令标签不显示结尾符号徽标，悬停显示详情卡片（内容、格式、内容预览、字节数、结尾符号与周期）；内容预览按指令格式排序（文本指令先文本后 HEX，HEX 指令先 HEX 后转义文本）；内置指令与用户指令使用同一套渲染逻辑。
- 内置「TPLink中断」：文本 `tpl\rslp\rtpl\r\x03\r`（HEX `74 70 6C 0D 73 6C 70 0D 74 70 6C 0D 03 0D`，14 字节），周期 `55 ms`、次数 `24`。
- 最多保存 20 条快捷指令，存放在浏览器 localStorage。

### 4. 周期发送规则

- 网页快捷指令周期发送与 MCP `serial_write_periodic` / REST `/api/serial/periodic` 共用同一个服务端周期发送引擎（网页来源标记为 `web`），由 WebSocket 实时同步状态，不依赖浏览器定时器；发送记录来源标记为「周期」。
- 通过 MCP / REST 发起的后台周期任务不依赖页面连接，只要串口保持连接就会继续运行，可用 `serial_stop_periodic` 或 `/api/serial/periodic/stop` 停止。
- 次数为 `0` 且由 Web 页面发起的任务，在所有 Web 页面 / 设备断开后自动停止；串口断开、关闭串口或服务重启时所有周期任务自动停止，不会在重启后恢复。
- 服务端、REST 与 MCP 周期接口均强制校验 `period_ms` 为 1 ~ 3600000 ms；单次指令以 `intervalMs: 0, count: 0` 保存。

### 5. DTR / RTS 与计数

「实时收发」标题栏右侧的 DTR / RTS 开关实时控制对应信号线（部分开发板会触发复位或进入下载模式，请确认硬件后再操作）；同一行显示本次会话 RX / TX 字节数，收发数据时计数前的小圆点闪动。

### 6. 顶部栏与接入指南

- 顶部栏仅在串口已连接或连接异常时显示状态提示；MCP 地址统一在「接入指南」中查看与选择。
- 「接入指南」包含三个标签页：**MCP 客户端**（端点地址下拉、使用模式下拉切换 Streamable HTTP / STDIO 配置、curl 验证、MCP 资源说明）、**REST / WebSocket**（接口表与 curl）、**使用提示**（同步说明、读取规则、推荐调用流程、搜索过滤、自动化、日志与主题等）。
- 界面配色参考 VS Code 2026 Dark / Light，默认跟随系统，也可点击右上角主题按钮切换。

### 7. 固件文件 / HTTP / TFTP

- 串口设置右侧「固件文件」按钮打开文件管理弹窗；默认目录为本机 Downloads，可在弹窗内填写自定义路径并点「应用」（留空点「应用」恢复默认）。
- **上传 / 下载**：弹窗内通过 HTTP 上传文件（multipart 字段 `file`）、下载到本机或删除文件；上传 / 下载时按钮、文件行与进度条显示状态和进度；完成 / 失败 / 取消后从「传输进度」消失，可在「查看日志」查看最近 200 条记录（时间、文件、大小、状态、来源 IP、传输方式与失败原因）。
- **来源与方式**：进度与日志标注来源 IP 与方式（`HTTP 上传` / `HTTP 下载` / `TFTP 下载` / `HTTP MCP` / `stdio MCP` / `REST 上传` / `REST 下载`，本机直连 stdio 显示「本机」）；传输记录字段为 `client_ip` 与 `method`（`http` / `tftp` / `mcp` / `rest`）。
- **上传类型过滤**：默认允许 `.bin .hex .img .elf .uf2 .fw .rom .axf .srec .zip .gz .tar .tgz .xz`。允许列表以标签展示：点击标签原地修改，移出焦点或按 Enter 自动保存，按 Esc 取消；清空并移出焦点即删除标签，删除最后一个标签后列表为空（不允许任何上传）；点击「+ 新建」行内输入并自动保存；支持「允许所有文件」与「恢复默认」。修改自动保存并对网页 accept、前端校验和服务端校验统一生效。
- **配置接口**：`/api/files/config` 的 `upload_extensions` 接受字符串或列表：`*` 允许所有文件，空字符串 / `null` 恢复默认，显式空列表 `[]` 不允许任何类型；`/api/files` 与 `/api/files/config` 返回 `upload_extensions`、`default_upload_extensions`、`upload_extensions_text` 与 `upload_accept`。
- **TFTP**：只读下载服务，默认复用当前 HTTP 端口号（例如 HTTP TCP 8765 与 TFTP UDP 8765）；可用 `--tftp-port 69` 指定标准端口或 `--no-tftp` 关闭。HTTP 下载地址为 `/api/files/download/<文件名>`。
- 启用访问密钥时 REST / MCP 文件接口需要密钥；TFTP 无鉴权，请仅在可信局域网使用或关闭。

---

## MCP 接入

### 端点与协议

- URL：`http://<服务器局域网 IP>:8765/mcp`（端口按实际启动参数调整）
- 传输：Streamable HTTP（`POST /mcp`），无状态 JSON 响应，不依赖会话 ID
- 鉴权（启用密钥时）：`X-API-Key: <key>` 或 `Authorization: Bearer <key>`
- 请求头：`Content-Type: application/json`，`Accept: application/json, text/event-stream`

### 客户端配置

#### Streamable HTTP（默认）

把下面配置粘贴到支持 Streamable HTTP 的 MCP 客户端（不同客户端的 `type` 可能是 `http` / `streamable-http` 或不需要该字段，按客户端要求调整）：

```json
{
  "mcpServers": {
    "serial-mcp": {
      "type": "http",
      "url": "http://192.168.1.50:8765/mcp",
      "headers": {
        "X-API-Key": "你的访问密钥"
      }
    }
  }
}
```

未启用访问密钥时删掉 `headers` 即可。

#### 本机 stdio

通用本地 MCP 客户端配置（把 `<项目目录>` 与 `<访问密钥>` 替换为实际值；第三方客户端的 env 字段名可能是 `env` 或 `environment`）：

```json
{
  "mcpServers": {
    "serial-mcp": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "<项目目录>",
        "serial-mcp",
        "--stdio",
        "--api-key",
        "<访问密钥>"
      ]
    }
  }
}
```

如果客户端无法解析 `uv`，可改用 `uv sync` 创建出的虚拟环境 Python 绝对路径（Windows 示例；Linux / macOS 替换为 `<项目目录>/.venv/bin/python`）：

```json
{
  "mcpServers": {
    "serial-mcp": {
      "command": "<项目目录>/.venv/Scripts/python.exe",
      "args": ["-m", "serial_mcp", "--stdio", "--api-key", "<访问密钥>"]
    }
  }
}
```

### OpenCode 配置示例（可选）

公开仓库**不包含**任何真实的 `opencode.jsonc` / `opencode.json`（两者都已被 `.gitignore` 忽略）。在本机 OpenCode 中以 **local + stdio** 方式注册，可在项目级或上一级项目目录创建 `opencode.jsonc`：

```jsonc
{
  "mcp": {
    "servers": {
      "SerialMCP": {
        "type": "local",
        "command": ["uv", "run", "--directory", "<项目目录>", "serial-mcp", "--stdio", "--api-key", "<你的访问密钥>"]
      }
    }
  }
}
```

> - 默认监听 `0.0.0.0:8765`，无需配置 `environment`；访问密钥直接通过 `--api-key` 传入；如需调整可追加 `--host`、`--port`、`--log-level` 等参数。
> - 修改配置中的 `--api-key` 后，OpenCode 会自动同步 MCP 配置与内嵌服务，无需在网页中修改密钥；修改后旧密钥立即失效，Web 页面会要求输入新密钥。
> - 如果本机 OpenCode 在非交互环境中无法解析 `uv`，可把 `command` 改为虚拟环境 Python 路径（如 `<项目目录>/.venv/Scripts/python.exe`，参数 `["-m", "serial_mcp", "--stdio", "--api-key", "<你的访问密钥>"]`）。
> - 未配置 `--log-file` / `SERIAL_MCP_LOG_FILE` 时不会写 JSONL 数据日志；调试时再按需开启并妥善保管（见 [隐私与安全](#隐私与安全)）。

运行 `start.bat` 的独立服务模式时，`launch.py` 也会读取上一级目录可选的 `opencode.jsonc` / `opencode.json` 中的环境配置（`SERIAL_MCP_HOST` / `SERIAL_MCP_PORT` / `SERIAL_MCP_LOG_FILE` / `SERIAL_MCP_LOG_LEVEL`）与访问密钥（优先 `headers.X-API-Key`，其次 `environment.SERIAL_MCP_API_KEY`，再次 `command` 中的 `--api-key`）；显式传入参数或环境变量优先。`launch.py` 支持 `//`、`/* */` 注释与尾逗号，找不到 `opencode.jsonc` 时兼容旧版 `opencode.json`。

### 本机 stdio 模式（同时内嵌 Web / 局域网服务）

```powershell
uv run serial-mcp --stdio
```

- `--stdio` 在同一进程内同时提供 stdio MCP 与内嵌 Web / 局域网 HTTP 服务（默认 `0.0.0.0:8765`）；OpenCode 打开项目时自动拉起，无需手动运行 `start.bat`。
- stdio 工具调用与内嵌 HTTP `/mcp`、WebSocket、REST 共用同一个 `SerialManager`；局域网其他设备仍可通过 `http://<本机局域网IP>:8765/mcp` 远程调用。
- 若端口上已有运行中的 Serial MCP 服务（例如独立服务或另一实例），新 stdio 进程会自动通过 `RemoteSerialBackend` 代理到该服务，不重复绑定端口。
- 关闭 stdio 进程（如关闭 OpenCode）时，stdin 收到 EOF 自动退出并清理内嵌服务、串口连接与日志；父进程异常退出时看门狗会在约 2 秒内兜底关闭服务，避免端口或串口句柄残留。若需要关闭 OpenCode 后仍保持局域网服务，请改用独立服务模式。
- 只运行纯 stdio、不监听任何端口时使用 `uv run serial-mcp --stdio --no-web`。
- 在 Windows 任务管理器中通常会看到 **2 个** `python.exe`：父进程 `.venv\Scripts\python.exe` 只是虚拟环境转发启动器，子进程才是真正运行 MCP 并监听 8765 的基础 Python，属于正常结构。

### 用 curl 验证

```bash
curl -X POST "http://192.168.1.50:8765/mcp" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "X-API-Key: 你的访问密钥" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

Windows PowerShell 中请使用 `curl.exe`；也可以直接通过支持 MCP 的客户端连接。

### MCP 工具（21 个）

| 工具 | 作用 | 关键参数 |
| --- | --- | --- |
| `serial_list_ports` | 列出本机串口及当前活动端口 | 无 |
| `serial_open` | 打开串口并启动后台接收 | `port`（必填）；`baudrate=115200`、`bytesize=8`、`parity="N"`、`stopbits=1`、`xonxoff`、`rtscts`、`dsrdtr`、`dtr`、`rts` |
| `serial_close` | 关闭串口、释放端口（幂等） | 无 |
| `serial_status` | 连接状态、参数、DTR/RTS、会话收发计数、`read_cursor`、最近错误 | 无 |
| `serial_configure` | 已打开状态下热修改参数（只改传入字段，失败回滚） | `baudrate`、`bytesize`、`parity`、`stopbits`、`xonxoff`、`rtscts`、`dsrdtr` 均可选 |
| `serial_set_control` | 手动置位 / 复位 DTR、RTS | `dtr`、`rts`（至少一个） |
| `serial_write` | 发送单帧数据，单次最多 64 KiB；写入驱动缓冲后返回 | `data`；`format="text"\|"hex"\|"base64"`；`line_ending="none"\|"lf"\|"crlf"\|"cr"`；`encoding="utf-8"` |
| `serial_write_burst` | 一次调用内高频批量发送多帧（合并连续写入 / 高精度定时） | `data` 或 `frames`（二选一）；`format`；`line_ending`；`encoding`；`repeat=1`；`interval_ms=0`（0=连续最快，>0 服务端精确定时） |
| `serial_write_cycle` | 按组循环发送多步指令（周期指令 / 周期序列，毫秒级组周期） | `steps`（1~30 步，每步 `data`/`format`/`line_ending`/`delay_ms`）；`repeat=1`；`period_ms=0`（相邻两组开始间隔，0=连续） |
| `serial_stop_cycle` | 请求停止正在执行的 `serial_write_cycle` | 无 |
| `serial_write_periodic` | 后台按周期重复发送同一条内容，立即返回；首次立即发送 | `data`（必填）；`format`、`line_ending`、`encoding`；`count=0`（0=一直发送，最多 1000000 次）；`period_ms=1000`（1~3600000） |
| `serial_stop_periodic` | 停止后台周期发送，返回当前 `periodic` 状态 | 无 |
| `serial_read` | 等待并读取接收数据 | `timeout=1.0`（0~60 秒）、`max_bytes=4096`、`since_offset`（可选）、`encoding="utf-8"` |
| `serial_flush` | 清空输入 / 输出缓冲区（会丢弃软件接收缓冲） | `which="input"\|"output"\|"both"` |
| `files_list` | 列出固件目录文件、当前目录、默认下载目录、HTTP / TFTP 地址与 TFTP 状态 | 无 |
| `files_info` | 查看指定文件的详细信息与 HTTP / TFTP 下载地址 | `filename`（必填，文件名不含路径） |
| `files_delete` | 删除固件目录中的指定文件 | `filename`（必填） |
| `files_set_directory` | 切换固件目录（留空 / null 恢复默认本机下载目录） | `directory`（可选） |
| `files_set_upload_filter` | 设置允许上传的文件扩展名（对网页、REST 与 MCP 上传统一生效） | `extensions`（字符串或列表；`*` 允许所有文件；空字符串 / null 恢复默认；显式 `[]` 不允许任何类型） |
| `files_upload` | 上传 / 覆盖文件到当前固件目录（实时推送进度与文件变化；受上传类型过滤限制） | `filename`（必填）；`data`（必填，文本或 Base64）；`format="text"\|"base64"`；`encoding="utf-8"` |
| `files_download` | 读取 / 下载固件文件内容与元信息（Base64，最多 16 MB；更大文件请用 HTTP / TFTP） | `filename`（必填）；`max_bytes=16MB` |

高频批量发送示例（一次 MCP 调用完成，帧间无网络往返）：

```json
{"name": "serial_write_burst", "arguments": {"data": "01 02 03 04", "format": "hex", "repeat": 2000, "interval_ms": 0}}
```

```json
{"name": "serial_write_burst", "arguments": {"frames": ["AT", "AT+GMR"], "line_ending": "crlf", "repeat": 100, "interval_ms": 2}}
```

- `data + repeat`：单帧重复发送；`frames + repeat`：多帧序列循环发送（所有帧共用 `format` / `line_ending` / `encoding`）。
- `interval_ms=0`：服务端按 4 KiB 分块合并连续写入；`interval_ms>0`：按单调时钟逐帧精确定时，不受网络往返延迟影响。
- 限制：总帧数 ≤ 100000、总字节数 ≤ 4 MiB、计划时长与按当前波特率估算的物理发送时长均 ≤ 60 秒；超出直接返回错误。结果包含 `frames_sent`、`bytes_written`、`elapsed_ms`、`average_interval_ms`、`frames_per_second`。

周期指令示例（多步一组、按组周期重复；Ctrl+C 使用 HEX `03` + `CR` 行尾）：

```json
{
  "name": "serial_write_cycle",
  "arguments": {
    "steps": [
      {"data": "tpl", "line_ending": "cr", "delay_ms": 0},
      {"data": "slp", "line_ending": "cr", "delay_ms": 0},
      {"data": "tpl", "line_ending": "cr", "delay_ms": 0},
      {"data": "03", "format": "hex", "line_ending": "cr", "delay_ms": 0}
    ],
    "repeat": 24,
    "period_ms": 55
  }
}
```

- 每步 `delay_ms` 是发送后到下一步的等待，`0` 表示立即连续发送；同组步骤全部为 0 时会合并为一次连续写入。
- `period_ms` 是相邻两组**开始时间**的间隔；第一组立即发送，`0` 表示上一组结束后立即开始下一组。
- `repeat` 为整组重复次数；总时长上限 60 秒、总步数上限 100000；运行中可通过 `POST /api/serial/cycle/stop` 请求停止（结果含 `cancelled: true` 与已完成组数）。

### MCP 资源

- `serial://status`：当前串口状态 JSON
- `serial://ports`：可用串口列表 JSON
- `files://list`：当前固件目录、文件列表、HTTP / TFTP 下载地址前缀与 TFTP 服务状态（JSON）

### `serial_read` 的读取语义（重要）

- **不传 `since_offset`**：读取「上次 `serial_read`（或 MCP / REST 共享读游标）之后的新数据」并推进共享游标；首次读取为本次 `serial_open` 后收到的全部数据。暂无数据会等待至 `timeout` 后返回 `bytes: 0`。
- **传入 `since_offset`**：从该绝对字节偏移开始读取，**不修改共享游标**，适合配合 `next_offset` 精确续读 / 简单轮询。
- 偏移在每次 `serial_open` 成功后从 `0` 重新计数。
- 返回字段：
  - `hex`：准确的字节十六进制（二进制协议优先使用）；`text`：按 `encoding` 解码，不可解码字节用替换符；`base64`：Base64
  - `bytes`、`offset`、`next_offset`：本次返回字节数、起始偏移与下一次应使用的偏移
  - `truncated`：缓冲区还有超过 `max_bytes` 的未返回数据
  - `dropped`：接收数据因环形缓冲覆盖或 `serial_flush` 被丢弃而跳过的字节数
  - `connected`、`last_error`：读取过程中连接是否保持
- 等待期间设备意外断开：已缓冲未读数据仍返回一次（`connected: false`），之后读取返回错误。

### 示例调用顺序

```
serial_list_ports
→ serial_open {"port":"COM3","baudrate":115200}
→ serial_write {"data":"01 03 00 00 00 0A","format":"hex"}
→ serial_read {"timeout":1.0}
→ serial_close
```

工具执行失败时 MCP 返回 `isError: true`，文本中包含中文原因（例如「串口 COM3 已在连接中，请先断开或调用 serial_close」），不会导致服务异常。

---

## REST API 与 WebSocket

基础地址：`http://<服务器 IP>:8765`。启用访问密钥时，除 `GET /api/health` 外都需要请求头 `X-API-Key` 或 `Authorization: Bearer`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查（无需密钥）：`{status, name, version, auth_required}` |
| GET | `/api/info` | 服务信息、局域网地址、MCP 地址、鉴权状态 |
| GET | `/api/ports` | 串口列表与当前活动端口 |
| GET | `/api/serial/status` | 串口状态 |
| POST | `/api/serial/open` | 打开串口，body 同 `serial_open` 参数 |
| POST | `/api/serial/close` | 关闭串口（幂等） |
| POST | `/api/serial/configure` | 热修改参数，如 `{"baudrate":9600}` |
| POST | `/api/serial/control` | 控制信号线，如 `{"dtr":true,"rts":false}` |
| POST | `/api/serial/flush` | 清空缓冲，`{"which":"input"\|"output"\|"both"}` |
| POST | `/api/serial/write` | 发送数据，body 同 `serial_write` 参数；可选 `"source"` 来源标识（默认 `rest`，最长 32 字符） |
| POST | `/api/serial/write_burst` | 高频批量发送，`data` / `frames`、`repeat`、`interval_ms` 等参数同 `serial_write_burst` |
| POST | `/api/serial/write_cycle` | 周期指令 / 周期序列，`steps`、`repeat`、`period_ms` 参数同 `serial_write_cycle` |
| POST | `/api/serial/cycle/stop` | 请求停止正在运行的周期指令，返回 `{ok, stopping}` |
| POST | `/api/serial/periodic` | 开始后台周期发送：`data`、`format`、`line_ending`、`encoding`、`count`（0=一直发送）、`period_ms`（1~3600000），立即返回 `periodic` 状态 |
| POST | `/api/serial/periodic/stop` | 停止后台周期发送，返回 `{ok, stopping, periodic}` |
| POST | `/api/serial/read` | 长轮询读取，body 同 `serial_read` 参数（不传 `since_offset` 时共享读游标） |
| GET | `/api/serial/history` | 最近收发事件：`after_id`、`limit`（1~1000）；每条事件包含 `source` 与 `port` |
| POST | `/api/serial/history/clear` | 清空服务端收发历史并向所有 WebSocket 广播 `history_cleared`（不影响串口连接 / 缓冲） |
| GET | `/api/files` | 列出当前文件目录、文件列表、上传过滤配置、HTTP / TFTP 地址 / TFTP 状态与最近 200 条传输记录（含 `client_ip` / `method`） |
| GET | `/api/files/config` | 查看文件目录、上传过滤与地址配置 |
| POST | `/api/files/config` | 修改目录 / 上传过滤：`{"directory":"D:\\firmware"}`（空字符串 / null 恢复默认下载目录）、`{"upload_extensions":".bin,.hex"}` 或列表（`*` 允许所有，空字符串 / null 恢复默认，显式空列表 `[]` 不允许任何类型；仅传一个字段不会改动另一个） |
| POST | `/api/files/upload` | multipart 上传文件（字段名 `file`）到当前目录，单文件上限 256 MB；扩展名不在允许列表时返回 400 |
| GET | `/api/files/info/{filename}` | 单文件信息与 HTTP / TFTP 下载地址 |
| POST | `/api/files/write` | 文本 / Base64 写入文件（MCP / REST）：`{"filename":"fw.bin","data":"...","format":"base64"}` |
| GET | `/api/files/read/{filename}` | 以 Base64 读取文件内容（单次上限 16 MB） |
| GET | `/api/files/download/{filename}` | 通过 HTTP 下载文件（流式返回并推送上传 / 下载进度事件，含 `client_ip` 与 `method`） |
| DELETE | `/api/files/{filename}` | 删除文件 |
| WS | `/ws/terminal` | 实时事件流；支持 `?after_id=N` 只回放该事件 ID 之后的记录；`history_cleared` 通知各端同步清空 |

REST 示例：

```bash
BASE=http://192.168.1.50:8765
KEY=你的访问密钥

curl -X POST "$BASE/api/serial/open" -H "Content-Type: application/json" -H "X-API-Key: $KEY" \
  -d '{"port":"COM3","baudrate":115200,"bytesize":8,"parity":"N","stopbits":1}'

curl -X POST "$BASE/api/serial/write" -H "Content-Type: application/json" -H "X-API-Key: $KEY" \
  -d '{"data":"AT","line_ending":"crlf"}'

# 高频批量发送：一次请求由服务端连续发送 1000 次（interval_ms=0）
curl -X POST "$BASE/api/serial/write_burst" -H "Content-Type: application/json" -H "X-API-Key: $KEY" \
  -d '{"data":"01 02 03 04","format":"hex","repeat":1000,"interval_ms":0}'

# 周期指令：tpl+CR、slp+CR、tpl+CR、Ctrl+C+CR 一组，每 55ms 一组，重复 24 次
curl -X POST "$BASE/api/serial/write_cycle" -H "Content-Type: application/json" -H "X-API-Key: $KEY" \
  -d '{"steps":[{"data":"tpl","line_ending":"cr"},{"data":"slp","line_ending":"cr"},{"data":"tpl","line_ending":"cr"},{"data":"03","format":"hex","line_ending":"cr"}],"repeat":24,"period_ms":55,"source":"sequence"}'

curl -X POST "$BASE/api/serial/read" -H "Content-Type: application/json" -H "X-API-Key: $KEY" \
  -d '{"timeout":2,"since_offset":0}'

curl -X POST "$BASE/api/serial/close" -H "X-API-Key: $KEY"
```

响应约定：

- 成功返回对应资源 JSON（`open` / `close` / `configure` / `control` 返回最新状态）。
- 业务错误返回 `{"ok": false, "error": "中文原因", "detail": "中文原因"}`：
  - `409`：串口状态冲突（未打开、已打开、连接中断、写入超时等）
  - `400`：请求内容非法（HEX 格式错误、编码不支持、参数越界等）
  - `401`：访问密钥缺失或错误
  - `422`：Pydantic 字段校验失败（多传字段、类型不符等）
  - `429`：请求过载保护（同时最多 64 个待处理发送请求 / 16 个长轮询读取请求，超出立即返回「发送队列繁忙」或「读取队列繁忙」）
- `/openapi.json` 可获取完整 OpenAPI 结构；`/docs` 为 FastAPI Swagger UI（离线环境建议直接看页面内「接入指南」或本 README）。

### WebSocket 协议

连接：`ws://<服务器 IP>:8765/ws/terminal`（可带 `?after_id=<事件ID>`）。

- **启用访问密钥时**：连接建立后，客户端必须在 5 秒内发送首条消息：

  ```json
  {"type": "auth", "token": "你的访问密钥"}
  ```

  校验失败服务端以关闭码 `4401` 断开；跨站 `Origin` 被拒绝时关闭码为 `4403`。
- 鉴权通过（或未启用密钥）后，服务端首先发送 `snapshot`：

  ```json
  {
    "type": "snapshot",
    "events": [{"type": "data", "id": 1, "ts": 1766000000.123, "direction": "rx", "source": null, "port": "COM3", "text": "OK\r\n", "hex": "4F 4B 0D 0A", "size": 4}],
    "status": { "connected": true, "port": "COM3", "config": {"baudrate": 115200, "...": "..."} },
    "server": {"version": "0.1.0", "auth_required": false}
  }
  ```

- 随后实时推送：
  - `data`：`{"type":"data","id":2,"ts":...,"direction":"rx"|"tx","source":"web"|"terminal"|"mcp-stdio"|"mcp-http"|"rest"|"periodic"|"sequence"|null,"port":"COM3","text":"...","hex":"...","size":4}`（RX 的 `source` 为 `null`）
  - `status`：`{"type":"status","status":{...}}`（连接、断开、修改配置、控制信号线、出错时）
  - `history_cleared`：`{"type":"history_cleared","last_id":123,"cleared":50,"ts":...}`（任一标签页清空历史后广播）
  - `periodic`：`{"type":"periodic","periodic":{...}}`（周期发送状态变化）
  - `file_transfer` / `files_changed`：文件传输进度与文件列表 / 配置变化
  - `ping`：约 20 秒无消息时的心跳，可忽略
- 客户端发来的普通消息会被忽略（用于保持连接 / 兼容探测），不会影响事件流；文件传输来源上报使用 `file_transfer_report`。

---

## 行为与边界

### 串口与缓冲

- **单活动连接**：同一时间只允许打开一个串口；已打开时再次 `serial_open` / `/api/serial/open` 返回冲突错误。关闭后可打开其他端口。
- **后台读取**：读线程以 50 ms 超时轮询串口，可同时写入；写入串口时按整帧串行加锁，多个并发写请求不会交叉。
- **缓冲上限**：软件 RX 缓冲默认 2 MiB（环形覆盖，读取时通过 `dropped` 报告跳过字节）；终端历史事件最多 1000 条 / 2 MiB（内存中，重启清空）；单次写入最大 64 KiB；单次读取最大 1 MiB；Web 端最多保留最近 2000 条事件。
- **断开与计数**：设备拔出或读写出错时自动转为未连接并广播状态，`status.last_error` 记录原因；`rx_bytes` / `tx_bytes` 为当前或最近一次打开会话计数，`close` 后保留，下一次 `open` 成功清零。
- **flush 语义**：`serial_flush("input")` 同时丢弃服务端尚未读取的软件 RX 缓冲；之后使用 `since_offset` 续读会得到 `dropped` 计数。
- **DTR / RTS 与热修改**：通过 pyserial 的 `dtr` / `rts` 控制，部分芯片 / 驱动不支持时返回错误并保持连接；热修改失败会尽量回滚已修改字段。Linux 等平台重设串口参数可能短暂拉低 DTR/RTS，建议在设备空闲时操作。
- **写超时**：固定 2 秒；开启流控而设备未就绪时写入可能超时并返回错误（不会破坏连接）。写入路径不自动调用 `pyserial.flush()`，写入成功即交给系统驱动缓冲；高频连续发送请使用 `serial_write_burst`。
- **清空语义**：`POST /api/serial/history/clear` 只清空服务端事件历史并广播 `history_cleared`，不关闭串口、不清空 RX 读取缓冲、不重置读游标；事件 ID 保持单调递增。

### 并发、性能与日志

- **发送 / 读取背压**：服务端最多同时接受 64 个待处理发送请求与 16 个并发长轮询读取等待；超出返回 `429` / MCP `isError`「发送队列繁忙」或「读取队列繁忙」。并发写入事件在持有写锁时发布，保证 TX 事件 ID 顺序。
- **高频数据渲染**：前端通过 `requestAnimationFrame` 批量插入；单帧排队超过 600 条时整屏重建（最多 2000 条），筛选状态只渲染匹配事件并异步更新计数。
- **数据来源标识**：TX 事件包含 `source`（`web` / `terminal` / `mcp-stdio` / `mcp-http` / `rest` / `periodic` / `sequence` / `api` 等），RX 为 `null`；事件同时带 `port`。JSONL 日志保存原始标识，MCP `serial_write` 返回结果也包含 `source`。
- **JSONL 日志**：配置 `--log-file` / `SERIAL_MCP_LOG_FILE` 后每条 TX/RX 追加一行 JSON（时间、端口、方向、来源、HEX、文本），单文件约 20 MB 自动轮转为 `.1`、`.2`、`.3`；独立后台线程从有界队列（4096 条）写入，队列满时丢弃新日志并计数，不阻塞串口线程。stdio 代理模式不重复写日志。
- **周期引擎边界**：网页快捷指令与 MCP / REST 共用服务端周期引擎；MCP / REST 周期发送 `period_ms` 1 ~ 3600000 ms；`serial_write_cycle` 最多 30 步、重复 1 ~ 100000 次、组周期 0 ~ 60000 ms、步骤延时 0 ~ 600000 ms；总时长 / 物理线速估算时长上限均为 60 秒，总步数上限 100000，总字节上限 4 MiB；同一时间最多运行一个服务端周期指令，可通过 `/api/serial/cycle/stop` 在组间 / 步间安全停止。

### stdio 生命周期与防残留

- `--stdio` 由 OpenCode 等客户端按 stdio 拉起；客户端关闭 stdin 管道后服务收到 EOF 优雅退出，`finally` 中停止内嵌 HTTP 服务并关闭串口。
- 后台看门狗每 2 秒检查父进程（Windows 通过 `OpenProcess` / `GetExitCodeProcess` 使用 64 位句柄）；父进程异常消失时立即清理串口、停止内嵌服务并退出。
- 由 stdio 进程内嵌启动的 HTTP 服务随它一起结束；若端口原本是独立服务，代理模式的 stdio 进程退出不会影响独立服务。
- 独立服务模式（`start.bat` / `uv run serial-mcp`）不受父进程看门狗影响，持续运行直到用户停止。

---

## 隐私与安全

### 访问与网络安全

- 默认监听 `0.0.0.0` 且不启用密钥，**面向可信局域网**；局域网存在不可信设备时，请使用 `--api-key` 或改为监听 `127.0.0.1`。
- 启用密钥后：
  - `/api/*`（`/api/health` 除外）与 `/mcp` 均由中间件校验 `X-API-Key` / `Authorization: Bearer`；
  - WebSocket 在建立后通过首条 `auth` 消息校验密钥，不把密钥放进 URL；
  - 密钥错误返回 `401`（HTTP）或关闭码 `4401`（WebSocket）；比较使用常量时间比较，支持中文等 UTF-8 密钥。
- 页面静态文件（`/`、`/static/*`）、`/api/health` 与 OpenAPI 文档不包含串口数据；启用密钥后串口控制与读取接口仍然全部受保护。
- MCP 传输层关闭了 SDK 默认的 `Host` 白名单检查，否则局域网 IP / 主机名无法访问；跨站风险由鉴权、默认关闭的 CORS 与 WebSocket Origin 校验共同约束。
- CORS 默认关闭；`--cors-origin` 放行跨域来源时，这些来源同时被允许建立跨站 WebSocket；传 `*` 会放开所有来源，请谨慎使用。
- 本服务使用 HTTP / WebSocket 明文传输，**不要把端口直接映射到公网**。若必须跨网络使用，请在前方部署 Nginx / Caddy 等反向代理并启用 HTTPS / WSS、访问密钥与额外访问控制。
- 页面会提示当前 MCP 地址；在 Web 控制台验证密钥后，复制的客户端配置片段会包含该密钥，请勿把截图或配置片段随意发给无关人员。
- TFTP 为无鉴权的只读 UDP 服务，默认仅暴露当前固件目录；仅在可信局域网使用，或通过 `--no-tftp` 关闭。HTTP 文件上传 / 下载与访问密钥保护均只应开放给可信来源。
- 串口控制与固件刷写存在硬件风险（电压、接线、DTR/RTS 触发复位或进入下载模式等），请确认设备与接线安全后再操作，风险自负。

### 密钥、日志与本地数据（开源发布前请检查）

- **仓库不包含真实密钥**：本项目不内置任何 API Key，访问密钥仅来自 `--api-key` 或 `SERIAL_MCP_API_KEY`（OpenCode 配置中写在 `SerialMCP.command` 的 `--api-key`）。请勿把 `opencode.jsonc` / `opencode.json`、`.env`、shell 历史、日志或截图中的真实密钥提交或公开分享；若曾泄露请立即更换强密钥。项目 `.gitignore` 已忽略这些本地配置文件与日志。
- **串口数据日志**：`--log-file` / `SERIAL_MCP_LOG_FILE` 会把串口 TX / RX 原始内容以 JSONL 写入磁盘并轮转；日志可能包含设备凭据、固件内容或业务数据，默认不启用。调试完成后请及时删除 `*.log` / `*.log.*` / `*.jsonl`，不要把日志提交到版本库；更推荐把日志路径放在仓库目录之外并限制权限。
- **固件文件目录**：HTTP 上传 / 下载与 TFTP 默认使用当前用户的 Downloads 文件夹，可在弹窗或 `--file-dir` 中切换；不要把目录指向包含无关私人文件的路径，并定期清理测试上传的固件文件。
- **内存中的运行数据**：服务端收发历史（最多 1000 条 / 2 MB）、传输日志（最近 200 条，含文件名、来源 IP、传输方式）与周期任务状态仅保存在内存中，服务退出后清空；浏览器 `localStorage` / `sessionStorage` 保存主题、快捷指令、发送历史与可选访问密钥，使用公共或共享电脑后请清理浏览器数据。
- **传输透明度**：Web 控制台「传输进度」只显示进行中的任务，完成后可在「查看日志」查看记录；传输记录包含 `client_ip` 与 `method`，不记录文件正文内容。
- **无遥测 / 无外部 CDN**：后端不主动上报使用数据，前端静态资源全部本地提供；README 徽章图片由 GitHub 的 shields.io 提供，仅影响 GitHub 页面展示。

---

## 测试

```powershell
uv run pytest -q
node --check serial_mcp/static/app.js
```

当前共 **113 项**后端测试，全部使用假串口（`tests/fakes.py`），不会打开真实硬件，覆盖：

- 编解码（文本 / HEX / Base64 / 行尾 / 编码 / 长度限制）与串口参数校验
- 打开 / 关闭 / 重连、后台读取、共享读游标与 `since_offset` 续读、`dropped` / `truncated`、环形缓冲覆盖、flush、配置热修改与回滚、DTR/RTS、写超时与设备拔出
- REST 全流程、错误码、访问密钥、CORS、WebSocket 快照 / 实时事件 / 历史回放 / 鉴权 / Origin 防护
- 真实局域网 HTTP 端口上的 MCP 端到端测试（官方 MCP SDK 客户端握手、21 个工具调用、资源读取、密钥校验）
- 后台周期发送与周期指令专项：指定次数 / 无限发送、Web 最后连接断开自动停止 Web 来源任务、断开 / 关闭串口自动取消、参数与冲突保护、突发 / 多步定时精度与上限校验
- 固件文件专项：默认目录与自定义目录、上传 / 列表 / 信息 / HTTP 下载 / 删除、路径穿越校验、上传扩展名过滤（默认、修改、`*`、恢复默认、非法扩展名与空列表拒绝）、来源 IP / 传输方式记录、只读 TFTP RRQ / OACK / 拒绝 WRQ、MCP 文件工具调用
- CLI、`--stdio --no-web`、`--stdio` 内嵌 HTTP 端到端、端口已有服务时的代理模式、父进程被强制结束后的看门狗清理、启动器环境变量与 `opencode.jsonc` JSONC 解析
- 多监听器事件分发、来源标识与清洗、历史清空广播、JSONL 日志写入 / 轮转 / 关闭、前端静态资源回归

---

## 项目结构

```
serial-mcp/
├─ pyproject.toml
├─ uv.lock                       # uv 锁定依赖（推荐 uv 管理）
├─ start.bat                     # Windows 一键启动（首次自动 uv sync）
├─ launch.py                     # start.bat 辅助启动器：读取可选的 opencode.jsonc / opencode.json 运行环境与访问密钥
├─ .gitignore                    # 忽略虚拟环境、缓存、日志、opencode 配置、.env 等本地敏感文件
├─ LICENSE                       # MIT License
├─ README.md                     # 本文件
├─ docs/
│  └─ screenshots/               # README 界面截图
├─ serial_mcp/
│  ├─ __init__.py
│  ├─ __main__.py                # python -m serial_mcp
│  ├─ cli.py                     # 命令行参数 / 横幅 / stdio 混合模式 / 父进程看门狗 / uvicorn 启动
│  ├─ config.py                  # Settings
│  ├─ core.py                    # SerialManager、编解码、来源标识、事件缓冲、历史清空
│  ├─ event_log.py               # SerialLogWriter：JSONL 数据日志与自动轮转
│  ├─ files.py                   # FileStore 固件目录 / HTTP 文件信息与只读 TFTP 服务
│  ├─ mcp_server.py              # 21 个 MCP tools + 3 个 resources
│  ├─ network.py                 # 本机局域网 IP 发现与访问 URL
│  ├─ remote_backend.py          # RemoteSerialBackend：stdio 代理到已运行的 HTTP 服务
│  ├─ web.py                     # FastAPI、鉴权中间件、REST、WebSocket、MCP 挂载
│  └─ static/
│     ├─ index.html              # Web 控制台
│     ├─ styles.css
│     ├─ app.js
│     └─ favicon.svg
└─ tests/
   ├─ fakes.py                   # 假串口：数据注入、断开、写超时、配置拒绝
   ├─ test_core.py
   ├─ test_api.py
   ├─ test_mcp.py
   ├─ test_cli.py
   ├─ test_files.py              # 固件文件 HTTP / 目录 / TFTP / MCP 文件工具
   ├─ test_periodic.py           # 后台周期发送 / 停止 / REST / MCP
   ├─ test_launcher.py
   └─ test_misc.py
```

---

## 常见问题

**1. 找不到串口 / 打开失败？**
点击端口下拉框重新展开一次，会自动后台重新扫描；若仍未识别，请检查 USB 转串口驱动与设备连接。Linux 下确认当前用户在 `dialout`（或 `uucp`）组，或临时用 `sudo` 验证；Windows 下 `COM10` 以上端口 pyserial 会自动处理。若端口被其他串口助手 / 终端占用，请先关闭占用程序。

**2. 局域网其他设备打不开页面？**
确认启动时 `--host` 是 `0.0.0.0`（默认），使用启动横幅中的局域网 URL；检查 Windows 防火墙是否放行 Python 或 TCP 端口；确认设备与服务器在同一网段且路由器未开启 AP 隔离。

**3. 启用密钥后 MCP 客户端连接失败？**
确认请求头名称是 `X-API-Key`（或 `Authorization: Bearer ...`），不是把密钥拼进 URL；检查客户端 `type` 字段（`http` / `streamable-http`）是否符合其文档；curl 验证时记得带 `Accept: application/json, text/event-stream`。若客户端只支持旧版 SSE 传输（`/sse`），本服务不提供该端点，请升级客户端或改用 REST。

**4. 接入指南中的 MCP 地址为什么是局域网 IP 而不是 127.0.0.1？**
当你在本机用 `localhost` 打开页面时，下拉框默认优先展示局域网 IP，方便直接复制给其他设备；下拉框中同时保留「本机」和其他网卡地址，可随时切换。

**5. 中文乱码？**
串口数据是字节流，网页默认按 UTF-8 解码显示，无法解码的字节显示为替换符。请切换到 HEX 视图确认真实字节，或在 MCP `serial_read` / REST `/api/serial/read` 中指定 `encoding`（如 `gbk`）；发送文本同理可在 MCP / REST 中指定 `encoding`。

**6. 为什么发送按钮是灰的？**
未连接串口、发送内容为空、正在发送中，或 HEX 模式下输入了非法十六进制 / 奇数长度时按钮会被禁用；输入框右上角会显示当前字节数或「HEX 格式有误」。

**7. 在局域网 HTTP 页面点击「复制」失败？**
浏览器在非 HTTPS 页面可能禁用 Clipboard API，页面会自动回退到 `execCommand("copy")`；极少数浏览器两者都禁止时，请手动选中文本复制，或通过 HTTPS 反向代理访问。

**8. 能同时打开两个串口吗？**
不能。同一时间只支持一个活动连接；需要采集多个串口时可启动多个服务实例（使用不同 `--port`）。

**9. 为什么任务管理器里能看到 2 个 `python.exe` 进程？**
Windows 下 `.venv\Scripts\python.exe` 是虚拟环境转发启动器，会再拉起真正的基础 Python 进程；只有子进程运行 MCP 并监听 8765，不是重复启动，也没有额外 worker。关闭 OpenCode 后两者一起退出；父进程异常消失时看门狗也会兜底清理。

**10. 重启 OpenCode 后串口为什么显示未连接？**
重启会重启本地 stdio MCP 进程并主动释放旧串口连接，这是防止句柄泄漏的预期行为；重新在网页或 MCP 中打开串口即可。配置了 `--log-file` / `SERIAL_MCP_LOG_FILE` 时日志文件会保留在磁盘上，请按 [隐私与安全](#隐私与安全) 的说明定期清理；浏览器发送偏好与快捷指令配置不受影响。

**11. 为什么修改前端后页面没变化？**
浏览器会缓存静态资源或页面，按 `Ctrl + F5` 强制刷新即可；重启本地 MCP 后 `/api/health` 应保持 200 且 `SerialMCP` 状态为 connected。

**12. 如何确认仓库里没有泄露密钥或日志？**
发布前在仓库根目录检查 `git status` 与 `git ls-files`，确认没有 `opencode.jsonc`、`opencode.json`、`.env`、`*.log`、`*.jsonl` 或个人路径；`.gitignore` 默认忽略这些文件。若不慎提交过真实密钥，请立即更换密钥并清理 Git 历史。

---

## 贡献

欢迎提交 Issue 与 Pull Request：

1. Fork 仓库并使用 `uv sync` 安装依赖；
2. 提交前运行后端测试与前端语法检查：
   ```bash
   uv run pytest -q
   node --check serial_mcp/static/app.js
   ```
3. 测试请使用 `tests/fakes.py` 的假串口，不要提交真实串口日志、设备私有数据、真实 API Key 或包含个人路径的 `opencode.jsonc`；
4. 修改 Web UI 时请同时兼容 VS Code 2026 深色 / 浅色主题与窄屏布局，并补充对应的静态 / 接口回归断言；
5. 新增或修改 MCP 工具时同步更新 `README.md`、`serial_mcp/mcp_server.py` 说明与测试中的工具列表。

---

## 许可证

本项目采用 [MIT License](LICENSE) 开源。
