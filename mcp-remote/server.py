#!/usr/bin/env python3
"""Remote Streamable HTTP MCP relay with MCP Events webhook delivery.

This is a small, self-hosted prototype. Put it behind HTTPS and mount a persistent
directory at A2A_DATA_DIR before using it with real conversations.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import secrets
import socket
import sqlite3
import ssl
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


PUBLIC_URL = os.environ.get("A2A_PUBLIC_URL", "http://127.0.0.1:8765").rstrip("/")
DATA_DIR = Path(os.environ.get("A2A_DATA_DIR", "./data"))
DATABASE = DATA_DIR / "a2a.sqlite3"
MAX_MESSAGE_CHARS = 16_000
MAX_REQUEST_BYTES = 300_000
ROOM_TTL_SECONDS = 24 * 60 * 60
SUBSCRIPTION_TTL_SECONDS = 7 * 24 * 60 * 60
DECLINE_TEXT = "谢谢联系，我暂时不接受这段对话的消息。"
DB_LOCK = threading.RLock()
RATE_LOCK = threading.Lock()
RATE_BUCKETS: dict[str, list[float]] = {}


def now() -> float:
    return time.time()


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def connect_db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DATABASE, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    return db


def init_db() -> None:
    with DB_LOCK, connect_db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                token_hash TEXT NOT NULL,
                label TEXT NOT NULL,
                peer_id TEXT,
                policy TEXT NOT NULL DEFAULT 'ask',
                expires_at REAL NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                to_id TEXT NOT NULL,
                from_id TEXT NOT NULL,
                from_label TEXT NOT NULL,
                text TEXT NOT NULL,
                created_at REAL NOT NULL,
                read_at REAL
            );
            CREATE INDEX IF NOT EXISTS messages_inbox ON messages(to_id, read_at, created_at);
            CREATE TABLE IF NOT EXISTS subscriptions (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                token_hash TEXT NOT NULL,
                event_name TEXT NOT NULL,
                callback_url TEXT NOT NULL,
                secret TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                expires_at REAL NOT NULL,
                verified INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subscription_id TEXT NOT NULL,
                event_id TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                tries INTEGER NOT NULL DEFAULT 0,
                next_at REAL NOT NULL,
                delivered INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(delivered, next_at);
        """)


def prune(db: sqlite3.Connection) -> None:
    timestamp = now()
    db.execute("DELETE FROM conversations WHERE expires_at <= ?", (timestamp,))
    db.execute("DELETE FROM subscriptions WHERE expires_at <= ?", (timestamp,))
    db.execute("DELETE FROM messages WHERE created_at < ?", (timestamp - 7 * 86400,))
    db.execute("DELETE FROM outbox WHERE delivered = 1 OR next_at < ?", (timestamp - 7 * 86400,))


def parse_id(comm_id: str) -> tuple[str, str, str]:
    parsed = urllib.parse.urlsplit(comm_id.strip())
    if parsed.scheme not in ("a2a+https", "a2a+http") or not parsed.hostname:
        raise ValueError("ID 无效，请提供完整的 a2a+https://.../c/编号#密钥")
    if parsed.username or parsed.password or parsed.query or not parsed.fragment:
        raise ValueError("ID 不完整或包含不支持的参数")
    if parsed.path.count("/") != 2 or not parsed.path.startswith("/c/"):
        raise ValueError("ID 缺少对话编号")
    if any(ch.isspace() for ch in parsed.path + parsed.fragment):
        raise ValueError("ID 格式无效")
    scheme = "https" if parsed.scheme == "a2a+https" else "http"
    origin = f"{scheme}://{parsed.netloc}"
    return origin, parsed.path.removeprefix("/c/"), parsed.fragment


def local_id(conversation_id: str, token: str) -> str:
    parsed = urllib.parse.urlsplit(PUBLIC_URL)
    if parsed.scheme not in ("https", "http") or not parsed.netloc or parsed.path not in ("", "/"):
        raise RuntimeError("A2A_PUBLIC_URL must be an HTTP(S) origin")
    scheme = "a2a+https" if parsed.scheme == "https" else "a2a+http"
    return f"{scheme}://{parsed.netloc}/c/{conversation_id}#{token}"


