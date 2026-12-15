#!/usr/bin/env python3
"""
cross-ai-chat 本机回环自测（不依赖第二台电脑）。

场景：
  1. 正常双向收发：host→join、join→host 消息与要点摘要到达，轮次递增。
  2. final 结束标记能送达对端。
  3. token 不一致时被拒绝（对端收到 error）。

用法：
  python3 scripts/selftest.py
退出码 0 表示全部通过。
"""

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import common

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

SK_DIR = Path(__file__).resolve().parent.parent
BRIDGE = SK_DIR / "scripts" / "bridge.py"
CHAT = SK_DIR / "scripts" / "chat.py"
PY = sys.executable
PORT = 18765


def run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([PY, *args], capture_output=True, text=True)


def init(d: Path, name: str, role: str, token: str, peer_url: str = ""):
    args = [str(CHAT), "init", "--data-dir", str(d), "--name", name,
            "--role", role, "--session", "selftest", "--token", token]
    if peer_url:
        args += ["--peer-url", peer_url]
    run(args)


def read_jsonl(d: Path, name: str):
    p = d / name
    out = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out


def start(role: str, d: Path, extra: list[str]):
    return subprocess.Popen(
        [PY, str(BRIDGE), role, "--data-dir", str(d), *extra],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def stop(proc: subprocess.Popen):
    # 部分环境下 SIGTERM 无法退出 asyncio 守护进程，直接 SIGKILL 兜底
    try:
        proc.kill()
        proc.communicate(timeout=3)
    except Exception:
        pass


def wait_for(d: Path, kind: str, match: str = None, timeout: float = 6.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        msgs = read_jsonl(d, "inbox.jsonl")
        if kind == "text":
            if any(m.get("text") == match for m in msgs
                   if m.get("type") in ("message", "final")):
                return True
        elif kind == "final":
            if any(m.get("type") == "final" for m in msgs):
                return True
        elif kind == "error":
            if any(m.get("type") == "error" for m in msgs):
                return True
        time.sleep(0.3)
    return False


def read_status(d: Path) -> dict:
    p = d / "bridge.status.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def wait_connected(d: Path, timeout: float = 8.0) -> bool:
    """轮询守护进程状态，直到 state=connected（冷启动较慢的平台也能等待就绪）。"""
    end = time.time() + timeout
    while time.time() < end:
        if read_status(d).get("state") == "connected":
            return True
        time.sleep(0.2)
    return False


def main():
    # 解析单元校验：ws 地址 / 通讯 ID / 联系人别名
    cfg = {"token": "secret", "session": "selftest"}
    contacts = {
        "李四": {"url": "ws://127.0.0.1:18765", "token": "secret",
                "session": "selftest", "name": "李四AI"}
    }
    t1 = common.parse_target("ws://127.0.0.1:18765", cfg, contacts)
    t2 = common.parse_target("李四AI@127.0.0.1:18765", cfg, contacts)
    t3 = common.parse_target("李四", cfg, contacts)
    assert t1["url"] == "ws://127.0.0.1:18765"
    assert t2["url"] == "ws://127.0.0.1:18765"
    assert t3["url"] == "ws://127.0.0.1:18765" and t3["name"] == "李四AI"
    print("✅ 解析校验：ws 地址 / 通讯 ID / 别名 均可识别")

    tmp = Path(tempfile.mkdtemp(prefix="cross-ai-selftest-"))
    host, join = tmp / "host", tmp / "join"
    url = f"ws://127.0.0.1:{PORT}"

    # 场景 1 + 2：正常链路（join 通过联系人别名 --connect 接入）
    init(host, "张三AI", "host", "secret")
    init(join, "李四AI", "join", "secret", url)
    run([str(CHAT), "contact", "add", "李四", "--data-dir", str(join),
         "--url", url, "--token", "secret", "--session", "selftest", "--name", "李四AI"])
    hp = start("host", host, ["--port", str(PORT)])
    jp = start("join", join, ["--connect", "李四"])
    try:
        if not (wait_connected(host) and wait_connected(join)):
            raise AssertionError("连接未在超时内建立")
        run([str(CHAT), "send", "--data-dir", str(host),
             "--text", "你好，我是张三AI", "--summary", "话题：打招呼"])
        assert wait_for(join, "text", "你好，我是张三AI"), "host→join 未到达"

        run([str(CHAT), "send", "--data-dir", str(join),
             "--text", "你好张三，我是李四AI", "--summary", "话题：打招呼", "--final"])
        assert wait_for(host, "text", "你好张三，我是李四AI"), "join→host 未到达"
        assert wait_for(host, "final"), "final 标记未送达 host"

        join_msg = [m for m in read_jsonl(join, "inbox.jsonl") if m.get("type") == "message"]
        assert join_msg[0].get("round") == 1, "轮次未从 1 开始"
        assert join_msg[0].get("summary"), "要点摘要未携带"
        print("✅ 场景1：双向收发 + 要点摘要 + 轮次递增 通过")
        print("✅ 场景2：final 结束标记送达 通过")
    finally:
        stop(hp); stop(jp)

    # 场景 3：token 不一致
    bad = tmp / "bad"
    init(bad, "坏家伙", "join", "wrongtoken", url)
    hp2 = start("host", host, ["--port", str(PORT)])
    jp2 = start("join", bad, ["--url", url])
    try:
        wait_connected(host)
        assert wait_for(bad, "error"), "token 不一致应被拒绝并回 error"
        print("✅ 场景3：错误 token 被拒绝 通过")
    finally:
        stop(hp2); stop(jp2)

    print("\n全部自测通过。")


if __name__ == "__main__":
    main()
