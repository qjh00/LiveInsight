"""DEV-16 Jinja2 HTML 报告渲染器。

职责：
  1. 加载 report.html 主模板（从 templates_dir）
  2. autoescape=True（**默认**对 {{ }} 变量做 HTML 转义——评论内容、昵称等自动安全）
  3. 禁止 | safe 过滤器（render 方法里直接禁用）
  4. 不调模型——只消费 ReportData dict

安全：
  - Jinja2 autoescape=True → 所有 {{ variable }} 自动 HTML 转义
  - 这意味着评论内容里的 <script>alert(1)</script> 会被渲染为纯文本 &lt;script&gt;...
  - 不允许 | safe 过滤器绕过转义
"""
from __future__ import annotations

from pathlib import Path


def render_html(data: dict, templates_dir: str | Path) -> str:
    """把 ReportData dict 渲染为 HTML 字符串。

    参数：
      - data: ReportData dict（由 domain.report_data.build_report_data 组装）
      - templates_dir: 包含 report.html 的目录

    返回：HTML str。失败抛 ImportError（jinja2 未装）或 FileNotFoundError（模板不存在）。
    """
    try:
        from jinja2 import Environment, FileSystemLoader, StrictUndefined
    except ImportError as e:
        raise ImportError("jinja2 未安装，无法渲染 HTML 报告") from e

    tdir = Path(templates_dir)
    template_file = tdir / "report.html"
    if not template_file.is_file():
        raise FileNotFoundError(f"报告模板不存在：{template_file}")

    # 关键安全：autoescape=True → 所有 {{ variable }} 自动 HTML 转义
    env = Environment(
        loader=FileSystemLoader(str(tdir)),
        autoescape=True,          # ★ 对 HTML 模板强制开启
        undefined=StrictUndefined, # 引用不存在字段时抛错（不静默为空）
        trim_blocks=True,         # 去掉 {% %} 后的换行
        lstrip_blocks=True,
        keep_trailing_newline=False,
    )
    # 安全加固：禁止 | safe 过滤器（防止绕过 autoescape）
    # Jinja2 默认有 safe，我们从 filters 里移除
    if "safe" in env.filters:
        env.filters.pop("safe", None)

    template = env.get_template("report.html")
    return template.render(**data)
