#!/usr/bin/env python3
"""
cross-ai-chat WebSocket 桥接守护进程。

职责：在两台电脑之间维持一条 WebSocket 长连接，通过本地文件箱（inbox/outbox）
与本机 AI Agent 交换消息。守护进程只负责“收发与保活”，不生成回复内容。

模式：
  host  启动 WebSocket 服务端，等待对端接入（一台电脑运行此模式）
  join  作为客户端连接 host 的地址（另一台电脑运行此模式）
  status 只读查看当前连接与文件箱状态（不启动守护进程）

文件箱（data-dir 下）：
  config.json       本机身份 / token / 会话配置（由 chat.py init 生成）
  inbox.jsonl       对端发来的消息，每行一条 JSON
  outbox.jsonl      本机待发 / 已发消息，每行一条 JSON
  bridge.status.json 守护进程实时状态

依赖：pip install websockets
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import common

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

try:
    import websockets
    from websockets.exceptions import ConnectionClosed
except ImportError:
    print("缺少依赖 websockets，请先执行: python3 -m pip install websockets", file=sys.stderr)
    sys.exit(2)


def now_ts() -> float:
    return time.time()


class Bridge:
    def __init__(self, data_dir: Path):
        self.dir = data_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.cfg_path = self.dir / "config.json"
        self.inbox_path = self.dir / "inbox.jsonl"
        self.outbox_path = self.dir / "outbox.jsonl"
        self.sentlog_path = self.dir / "sent.log"
        self.status_path = self.dir / "bridge.status.json"
        self.sent_ids = self._load_sent_ids()

        cfg = self._load_config()
        self.name: str = cfg.get("name", "本机AI")
        self.token: str = cfg.get("token", "")
        self.session: str = cfg.get("session", "default")
        self.role: str = cfg.get("role", "join")

        self.ws = None
        self.ws_lock = asyncio.Lock()
        self.outbox_lock = asyncio.Lock()
        self.handshook = False
        self._status = {
            "state": "closed",
            "role": self.role,
            "peer": None,
            "peer_name": None,
            "updated_ts": now_ts(),
            "last_error": None,
        }
        self._write_status()

    # ---------- 配置 / 状态 ----------

    def _load_config(self) -> dict:
        if self.cfg_path.exists():
            return json.loads(self.cfg_path.read_text(encoding="utf-8"))
        return {}

    def _save_config(self, patch: dict) -> None:
        cfg = self._load_config()
        cfg.update(patch)
        self.cfg_path.write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _write_status(self, **kw) -> None:
        self._status.update(kw)
        self._status["updated_ts"] = now_ts()
        self._status["inbox_count"] = self._count_lines(self.inbox_path)
        self._status["outbox_pending"] = self._pending_count()
        self.status_path.write_text(
            json.dumps(self._status, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @staticmethod
    def _count_lines(path: Path) -> int:
        if not path.exists():
            return 0
        return sum(1 for _ in path.open(encoding="utf-8"))

    def _load_sent_ids(self) -> set:
        ids = set()
        if self.sentlog_path.exists():
            for line in self.sentlog_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    try:
                        ids.add(json.loads(line).get("id"))
                    except json.JSONDecodeError:
                        continue
        return ids

    def _append_sentlog(self, mid: str, round_no) -> None:
        with self.sentlog_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(
                {"id": mid, "round": round_no, "sent_ts": now_ts()},
                ensure_ascii=False) + "\n")

    def _pending_count(self) -> int:
        n = 0
        for it in self._read_outbox():
            if it.get("sent") is True or it.get("id") in self.sent_ids:
                continue
            n += 1
        return n

    # ---------- 文件箱 ----------

    def append_inbox(self, msg: dict) -> None:
        msg = dict(msg)
        msg.setdefault("direction", "in")
        msg["received_ts"] = now_ts()
        with self.inbox_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self._write_status()

    def _read_outbox(self) -> list[dict]:
        if not self.outbox_path.exists():
            return []
        items = []
        for line in self.outbox_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return items

    # ---------- 协议 ----------

    def _auth_ok(self, msg: dict) -> bool:
        # 未配置 token 时不做强校验（仅限本机回环测试）；线上务必配置 token
        if not self.token:
            return True
        return msg.get("token") == self.token

    def _hello(self) -> dict:
        return {
            "type": "hello",
            "session": self.session,
            "speaker": self.name,
            "name": self.name,
            "token": self.token,
            "ts": now_ts(),
        }

    async def flush_outbox(self) -> None:
        """扫描 outbox 追加队列，发出尚未发送的条目（不重写队列文件）。"""
        async with self.outbox_lock:
            if self.ws is None:
                return
            for it in self._read_outbox():
                mid = it.get("id")
                if it.get("sent") is True or mid in self.sent_ids:
                    continue
                it.setdefault("token", self.token)
                it.setdefault("ts", now_ts())
                it.setdefault("speaker", self.name)
                it.setdefault("session", self.session)
                try:
                    await self.ws.send(json.dumps(it, ensure_ascii=False))
                except (ConnectionClosed, OSError) as exc:
                    self._write_status(last_error=f"send failed: {exc}")
                    break
                self.sent_ids.add(mid)
                self._append_sentlog(mid, it.get("round"))
            self._write_status()

    # ---------- 接收 ----------

    async def _handle_message(self, ws, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            self.append_inbox({"type": "raw", "text": raw, "error": "non-json"})
            return

        mtype = msg.get("type")

        # error 通告消息跳过鉴权，确保对端能收到拒绝原因
        if mtype != "error" and not self._auth_ok(msg):
            await ws.send(json.dumps({"type": "error", "reason": "auth"}))
            await ws.close(code=1008, reason="invalid token")
            return
        if mtype == "hello":
            self._save_config({"peer_name": msg.get("name") or msg.get("speaker")})
            self._write_status(peer_name=msg.get("name") or msg.get("speaker"))
            self.append_inbox(msg)
            # 握手只回一次，避免 hello 乒乓刷屏
            if not self.handshook:
                self.handshook = True
                await ws.send(json.dumps(self._hello(), ensure_ascii=False))
            return

        if mtype == "error":
            self._write_status(last_error=msg.get("reason", "peer error"))
            self.append_inbox(msg)
            return

        # message / final / ping 等一律落入收件箱
        self.append_inbox(msg)
        if mtype == "ping":
            await ws.send(
                json.dumps({"type": "pong", "ts": now_ts(), "token": self.token},
                           ensure_ascii=False)
            )

    async def _recv_loop(self, ws) -> None:
        try:
            async for raw in ws:
                await self._handle_message(ws, raw)
        except ConnectionClosed:
            raise
        except Exception as exc:
            import traceback
            traceback.print_exc()
            self._write_status(last_error=f"{type(exc).__name__}: {exc}")
            raise

    # ---------- host 模式 ----------

    async def run_host(self, host: str, port: int) -> None:
        async def handler(ws):
            async with self.ws_lock:
                self.ws = ws
            self.handshook = False
            peer = getattr(ws, "remote_address", None)
            peer_str = f"{peer[0]}:{peer[1]}" if peer else "unknown"
            self._write_status(state="connected", peer=peer_str, last_error=None)
            try:
                await self._recv_loop(ws)
            finally:
                async with self.ws_lock:
                    self.ws = None
                self._write_status(state="closed", peer=peer_str)

        async def send_loop():
            while True:
                if self.ws is not None:
                    await self.flush_outbox()
                await asyncio.sleep(0.5)

        asyncio.create_task(send_loop())
        async with websockets.serve(handler, host, port, max_size=2 ** 20):
            self._write_status(state="connected", role="host",
                               peer=f"listening on {host}:{port}")
            print(f"[host] 监听 ws://{host}:{port} ，等待对端 join …", flush=True)
            await asyncio.Future()  # 常驻

    # ---------- join 模式 ----------

    async def run_join(self, url: str) -> None:
        backoff = 3
        while True:
            try:
                self._write_status(state="connecting", peer=url, last_error=None)
                async with websockets.connect(url, max_size=2 ** 20) as ws:
                    self.ws = ws
                    self.handshook = False
                    backoff = 3
                    # 主动握手
                    await ws.send(json.dumps(self._hello(), ensure_ascii=False))
                    self.handshook = True
                    self._write_status(state="connected", peer=url)
                    print(f"[join] 已连接 {url}", flush=True)

                    recv_task = asyncio.create_task(self._recv_loop(ws))
                    try:
                        while True:
                            await self.flush_outbox()
                            await asyncio.sleep(0.5)
                    finally:
                        recv_task.cancel()
                        self.ws = None
                        self._write_status(state="closed", peer=url)
            except (ConnectionClosed, OSError, asyncio.TimeoutError) as exc:
                self._write_status(state="reconnecting", peer=url,
                                   last_error=str(exc))
                print(f"[join] 连接断开：{exc}，{backoff}s 后重连 …", flush=True)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)
            except Exception as exc:  # 兜底，避免守护进程退出
                self._write_status(state="reconnecting", peer=url, last_error=str(exc))
                print(f"[join] 异常：{exc}，{backoff}s 后重试 …", flush=True)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)


def cmd_status(data_dir: Path) -> int:
    # 只读状态文件，不实例化 Bridge，避免构造函数把状态覆写为 closed
    st_path = data_dir / "bridge.status.json"
    st = json.loads(st_path.read_text(encoding="utf-8")) if st_path.exists() \
        else {"state": "not-started"}
    print(json.dumps(st, ensure_ascii=False, indent=2))
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="cross-ai-chat WebSocket 桥接")
    sub = ap.add_subparsers(dest="command", required=True)

    p_host = sub.add_parser("host", help="作为服务端等待对端")
    p_host.add_argument("--data-dir", required=True)
    p_host.add_argument("--host", default="0.0.0.0")
    p_host.add_argument("--port", type=int, default=8765)

    p_join = sub.add_parser("join", help="作为客户端连接对端")
    p_join.add_argument("--data-dir", required=True)
    p_join.add_argument("--url", default="", help="对端 ws://host:port")
    p_join.add_argument("--connect", default="",
                        help="通讯 ID（名@IP:端口）、联系人别名，或 ws://地址:端口")

    p_status = sub.add_parser("status", help="查看状态")
    p_status.add_argument("--data-dir", required=True)

    args = ap.parse_args()
    data_dir = Path(args.data_dir)

    if args.command == "status":
        sys.exit(cmd_status(data_dir))

    join_url = ""
    if args.command == "join":
        cfg = common.load_config(data_dir)
        contacts = common.load_contacts(data_dir)
        spec = args.connect or args.url
        if spec:
            try:
                target = common.parse_target(spec, cfg, contacts)
            except ValueError as exc:
                print(f"解析连接目标失败：{exc}", file=sys.stderr)
                sys.exit(1)
            patch = {"peer_url": target["url"]}
            if target.get("token"):
                patch["token"] = target["token"]
            if target.get("session"):
                patch["session"] = target["session"]
            if target.get("name"):
                patch["peer_name"] = target["name"]
            common.save_config(data_dir, patch)
            join_url = target["url"]
        else:
            join_url = cfg.get("peer_url", "")
        if not join_url:
            print("未提供连接目标：用 --connect / --url，或在 config.json 配置 peer_url",
                  file=sys.stderr)
            sys.exit(1)

    bridge = Bridge(data_dir)
    try:
        if args.command == "host":
            asyncio.run(bridge.run_host(args.host, args.port))
        elif args.command == "join":
            asyncio.run(bridge.run_join(join_url))
    except KeyboardInterrupt:
        print("\n已停止桥接。", flush=True)


if __name__ == "__main__":
    main()
