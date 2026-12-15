#!/usr/bin/env bash
# cross-ai-chat 技能安装脚本。
# 把本仓库安装到本机豆包/AI 的 user_skills 目录，安装 Python 依赖并可选自测。
#
# 用法：
#   bash install.sh [--target <user_skills 目录>] [--link] [--no-deps] [--no-selftest]
#
# 选项：
#   --target <dir>   显式指定 user_skills 目录（跳过自动探测）
#   --link           用软链代替复制（便于 git pull 更新；默认复制）
#   --no-deps        跳过 pip 安装 websockets
#   --no-selftest    跳过本机回环自测
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LINK=0
INSTALL_DEPS=1
RUN_SELFTEST=1
TARGET="${DOUBAO_USER_SKILLS:-}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target) TARGET="$2"; shift 2 ;;
    --link) LINK=1; shift ;;
    --no-deps) INSTALL_DEPS=0; shift ;;
    --no-selftest) RUN_SELFTEST=0; shift ;;
    *) echo "未知参数: $1" >&2; exit 1 ;;
  esac
done

# 自动探测 user_skills 目录
if [[ -z "$TARGET" ]]; then
  candidates=(
    "$HOME/.doubao/agent_mode/workspace/.user_skills"
    "$HOME/Library/Application Support/DoubaoWork/Default/.doubaowork/agent_mode/workspace/.user_skills"
  )
  for c in "${candidates[@]}"; do
    if [[ -d "$c" ]]; then TARGET="$c"; break; fi
  done
fi

if [[ -z "$TARGET" ]]; then
  echo "未找到 user_skills 目录，请用 --target <目录> 显式指定。" >&2
  exit 1
fi

DEST="$TARGET/cross-ai-chat"
echo "仓库目录：$REPO_DIR"
echo "安装目标：$DEST"

mkdir -p "$TARGET"
if [[ -e "$DEST" || -L "$DEST" ]]; then
  echo "目标已存在，先移除旧版本：$DEST" >&2
  rm -rf "$DEST"
fi

if [[ "$LINK" -eq 1 ]]; then
  ln -s "$REPO_DIR" "$DEST"
  echo "已建立软链。"
else
  mkdir -p "$DEST"
  cp -R "$REPO_DIR/." "$DEST/"
  # 清掉可能随仓库带进来的缓存
  rm -rf "$DEST/__pycache__" "$DEST/scripts/__pycache__"
  echo "已复制文件。"
fi

if [[ "$INSTALL_DEPS" -eq 1 ]]; then
  echo "检查 Python 依赖 websockets …"
  if ! python3 -c "import websockets" 2>/dev/null; then
    python3 -m pip install websockets
  else
    echo "websockets 已安装。"
  fi
fi

if [[ "$RUN_SELFTEST" -eq 1 ]]; then
  echo "运行本机回环自测 …"
  python3 "$DEST/scripts/selftest.py"
fi

echo
echo "安装完成。重新加载豆包/AI 后即可使用 cross-ai-chat 技能。"
echo "协议与联网说明：$DEST/references/protocol.md 、$DEST/references/network.md"
