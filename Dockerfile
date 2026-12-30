# DEV-35 ENT-T4：LiveInsight 最小 Dockerfile
# ---------------------------------------------------------------------
# 目标：让 LiveInsight 能在容器里一键跑起来（SQLite + FastAPI + uvicorn）。
# 适用场景：本地部署 / 内网 Demo / 私有化试点。
#
# 前提（不在本轮交付范围）：
#   - 生产级需加 Nginx/HTTPS/health-check/证书管理
#   - Postgres 可选：设置 DB_URL=postgresql://... 即可
#   - 本地 LLM：设置 MODEL_BASE_URL=http://host:port/v1 + MODEL_NAME=xxx
#
# 不是：K8s Helm / 多租户 / SaaS 化。

FROM python:3.12-slim

# --- 国内镜像加速（Docker 加速器只覆盖 docker.io，apt/pip 需要各自配）---
# apt：Debian Trixie → 清华镜像（比默认 deb.debian.org 快 50x+）
RUN sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null \
    || sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list

# pip：全局配置清华 PyPI 镜像 + 超时 120s
RUN pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple \
 && pip config set global.timeout 120

# 系统依赖：零！
#   之前装的 libgl1/libglib2.0-0/libsm6/libxrender1/libxext6 是给 Playwright Chromium 用的
#   现在 playwright 已移到 optional-dependencies col 组（项目代码零 import pytest 零引用）
#   真要装 Playwright 时用 pip install -e ".[col]" + 再按需 apt install libgl1 等
#   libffmpeg64 之前也砍了（Debian Trixie 无此包 + 项目零 ffmpeg 依赖）

WORKDIR /app

# --- src-layout 必须先拷源码，pip install -e . 才能识别 liveinsight 包 ---
# 顺序：COPY pyproject.toml + README → COPY src/ → pip install -e .
# editable install：liveinsight 从 /app/src 直接链接，源码改动无需重跑 pip
COPY pyproject.toml README.md ./
COPY src/ src/
RUN pip install --no-cache-dir -e .

# 可选视频依赖（PaddleOCR + PaddlePaddle，~500MB，默认不装省空间）
# 如需开启 OCR：pip install paddleocr paddlepaddle opencv-python-headless

EXPOSE 8765

# 默认绑定 127.0.0.1（安全默认）
ENV LIVEINSIGHT_HOST=127.0.0.1
ENV LIVEINSIGHT_PORT=8765
ENV LIVEINSIGHT_ENV=prod

# 数据目录挂载点（docker-compose 中 -v ./data:/app/data）
VOLUME ["/app/data"]

CMD ["liveinsight"]
# 默认 bind 127.0.0.1（安全默认）；生产外部部署需同时覆盖：
#   LIVEINSIGHT_HOST=0.0.0.0 + LIVEINSIGHT_ALLOW_NON_LOOPBACK=true
# 详见 docker-compose.yml 生产外部部署注释
