r"""真实链路一键体验：真实评论数据 + 真实大模型 + 飞书长连接 + 打开浏览器。

和 quick_demo.py 的区别：
  - 不强制 Fake（不设 LIVEINSIGHT_FORCE_FAKE）→ 走 .env 里的真实大模型（qwen）
  - 不关闭 IM 渠道（不设 IM_CHANNELS=none）→ 走 .env 默认 lark → 启动飞书长连接
  - 数据不再用 69 条 mock，而是把「评论模拟数据」转成可导入 CSV 再导入

运行方式（PowerShell 一行）：
    .\.venv\Scripts\python.exe scripts\quick_demo_real.py

它做的事：
  1. 调用 scripts/prepare_real_data.py 生成 backup/real-data/*.csv（女装 1766 条 / 美妆护肤 1984 条）
  2. 启动 LiveInsight（真实模型 + 飞书渠道）
  3. 建/复用同房间两场：real-女装、real-美妆护肤，导入 CSV
  4. 给两场跑真实大模型主题分析（会消耗少量 API 费用，耗时几十秒到几分钟）
  5. 自动打开浏览器；打印浏览器地址与飞书命令

注意：真实模型会产生少量 API 费用（评估报告口径：5000 条评论一次分析约 ¥0.1~0.5）。
"""
from __future__ import annotations

import functools
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)

PORT = 8768
BASE = f"http://127.0.0.1:{PORT}"
ROOM_ID = "room_real_live"

# 实时刷新输出（stdout 被管道捕获时不会块缓冲）
print = functools.partial(print, flush=True)  # noqa: A001


# ---------- HTTP 工具 ----------
def _parse(status, raw):
    try:
        return status, json.loads(raw)
    except Exception:
        return status, raw


def api(method, path, token=None, json_body=None, timeout=60):
    url = f"{BASE}{path}"
    headers = {}
    if token:
        headers["X-Session-Token"] = token
    body = None
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, method=method, headers=headers, data=body)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
        return _parse(resp.status, resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return _parse(e.code, e.read().decode("utf-8"))


def api_upload_csv(path, token, file_path, timeout=120):
    url = f"{BASE}{path}"
    boundary = "----LiveInsightRealDemoBoundary"
    filename = Path(file_path).name
    file_bytes = Path(file_path).read_bytes()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: text/csv\r\n\r\n"
    ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = urllib.request.Request(url, method="POST", data=body, headers={
        "X-Session-Token": token,
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body)),
    })
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
        return _parse(resp.status, resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return _parse(e.code, e.read().decode("utf-8"))


# ---------- 进程/端口工具 ----------
def kill_port(port):
    try:
        r = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, timeout=10)
        pids = set()
        for line in r.stdout.splitlines():
            p = line.split()
            if len(p) >= 5 and f":{port}" in p[1] and "LISTENING" in p[3]:
                try:
                    pid = int(p[4])
                    if pid != os.getpid():
                        pids.add(pid)
                except ValueError:
                    pass
        for pid in pids:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=10)
            print(f"  killed PID {pid}")
        return bool(pids)
    except Exception:
        return False


def wait_port_free(port, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return True
        time.sleep(0.3)
    return False


def wait_port_open(port, timeout=40):
    t0 = time.time()
    while time.time() - t0 < timeout:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.5)
    return False


def wait_theme_run(run_id, token, timeout=900):
    """轮询主题分析 run 直到终态；期间打印状态变化与耗时。返回最终 status。"""
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        s, data = api("GET", f"/api/v1/analyses/{run_id}", token, timeout=30)
        if s == 200 and isinstance(data, dict):
            st = data.get("status", "unknown")
            if st != last:
                print(f"    状态: {st}  (已等待 {time.time() - t0:.0f}s)")
                last = st
            if st in ("succeeded", "failed", "empty", "cancelled", "interrupted"):
                return st
        time.sleep(2)
    return last or "timeout"


