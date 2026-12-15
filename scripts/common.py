#!/usr/bin/env python3
"""
cross-ai-chat 共享工具：配置 / 联系人读写、本机 IP 探测、连接目标解析。

被 chat.py 与 bridge.py 复用，避免解析逻辑分叉。
"""

import json
import socket
from pathlib import Path
from typing import Optional


# ---------- 通用 JSON 读写 ----------

def _read_json(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default
    return default


def load_config(data_dir: Path) -> dict:
    return _read_json(data_dir / "config.json", {})


def save_config(data_dir: Path, patch: dict) -> None:
    cfg = load_config(data_dir)
    cfg.update(patch)
    (data_dir / "config.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def load_contacts(data_dir: Path) -> dict:
    return _read_json(data_dir / "contacts.json", {})


def save_contacts(data_dir: Path, contacts: dict) -> None:
    (data_dir / "contacts.json").write_text(
        json.dumps(contacts, ensure_ascii=False, indent=2), encoding="utf-8"
    )


# ---------- 本机 IP 探测 ----------

def detect_ipv4() -> list[str]:
    """返回本机可用的 IPv4 列表（排除回环 / 链路本地），不真正发包。"""
    ips: list[str] = []

    def _add(ip: str) -> None:
        if not ip or ip in ips:
            return
        if ip.startswith("127.") or ip.startswith("169.254."):
            return
        ips.append(ip)

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            _add(info[4][0])
    except Exception:
        pass

    # 兜底：用一个 UDP 连接取出口地址（不实际发送数据包）
    if not ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            _add(s.getsockname()[0])
            s.close()
        except Exception:
            pass
    return ips


# ---------- 连接目标解析 ----------

def parse_target(spec: str, cfg: dict, contacts: dict) -> dict:
    """
    把连接目标解析成 {url, token, session, name}。

    支持三种写法：
      1. 完整协议：ws://host:port 或 wss://host:port（原样使用）
      2. 通讯 ID：显示名@host:port（如 张三AI@192.168.1.150:8765）
      3. 别名：contacts.json 里登记的名字
      另：host:port 也按 ws://host:port 处理。
    """
    spec = (spec or "").strip()
    if not spec:
        raise ValueError("连接目标为空")

    # 3. 别名优先（仅当 contacts 里确实有这个键，避免把 IP 别名误判）
    if spec in contacts:
        c = contacts[spec]
        return {
            "url": c.get("url", ""),
            "token": c.get("token", cfg.get("token", "")),
            "session": c.get("session", cfg.get("session", "")),
            "name": c.get("name", ""),
        }

    if spec.startswith("ws://") or spec.startswith("wss://"):
        url = spec
    elif "@" in spec:
        _name, hostport = spec.rsplit("@", 1)
        url = "ws://" + hostport
    else:
        url = "ws://" + spec

    return {
        "url": url,
        "token": cfg.get("token", ""),
        "session": cfg.get("session", ""),
        "name": "",
    }


def target_to_id(name: str, host: str, port: int) -> str:
    """把本机身份拼成通讯 ID：显示名@host:port。"""
    return f"{name}@{host}:{port}"


def host_port_from_url(url: str) -> tuple[Optional[str], Optional[int]]:
    """从 ws://host:port 里拆出 host 与 port。"""
    if not url:
        return None, None
    rest = url.split("://", 1)[1] if "://" in url else url
    hostport = rest.split("/", 1)[0]
    if ":" in hostport:
        host, port_s = hostport.rsplit(":", 1)
        try:
            return host, int(port_s)
        except ValueError:
            return host, None
    return host, None
