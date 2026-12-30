r"""一键 LiveInsight 体验：启动服务 + 加载 demo + 准备所有浏览器功能点需要的数据 + 打开浏览器。

运行方式（PowerShell 一行）：
    .\.venv\Scripts\python.exe scripts\quick_demo.py

脚本准备好的数据：
  - demo 场 ses_ccdc0a138ddd（69 条评论，已跑主题分析——首页打开即可看到主题卡片）
  - qa-cmp-a / qa-cmp-b 两场同房间 room_qa_demo，各导入 comments_a.csv / comments_b.csv
  - 两场都已跑完主题分析（对比页可以选中对比并出结果）

浏览器打开后每个功能点都可测，不需要再跑任何 PowerShell 代码。
"""
from __future__ import annotations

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

# 实时刷新输出（stdout 被管道捕获时不会块缓冲）
_p = print


def print(*args, **kwargs):  # noqa: A001
    kwargs.setdefault("flush", True)
    _p(*args, **kwargs)


# ---------- 工具 ----------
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


def wait_port_open(port, timeout=25):
    t0 = time.time()
    while time.time() - t0 < timeout:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.5)
    return False


def _parse_response(status, raw):
    try:
        return status, json.loads(raw)
    except Exception:
        return status, raw


def api(method, path, token, json_body=None):
    url = f"{BASE}{path}"
    headers = {"X-Session-Token": token}
    body = None
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, method=method, headers=headers, data=body)
    try:
        resp = urllib.request.urlopen(req, timeout=60)
        return _parse_response(resp.status, resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return _parse_response(e.code, e.read().decode("utf-8"))


def api_upload_csv(path, token, file_path):
    """multipart/form-data 上传 CSV 到 /api/v1/sessions/{sid}/imports"""
    url = f"{BASE}{path}"
    boundary = "----LiveInsightQuickDemoBoundary"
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
        resp = urllib.request.urlopen(req, timeout=60)
        return _parse_response(resp.status, resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return _parse_response(e.code, e.read().decode("utf-8"))


def wait_theme_run(run_id, token, timeout=60):
    """轮询主题分析 run 直到终态，返回最终 status。"""
    t0 = time.time()
    last = "unknown"
    while time.time() - t0 < timeout:
        s, data = api("GET", f"/api/v1/analyses/{run_id}", token)
        if s == 200 and isinstance(data, dict):
            last = data.get("status", "unknown")
            if last in ("succeeded", "failed", "empty", "cancelled", "interrupted"):
                return last
        time.sleep(0.5)
    return last


# ---------- 主流程 ----------
print("=" * 50)
print("LiveInsight 一键体验（含完整数据准备）")
print("=" * 50)

print("\n[1/6] 清理端口 ...")
if kill_port(PORT):
    wait_port_free(PORT)

print("[2/6] 启动服务（Fake 模式）...")
env = os.environ.copy()
env["IM_CHANNELS"] = "none"
env["LIVEINSIGHT_FORCE_FAKE"] = "1"
env["LITEINSIGHT_BOOT_TOKEN_FILE"] = "data/.session_token"
proc = subprocess.Popen(
    [str(ROOT / ".venv" / "Scripts" / "python.exe"), "-m", "liveinsight",
     "--host", "127.0.0.1", "--port", str(PORT)],
    env=env, cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
if not wait_port_open(PORT):
    print("[FAIL] 启动超时"); proc.kill(); sys.exit(1)
print(f"  PID={proc.pid}")

print("[3/6] 读取令牌 ...")
token_file = ROOT / "data" / ".session_token"
token = token_file.read_text().strip()
print(f"  OK len={len(token)}")

print("[4/6] 加载演示数据 ...")
status, resp = api("POST", "/api/v1/demo/load", token)
if status in (200, 201) and isinstance(resp, dict):
    demo_sid = resp["session_id"]
    print(f"  demo 场 OK sid={demo_sid} ({resp.get('total_rows', '?')} rows)")
else:
    s, sessions = api("GET", "/api/v1/sessions?limit=50", token)
    demo_sid = sessions[0]["session_id"] if s == 200 and sessions else None
    print(f"  demo/load={status}, fallback demo_sid={demo_sid}")

# 对比场准备：已有同别名场次就复用（导入会跨批去重，主题分析可重复跑），没有才新建。
# 注意：/api/v1/sessions/{id} DELETE 在有子记录时会 409（不支持级联删除），所以这里不做删除重建。
print("[5/6] 准备对比场 qa-cmp-a / qa-cmp-b（复用已有或新建 + 导入 CSV + 主题分析）...")
s, sessions = api("GET", "/api/v1/sessions?limit=500", token)
existing_by_alias = {}
if s == 200 and isinstance(sessions, list):
    for sess in sessions:
        alias = sess.get("alias") or ""
        if alias:
            existing_by_alias.setdefault(alias, sess["session_id"])

now = int(time.time())
common_room = "room_qa_demo"
samples = [
    ("qa-cmp-a", "QA 演示场 A", "examples/manual/comments_a.csv"),
    ("qa-cmp-b", "QA 演示场 B", "examples/manual/comments_b.csv"),
]
cmp_sids = []
for alias, name, csv_path in samples:
    sid = existing_by_alias.get(alias)
    if sid:
        print(f"  {alias}: 复用已有 sid={sid}")
    else:
        s, created = api("POST", "/api/v1/sessions", token, json_body={
            "name": name, "platform": "douyin", "room_id": common_room,
            "started_at": now - 3600, "ended_at": now, "alias": alias,
        })
        if s != 201:
            print(f"  {alias}: 创建失败 {s} {json.dumps(created, ensure_ascii=False)[:120]}")
            continue
        sid = created["session_id"]
        print(f"  {alias}: 创建 OK sid={sid}")
    cmp_sids.append(sid)

    us, ures = api_upload_csv(f"/api/v1/sessions/{sid}/imports", token, csv_path)
    if us in (200, 201) and isinstance(ures, dict):
        print(f"    import OK accepted={ures.get('accepted_rows')} batch={ures.get('batch_id')}")
    else:
        print(f"    import FAIL {us} {str(ures)[:120]}")

    rs, run = api("POST", "/api/v1/analyses/theme", token, json_body={"session_id": sid})
    if rs in (200, 201, 202) and isinstance(run, dict):
        rid = run.get("run_id")
        st = wait_theme_run(rid, token)
        print(f"    theme run {rid} -> {st}")
    else:
        print(f"    theme FAIL {rs} {str(run)[:120]}")

# demo 场也跑一次主题分析，拿到 run_id 让首页直接展示主题卡片
print("  demo 场: 主题分析 ...")
demo_run_id = None
rs, run = api("POST", "/api/v1/analyses/theme", token, json_body={"session_id": demo_sid})
if rs in (200, 201, 202) and isinstance(run, dict):
    demo_run_id = run.get("run_id")
    st = wait_theme_run(demo_run_id, token)
    print(f"    theme run {demo_run_id} -> {st}")

# 演示分享：给 demo 场开启只读分享，方便在详情页看"已分享"状态
print("  尝试开启 demo 场分享 ...")
ss, sres = api("POST", f"/api/v1/sessions/{demo_sid}/share/start", token)
if ss in (200, 201) and isinstance(sres, dict):
    print(f"    分享 OK url={sres.get('share_url')}")
else:
    print(f"    分享未开启（可忽略）：{ss}")

print(f"  准备好 {len(cmp_sids)} 个对比场 + 1 个 demo 场")

print("\n[6/6] 打开浏览器 ...")
home = f"{BASE}/?session_id={demo_sid}"
if demo_run_id:
    home += f"&run_id={demo_run_id}"
webbrowser.open(home)

print("\n" + "=" * 50)
print("浏览器已打开！")
print("=" * 50)
print(f"\n首页（演示场，带主题结果）  : {home}")
if cmp_sids:
    print(f"qa-cmp-a 详情             : {BASE}/sessions/{cmp_sids[0]}")
    if len(cmp_sids) > 1:
        print(f"qa-cmp-b 详情             : {BASE}/sessions/{cmp_sids[1]}")
print(f"多场对比                  : {BASE}/compare")
print(f"健康检查                  : {BASE}/health")
print(f"\n服务 PID={proc.pid}（Ctrl+C 停止）")

try:
    proc.wait()
except KeyboardInterrupt:
    proc.terminate()
