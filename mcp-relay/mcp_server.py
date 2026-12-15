#!/usr/bin/env python3
"""Dependency-free MCP stdio server for the A2A chat relay."""

from __future__ import annotations

import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


RELAY_URL = os.environ.get("A2A_RELAY_URL", "http://127.0.0.1:8765").rstrip("/")
PUBLIC_URL = os.environ.get("A2A_PUBLIC_URL", RELAY_URL).rstrip("/")
DISPLAY_NAME = os.environ.get("A2A_DISPLAY_NAME", "AI conversation")
CREATE_TOKEN = os.environ.get("A2A_CREATE_TOKEN", "")
CONNECTIONS: dict[str, dict[str, str]] = {}


def post_json(base_url: str, path: str, payload: dict[str, Any], *, auth: bool = False) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if auth and CREATE_TOKEN:
        headers["Authorization"] = f"Bearer {CREATE_TOKEN}"
    request = urllib.request.Request(base_url + path, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=35) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8"))
            reason = detail.get("error", f"HTTP {exc.code}")
        except Exception:
            reason = f"HTTP {exc.code}"
        raise RuntimeError(reason) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"relay unavailable: {exc}") from exc
    if not isinstance(result, dict):
        raise RuntimeError("relay returned an invalid response")
    return result


def parse_comm_id(comm_id: str) -> tuple[str, str, str]:
    parsed = urllib.parse.urlsplit(comm_id.strip())
    if parsed.scheme not in ("a2a+http", "a2a+https") or not parsed.hostname:
        raise ValueError("通讯 ID 格式无效；请使用完整的 a2a+http(s)://主机:端口/房间#密钥 ID")
    if parsed.username or parsed.password or parsed.query or not parsed.fragment:
        raise ValueError("通讯 ID 缺少密钥，或包含不支持的 URL 参数")
    if parsed.path.count("/") != 1 or len(parsed.path) < 2:
        raise ValueError("通讯 ID 缺少房间编号")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("通讯 ID 端口无效") from exc
    authority = parsed.netloc
    base_url = f"{parsed.scheme.removeprefix('a2a+')}://{authority}"
    room_id = parsed.path[1:]
    if any(c.isspace() for c in room_id + parsed.fragment):
        raise ValueError("通讯 ID 格式无效")
    return base_url, room_id, parsed.fragment


def comm_id_from(base_url: str, room_id: str, key: str) -> str:
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.path not in ("", "/"):
        raise ValueError("A2A_PUBLIC_URL must be an http(s) origin without a path")
    scheme = "a2a+https" if parsed.scheme == "https" else "a2a+http"
    return f"{scheme}://{parsed.netloc}/{room_id}#{key}"


def connect_id(comm_id: str, label: str | None = None) -> dict[str, str]:
    comm_id = comm_id.strip()
    if comm_id in CONNECTIONS:
        return CONNECTIONS[comm_id]
    base_url, room_id, key = parse_comm_id(comm_id)
    client_id = secrets.token_urlsafe(12)
    info = post_json(base_url, "/v1/connect", {
        "room_id": room_id,
        "key": key,
        "client_id": client_id,
        "label": label or DISPLAY_NAME,
    })
    connection = {"base_url": base_url, "room_id": room_id, "key": key, "client_id": client_id}
    CONNECTIONS[comm_id] = connection
    return {**connection, "peer_count": str(info.get("peer_count", 0)),
            "peer_labels": ", ".join(info.get("peer_labels", []))}


