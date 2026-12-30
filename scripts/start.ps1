# LiveInsight 启动脚本（Windows PowerShell）
# 从自身位置解析项目根，数据目录固定在工作区，不写 C 盘。
# 用法：.\scripts\start.ps1 [--port 9000]
# 若被执行策略拦截，可直接运行：uv run python -m liveinsight
$ErrorActionPreference = "Stop"

# 控制台 UTF-8，避免中文乱码
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = (Resolve-Path (Join-Path $ScriptDir "..")).Path
Set-Location $ProjectRoot
$env:LIVEINSIGHT_PROJECT_ROOT = $ProjectRoot

Write-Host "[LiveInsight] 项目根: $ProjectRoot"

if (-not (Test-Path (Join-Path $ProjectRoot ".venv"))) {
    Write-Host "[LiveInsight] 首次运行，同步依赖..."
    uv sync --extra dev
    if ($LASTEXITCODE -ne 0) {
        Write-Error "依赖同步失败，请检查 uv 与网络。"
        exit 1
    }
}

# BUG-1 DEV-33：令牌持久化（供 demo_check.ps1 等脚本读取）
# app.py 内部已有 LITEINSIGHT_BOOT_TOKEN_FILE 钩子，设此 env 即自动写入
$env:LITEINSIGHT_BOOT_TOKEN_FILE = Join-Path $ProjectRoot "data\.session_token"

uv run python -m liveinsight @args
exit $LASTEXITCODE
