import json
import os
import re
import socket
import subprocess
import sys
import time
import unittest
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class MCPProcess:
    def __init__(self, env):
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "mcp_server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
        self.next_id = 1
        self.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
        self.send_notification("notifications/initialized")

    def send_notification(self, method):
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.proc.stdin.flush()

    def rpc(self, method, params=None):
        request_id = self.next_id
        self.next_id += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                error = self.proc.stderr.read()
                raise AssertionError(f"MCP server stopped unexpectedly: {error}")
            response = json.loads(line)
            if response.get("id") == request_id:
                return response

    def tool(self, name, arguments):
        result = self.rpc("tools/call", {"name": name, "arguments": arguments})["result"]
        text = result["content"][0]["text"]
        if result.get("isError"):
            raise AssertionError(f"tool {name} failed: {text}")
        return text

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if stream and not stream.closed:
                stream.close()


class BridgeIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        env = os.environ.copy()
        env.update({"A2A_BIND_HOST": "127.0.0.1", "A2A_BIND_PORT": str(self.port)})
        self.relay = subprocess.Popen(
            [sys.executable, str(ROOT / "relay_server.py")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                urllib.request.urlopen(self.base + "/health", timeout=0.2).read()
                break
            except Exception:
                time.sleep(0.05)
        else:
            self.fail("relay did not start")
        self.mcp_env = os.environ.copy()
        self.mcp_env.update({"A2A_RELAY_URL": self.base, "A2A_PUBLIC_URL": self.base})
        self.a = MCPProcess(self.mcp_env)
        self.b = MCPProcess(self.mcp_env)

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.relay.terminate()
        self.relay.wait(timeout=5)

    def test_two_conversations_exchange_messages(self):
        created = self.a.tool("create_link", {"label": "张三-A"})
        match = re.search(r"`(a2a\+http://[^`]+)`", created)
        self.assertIsNotNone(match, created)
        comm_id = match.group(1)

        connected = self.b.tool("connect", {"comm_id": comm_id, "label": "李四-B"})
        self.assertIn("当前已加入人数：2", connected)

        self.a.tool("send_message", {"comm_id": comm_id, "text": "你好，李四的 AI。"})
        received_b = self.b.tool("receive_message", {"comm_id": comm_id, "wait_seconds": 1})
        self.assertIn("你好，李四的 AI。", received_b)
        self.assertIn("张三-A", received_b)

        self.b.tool("send_message", {"comm_id": comm_id, "text": "你好，张三的 AI。"})
        received_a = self.a.tool("receive_message", {"comm_id": comm_id, "wait_seconds": 1})
        self.assertIn("你好，张三的 AI。", received_a)
        self.assertIn("李四-B", received_a)


if __name__ == "__main__":
    unittest.main()