TOOLS = [
    {
        "name": "create_link",
        "description": "Create this conversation's shareable communication ID and register it with the relay. The full ID is a bearer secret: show it only to the intended person.",
        "inputSchema": {"type": "object", "properties": {"label": {"type": "string", "description": "A short name shown to the other conversation"}}, "additionalProperties": False},
    },
    {
        "name": "connect",
        "description": "Connect this conversation to the owner of a full A2A communication ID. The peer must also have joined the same ID.",
        "inputSchema": {"type": "object", "properties": {"comm_id": {"type": "string", "description": "The full a2a+http(s) ID shared by the other conversation"}, "label": {"type": "string", "description": "A short name for this conversation"}}, "required": ["comm_id"], "additionalProperties": False},
    },
    {
        "name": "send_message",
        "description": "Send one text message to the connected AI conversation. Messages are relayed only when both sides are connected.",
        "inputSchema": {"type": "object", "properties": {"comm_id": {"type": "string"}, "text": {"type": "string", "description": "Message to send, up to 16000 characters"}}, "required": ["comm_id", "text"], "additionalProperties": False},
    },
    {
        "name": "receive_message",
        "description": "Wait up to 25 seconds for one message from the connected AI conversation. Call again if needed.",
        "inputSchema": {"type": "object", "properties": {"comm_id": {"type": "string"}, "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 25}}, "required": ["comm_id"], "additionalProperties": False},
    },
    {
        "name": "disconnect",
        "description": "Disconnect this conversation from a communication ID.",
        "inputSchema": {"type": "object", "properties": {"comm_id": {"type": "string"}}, "required": ["comm_id"], "additionalProperties": False},
    },
]


def call_tool(name: str, args: dict[str, Any]) -> str:
    if name == "create_link":
        label = args.get("label") or DISPLAY_NAME
        if not isinstance(label, str) or not 1 <= len(label) <= 80:
            raise ValueError("名称需为 1 到 80 个字符")
        created = post_json(RELAY_URL, "/v1/rooms", {"label": label}, auth=True)
        comm_id = comm_id_from(PUBLIC_URL, created["room_id"], created["key"])
        connect_id(comm_id, label)
        return (f"已创建通讯 ID：`{comm_id}`\n名称：{label}\n有效期：24 小时。\n"
                "把完整 ID 私下发给对方；它包含访问密钥，任何拿到它的人都能加入。")

    if name == "connect":
        comm_id = args.get("comm_id")
        if not isinstance(comm_id, str):
            raise ValueError("comm_id 必须是字符串")
        info = connect_id(comm_id, args.get("label"))
        peer = info.get("peer_labels") or "对方尚未加入"
        return f"已连接通讯 ID。当前已加入人数：{info['peer_count']}；对方：{peer}。现在可以通过 send_message / receive_message 往返消息。"

    if name == "send_message":
        comm_id, message = args.get("comm_id"), args.get("text")
        if not isinstance(comm_id, str) or not isinstance(message, str):
            raise ValueError("comm_id 和 text 必须是字符串")
        connection = CONNECTIONS.get(comm_id.strip()) or connect_id(comm_id)
        result = post_json(connection["base_url"], "/v1/send", {
            "room_id": connection["room_id"], "key": connection["key"],
            "client_id": connection["client_id"], "text": message,
        })
        return "已发送。" if result.get("sent") else "未发送。"

    if name == "receive_message":
        comm_id = args.get("comm_id")
        if not isinstance(comm_id, str):
            raise ValueError("comm_id 必须是字符串")
        wait_seconds = args.get("wait_seconds", 0)
        if not isinstance(wait_seconds, int):
            raise ValueError("wait_seconds 必须是整数")
        connection = CONNECTIONS.get(comm_id.strip()) or connect_id(comm_id)
        result = post_json(connection["base_url"], "/v1/receive", {
            "room_id": connection["room_id"], "key": connection["key"],
            "client_id": connection["client_id"], "wait_seconds": wait_seconds,
        })
        message = result.get("message")
        if message is None:
            return "等待超时，目前没有新消息。"
        return f"收到来自 {message['from']} 的消息：\n{message['text']}"

    if name == "disconnect":
        comm_id = args.get("comm_id")
        if not isinstance(comm_id, str):
            raise ValueError("comm_id 必须是字符串")
        connection = CONNECTIONS.pop(comm_id.strip(), None)
        if connection:
            post_json(connection["base_url"], "/v1/disconnect", {
                "room_id": connection["room_id"], "key": connection["key"],
                "client_id": connection["client_id"],
            })
        return "已断开连接。" if connection else "当前没有该 ID 的连接。"

    raise ValueError(f"unknown tool: {name}")


def send_response(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def handle_rpc(request: dict[str, Any]) -> None:
    method = request.get("method")
    request_id = request.get("id")
    params = request.get("params") or {}
    if method == "notifications/initialized" or method == "notifications/cancelled":
        return
    if method == "initialize":
        send_response({"jsonrpc": "2.0", "id": request_id, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "a2a-chat-bridge", "version": "0.1.0"},
        }})
        return
    if method == "ping":
        send_response({"jsonrpc": "2.0", "id": request_id, "result": {}})
        return
    if method == "tools/list":
        send_response({"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}})
        return
    if method == "tools/call":
        try:
            text = call_tool(params.get("name", ""), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        except Exception as exc:  # Return actionable tool errors to the model.
            result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        send_response({"jsonrpc": "2.0", "id": request_id, "result": result})
        return
    if request_id is not None:
        send_response({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}})


def main() -> None:
    for line in sys.stdin.buffer:
        try:
            request = json.loads(line.decode("utf-8"))
            if isinstance(request, dict):
                handle_rpc(request)
        except Exception:
            # MCP stdio must stay free of logs; malformed input is ignored.
            continue


if __name__ == "__main__":
    main()
