#!/usr/bin/env python3
"""
cross-ai-chat 本地文件箱 CLI。

本机 AI Agent 通过本脚本与 bridge.py 守护进程交换消息，不直接操作网络：
  init    初始化会话目录与身份配置
  inbox   查看对端发来的消息（--unread 仅看未读）
  send    把本轮发言写入待发箱（bridge 守护进程会自动发出）
  notes   查看 / 维护本地要点笔记（只存要点，不传完整历史）
  status  查看桥接状态

消息默认只携带“本轮发言原文 + 一段要点摘要”，不同步完整对话历史。
"""

import argparse
import json
import secrets
import sys
import time
import uuid
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


NOTES_TEMPLATE = """# 对话要点（本地维护，不外传完整历史）

- 话题：
- 已达成共识：
- 己方立场：
- 对方立场：
- 待决问题：
- 最近更新：
"""


def now_ts() -> float:
    return time.time()


def load_jsonl(path: Path) -> list[dict]:
    items = []
    if not path.exists():
        return items
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return items


def cmd_init(args) -> int:
    d = Path(args.data_dir)
    d.mkdir(parents=True, exist_ok=True)
    cfg_path = d / "config.json"

    if cfg_path.exists() and not args.force:
        print("config.json 已存在（如需覆盖加 --force）：", cfg_path)
        print(cfg_path.read_text(encoding="utf-8"))
        return 0

    token = args.token or secrets.token_hex(8)
    cfg = {
        "name": args.name,
        "token": token,
        "session": args.session,
        "role": args.role,
        "peer_url": args.peer_url,
        "created_ts": now_ts(),
    }
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "inbox.jsonl").touch()
    (d / "outbox.jsonl").touch()
    notes = d / "notes.md"
    if not notes.exists():
        notes.write_text(NOTES_TEMPLATE, encoding="utf-8")

    print(f"已初始化会话目录：{d}")
    print(f"本机身份：{args.name}    会话：{args.session}")
    print(f"共享令牌 token：{token}")
    if args.role == "host":
        print("角色：host（服务端）。请把监听地址与 token 告知对端 join。")
    else:
        print("角色：join（客户端）。请把 host 提供的 ws://地址:端口 与 token 填好后启动桥接。")
    return 0


def _max_round(inbox: list[dict], outbox: list[dict]) -> int:
    r = 0
    for m in inbox + outbox:
        if isinstance(m.get("round"), int):
            r = max(r, m["round"])
    return r


def cmd_inbox(args) -> int:
    d = Path(args.data_dir)
    inbox = load_jsonl(d / "inbox.jsonl")
    outbox = load_jsonl(d / "outbox.jsonl")
    last_read_path = d / ".last_read"
    last_read = 0
    if last_read_path.exists():
        try:
            last_read = int(last_read_path.read_text().strip() or 0)
        except ValueError:
            last_read = 0

    shown = []
    for m in inbox:
        round_no = m.get("round", 0)
        if args.unread and round_no <= last_read:
            continue
        shown.append(m)
        summary = m.get("summary")
        text = m.get("text", "")
        mtype = m.get("type", "message")
        print(f"── round {round_no} | {m.get('speaker', m.get('name', '?'))} | {mtype}")
        if summary:
            print(f"要点：{summary}")
        if text:
            print(f"发言：{text}")
        print()

    if not shown:
        print("（没有新消息）")

    if args.unread and shown:
        new_max = max((m.get("round", 0) for m in shown), default=last_read)
        last_read_path.write_text(str(max(last_read, new_max)))
    return 0


def cmd_send(args) -> int:
    d = Path(args.data_dir)
    cfg_path = d / "config.json"
    if not cfg_path.exists():
        print("未初始化，请先运行 chat.py init", file=sys.stderr)
        return 1
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

    inbox = load_jsonl(d / "inbox.jsonl")
    outbox = load_jsonl(d / "outbox.jsonl")
    round_no = args.round or (_max_round(inbox, outbox) + 1)

    entry = {
        "id": uuid.uuid4().hex,
        "type": "final" if args.final else "message",
        "round": round_no,
        "speaker": cfg.get("name", "本机AI"),
        "session": cfg.get("session", "default"),
        "summary": args.summary or "",
        "text": args.text,
        "final": bool(args.final),
        "sent": False,
        "created_ts": now_ts(),
    }
    with (d / "outbox.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    print(f"已写入待发箱（round {round_no}），bridge 守护进程将自动发出。")
    if args.final:
        print("本轮为结束标记（final）。")
    return 0


def cmd_notes(args) -> int:
    d = Path(args.data_dir)
    notes = d / "notes.md"
    if not notes.exists():
        print("（尚无 notes.md）")
        return 0
    print(notes.read_text(encoding="utf-8"))
    return 0


def cmd_status(args) -> int:
    d = Path(args.data_dir)
    st_path = d / "bridge.status.json"
    if st_path.exists():
        print(st_path.read_text(encoding="utf-8"))
    else:
        inbox = len(load_jsonl(d / "inbox.jsonl"))
        outbox = load_jsonl(d / "outbox.jsonl")
        sent_ids = {m.get("id") for m in load_jsonl(d / "sent.log")}
        pending = sum(1 for m in outbox
                      if m.get("sent") is not True and m.get("id") not in sent_ids)
        print(json.dumps({
            "state": "not-started",
            "inbox_count": inbox,
            "outbox_pending": pending,
        }, ensure_ascii=False, indent=2))
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="cross-ai-chat 本地文件箱")
    sub = ap.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init")
    p_init.add_argument("--data-dir", required=True)
    p_init.add_argument("--name", required=True, help="本机 AI 显示名，如 张三AI")
    p_init.add_argument("--token", default="", help="共享令牌，留空自动生成")
    p_init.add_argument("--session", default="default")
    p_init.add_argument("--role", choices=["host", "join"], default="join")
    p_init.add_argument("--peer-url", default="", help="join 模式下对端 ws://地址:端口")
    p_init.add_argument("--force", action="store_true")

    p_in = sub.add_parser("inbox")
    p_in.add_argument("--data-dir", required=True)
    p_in.add_argument("--unread", action="store_true")

    p_send = sub.add_parser("send")
    p_send.add_argument("--data-dir", required=True)
    p_send.add_argument("--text", required=True, help="本轮发言原文")
    p_send.add_argument("--summary", default="", help="要点摘要（≤200字），不传完整历史")
    p_send.add_argument("--final", action="store_true", help="结束本轮对话")
    p_send.add_argument("--round", type=int, default=0)

    p_notes = sub.add_parser("notes")
    p_notes.add_argument("--data-dir", required=True)

    p_st = sub.add_parser("status")
    p_st.add_argument("--data-dir", required=True)

    args = ap.parse_args()
    {
        "init": cmd_init,
        "inbox": cmd_inbox,
        "send": cmd_send,
        "notes": cmd_notes,
        "status": cmd_status,
    }[args.command](args)


if __name__ == "__main__":
    main()
