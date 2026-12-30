#!/usr/bin/env bash
# LiveInsight 启动脚本（Unix / macOS）
# 从自身位置解析项目根，数据目录固定在工作区，不写用户主目录。
# 用法：./scripts/start.sh [--port 9000]
set -euo pipefail

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"
export LIVEINSIGHT_PROJECT_ROOT="$PROJECT_ROOT"

echo "[LiveInsight] 项目根: $PROJECT_ROOT"

if [ ! -d ".venv" ]; then
    echo "[LiveInsight] 首次运行，同步依赖..."
    uv sync --extra dev
fi

exec uv run python -m liveinsight "$@"
