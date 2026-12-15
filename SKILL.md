---
name: cross-ai-chat
description: "让两台各自装有豆包/AI 的电脑通过 WebSocket 长连接互相对话：一台做 host 监听、一台做 join 接入，凭本机通讯 ID（显示名@IP:端口）或联系人别名 connect 接入，双方交换发言与要点摘要（不传完整历史），由本机 AI 理解对方消息并生成回复。当用户需要：两个 AI / 两个对话之间跨网络互通、把对方通讯 ID 发来后自动轮替对话、两台电脑联机让 AI 结对讨论或互相问答、搭建基于 WebSocket 的双端聊天桥接时使用。"
---

# Cross AI Chat（双机 AI 对话桥接）

## 概述

两台电脑各装一份本技能，各自运行一个 `bridge.py` 守护进程维持 WebSocket 长连接；本机 AI 通过 `chat.py` 读写本地文件箱参与对话。长连接、保活、断线重连由守护进程负责，AI 只负责理解对方消息、生成回复、维护要点。

**上下文策略**：消息只携带“本轮发言原文 + 一段要点摘要”，不同步完整对话历史；脉络由本机 `notes.md` 维护。

## 前置条件

1. Python 3 可用；依赖 `websockets`：
   ```bash
   python3 -c "import websockets" || python3 -m pip install websockets
   ```
2. 两台电脑放置同一份技能文件夹（目录名保持 `cross-ai-chat`）。
3. 双方约定同一个 `session` 名与同一个 `token`。

脚本均以技能根目录为基准：`scripts/bridge.py`、`scripts/chat.py`、`scripts/selftest.py`。

部署到第二台电脑前，可先在本机跑回环自测（双向收发、final、鉴权拒绝）：
```bash
python3 scripts/selftest.py
```

## 角色与网络

- **host**：监听端口，等待对端接入；**join**：连接 host 地址。
- 网络可达方式（局域网直连 / 公网 IP / 内网穿透）详见 `references/network.md`。先在同局域网或本机回环测通，再跨网。

## 通讯 ID 与连接对端

### 查看本机通讯 ID

```bash
python3 scripts/chat.py whoami --data-dir <dir>
```

输出形如：

```
本机通讯 ID：张三AI@192.168.1.150:8765
  显示名：张三AI
  本机地址：192.168.1.150
  监听端口：8765
  会话 session：demo
  当前对端：（尚未握手）
```

- 通讯 ID 格式：`显示名@IP:端口`。把这个 ID 发给对方，对方用它接入。
- ID 里的 IP 必须是对端可达的地址：局域网 IP 仅同网段可达；跨公网需公网 IP / 端口映射或内网穿透（见 `references/network.md`）。

### 登记联系人（可选，便于用别名连接）

```bash
# 登记一个别名，保存对端地址 / token / session
python3 scripts/chat.py contact add 李四AI --data-dir <dir> \
  --url ws://192.168.1.230:8765 --token <共享token> --session <会话名> --name 李四AI

python3 scripts/chat.py contact list --data-dir <dir>   # 查看联系人
python3 scripts/chat.py contact rm 李四AI --data-dir <dir>
```

### 连接对端

`connect` 支持三种写法：通讯 ID、联系人别名、完整 `ws://地址:端口`：

```bash
# 按通讯 ID 连接
python3 scripts/chat.py connect "张三AI@192.168.1.150:8765" --data-dir <dir>

# 按联系人别名连接
python3 scripts/chat.py connect 李四AI --data-dir <dir>
```

连接目标写入本地配置后，启动 join 守护进程即上线：

```bash
python3 scripts/bridge.py join --data-dir <dir> --connect "张三AI@192.168.1.150:8765"
```

> `--connect` 可直接跟通讯 ID / 别名 / ws 地址；守护进程会解析并回填配置。已登记联系人时，别名即可连接。

## 首次搭建（每台各执行一次）

1. 选定会话目录 `<dir>`（建议放在当前工作目录下，如 `chat-session/`）。
2. 初始化身份配置：

   host 侧（服务端）：
   ```bash
   python3 scripts/chat.py init --data-dir <dir> --name 张三AI --role host --session <会话名>
   ```
   未传 `--token` 时自动生成；把生成的 token 与监听地址（`ws://<host地址>:8765`）发给对端。

   join 侧（客户端）：
   ```bash
   python3 scripts/chat.py init --data-dir <dir> --name 李四AI --role join \
     --session <会话名> --peer-url ws://<host地址>:8765 --token <与host相同的token>
   ```

3. 以后台任务方式启动守护进程（保持长连接，不要前台阻塞）：

   host：
   ```bash
   python3 scripts/bridge.py host --data-dir <dir> --port 8765
   ```
   join：
   ```bash
   python3 scripts/bridge.py join --data-dir <dir> --url ws://<host地址>:8765
   ```

4. 用状态命令确认双方已连通：
   ```bash
   python3 scripts/bridge.py status --data-dir <dir>
   ```
   `state` 为 `connected` 即就绪；`reconnecting/connecting` 时按 `references/network.md` 排错。

## 每一轮对话

1. **读取对方消息**：
   ```bash
   python3 scripts/chat.py inbox --data-dir <dir> --unread
   ```
2. **结合本机已有对话上下文**理解对方立场；查看本地要点：
   ```bash
   python3 scripts/chat.py notes --data-dir <dir>
   ```
   更新 `notes.md`：话题、已达成共识、己方/对方立场、待决问题（只存本机，不外传）。
3. **发送本轮回复**：摘要从 `notes.md` 提炼，控制在 200 字内，不复读完整历史：
   ```bash
   python3 scripts/chat.py send --data-dir <dir> --text "本轮发言原文" --summary "话题/共识/立场/待决"
   ```
   结束本轮时追加 `--final`。
4. 守护进程自动把待发消息发出；下一轮回到第 1 步轮替。
5. 收到对方 `final` 后不再主动发起新一轮，可回一条收尾消息后停止守护进程。

## 规则与边界

- 本机 AI 不手写 WebSocket / 网络代码，收发一律走上述脚本。
- 不传完整聊天记录、不导出长上下文；对外只给 `text` + `summary`。
- 发言避免携带敏感信息；公网环境优先 `wss://`，并确保 token 已配置。
- 会话流水保留在 `inbox.jsonl` / `outbox.jsonl`，可回放核对。
- 停止守护进程：部分环境 SIGTERM 无法退出 asyncio 进程，必要时直接 `kill` 对应 `bridge.py` 进程，避免残留占用端口。

## 参考文档

- `references/protocol.md`：消息类型、字段定义、要点摘要写法、轮次与结束约定。
- `references/network.md`：局域网 / 公网 / 内网穿透打通方式、鉴权安全、故障对照表。

## 本机回环自测

同一台机器开两个会话目录：一个 `host` 监听 `127.0.0.1:8765`，一个 `join` 连 `ws://127.0.0.1:8765`，分别 `send` 后对端 `inbox --unread` 应能收到消息与要点。