# ---------- 主流程 ----------
def main() -> int:
    print("=" * 56)
    print("LiveInsight 真实链路体验（真实评论 + 真实模型 + 飞书）")
    print("=" * 56)

    # 1) 真实评论数据
    print("\n[1/6] 准备真实评论数据（评论模拟数据 → 可导入 CSV）...")
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "prepare_real_data.py")],
                       cwd=str(ROOT))
    if r.returncode != 0:
        print("[FAIL] prepare_real_data.py 失败")
        return 1
    samples = [
        ("real-女装", "真实评论演示场 · 女装", ROOT / "backup" / "real-data" / "女装_真实评论.csv"),
        ("real-美妆护肤", "真实评论演示场 · 美妆护肤", ROOT / "backup" / "real-data" / "美妆护肤_真实评论.csv"),
    ]
    for _, _, csv_path in samples:
        if not csv_path.exists():
            print(f"[FAIL] 缺少数据文件: {csv_path}")
            return 1

    # 2) 启动服务（真实模型 + 飞书渠道）
    print("\n[2/6] 启动服务（真实模型 + 飞书长连接）...")
    if kill_port(PORT):
        wait_port_free(PORT)

    env = os.environ.copy()
    env.pop("LIVEINSIGHT_FORCE_FAKE", None)   # 不强制假模型 → .env 配了 key 就走 Real
    env.pop("IM_CHANNELS", None)              # 不关闭 IM → 默认 lark → 启动飞书长连接
    env["LITEINSIGHT_BOOT_TOKEN_FILE"] = "data/.session_token"

    proc = subprocess.Popen(
        [str(ROOT / ".venv" / "Scripts" / "python.exe"), "-m", "liveinsight",
         "--host", "127.0.0.1", "--port", str(PORT)],
        env=env, cwd=str(ROOT),
    )
    if not wait_port_open(PORT):
        print("[FAIL] 服务启动超时（可看本窗口上面的日志）")
        proc.terminate()
        return 1
    print(f"  服务已起来 PID={proc.pid}")

    # 3) 健康检查：确认真实模型
    print("\n[3/6] 检查运行模式 ...")
    s, health = api("GET", "/health")
    if s != 200 or not isinstance(health, dict):
        print(f"[FAIL] /health 返回 {s}")
        return 1
    model_info = health.get("model") or {}
    print(f"  model.configured={model_info.get('configured')} model={model_info.get('model')}")
    if not model_info.get("configured"):
        print("  ⚠️ 未检测到真实模型配置（.env 的 MODEL_API_KEY/MODEL_BASE_URL）——"
              "当前会退回 Fake 模式，请检查 .env 后重试")

    # 4) 读令牌
    print("\n[4/6] 读取令牌 ...")
    token_file = ROOT / "data" / ".session_token"
    for _ in range(20):
        if token_file.exists():
            token = token_file.read_text().strip()
            if token:
                break
        time.sleep(0.5)
    else:
        print("[FAIL] 令牌文件没生成"); proc.terminate(); return 1
    print(f"  OK len={len(token)}")

    # 5) 建场次（复用已有 / 新建）→ 导入 CSV
    print("\n[5/6] 准备两场真实评论（同房间 room_real_live）...")
    s, sessions = api("GET", "/api/v1/sessions?limit=500", token)
    existing_by_alias = {}
    if s == 200 and isinstance(sessions, list):
        for sess in sessions:
            alias = sess.get("alias") or ""
            if alias:
                existing_by_alias.setdefault(alias, sess["session_id"])

    now = int(time.time())
    session_runs = {}   # label -> (sid, run_id)
    for alias, name, csv_path in samples:
        sid = existing_by_alias.get(alias)
        if sid:
            print(f"  {alias}: 复用已有 sid={sid}")
        else:
            s, created = api("POST", "/api/v1/sessions", token, json_body={
                "name": name, "platform": "douyin", "room_id": ROOM_ID,
                "started_at": now - 3600, "ended_at": now, "alias": alias,
            })
            if s != 201:
                print(f"  {alias}: 创建失败 {s} {str(created)[:160]}")
                continue
            sid = created["session_id"]
            print(f"  {alias}: 创建 OK sid={sid}")

        us, ures = api_upload_csv(f"/api/v1/sessions/{sid}/imports", token, csv_path)
        if us in (200, 201) and isinstance(ures, dict):
            print(f"    import OK accepted={ures.get('accepted_rows')} "
                  f"inserted={ures.get('inserted_rows', '?')} batch={ures.get('batch_id')}")
        else:
            print(f"    import → {us} {str(ures)[:160]}")

        rs, run = api("POST", "/api/v1/analyses/theme", token, json_body={"session_id": sid})
        if rs in (200, 201, 202) and isinstance(run, dict):
            rid = run.get("run_id")
            print(f"    theme 已提交 run={rid}")
            session_runs[alias] = (sid, rid)
        else:
            print(f"    theme 提交失败 {rs} {str(run)[:160]}")

    # 6) 等待真实大模型主题分析（耗时较长，会打印进度）
    print("\n[6/6] 等待真实模型主题分析完成（真实调用，请耐心等待）...")
    for alias, (sid, rid) in list(session_runs.items()):
        print(f"  {alias} (sid={sid}, run={rid}):")
        t0 = time.time()
        st = wait_theme_run(rid, token)
        print(f"    → 最终状态: {st}，耗时 {time.time() - t0:.0f}s")

    # 打开浏览器：带 run_id 的首页（女装场）
    target = session_runs.get("real-女装")
    home = f"{BASE}/?session_id={target[0]}&run_id={target[1]}" if target else f"{BASE}/"
    webbrowser.open(home)

    print("\n" + "=" * 56)
    print("浏览器已打开（真实模型 + 真实评论）")
    print("=" * 56)
    print(f"\n首页（女装场，带真实分析结果）: {home}")
    if "real-女装" in session_runs:
        sid_a, rid_a = session_runs["real-女装"]
        print(f"女装场详情                  : {BASE}/sessions/{sid_a}")
    if "real-美妆护肤" in session_runs:
        sid_b, rid_b = session_runs["real-美妆护肤"]
        print(f"美妆护肤场详情              : {BASE}/sessions/{sid_b}")
        rid_b_show = rid_b or ""
        print(f"美妆护肤场分析结果          : {BASE}/?session_id={sid_b}&run_id={rid_b_show}")
    print(f"多场对比（选 room_real_live）: {BASE}/compare")
    print(f"健康检查                    : {BASE}/health")
    print()
    print("飞书渠道已随服务启动（日志里应有「IM 渠道已启动 platform=lark」）。")
    print("在飞书里给自建应用机器人发私聊，试试：")
    print("  /help")
    print("  /sessions")
    print("  /analyze real-女装")
    print("  /ask real-女装 观众最关心什么")
    print("  /compare real-女装 real-美妆护肤")
    print("  /task <任务号>")
    print()
    print(f"服务 PID={proc.pid}（Ctrl+C 停止；关掉本窗口服务就停了）")

    try:
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
