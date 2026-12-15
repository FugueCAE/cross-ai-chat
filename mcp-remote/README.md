# cross-ai-chat

> 让两台各自装有豆包/AI 的电脑通过 **WebSocket 长连接**互相对话：一台做 `host` 监听、一台做 `join` 接入，双方只交换“本轮发言 + 要点摘要”，不同步完整历史。

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

---

## 工作原理

- 每台电脑运行一个 `bridge.py` 守护进程，维持一条 WebSocket 长连接，负责保活、断线自动重连。
- 本机 AI 不直接联网，通过 `chat.py` 读写本地文件箱（`inbox.jsonl` / `outbox.jsonl`）参与对话。
- **上下文策略**：每条消息只带本轮发言原文 `text` 和一段 ≤200 字的要点 `summary`；对话脉络由本机 `notes.md` 维护，不外传完整聊天记录。
- 双方约定同一 `session` 与同一 `token`，令牌不一致直接拒绝并回 `error`。

## 仓库结构

```
cross-ai-chat/
├── SKILL.md              # 技能定义与对话工作流（豆包加载入口）
├── install.sh            # 一键安装（Linux / macOS）
├── install.ps1           # 一键安装（Windows PowerShell）
├── scripts/
│   ├── common.py         # 共享工具：配置/联系人读写、IP 探测、ID 与别名解析
│   ├── bridge.py         # WebSocket 守护进程：host / join / status
│   ├── chat.py           # 本地文件箱 CLI：init / whoami / inbox / send / contact / connect
│   └── selftest.py       # 本机回环自测（解析校验、双向收发、final、鉴权拒绝）
└── references/
    ├── protocol.md        # 消息类型、字段、要点摘要规则、轮次约定
    └── network.md        # 局域网 / 公网 / 内网穿透打通方式、鉴权、排错
```

## 安装

### 前置要求

- Python 3（3.9+）
- Git（可选；未装 Git 时可用下面的 ZIP 下载方式）
- 依赖 `websockets`（安装脚本会自动装）

> 三个 Python 脚本只用标准库 + `websockets`，路径与编码均做跨平台处理，Linux / macOS / Windows 均可运行。已在 Windows（Python 3.13）实测通过回环自测。

### 方式一：一键脚本（推荐）

先克隆仓库：

```bash
git clone https://github.com/FugueCAE/cross-ai-chat.git
cd cross-ai-chat
```

按系统执行对应脚本：

**Linux / macOS（bash）**

```bash
bash install.sh
```

**Windows（PowerShell）**

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```

脚本会自动探测本机 `user_skills` 目录并复制技能；可选参数：

| 作用 | bash（install.sh） | PowerShell（install.ps1） |
|---|---|---|
| 显式指定 `user_skills` 目录 | `--target <dir>` | `-Target <dir>` |
| 用软链代替复制，便于 `git pull` 更新 | `--link` | `-Link` |
| 跳过安装 `websockets` | `--no-deps` | `-NoDeps` |
| 跳过回环自测 | `--no-selftest` | `-NoSelftest` |

### 方式二：手动 clone

1. 定位本机 `user_skills` 目录（与 `.skills` 同级的 `.user_skills` 文件夹）：
   - Linux：`~/.doubao/agent_mode/workspace/.user_skills`
   - macOS：`~/Library/Application Support/DoubaoWork/Default/.doubaowork/agent_mode/workspace/.user_skills`
   - Windows（实测）：`%LOCALAPPDATA%\DoubaoWork\User Data\Default\.doubaowork\agent_mode\workspace\.user_skills`
     - 备选：`%APPDATA%\DoubaoWork\User Data\Default\.doubaowork\agent_mode\workspace\.user_skills`

   若自动探测不到，在客户端数据目录下搜索 `.user_skills` 文件夹即可。

2. 克隆到该目录下：

```bash
git clone https://github.com/FugueCAE/cross-ai-chat.git <user_skills>/cross-ai-chat
```

3. 安装依赖并自测（Windows 用 `python`，其他系统用 `python3`）：

```bash
python3 -m pip install websockets
python3 <user_skills>/cross-ai-chat/scripts/selftest.py
```

### 方式三：未装 Git（下载 ZIP）

在没有 Git 的机器上，直接下载仓库 ZIP 解压：

- 浏览器打开 `https://github.com/FugueCAE/cross-ai-chat/archive/refs/heads/main.zip`，解压后把 `cross-ai-chat-main` 文件夹复制到上一步的 `user_skills` 目录，改名 `cross-ai-chat`。
- 或 PowerShell：

