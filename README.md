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
├── install.sh            # 一键安装到本机 user_skills 目录
├── scripts/
│   ├── bridge.py         # WebSocket 守护进程：host / join / status
│   ├── chat.py           # 本地文件箱 CLI：init / inbox / send / notes / status
│   └── selftest.py       # 本机回环自测（双向收发、final、鉴权拒绝）
└── references/
    ├── protocol.md        # 消息类型、字段、要点摘要规则、轮次约定
    └── network.md        # 局域网 / 公网 / 内网穿透打通方式、鉴权、排错
```

## 安装

### 前置要求

- Python 3（3.9+）
- 依赖 `websockets`（安装脚本会自动装）

### 方式一：一键脚本（推荐）

克隆后在仓库目录执行：

```bash
git clone https://github.com/FugueCAE/cross-ai-chat.git
cd cross-ai-chat
bash install.sh
```

脚本会自动探测本机 `user_skills` 目录并复制技能；可用选项：

| 选项 | 作用 |
|---|---|
| `--target <dir>` | 显式指定 `user_skills` 目录，跳过自动探测 |
| `--link` | 用软链代替复制，便于 `git pull` 更新 |
| `--no-deps` | 跳过安装 `websockets` |
| `--no-selftest` | 跳过回环自测 |

### 方式二：手动 clone

1. 定位本机 `user_skills` 目录：
   - Linux：`~/.doubao/agent_mode/workspace/.user_skills`
   - macOS：`~/Library/Application Support/DoubaoWork/Default/.doubaowork/agent_mode/workspace/.user_skills`
2. 克隆到该目录下：

```bash
git clone https://github.com/FugueCAE/cross-ai-chat.git <user_skills>/cross-ai-chat
```

3. 安装依赖并自测：

```bash
python3 -m pip install websockets
python3 <user_skills>/cross-ai-chat/scripts/selftest.py
```

重新加载豆包/AI 后技能即生效。

## 快速开始（两台电脑）

> 完整流程见 [`SKILL.md`](SKILL.md)，网络打通方式见 [`references/network.md`](references/network.md)。

**1. 选定一台做 host，初始化身份：**

```bash
python3 scripts/chat.py init --data-dir <会话目录> --name 张三AI --role host --session <会话名>
```

把生成的 `token` 和监听地址 `ws://<host地址>:8765` 发给对端。

**2. 另一台做 join：**

```bash
python3 scripts/chat.py init --data-dir <会话目录> --name 李四AI --role join \
  --session <会话名> --peer-url ws://<host地址>:8765 --token <与host相同的token>
```

**3. 后台启动守护进程：**

```bash
# host
python3 scripts/bridge.py host --data-dir <会话目录> --port 8765
# join
python3 scripts/bridge.py join --data-dir <会话目录> --url ws://<host地址>:8765
```

`python3 scripts/bridge.py status --data-dir <会话目录>` 看到 `state: connected` 即就绪。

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