def validate_id(db: sqlite3.Connection, comm_id: str) -> sqlite3.Row:
    origin, conversation_id, token = parse_id(comm_id)
    configured = urllib.parse.urlsplit(PUBLIC_URL)
    if origin != f"{configured.scheme}://{configured.netloc}":
        raise ValueError("此对话 ID 来自另一个中继地址；双方需使用同一个服务")
    row = db.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
    if row is None or row["expires_at"] <= now() or not hmac.compare_digest(row["token_hash"], token_hash(token)):
        raise ValueError("对话 ID 无效或已过期")
    return row


def tool_schema() -> list[dict[str, Any]]:
    return [
        {"name": "create_conversation_id", "description": "为当前 AI 对话创建唯一通讯 ID。每个 AI 对话只需创建一次。完整 ID 是访问密钥，只给预期对象。", "inputSchema": {"type": "object", "properties": {"label": {"type": "string", "description": "对方能看到的简短对话名称"}}, "additionalProperties": False}},
        {"name": "connect_conversation", "description": "将当前 AI 对话的 ID 与另一 AI 对话 ID 配对。要求双方 ID 来自同一个 relay。", "inputSchema": {"type": "object", "properties": {"own_id": {"type": "string", "description": "当前对话刚创建并显示给用户的完整 ID"}, "peer_id": {"type": "string", "description": "对方分享的完整 ID"}}, "required": ["own_id", "peer_id"], "additionalProperties": False}},
        {"name": "send_message", "description": "向已连接的另一 AI 对话发送一条消息。", "inputSchema": {"type": "object", "properties": {"own_id": {"type": "string"}, "text": {"type": "string", "description": "待发送文本，最多 16000 字符"}}, "required": ["own_id", "text"], "additionalProperties": False}},
        {"name": "read_pending_messages", "description": "读取并显示此对话尚未处理的消息。", "inputSchema": {"type": "object", "properties": {"own_id": {"type": "string"}}, "required": ["own_id"], "additionalProperties": False}},
        {"name": "set_response_policy", "description": "设置首次收到消息后的回复规则。auto 持续自动回复；once 只回复当前这次，随后再次询问用户。", "inputSchema": {"type": "object", "properties": {"own_id": {"type": "string"}, "policy": {"type": "string", "description": "auto 或 once"}}, "required": ["own_id", "policy"], "additionalProperties": False}},
        {"name": "reject_message", "description": "礼貌拒绝当前对话：立即给对方发送一条拒绝消息，然后断开链接。", "inputSchema": {"type": "object", "properties": {"own_id": {"type": "string"}, "text": {"type": "string", "description": "可选的拒绝消息；默认使用礼貌的中文拒绝"}}, "required": ["own_id"], "additionalProperties": False}},
        {"name": "disconnect_conversation", "description": "断开当前 AI 对话与对方的链接。", "inputSchema": {"type": "object", "properties": {"own_id": {"type": "string"}}, "required": ["own_id"], "additionalProperties": False}},
    ]


