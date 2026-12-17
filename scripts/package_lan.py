"""Build the standalone importable LAN skill from tracked source only."""
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
FILES = ["SKILL.md", "scripts/lan.py", "scripts/lan-client.cjs", "LICENSE"]


def build(target):
    with ZipFile(target, "w") as archive:
        for name in FILES:
            entry = ZipInfo("cross-ai-chat/" + name)
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, (ROOT / name).read_bytes(), compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    build(ROOT / "cross-ai-chat.zip")
