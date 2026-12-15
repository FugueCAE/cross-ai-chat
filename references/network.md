# 跨网络打通、鉴权与排错

## 目录
- [1. 角色与地址分配](#1-角色与地址分配)
- [2. 场景 A：同一局域网](#2-场景-a同一局域网)
- [3. 场景 B：host 有公网 IP 或云服务器](#3-场景-bhost-有公网-ip-或云服务器)
- [4. 场景 C：双方都在 NAT 后（内网穿透）](#4-场景-c双方都在-nat-后内网穿透)
- [5. 安全与鉴权](#5-安全与鉴权)
- [6. 常用排查命令](#6-常用排查命令)
- [7. 故障对照表](#7-故障对照表)

## 1. 角色与地址分配

- 一台电脑运行 `host`：监听一个 TCP 端口（默认 8765），等待对端接入。
- 另一台运行 `join`：填 host 侧可达的 `ws://地址:端口` 与相同 token。
- 谁做 host 都行；通常把“有公网地址或愿意开穿透”的一台设为 host。
- 通讯 ID 格式为 `显示名@IP:端口`（`whoami` 生成）。**ID 里的 IP 必须是对端可达的地址**：局域网 IP 仅同网段可达；跨公网必须用公网 IP / 端口映射，或经内网穿透隧道地址；ID 本身不提供穿透能力。

## 2. 场景 A：同一局域网

1. host 侧查本机局域网 IP：
   - macOS：`ipconfig getifaddr en0`
   - Linux：`hostname -I`
2. host 启动：`bridge.py host --host 0.0.0.0 --port 8765`
3. join 连接：`ws://<host局域网IP>:8765`
4. 先在同一 Wi-Fi/网段用本场景跑通，再上跨网。

## 3. 场景 B：host 有公网 IP 或云服务器

1. host 直接监听公网网卡：`bridge.py host --host 0.0.0.0 --port 8765`。
2. 云服务器安全组 / 防火墙放行该 TCP 端口。
3. join 连接 `ws://<公网IP>:8765`。
4. 若前面有 Nginx / 反代做 TLS，对外用 `wss://<域名>/<路径>`，反代把 Upgrade 头转发到本地 8765。

## 4. 场景 C：双方都在 NAT 后（内网穿透）

家用宽带没有公网 IP 时，host 本机端口需要通过隧道暴露给公网，join 连隧道地址。三选一：

### 4.1 frp（需一台公网服务器）

- 公网服务器跑 `frps`，放行绑定端口。
- host 本机跑 `frpc`，把本地 `8765` 映射到公网服务器端口，例如 `remote_port = 8765`。
- join 连 `ws://<公网服务器IP>:8765`。

### 4.2 ngrok（最快上手）

- host 本机执行：`ngrok tcp 8765`。
- 控制台给出形如 `tcp://0.tcp.ngrok.io:12345` 的地址；对应 WS 地址为 `ws://0.tcp.ngrok.io:12345`。
- join 填该地址与同一 token。

### 4.3 Cloudflare Tunnel（对外 wss）

- 用 `cloudflared` 把本地 8765 暴露为一个公网域名，join 使用 `wss://<域名>`。

> 穿透隧道的地址/端口每次重启可能变化，重连后需把新地址发给对端更新 `peer-url`。

## 5. 安全与鉴权

- **务必配置 token**：`chat.py init --token` 双方填同一个值；未配置 token 时仅放行本机回环测试，不要暴露到公网。
- 公网环境优先走 `wss://`（TLS），避免令牌与明文发言被嗅探。
- 防火墙 / 安全组只放行必要端口；不用时关闭隧道与守护进程。
- 会话内容经第三方穿透服务商时，避免在发言中携带敏感信息。

## 6. 常用排查命令

```bash
# 查看桥接状态（连接态、收件/待发计数、最近报错）
python3 scripts/bridge.py status --data-dir <会话目录>

# 看本机待发是否卡住（sent=false 即未发出）
cat <会话目录>/outbox.jsonl

# 看对端是否有消息进来
python3 scripts/chat.py inbox --data-dir <会话目录>

# 确认端口在监听（host 侧）
lsof -nP -iTCP:8765 -sTCP:LISTEN      # macOS / Linux
```

## 7. 故障对照表

| 现象 | 可能原因 | 处理 |
|---|---|---|
| join 报连接拒绝 / 超时 | host 未启动、地址端口错、防火墙未放行、隧道未生效 | 先确认 host 在监听；核对 `peer-url`；局域网先直连测通 |
| 收到 `error: auth` | 双方 token 不一致 | 核对 `config.json` 中 token，重新 init 或手动改一致 |
| 连接频繁断开重连 | 网络波动、NAT 超时、隧道空闲回收 | 守护进程已自动退避重连；检查隧道保活；必要时缩短发言间隔 |
| 待发消息一直 `sent:false` | WebSocket 未连上 | 看 `bridge.status.json` 的 `state`；待连接为 connected 后会自动补发 |
| 对方收不到，但显示已发 | 消息进了对端收件箱但 Agent 未读取 | 在对端执行 `chat.py inbox --unread` |
| `wss://` 连不上却用 `ws://` | 协议与反代不匹配 | 反代 TLS 入口用 wss，直连用 ws，两端保持一致 |
| 提示 `No module named websockets` | 依赖未装 | `python3 -m pip install websockets` |
| 新 host 绑定失败、join 连到旧目录实例、消息发不出去 | 上一轮 bridge 残留占用端口 | `kill` 残留 `bridge.py` 进程，确认端口空闲后再启动 |
