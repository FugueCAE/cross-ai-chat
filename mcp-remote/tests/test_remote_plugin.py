import json
import os
import re
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.request import Request, urlopen

os.environ["A2A_PUBLIC_URL"] = "http://127.0.0.1:8765"
import server


class RemotePluginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        server.DATA_DIR = __import__("pathlib").Path(cls.tmp.name)
        server.DATABASE = server.DATA_DIR / "test.sqlite3"
        server.PUBLIC_URL = "http://127.0.0.1:8765"
        server.init_db()
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.http.server_address[1]
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.tmp.cleanup()

    def rpc(self, method, params=None, req_id=1):
        body = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}).encode()
        req = Request(f"http://127.0.0.1:{self.port}/mcp", data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(req, timeout=5) as response:
            return json.loads(response.read())

    def create_id(self, label):
        response = self.rpc("tools/call", {"name": "create_conversation_id", "arguments": {"label": label}})
        text = response["result"]["content"][0]["text"]
        match = re.search(r"`(a2a\+http[^`]+)`", text)
        self.assertIsNotNone(match, text)
        return match.group(1)

    def call_tool(self, name, args):
        return self.rpc("tools/call", {"name": name, "arguments": args})["result"]["content"][0]["text"]

    def test_two_conversations_connect_exchange_and_reject(self):
        a_id = self.create_id("对话 A")
        b_id = self.create_id("对话 B")
        self.assertNotEqual(a_id, b_id)

        connected = self.call_tool("connect_conversation", {"own_id": b_id, "peer_id": a_id})
        self.assertIn("已连接", connected)
        sent = self.call_tool("send_message", {"own_id": a_id, "text": "你好，来自 A"})
        self.assertIn("已发送", sent)
        received = self.call_tool("read_pending_messages", {"own_id": b_id})
        self.assertIn("你好，来自 A", received)

        policy = self.call_tool("set_response_policy", {"own_id": b_id, "policy": "once"})
        self.assertIn("仅回复一次", policy)
        self.call_tool("send_message", {"own_id": b_id, "text": "来自 B 的唯一回复"})
        peer_received = self.call_tool("read_pending_messages", {"own_id": a_id})
        self.assertIn("来自 B 的唯一回复", peer_received)
        self.assertEqual(server.validate_id(server.connect_db(), b_id)["policy"], "ask")

        rejected = self.call_tool("reject_message", {"own_id": b_id})
        self.assertIn("发送拒绝消息", rejected)
        self.assertIn(server.DECLINE_TEXT, self.call_tool("read_pending_messages", {"own_id": a_id}))
        disconnected = self.call_tool("send_message", {"own_id": a_id, "text": "再次联系"})
        self.assertTrue("尚未连接" in disconnected or "对方" in disconnected or "Error" in disconnected)

    def test_events_are_advertised_and_private_callback_is_blocked(self):
        initialized = self.rpc("initialize", {"protocolVersion": "2025-03-26"})
        self.assertIn("events", initialized["result"]["capabilities"])
        events = self.rpc("events/list")
        self.assertEqual(events["result"]["events"][0]["name"], "message.created")

        comm_id = self.create_id("回调安全检查")
        _, conv_id, token = server.parse_id(comm_id)
        secret = "whsec_" + __import__("base64").b64encode(b"x" * 32).decode()
        subscribed = self.rpc("events/subscribe", {
            "name": "message.created",
            "arguments": {"conversation_id": conv_id, "token": token},
            "delivery": {"mode": "webhook", "url": "https://127.0.0.1/hook", "secret": secret}
        })
        self.assertEqual(subscribed["error"]["code"], -32000)
        self.assertIn("公网", subscribed["error"]["message"])

    def test_signed_event_subscription_queues_incoming_messages(self):
        own_id = self.create_id("订阅方")
        peer_id = self.create_id("发送方")
        _, own_conversation, own_token = server.parse_id(own_id)
        secret = "whsec_" + __import__("base64").b64encode(b"s" * 32).decode()

        def echo_challenge(url, body, event_id, signing_key, subscription_id):
            challenge = json.loads(body)["challenge"]
            return 200, json.dumps({"challenge": challenge}).encode()

        with mock.patch.object(server, "signed_post", side_effect=echo_challenge):
            subscribed = self.rpc("events/subscribe", {
                "name": "message.created",
                "arguments": {"conversation_id": own_conversation, "token": own_token},
                "delivery": {"mode": "webhook", "url": "https://events.example.net/hook", "secret": secret}
            })
        self.assertIn("id", subscribed["result"])
        self.call_tool("connect_conversation", {"own_id": peer_id, "peer_id": own_id})
        self.call_tool("send_message", {"own_id": peer_id, "text": "事件应显示这条内容"})

        with server.connect_db() as db:
            queued = db.execute("SELECT payload_json FROM outbox WHERE subscription_id=? AND delivered=0", (subscribed["result"]["id"],)).fetchone()
        self.assertIsNotNone(queued)
        self.assertIn("事件应显示这条内容", queued["payload_json"])

    def test_unknown_method_reports_protocol_error(self):
        response = self.rpc("no/such-method")
        self.assertEqual(response["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
