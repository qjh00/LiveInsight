# LiveInsight 演示走查脚本（DEV-19）
# 功能：
#   1. 检查 .venv 依赖是否就绪，没就绪就尝试安装
#   2. 启动应用（非阻塞）
#   3. 等待应用就绪 → POST /demo/load 加载模拟数据
#   4. GET /demo/status 确认 loaded=true，打印 session_id
#   5. 提示：可继续走查 /analyses /reports 等端点
#
# 前置：已经 cd 到项目根目录 LiveInsight/
# 依赖：Windows PowerShell 5+、Python 3.12.x

param(
    [switch]$SkipInstall,     # 跳过依赖安装（已安装过时）
    [switch]$KeepServer       # 脚本结束后保持服务器运行（默认自动关闭）
)

$ErrorActionPreference = "Stop"

# --- 0. 项目根（scripts/ 的上一级；DEV-28 修复：旧取法拿到 scripts/ 自身导致找不到 .venv） ---
$scriptsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptsDir
Set-Location $projectRoot
Write-Host "[demo_check] 项目根: $projectRoot" -ForegroundColor Cyan

# --- 1. 检查 .venv ---
$pyExe = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $pyExe)) {
    if ($SkipInstall) {
        Write-Host "[demo_check] 跳过依赖安装但 .venv 不存在，退出" -ForegroundColor Red
        exit 1
    }
    Write-Host "[demo_check] .venv 不存在，尝试创建依赖..." -ForegroundColor Yellow
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        uv sync --extra dev
    } elseif (Get-Command pip -ErrorAction SilentlyContinue) {
        python -m venv .venv
        & .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
    } else {
        Write-Host "[demo_check] 找不到 uv 或 pip，无法安装依赖" -ForegroundColor Red
        exit 1
    }
}

# --- 2. 启动服务器（后台） ---
$port = 8765
$healthUrl = "http://127.0.0.1:$port/health"

Write-Host "[demo_check] 启动服务器..." -ForegroundColor Cyan
$serverProc = Start-Process -FilePath $pyExe -ArgumentList "-m", "liveinsight" -WorkingDirectory $projectRoot -PassThru -WindowStyle Hidden
Write-Host "[demo_check] 进程 PID: $($serverProc.Id)" -ForegroundColor Gray

# --- 3. 等待健康检查就绪 ---
$maxWaitSec = 30
$waited = 0
while ($waited -lt $maxWaitSec) {
    try {
        $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
        Write-Host "[demo_check] /health OK (model.configured=$($health.model.configured))" -ForegroundColor Green
        break
    } catch {
        Start-Sleep -Seconds 1
        $waited++
    }
}
if ($waited -ge $maxWaitSec) {
    Write-Host "[demo_check] 健康检查超时，服务器可能未启动" -ForegroundColor Red
    Stop-Process -Id $serverProc.Id -ErrorAction SilentlyContinue
    exit 1
}

# --- 4. 加载演示数据 ---
# DEV-33 BUG-1 修复：令牌获取优先级调整
#   ① data/.session_token 文件（start.ps1 启动时写入，DEV-27 预留 env 钩子）
#   ② 页面 HTML 正则匹配（index.html 经 hx-headers 注入 X-Session-Token）
#   ③ /health 端点 token 字段（兜底）
# 旧逻辑只有 ②+③，start.ps1 未写文件 → 恒失败 → 403。
$loadUrl = "http://127.0.0.1:$port/api/v1/demo/load"
$token = $null

# ① 优先：从 start.ps1 写入的令牌文件读取
$tokenFile = Join-Path $projectRoot "data\.session_token"
if (Test-Path $tokenFile) {
    $token = (Get-Content $tokenFile -Raw -ErrorAction SilentlyContinue).Trim()
    if ($token.Length -ge 30) {
        Write-Host "[demo_check] 令牌从 data/.session_token 读取（BUG-1 DEV-33 修复）" -ForegroundColor Green
    } else {
        $token = $null  # 文件内容异常 → 降级
    }
}

