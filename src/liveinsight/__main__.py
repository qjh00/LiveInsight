"""命令行入口：python -m liveinsight 或 liveinsight。

唯一启动入口：解析参数 -> 加载配置 -> 启动就绪检查 -> 启动 uvicorn。
启动脚本（scripts/start.ps1 / start.sh）只是薄封装，不绕过此入口。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .app import create_app
from .config import get_settings
from .errors import AppError


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="liveinsight", description="LiveInsight 应用入口")
    parser.add_argument("--host", default=None, help="监听地址（默认 127.0.0.1，仅回环）")
    parser.add_argument("--port", type=int, default=None, help="监听端口（默认 8765）")
    parser.add_argument(
        "--project-root",
        default=None,
        help="项目根目录（默认由包位置自动推导）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    root = Path(args.project_root).resolve() if args.project_root else None
    settings = get_settings(project_root=root)
    if args.host:
        settings.host = args.host
    if args.port:
        settings.port = args.port

    try:
        app = create_app(settings)
    except AppError as exc:
        sys.stderr.write(f"[启动失败] {exc.code}: {exc.message}\n")
        if exc.next_action:
            sys.stderr.write(f"  下一步: {exc.next_action}\n")
        return 1

    import uvicorn

    uvicorn.run(app, host=settings.host, port=settings.port, log_config=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