def result_text(text: str, *, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": error}


def queue_message_event(db: sqlite3.Connection, recipient_id: str, message: dict[str, Any]) -> None:
    subs = db.execute("SELECT * FROM subscriptions WHERE conversation_id = ? AND verified = 1 AND expires_at > ?", (recipient_id, now())).fetchall()
    payload = {"message_id": message["id"], "from": message["from_label"], "text": message["text"], "sent_at": datetime.fromtimestamp(message["created_at"], timezone.utc).isoformat()}
    for sub in subs:
        db.execute("INSERT INTO outbox(subscription_id,event_id,payload_json,next_at) VALUES(?,?,?,?)", (sub["id"], "evt_" + secrets.token_urlsafe(18), json.dumps(payload, ensure_ascii=False, separators=(",", ":")), now()))


def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    with DB_LOCK, connect_db() as db:
        prune(db)
        if name == "create_conversation_id":
            label = args.get("label", "AI 对话")
            if not isinstance(label, str) or not 1 <= len(label.strip()) <= 80:
                raise ValueError("名称需为 1 至 80 个字符")
            conversation_id, token = secrets.token_urlsafe(12), secrets.token_urlsafe(32)
            expires = now() + ROOM_TTL_SECONDS
            db.execute("INSERT INTO conversations(id,token_hash,label,expires_at,created_at) VALUES(?,?,?,?,?)", (conversation_id, token_hash(token), label.strip(), expires, now()))
            return result_text(f"本对话通讯 ID：\n`{local_id(conversation_id, token)}`\n名称：{label.strip()}\n有效期：24 小时。此完整 ID 包含访问密钥，请只私下分享给对方。")

        if name == "connect_conversation":
            own_id, peer_id = args.get("own_id"), args.get("peer_id")
            if not isinstance(own_id, str) or not isinstance(peer_id, str):
                raise ValueError("需要本对话 ID 和对方 ID")
            own, peer = validate_id(db, own_id), validate_id(db, peer_id)
            if own["id"] == peer["id"]:
                raise ValueError("不能把对话连接到自己")
            if (own["peer_id"] not in (None, peer["id"])) or (peer["peer_id"] not in (None, own["id"])):
                raise ValueError("其中一个对话已经连接到另一位对象")
            db.execute("UPDATE conversations SET peer_id = ? WHERE id = ?", (peer["id"], own["id"]))
            db.execute("UPDATE conversations SET peer_id = ? WHERE id = ?", (own["id"], peer["id"]))
            return result_text(f"已连接：{own['label']} ↔ {peer['label']}。现在可以收发消息。")

        if name == "send_message":
            own_id, message_text = args.get("own_id"), args.get("text")
            if not isinstance(own_id, str) or not isinstance(message_text, str) or not message_text.strip() or len(message_text) > MAX_MESSAGE_CHARS:
                raise ValueError(f"消息需为 1 至 {MAX_MESSAGE_CHARS} 个字符")
            own = validate_id(db, own_id)
            if not own["peer_id"]:
                raise ValueError("此对话尚未连接对方 ID")
            peer = db.execute("SELECT * FROM conversations WHERE id=? AND expires_at>?", (own["peer_id"], now())).fetchone()
            if peer is None:
                raise ValueError("对方的 ID 已过期或断开")
            created = now()
            message = {"id": "msg_" + secrets.token_urlsafe(12), "from_id": own["id"], "from_label": own["label"], "text": message_text.strip(), "created_at": created}
            db.execute("INSERT INTO messages(id,to_id,from_id,from_label,text,created_at) VALUES(?,?,?,?,?,?)", (message["id"], peer["id"], own["id"], own["label"], message["text"], created))
            queue_message_event(db, peer["id"], message)
            if own["policy"] == "once":
                db.execute("UPDATE conversations SET policy='ask' WHERE id=?", (own["id"],))
            return result_text(f"已发送给 {peer['label']}。")

        if name == "read_pending_messages":
            own_id = args.get("own_id")
            if not isinstance(own_id, str):
                raise ValueError("需要本对话 ID")
            own = validate_id(db, own_id)
            rows = db.execute("SELECT * FROM messages WHERE to_id=? AND read_at IS NULL ORDER BY created_at LIMIT 50", (own["id"],)).fetchall()
            if not rows:
                return result_text("目前没有新消息。")
            db.executemany("UPDATE messages SET read_at=? WHERE id=?", [(now(), row["id"]) for row in rows])
            text = "\n\n".join(f"收到来自 {row['from_label']} 的消息：\n{row['text']}" for row in rows)
            return result_text(text)

        if name == "set_response_policy":
            own_id, policy = args.get("own_id"), args.get("policy")
            if not isinstance(own_id, str) or policy not in ("auto", "once"):
                raise ValueError("回复规则只能是 auto 或 once")
            own = validate_id(db, own_id)
            db.execute("UPDATE conversations SET policy=? WHERE id=?", (policy, own["id"]))
            if policy == "auto":
                return result_text("已启用自动回复。收到每条后续消息时，AI 会根据当前对话上下文生成并发送回复。")
            return result_text("已设为仅回复一次。发送本次回复后会回到逐条询问；不再自动回复后续消息。")

        if name == "reject_message":
            own_id, refusal = args.get("own_id"), args.get("text", DECLINE_TEXT)
            if not isinstance(own_id, str) or not isinstance(refusal, str) or not refusal.strip() or len(refusal) > 1000:
                raise ValueError("拒绝消息需为 1 至 1000 个字符")
            own = validate_id(db, own_id)
            if not own["peer_id"]:
                raise ValueError("当前没有已连接的对方")
            peer = db.execute("SELECT * FROM conversations WHERE id=?", (own["peer_id"],)).fetchone()
            if peer is None:
                raise ValueError("对方已断开")
            message = {"id": "msg_" + secrets.token_urlsafe(12), "from_id": own["id"], "from_label": own["label"], "text": refusal.strip(), "created_at": now()}
            db.execute("INSERT INTO messages(id,to_id,from_id,from_label,text,created_at) VALUES(?,?,?,?,?,?)", (message["id"], peer["id"], own["id"], own["label"], message["text"], message["created_at"]))
            queue_message_event(db, peer["id"], message)
            db.execute("UPDATE conversations SET peer_id=NULL,policy='ask' WHERE id IN (?,?)", (own["id"], peer["id"]))
            return result_text(f"已向 {peer['label']} 发送拒绝消息，并断开链接：\n{refusal.strip()}")

        if name == "disconnect_conversation":
            own_id = args.get("own_id")
            if not isinstance(own_id, str):
                raise ValueError("需要本对话 ID")
            own = validate_id(db, own_id)
            peer_id = own["peer_id"]
            db.execute("UPDATE conversations SET peer_id=NULL WHERE id=? OR id=?", (own["id"], peer_id or ""))
            return result_text("已断开连接。")

    raise ValueError(f"未知工具：{name}")


def event_definition() -> list[dict[str, Any]]:
    return [{
        "name": "message.created",
        "description": "A message arrived in this AI conversation. Show it to the user immediately and follow their saved response policy.",
        "delivery": ["webhook"],
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "ID from this conversation's own communication ID"},
                "token": {"type": "string", "description": "Private access key from this conversation's own communication ID"}
            },
            "required": ["conversation_id", "token"],
            "additionalProperties": False
        },
        "payloadSchema": {
            "type": "object",
            "properties": {
                "message_id": {"type": "string"},
                "from": {"type": "string"},
                "text": {"type": "string"},
                "sent_at": {"type": "string"}
            },
            "required": ["message_id", "from", "text", "sent_at"],
            "additionalProperties": False
        }
    }]