# ② 兜底：页面 HTML 正则匹配
if (-not $token) {
    try {
        $pageHtml = (Invoke-WebRequest -Uri "http://127.0.0.1:$port/" -TimeoutSec 5 -UseBasicParsing).Content
        $m = [regex]::Match($pageHtml, 'X-Session-Token[''"]?\s*[:=]\s*[''"]([A-Za-z0-9_\-]+)[''"]')
        if ($m.Success) {
            $token = $m.Groups[1].Value
            Write-Host "[demo_check] 令牌从页面 HTML 正则提取" -ForegroundColor Gray
        }
    } catch {
        # 页面不可达时走下方兜底
    }
}

# ③ 兜底：health.token（若未来 health 返回令牌）
if (-not $token) { $token = $health.token }

# ④ 全部失败：提示手动获取
if (-not $token) {
    Write-Host "[demo_check] 写令牌获取失败。请手动获取后重试：" -ForegroundColor Red
    Write-Host "             1) 服务启动日志中找 'X-Session-Token: <令牌>' 行" -ForegroundColor Yellow
    Write-Host "             2) 或浏览器打开 http://127.0.0.1:$port/ 查看源码中 hx-headers 的 X-Session-Token" -ForegroundColor Yellow
    Write-Host "             （安全约束：不提供无鉴权后门，写请求必须携带 X-Session-Token）" -ForegroundColor Yellow
    if (-not $KeepServer) { Stop-Process -Id $serverProc.Id -ErrorAction SilentlyContinue }
    exit 1
}

Write-Host "[demo_check] POST /demo/load ..." -ForegroundColor Cyan
try {
    $headers = @{}
    if ($token) { $headers["X-Session-Token"] = $token }
    $loadResp = Invoke-RestMethod -Method POST -Uri $loadUrl -Headers $headers
    Write-Host "[demo_check] loaded session_id=$($loadResp.session_id)" -ForegroundColor Green
    Write-Host "             total=$($loadResp.total_rows), inserted=$($loadResp.inserted_rows), dedup=$($loadResp.dedup_rows), rejected=$($loadResp.rejected_rows)" -ForegroundColor Gray
} catch {
    Write-Host "[demo_check] load 失败: $_" -ForegroundColor Red
    if (-not $KeepServer) { Stop-Process -Id $serverProc.Id -ErrorAction SilentlyContinue }
    exit 1
}

# --- 5. 确认状态 ---
$statusUrl = "http://127.0.0.1:$port/api/v1/demo/status"
try {
    $statusResp = Invoke-RestMethod -Uri $statusUrl
    Write-Host "[demo_check] /demo/status loaded=$($statusResp.loaded)" -ForegroundColor Green
} catch {
    Write-Host "[demo_check] status 失败: $_" -ForegroundColor Red
}

# --- 6. 提示 ---
Write-Host ""
Write-Host "=== 演示走查清单 ===" -ForegroundColor Cyan
Write-Host "1. GET  http://127.0.0.1:$port/health              — 健康检查"
Write-Host "2. GET  http://127.0.0.1:$port/api/v1/sessions     — 看到 mock 场次"
Write-Host "3. POST http://127.0.0.1:$port/api/v1/analyses/theme — body: {`"session_id`": `"...`"}（写请求需带 X-Session-Token: <启动令牌>）"
Write-Host "   （如果 MODEL_BASE_URL 未配置，会失败但返回 FAILED 状态，不生成假结论）"
Write-Host "4. 有模型配置后，上面 POST 成功 → 再 POST /api/v1/reports/{run_id}/export?format=html → 得到报告"
Write-Host "5. 报告里会显示"模拟数据"标识（来源类型 + header tag）"
Write-Host ""

if (-not $KeepServer) {
    Write-Host "脚本结束（默认自动关闭服务器；加 -KeepServer 保持运行）" -ForegroundColor Gray
    Stop-Process -Id $serverProc.Id -ErrorAction SilentlyContinue
    Write-Host "[demo_check] 服务器已关闭" -ForegroundColor Green
} else {
    Write-Host "[demo_check] 服务器保持运行 (PID $($serverProc.Id))，按 Ctrl+C 退出脚本" -ForegroundColor Yellow
    Write-Host "             关闭服务器: Stop-Process -Id $($serverProc.Id)" -ForegroundColor Gray
}
