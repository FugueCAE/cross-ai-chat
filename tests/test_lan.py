"""Exercise the installed skill's CLI in separate, temporary user profiles."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
NODE = shutil.which("node")


class LanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_cli(self, *args, profile="host", node=False, expect_ok=True):
        exe, script = (NODE, "lan-client.cjs") if node else (sys.executable, "lan.py")
        env = dict(os.environ, CROSS_AI_BIND="127.0.0.1",
                   CROSS_AI_HOME=str(self.root / profile), PYTHONIOENCODING="utf-8")
        proc = subprocess.run(
            [exe, str(SCRIPTS / script), *args],
            cwd=self.root, env=env, timeout=12, capture_output=True, encoding="utf-8",
        )
        result = json.loads(proc.stdout)
        self.assertEqual(proc.returncode == 0, result["ok"], proc.stderr or proc.stdout)
        if expect_ok is not None:
            self.assertEqual(result["ok"], expect_ok, result)
        return result

    def invite(self):
        host = self.run_cli("open")
        self.addCleanup(self.run_cli, "stop", "--chat", host["chat"])
        self.assertRegex(host["id"], r"^127\.0\.0\.1:\d+/[0-9a-f]{32}$")
        return host

    def join(self, invitation, node=False):
        joined = self.run_cli("connect", invitation, "--wait", "0", profile="guest", node=node)
        self.assertTrue(joined["connected"])
        return joined

    def receive(self, host):
        return self.run_cli("receive", "--chat", host["chat"], "--wait", "0").get("message")

    def test_connect_delivers_waiting_message_and_once_resets(self):
        host = self.invite()
        text = '你好，豆包！\n请回答 “收到”。'
        self.run_cli("send", "--chat", host["chat"], "--text", text)
        guest = self.join(host["id"])
        self.assertEqual(guest["message"]["text"], text)
        self.assertEqual(guest["mode"], "ask")
        reply = self.run_cli("once", "--chat", guest["chat"], "--text", "收到", profile="guest")
        self.assertEqual(reply["mode"], "ask")
        self.assertEqual(self.receive(host)["text"], "收到")
        self.assertIsNone(self.receive(host))
        self.assertEqual(self.run_cli("status", "--chat", host["chat"])["pending"]["text"], "收到")
        self.run_cli("once", "--chat", host["chat"], "--text", "第二条")
        next_msg = self.run_cli("receive", "--chat", guest["chat"], "--wait", "0", profile="guest")
        self.assertEqual(next_msg["mode"], "ask")
        self.assertEqual(next_msg["message"]["text"], "第二条")

    def test_separate_conversations_and_auto_mode(self):
        first, second = self.invite(), self.invite()
        self.assertNotEqual(first["id"], second["id"])
        a, b = self.join(first["id"]), self.join(second["id"])
        self.assertNotEqual(a["chat"], b["chat"])
        self.run_cli("send", "--chat", a["chat"], "--text", "A", profile="guest")
        self.assertIsNone(self.receive(second))
        self.assertEqual(self.receive(first)["text"], "A")
        auto = self.run_cli("auto", "--chat", first["chat"], "--text", "自动回复 A")
        self.assertEqual(auto["mode"], "auto")
        self.assertEqual(self.run_cli("status", "--chat", first["chat"])["mode"], "auto")
        self.assertEqual(self.run_cli("status", "--chat", second["chat"])["mode"], "ask")
        got = self.run_cli("receive", "--chat", a["chat"], "--wait", "0", profile="guest")
        self.assertEqual(got["message"]["text"], "自动回复 A")

    def test_refusal_survives_disconnect_and_is_not_repeated(self):
        host = self.invite()
        self.run_cli("send", "--chat", host["chat"], "--text", "可以聊聊吗？")
        guest = self.join(host["id"])
        self.run_cli("reject", "--chat", guest["chat"], profile="guest")
        notice = self.receive(host)
        self.assertEqual(notice["kind"], "refusal")
        self.assertTrue(notice["text"])
        self.assertFalse(self.run_cli("status", "--chat", host["chat"])["connected"])
        # Both an idempotent acknowledgement and an explicit closed error are fine.
        self.run_cli("reject", "--chat", guest["chat"], profile="guest", expect_ok=None)
        self.assertIsNone(self.receive(host))

    def test_invalid_invites_cannot_claim_slot(self):
        host = self.invite()
        invite = host["id"]
        wrong = invite[:-1] + ("0" if invite[-1] != "0" else "1")
        for bad in (wrong, "not-an-id", invite + "/bad"):
            with self.subTest(invitation=bad):
                self.run_cli("connect", bad, "--wait", "0", profile="guest", expect_ok=False)
        self.join(invite)
        self.run_cli("connect", invite, "--wait", "0", profile="other", expect_ok=False)

    @unittest.skipUnless(NODE, "Node.js is unavailable")
    def test_node_client_can_join_and_reply(self):
        host = self.invite()
        self.run_cli("send", "--chat", host["chat"], "--text", "你好")
        guest = self.join("“" + host["id"] + "”", node=True)
        self.assertEqual(guest["message"]["text"], "你好")
        self.run_cli("once", "--chat", guest["chat"], "--text", "已收到", profile="guest", node=True)
        self.assertEqual(self.receive(host)["text"], "已收到")


if __name__ == "__main__":
    unittest.main()