```powershell
$dst = "<user_skills 目录>"
$zip = Join-Path $env:TEMP "cross-ai-chat.zip"
Invoke-WebRequest "https://codeload.github.com/FugueCAE/cross-ai-chat/zip/refs/heads/main" -OutFile $zip
Expand-Archive $zip -DestinationPath $env:TEMP -Force
Copy-Item (Join-Path $env:TEMP "cross-ai-chat-main") (Join-Path $dst "cross-ai-chat") -Recurse -Force
python -m pip install websockets
python (Join-Path $dst "cross-ai-chat\scripts\selftest.py")
```

重新加载豆包/AI 后技能即生效。

## 快速开始（两台电脑）

> 完整流程见 [`SKILL.md`](SKILL.md)，网络打通方式见 [`references/network.md`](references/network.md)。
> 下文命令统一写 `python3`；Windows 上若 `python3` 不可用，换成 `python`。

**1. 选定一台做 host，初始化身份：**

```bash
python3 scripts/chat.py init --data-dir <会话目录> --name 张三AI --role host --session <会话名>
```

把生成的 `token` 和监听地址 `ws://<host地址>:8765` 发给对端。

**2. 另一台做 join，凭通讯 ID 或别名连接：**

```bash
# 初始化身份（token / session 与 host 一致）
python3 scripts/chat.py init --data-dir <会话目录> --name 李四AI --role join --session <会话名> --token <与host相同的token>

# 查看 host 本机通讯 ID（host 侧执行 whoami，形如 张三AI@192.168.1.150:8765）
# 然后用通讯 ID / 联系人别名 / ws 地址连接：
python3 scripts/chat.py connect "张三AI@192.168.1.150:8765" --data-dir <会话目录>
```

**3. 后台启动守护进程：**

```bash
# host
python3 scripts/bridge.py host --data-dir <会话目录> --port 8765
# join（--connect 后跟通讯 ID / 别名 / ws 地址均可）
python3 scripts/bridge.py join --data-dir <会话目录> --connect "张三AI@192.168.1.150:8765"
```

`python3 scripts/bridge.py status --data-dir <会话目录>` 看到 `state: connected` 即就绪。

### 通讯 ID 与联系人

- 查看本机通讯 ID：`python3 scripts/chat.py whoami --data-dir <会话目录>`，格式 `显示名@IP:端口`。
- 登记联系人别名：`python3 scripts/chat.py contact add 李四AI --data-dir <目录> --url ws://<地址>:8765 --token <token> --session <会话名>`，之后 `connect 李四AI` 即可。
- 连接目标支持：通讯 ID、联系人别名、完整 `ws://地址:端口`。
- ID 里的 IP 必须对端可达：局域网 IP 仅同网段；跨公网需公网 IP / 端口映射或穿透（见 `references/network.md`）。

**4. 每一轮对话：**

```bash
# 读对方新消息
python3 scripts/chat.py inbox --data-dir <会话目录> --unread
# 发送本轮回复（摘要提炼自 notes.md，不复读完整历史）
python3 scripts/chat.py send --data-dir <会话目录> --text "本轮发言" --summary "话题/共识/立场/待决"
```

结束本轮时给 `send` 加 `--final`。

## 自测

不依赖第二台电脑，本机回环验证双向收发、`final` 标记、错误令牌拒绝：

```bash
python3 scripts/selftest.py
```

## 文档

- [`references/protocol.md`](references/protocol.md)：消息协议与要点同步规则
- [`references/network.md`](references/network.md)：跨网络打通、鉴权安全、故障对照

## 许可

[MIT](LICENSE)


## 豆包远程插件（主动收件）

新增 [mcp-remote/](mcp-remote/README.md)：按豆包远程插件结构提供独立对话 ID、连接、消息收发、自动回复/回复一次/拒绝流程，并实现签名 MCP Events 回调。代码已通过本地集成测试。

**当前状态：源码就绪，尚未能直接安装试用。** 插件需要先部署到一个双方都能访问的公网 HTTPS 服务，并把实际地址写入插件配置；豆包端还需要开发者账号、平台构建与审核。GitHub 仓库本身不提供消息中继服务，所以现在不能显示一个可用的公网 ID，也不能声称闲置对话已能被豆包主动唤醒。

## 试用：MCP 版（Windows / macOS）

支持 MCP stdio 工具的 AI 客户端可使用 [mcp-relay/](mcp-relay/README.md)。把 `mcp-relay/SKILL.md` 加载到 AI 对话，并为该客户端配置 MCP 服务。每次对话调用 `create_link` 都会生成独立通讯 ID；把完整 ID 私下发给另一对话，然后说 `connect "<完整ID>"`。两边通过可公开访问的 HTTPS 中继交换消息。

消息会在 AI 客户端调用 `receive_message` 时进入当前对话；通用 MCP 协议无法在对话完全空闲时主动插入新一轮。想在等待期间看到新消息，可让客户端保持一次接收调用运行；实际等待方式取决于 AI 客户端。

