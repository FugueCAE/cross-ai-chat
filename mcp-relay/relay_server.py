#!/usr/bin/env python3
"""Small in-memory relay for linking two AI conversations."""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse


MAX_MESSAGE_CHARS = 16_000
MAX_INBOX_MESSAGES = 100
DEFAULT_TTL_SECONDS = 24 * 60 * 60


class Room:
    def __init__(self, label: str, ttl_seconds: int) -> None:
        self.key = secrets.token_urlsafe(24)
        self.expires_at = time.time() + ttl_seconds
        self.clients: dict[str, str] = {}
        self.inboxes: dict[str, deque[dict[str, Any]]] = {}
        self.label = label


class RelayState:
    def __init__(self) -> None:
        self.rooms: dict[str, Room] = {}
        self.condition = threading.Condition()

    def cleanup(self) -> None:
        now = time.time()
        for room_id in [rid for rid, room in self.rooms.items() if room.expires_at <= now]:
            del self.rooms[room_id]


STATE = RelayState()


class Handler(BaseHTTPRequestHandler):
    server_version = "A2AChatBridge/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Avoid logging request bodies, IDs, or bearer keys.
        super().log_message(fmt, *args)

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 1_000_000:
                raise ValueError("body size is invalid")
            obj = json.loads(self.rfile.read(length))
            if not isinstance(obj, dict):
                raise ValueError("JSON body must be an object")
            return obj
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError("invalid JSON request") from exc

    def _room(self, body: dict[str, Any]) -> tuple[str, Room] | None:
        room_id, key = body.get("room_id"), body.get("key")
        if not isinstance(room_id, str) or not isinstance(key, str):
            return None
        with STATE.condition:
            STATE.cleanup()
            room = STATE.rooms.get(room_id)
            if room is None or not secrets.compare_digest(room.key, key):
                return None
            return room_id, room

    def do_GET(self) -> None:  # noqa: N802
        if urlparse(self.path).path == "/health":
            self._json(200, {"ok": True, "service": "a2a-chat-bridge"})
            return
        self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            body = self._body()
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return

        if path == "/v1/rooms":
            expected_token = os.environ.get("A2A_CREATE_TOKEN", "")
            provided = self.headers.get("Authorization", "")
            if expected_token and not secrets.compare_digest(
                provided, f"Bearer {expected_token}"
            ):
                self._json(401, {"error": "create_unauthorized"})
                return
            label = body.get("label", "AI conversation")
            ttl = body.get("ttl_seconds", DEFAULT_TTL_SECONDS)
            if not isinstance(label, str) or not 1 <= len(label) <= 80:
                self._json(400, {"error": "label must be 1-80 characters"})
                return
            if not isinstance(ttl, int) or not 60 <= ttl <= 7 * 24 * 60 * 60:
                self._json(400, {"error": "ttl_seconds must be between 60 and 604800"})
                return
            room_id = secrets.token_urlsafe(12)
            room = Room(label, ttl)
            with STATE.condition:
                STATE.cleanup()
                STATE.rooms[room_id] = room
            self._json(201, {"room_id": room_id, "key": room.key, "expires_at": room.expires_at})
            return

        if path == "/v1/connect":
            pair = self._room(body)
            client_id, label = body.get("client_id"), body.get("label", "AI conversation")
            if pair is None:
                self._json(404, {"error": "invalid_or_expired_id"})
                return
            if not isinstance(client_id, str) or not isinstance(label, str):
                self._json(400, {"error": "client_id and label must be strings"})
                return
            room_id, room = pair
            with STATE.condition:
                if client_id not in room.clients and len(room.clients) >= 2:
                    self._json(409, {"error": "room_full"})
                    return
                room.clients[client_id] = label[:80]
                room.inboxes.setdefault(client_id, deque())
                STATE.condition.notify_all()
                self._json(200, {
                    "connected": True,
                    "peer_count": len(room.clients),
                    "your_label": room.clients[client_id],
                    "peer_labels": [v for k, v in room.clients.items() if k != client_id],
                    "expires_at": room.expires_at,
                })
            return

        if path == "/v1/send":
            pair = self._room(body)
            sender_id, message = body.get("client_id"), body.get("text")
            if pair is None:
                self._json(404, {"error": "invalid_or_expired_id"})
                return
            if not isinstance(sender_id, str) or not isinstance(message, str):
                self._json(400, {"error": "client_id and text must be strings"})
                return
            if not message.strip() or len(message) > MAX_MESSAGE_CHARS:
                self._json(400, {"error": f"text must be 1-{MAX_MESSAGE_CHARS} characters"})
                return
            room_id, room = pair
            with STATE.condition:
                if sender_id not in room.clients:
                    self._json(403, {"error": "client_not_connected"})
                    return
                peers = [cid for cid in room.clients if cid != sender_id]
                if not peers:
                    self._json(409, {"error": "peer_not_connected"})
                    return
                inbox = room.inboxes[peers[0]]
                if len(inbox) >= MAX_INBOX_MESSAGES:
                    self._json(429, {"error": "peer_inbox_full"})
                    return
                inbox.append({
                    "message_id": secrets.token_urlsafe(9),
                    "from": room.clients[sender_id],
                    "text": message,
                    "sent_at": time.time(),
                })
                STATE.condition.notify_all()
            self._json(202, {"sent": True})
            return

        if path == "/v1/receive":
            pair = self._room(body)
            client_id = body.get("client_id")
            wait_seconds = body.get("wait_seconds", 0)
            if pair is None:
                self._json(404, {"error": "invalid_or_expired_id"})
                return
            if not isinstance(client_id, str) or not isinstance(wait_seconds, int):
                self._json(400, {"error": "client_id and integer wait_seconds are required"})
                return
            wait_seconds = max(0, min(wait_seconds, 25))
            _, room = pair
            deadline = time.time() + wait_seconds
            with STATE.condition:
                if client_id not in room.clients:
                    self._json(403, {"error": "client_not_connected"})
                    return
                inbox = room.inboxes[client_id]
                while not inbox and time.time() < deadline:
                    STATE.condition.wait(timeout=deadline - time.time())
                    if room.expires_at <= time.time():
                        self._json(404, {"error": "invalid_or_expired_id"})
                        return
                if inbox:
                    self._json(200, {"message": inbox.popleft()})
                else:
                    self._json(200, {"message": None})
            return

        if path == "/v1/disconnect":
            pair = self._room(body)
            client_id = body.get("client_id")
            if pair is None:
                self._json(404, {"error": "invalid_or_expired_id"})
                return
            _, room = pair
            with STATE.condition:
                if isinstance(client_id, str):
                    room.clients.pop(client_id, None)
                    room.inboxes.pop(client_id, None)
                self._json(200, {"disconnected": True})
            return

        self._json(404, {"error": "not_found"})


def main() -> None:
    host = os.environ.get("A2A_BIND_HOST", "127.0.0.1")
    port = int(os.environ.get("A2A_BIND_PORT", os.environ.get("PORT", "8765")))
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"A2A chat relay listening on {host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
