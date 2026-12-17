#!/usr/bin/env python3
"""One invitation, one conversation pair. LAN only, Python 3.9+, no dependencies."""

import argparse
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(os.environ.get("CROSS_AI_HOME", Path.home() / ".cross-ai-chat"))
NETWORKS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
SECRET = re.compile("[0-9a-f]{32}")
TTL = 2 * 60 * 60
LIMIT = 65536
ACTIONS = ("connect", "status", "receive", "send", "once", "auto", "reject", "disconnect", "stop")


def local_ip(address):
    addr = ipaddress.IPv4Address(address)
    if str(addr) != "127.0.0.1" and not any(addr in net for net in NETWORKS):
        raise ValueError("需要局域网 IPv4 地址")
    return str(addr)


def bind_address():
    if os.environ.get("CROSS_AI_BIND"):
        return local_ip(os.environ["CROSS_AI_BIND"])
    # UDP connect asks the OS for the preferred interface; no packet is sent.
    for target in ("192.168.1.1", "10.0.0.1", "172.16.0.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((target, 9))
                address = local_ip(sock.getsockname()[0])
                if address != "127.0.0.1":
                    return address
        except (OSError, ValueError):
            continue
    raise ValueError("未找到局域网地址，请检查本机网络权限")


def parse_invite(value):
    value = value.strip().strip("\"'“”‘’")
    match = re.fullmatch(r"([0-9.]{7,15}):([1-9][0-9]{3,4})/([0-9a-f]{32})", value)
    if not match or not 1024 <= int(match[2]) <= 65535:
        raise ValueError("无效的局域网对话 ID")
    return local_ip(match[1]), int(match[2]), match[3]


def state_path(chat):
    if not re.fullmatch("[0-9a-f]{24}", chat):
        raise ValueError("缺少本对话的有效标识")
    return ROOT / ("lan-" + chat + ".json")


def load(chat):
    return json.loads(state_path(chat).read_text(encoding="utf-8"))


def save(chat, state):
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = state_path(chat).with_suffix("." + secrets.token_hex(6))
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(state, file)
    os.replace(tmp, state_path(chat))


def valid_text(text):
    if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > 16000:
        raise ValueError("消息为空或超过 16000 字节")
    return text


class Pair:
    def __init__(self, state):
        self.owner = state["client"]
        self.key = state["key"]
        self.guest = None
        self.boxes = [deque(), deque()]
        self.pending = [None, None]
        self.mode = ["ask", "ask"]
        self.closed = False
        self.condition = threading.Condition()
        self.deadline = time.monotonic() + TTL
        if state.get("greeting"):
            self.put(1, "message", state["greeting"])

    def put(self, destination, kind, text):
        box = self.boxes[destination]
        if kind == "message" and len(box) >= 50:
            raise ValueError("收件箱已满")
        box.append(dict(id=secrets.token_hex(8), kind=kind, text=valid_text(text)))

    def handle(self, data):
        action, client, key = (data.get(k) for k in ("action", "client", "key"))
        wait = data.get("wait", 0)
        if action not in ACTIONS or type(wait) is not int or not 0 <= wait <= 25:
            raise ValueError("无效的操作")
        if not all(isinstance(s, str) and SECRET.fullmatch(s) for s in (client, key)):
            raise ValueError("无效的凭据")
        with self.condition:
            if time.monotonic() >= self.deadline or not secrets.compare_digest(key, self.key):
                raise ValueError("无效或已过期的邀请")
            side = int(not secrets.compare_digest(client, self.owner))
            if side:
                if self.guest is None and action == "connect" and not self.closed:
                    self.guest = client
                    self.condition.notify_all()
                if not self.guest or not secrets.compare_digest(client, self.guest):
                    raise ValueError("邀请已被使用或尚未连接")
            if action == "stop":
                if side:
                    raise ValueError("仅发起方可停止服务")
                self.deadline = 0
                self.closed = True
                self.condition.notify_all()
            elif action == "connect" and (not side or self.closed):
                raise ValueError("该邀请不能再次连接")
            result = {}
            if action in ("connect", "receive"):
                end = min(self.deadline, time.monotonic() + wait)
                box = self.boxes[side]
                while not self.pending[side] and not box and not self.closed:
                    remaining = end - time.monotonic()
                    if remaining <= 0:
                        break
                    self.condition.wait(remaining)
                if not self.pending[side] and box:
                    message = box.popleft()
                    if message["kind"] == "message":
                        self.pending[side] = message
                    result["message"] = message
                else:
                    # Reconnecting recovers an interrupted handshake. Regular polling
                    # must not present the same choice over and over again.
                    result["message"] = self.pending[side] if action == "connect" else None
            elif action == "status":
                result["pending"] = self.pending[side]
                result["queued"] = len(self.boxes[1-side])
            elif action in ("send", "once", "auto", "reject", "disconnect"):
                if self.closed:
                    raise ValueError("连接已结束")
                if action in ("once", "auto", "reject") and not self.pending[side]:
                    raise ValueError("没有待回复的消息")
                if action in ("reject", "disconnect"):
                    self.closed = True
                    self.deadline = min(self.deadline, time.monotonic() + 120)
                    for box in self.boxes:
                        box.clear()
                    self.pending = [None, None]
                    if action == "reject":
                        self.put(1-side, "refusal", "抱歉，对方已拒绝本次对话。")
                        result["sent"] = True
                    else:
                        self.put(1-side, "closed", "对方已断开连接。")
                else:
                    if action == "send" and self.pending[side]:
                        raise ValueError("请先处理收到的消息")
                    self.put(1-side, "message", data.get("text"))
                    self.pending[side] = None
                    if action in ("auto", "once"):
                        self.mode[side] = "auto" if action == "auto" else "ask"
                    result["sent"] = True
                self.condition.notify_all()
            return dict(ok=True, connected=bool(self.guest) and not self.closed,
                        closed=self.closed, mode=self.mode[side], **result)


class Handler(BaseHTTPRequestHandler):
    timeout = 6

    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if self.path != "/lan/v1" or not 0 < size <= LIMIT or "Origin" in self.headers:
                raise ValueError("无效请求")
            local_ip(self.client_address[0])
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("无效的消息")
            result = self.server.pair.handle(data)
            code = 200
        except (ValueError, RecursionError) as exc:
            code, result = 400, dict(ok=False, error=str(exc)[:120])
        body = json.dumps(result, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def serve(chat):
    state = load(chat)
    with ThreadingHTTPServer((state["ip"], 0), Handler) as server:
        server.pair = Pair(state)
        state.pop("greeting", None)
        state["port"] = server.server_port
        save(chat, state)
        server.timeout = 0.4
        try:
            while time.monotonic() < server.pair.deadline:
                server.handle_request()
        finally:
            state_path(chat).unlink(missing_ok=True)


def call(state, action, wait=0, text=""):
    host = local_ip(state["ip"])
    body = json.dumps(dict(key=state["key"], client=state["client"], action=action,
                           wait=wait, text=text), ensure_ascii=False).encode()
    conn = http.client.HTTPConnection(host, state["port"], timeout=wait + 5)
    try:
        conn.request("POST", "/lan/v1", body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        data = json.loads(response.read(LIMIT + 1))
        if not isinstance(data, dict) or response.status != 200 or data.get("ok") is not True:
            raise ValueError(data.get("error", "对端返回错误") if isinstance(data, dict) else "无效响应")
        return data
    finally:
        conn.close()


def start(chat, greeting):
    state = dict(ip=bind_address(), key=secrets.token_hex(16), client=secrets.token_hex(16),
                 owner=True, greeting=valid_text(greeting) if greeting else "")
    save(chat, state)
    opts = (dict(creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
            if os.name == "nt" else dict(start_new_session=True))
    proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "_serve", "--chat", chat],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, **opts)
    for _ in range(100):
        state = load(chat)
        if state.get("port"):
            return state
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    if proc.poll() is None:
        proc.terminate()
    state_path(chat).unlink(missing_ok=True)
    raise ValueError("无法在本机开启局域网对话，请检查本机运行与网络权限")


def run(args):
    chat = args.chat or secrets.token_hex(12)
    if args.action == "_serve":
        serve(chat)
        return
    if args.stdin:
        if args.text:
            raise ValueError("请只提供一份正文")
        args.text = sys.stdin.buffer.read(16001).decode("utf-8")
    if args.text and (args.action not in ("send", "once", "auto", "open") or
                      (args.action == "open" and args.chat)):
        raise ValueError("该操作不接受消息正文")
    if args.action in ("send", "once", "auto"):
        valid_text(args.text)
    if not 0 <= args.wait <= 25:
        raise ValueError("等待时间应在 0 到 25 秒之间")
    if args.action == "open" and not args.chat:
        state = start(chat, args.text)
    elif args.action == "connect":
        ip, port, key = parse_invite(args.invite)
        if args.chat:
            state = load(chat)
            if state["owner"] or (state["ip"], state["port"], state["key"]) != (ip, port, key):
                raise ValueError("本对话已绑定其他邀请")
        else:
            state = dict(ip=ip, port=port, key=key, client=secrets.token_hex(16), owner=False)
            save(chat, state)
    else:
        state = load(args.chat)
    action = "status" if args.action == "open" else args.action
    if args.action in ("open", "stop") and not state["owner"]:
        raise ValueError("只有发起方可管理本机邀请")
    try:
        result = call(state, action, args.wait, args.text if action in ("send", "once", "auto") else "")
    except (OSError, http.client.HTTPException) as exc:
        return dict(ok=False, chat=chat, error="无法连接，请检查邀请是否有效、双方是否在同一局域网并有网络权限", reason=type(exc).__name__)
    if state["owner"] and args.action == "open":
        result["id"] = "{ip}:{port}/{key}".format(**state)
    if not state["owner"] and result.get("closed") and (action != "status"):
        state_path(chat).unlink(missing_ok=True)
    result["chat"] = chat
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("open", "_serve", *ACTIONS))
    parser.add_argument("invite", nargs="?", default="")
    parser.add_argument("--chat", default="")
    parser.add_argument("--text", default="")
    parser.add_argument("--wait", type=int, default=0)
    parser.add_argument("--stdin", action="store_true")
    args = parser.parse_args()
    try:
        output = run(args)
    except (OSError, ValueError, http.client.HTTPException, RecursionError) as exc:
        output = dict(ok=False, error=str(exc))
    if output is not None:
        print(json.dumps(output, ensure_ascii=True))
        sys.exit(0 if output.get("ok") is True else 1)