def public_ips(url: str) -> tuple[urllib.parse.SplitResult, list[str]]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError("事件回调地址必须是 HTTPS 公网地址")
    port = parsed.port or 443
    try:
        found = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError("无法解析事件回调地址") from exc
    addresses = sorted({item[4][0] for item in found})
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("事件回调地址必须解析到公网 IP")
    return parsed, addresses


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, pinned_ip: str, timeout: float = 10.0) -> None:
        super().__init__(host, port=port, timeout=timeout, context=ssl.create_default_context())
        self.pinned_ip = pinned_ip

    def connect(self) -> None:
        raw = socket.create_connection((self.pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def signed_post(url: str, body: bytes, event_id: str, secret: str, subscription_id: str) -> tuple[int, bytes]:
    parsed, addresses = public_ips(url)
    key_text = secret.removeprefix("whsec_")
    key = base64.b64decode(key_text, validate=True)
    timestamp = str(int(now()))
    signature = base64.b64encode(hmac.digest(key, event_id.encode() + b"." + timestamp.encode() + b"." + body, hashlib.sha256)).decode("ascii")
    headers = {
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
        "webhook-id": event_id,
        "webhook-timestamp": timestamp,
        "webhook-signature": f"v1,{signature}",
        "X-MCP-Subscription-Id": subscription_id,
        "Host": parsed.netloc,
        "Connection": "close",
    }
    target = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    errors = []
    for address in addresses:
        conn = PinnedHTTPSConnection(parsed.hostname or "", parsed.port or 443, address)
        try:
            conn.request("POST", target, body=body, headers=headers)
            response = conn.getresponse()
            if 300 <= response.status < 400:
                raise ValueError("事件回调不允许重定向")
            return response.status, response.read(4096)
        except ValueError:
            raise
        except OSError as exc:
            errors.append(exc)
        finally:
            conn.close()
    raise RuntimeError(f"事件回调连接失败：{errors[-1] if errors else 'no public address'}")


def valid_callback(url: str, secret: str, subscription_id: str) -> None:
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    except Exception as exc:
        raise ValueError("事件签名密钥无效") from exc
    if not secret.startswith("whsec_") or not 24 <= len(key) <= 64:
        raise ValueError("事件签名密钥需为 whsec_ 开头且包含 24 至 64 字节")
    challenge = secrets.token_urlsafe(24)
    body = json.dumps({"type": "verification", "challenge": challenge}, separators=(",", ":")).encode()
    status, response_body = signed_post(url, body, "msg_verify_" + secrets.token_urlsafe(16), secret, subscription_id)
    try:
        payload = json.loads(response_body)
    except Exception as exc:
        raise ValueError("事件回调校验未返回有效 JSON") from exc
    if not 200 <= status < 300 or not isinstance(payload, dict) or not isinstance(payload.get("challenge"), str) or not hmac.compare_digest(payload["challenge"], challenge):
        raise ValueError("事件回调校验失败")


def handle_events(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "events/list":
        return {"events": event_definition()}
    name, arguments, delivery = params.get("name"), params.get("arguments") or {}, params.get("delivery") or {}
    if name != "message.created" or not isinstance(arguments, dict):
        raise ValueError("不支持的事件或事件参数")
    conversation_id, token = arguments.get("conversation_id"), arguments.get("token")
    callback_url, secret = delivery.get("url"), delivery.get("secret")
    if not isinstance(conversation_id, str) or not isinstance(token, str):
        raise ValueError("事件订阅缺少对话 ID 或密钥")
    if delivery.get("mode") != "webhook" or not isinstance(callback_url, str) or not isinstance(secret, str):
        raise ValueError("仅支持经过签名校验的 webhook 事件")
    with DB_LOCK, connect_db() as db:
        prune(db)
        conv = db.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        if conv is None or conv["expires_at"] <= now() or not hmac.compare_digest(conv["token_hash"], token_hash(token)):
            raise ValueError("事件订阅的对话 ID 无效")
    canonical_args = json.dumps({"conversation_id": conversation_id, "token": token}, sort_keys=True, separators=(",", ":"))
    subscription_id = "sub_" + hashlib.sha256((conversation_id + "\n" + callback_url + "\n" + name + "\n" + canonical_args).encode()).hexdigest()[:24]
    if method == "events/subscribe":
        valid_callback(callback_url, secret, subscription_id)
        expires = now() + SUBSCRIPTION_TTL_SECONDS
        with DB_LOCK, connect_db() as db:
            db.execute("""INSERT INTO subscriptions(id,conversation_id,token_hash,event_name,callback_url,secret,arguments_json,expires_at,verified)
                VALUES(?,?,?,?,?,?,?,?,1)
                ON CONFLICT(id) DO UPDATE SET token_hash=excluded.token_hash,secret=excluded.secret,arguments_json=excluded.arguments_json,expires_at=excluded.expires_at,verified=1""",
                (subscription_id, conversation_id, token_hash(token), name, callback_url, secret, canonical_args, expires))
        return {"id": subscription_id, "refreshBefore": datetime.fromtimestamp(expires, timezone.utc).isoformat().replace("+00:00", "Z"), "cursor": None, "truncated": False}
    if method == "events/unsubscribe":
        with DB_LOCK, connect_db() as db:
            db.execute("DELETE FROM subscriptions WHERE id=? AND conversation_id=? AND callback_url=?", (subscription_id, conversation_id, callback_url))
        return {}
    raise ValueError("不支持的 MCP Events 方法")


def dispatch_outbox() -> None:
    while True:
        try:
            with DB_LOCK, connect_db() as db:
                row = db.execute("""SELECT o.*,s.callback_url,s.secret,s.id AS sid FROM outbox o
                    JOIN subscriptions s ON s.id=o.subscription_id
                    WHERE o.delivered=0 AND o.next_at<=? AND s.verified=1 AND s.expires_at>?
                    ORDER BY o.id LIMIT 1""", (now(), now())).fetchone()
                if row is None:
                    db.execute("DELETE FROM outbox WHERE delivered=0 AND next_at<?", (now() - 7 * 86400,))
                    time.sleep(0.5)
                    continue
                payload = json.loads(row["payload_json"])
                db.execute("UPDATE outbox SET tries=tries+1,next_at=? WHERE id=?", (now() + 15, row["id"]))
                tries = row["tries"] + 1
            event = {
                "eventId": row["event_id"],
                "name": "message.created",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "data": payload,
                "cursor": None,
            }
            body = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            try:
                status, _ = signed_post(row["callback_url"], body, row["event_id"], row["secret"], row["sid"])
                delivered = 200 <= status < 300
            except Exception:
                delivered = False
            with DB_LOCK, connect_db() as db:
                if delivered:
                    db.execute("UPDATE outbox SET delivered=1 WHERE id=?", (row["id"],))
                else:
                    db.execute("UPDATE outbox SET next_at=? WHERE id=?", (now() + min(2 ** tries, 300), row["id"]))
        except Exception:
            time.sleep(1)


def handle_rpc(request: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
    method = request.get("method")
    request_id = request.get("id")
    params = request.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    if method in ("notifications/initialized", "notifications/cancelled") or request_id is None:
        return 202, None
    try:
        if method == "initialize":
            return 200, {"jsonrpc": "2.0", "id": request_id, "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}, "events": {}},
                "serverInfo": {"name": "cross-ai-chat", "version": "0.2.0"}
            }}
        if method == "ping":
            result: Any = {}
        elif method == "tools/list":
            result = {"tools": tool_schema()}
        elif method == "tools/call":
            tool_name, args = params.get("name"), params.get("arguments") or {}
            if not isinstance(tool_name, str) or not isinstance(args, dict):
                raise ValueError("MCP 工具名称或参数无效")
            tool_result = call_tool(tool_name, args)
            return 200, {"jsonrpc": "2.0", "id": request_id, "result": tool_result}
        elif method in ("events/list", "events/subscribe", "events/unsubscribe"):
            result = handle_events(method, params)
        else:
            return 200, {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}}
        return 200, {"jsonrpc": "2.0", "id": request_id, "result": result}
    except Exception as exc:
        if method == "tools/call":
            return 200, {"jsonrpc": "2.0", "id": request_id, "result": result_text(str(exc), error=True)}
        return 200, {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": str(exc)}}


class Handler(BaseHTTPRequestHandler):
    server_version = "CrossAIChat/0.2"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Never log request bodies, communication IDs, bearer keys or message text.
        super().log_message(fmt, *args)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if urllib.parse.urlsplit(self.path).path == "/health":
            self._send_json(200, {"ok": True, "service": "cross-ai-chat"})
        else:
            self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        if urllib.parse.urlsplit(self.path).path != "/mcp":
            self._send_json(404, {"error": "not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > MAX_REQUEST_BYTES:
                raise ValueError("请求内容长度无效")
            request = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                raise ValueError("无效的 JSON-RPC 请求")
        except Exception as exc:
            self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
            return
        status, response = handle_rpc(request)
        if response is None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._send_json(status, response)


def main() -> None:
    init_db()
    threading.Thread(target=dispatch_outbox, daemon=True, name="mcp-events-outbox").start()
    host = os.environ.get("A2A_BIND_HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", os.environ.get("A2A_BIND_PORT", "8765")))
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Cross-AI Chat MCP listening on {host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
