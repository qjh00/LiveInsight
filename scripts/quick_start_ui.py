"""快速启动脚本：启动服务器，获取令牌，加载 demo 数据。"""
import os
import re
import sys
import time
import subprocess
import urllib.request
import urllib.error

os.environ["IM_CHANNELS"] = "none"
os.environ["LIVEINSIGHT_FORCE_FAKE"] = "1"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHON = os.path.join(ROOT, ".venv", "Scripts", "python.exe")

# 启动服务器
proc = subprocess.Popen(
    [PYTHON, "-m", "liveinsight", "--host", "127.0.0.1", "--port", "8765"],
    cwd=ROOT,
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
    bufsize=1,
)

token = None
start = time.time()

# 读取输出直到找到令牌或超时
while time.time() - start < 15:
    line = proc.stdout.readline()
    if line:
        print(line.rstrip())
        m = re.search(r"X-Session-Token:\s+(\S+)", line)
        if m:
            token = m.group(1)
            break
    if proc.poll() is not None:
        break

if not token:
    print("ERROR: 未能获取启动令牌")
    proc.terminate()
    sys.exit(1)

print(f"\n令牌: {token}")

# 等服务器就绪
time.sleep(3)

# 加载 demo
req = urllib.request.Request(
    "http://127.0.0.1:8765/api/v1/demo/load",
    method="POST",
    headers={"X-Session-Token": token},
)
try:
    with urllib.request.urlopen(req) as resp:
        print(f"Demo 加载: {resp.status}")
        print(resp.read().decode())
except urllib.error.HTTPError as e:
    print(f"Demo 加载失败: {e.code} {e.read().decode()}")

# 保持服务器运行
print("\n服务器已启动，PID:", proc.pid)
print("按 Ctrl+C 停止")
try:
    proc.wait()
except KeyboardInterrupt:
    proc.terminate()
