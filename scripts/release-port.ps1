# 端口占用诊断与尽力清理（2026-11-29）
#
# 用途：Demiurge 启动时报「无法结束占用端口的进程」或「端口被占用」时，手动跑这个。
#
# 背景（用户实锤）：8010 曾被一个 **tasklist / Get-Process 里都查不到** 的 PID 占着——
# 进程已退出但 Windows 未回收监听 socket。这种「幽灵监听」下任何「杀进程」都无效，
# 管理员身份也一样。所以本脚本分两步：先诊断「属主到底存不存在」，再决定怎么处理。
#
# 用法：
#   .\scripts\release-port.ps1              # 诊断默认端口 8010
#   .\scripts\release-port.ps1 -Port 8011   # 指定端口
#   .\scripts\release-port.ps1 -Force       # 诊断后尽力结束仍存活的属主进程

param(
  [int]$Port = 8010,
  [switch]$Force
)

$ErrorActionPreference = "Stop"

function Test-PortOpen([int]$P) {
  $c = Get-NetTCPConnection -LocalPort $P -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
  return $null -ne $c
}

Write-Host "== Demiurge 端口占用诊断：$Port ==" -ForegroundColor Cyan

if (-not (Test-PortOpen $Port)) {
  Write-Host "端口 $Port 当前空闲，无需处理。" -ForegroundColor Green
  exit 0
}

$conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
$owner = [int]$conn.OwningProcess
Write-Host "端口 $Port 被 PID $owner 监听。"

$proc = Get-Process -Id $owner -ErrorAction SilentlyContinue
if ($null -eq $proc) {
  # 关键分支：本地视野里看不到这个 PID
  #
  # 2026-11-29 真机校正：**不要**直接断定"进程已退出、句柄残留"。实测过 8010 上
  # 的进程仍在正常响应 HTTP，只是它跑在比当前 shell 更高的完整性级别下——低权限
  # 既读不到映像路径、也杀不掉（taskkill 报的是拒绝访问）。两种成因的出路不同，
  # 所以把两种可能都摆出来，并现场验证是哪一种。
  Write-Host ""
  Write-Host "该 PID 在当前权限视野里【查不到】。有两种可能：" -ForegroundColor Red
  Write-Host "  A) 进程属于更高权限（如管理员会话）——它可能仍在正常服务，只是你杀不掉；"
  Write-Host "  B) 进程已退出，系统尚未回收监听 socket（句柄残留）。"
  Write-Host ""
  Write-Host "先验证是 A 还是 B（端口能返回 HTTP 响应就是 A）：" -ForegroundColor Cyan
  try {
    $probe = Invoke-WebRequest "http://127.0.0.1:$Port/api/health" -TimeoutSec 3 -UseBasicParsing
    Write-Host "  ⇒ 端口有响应（$($probe.StatusCode)），属于 A：有程序在正常服务。" -ForegroundColor Yellow
    Write-Host "     处理：用管理员身份结束 PID $owner，或直接在 Demiurge 设置里换端口。"
    Write-Host "     注意它本身是能用的——保留现状也是一种选择。"
  } catch {
    Write-Host "  ⇒ 端口无 HTTP 响应，更可能是 B（残留）。" -ForegroundColor Yellow
  }
  Write-Host ""
  Write-Host "可选处理（按推荐顺序）：" -ForegroundColor Cyan
  Write-Host "  1. 管理员 PowerShell 执行 taskkill /F /PID $owner；"
  Write-Host "  2. 在 Demiurge 设置里换端口（如 8011）后启动——最快，且不影响数据；"
  Write-Host "  3. 重启电脑，彻底释放。"
  Write-Host ""
  Write-Host "正在等待 30 秒观察是否会自行释放…" -ForegroundColor DarkGray
  for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    if (-not (Test-PortOpen $Port)) {
      Write-Host "端口已自行释放 ✓（等待 $($i + 1) 秒）" -ForegroundColor Green
      exit 0
    }
  }
  Write-Host "30 秒后仍被占用。请按上面第 1 或第 2 条处理。" -ForegroundColor Yellow
  exit 1
}

# 属主是真进程
Write-Host "属主进程：$($proc.ProcessName)（PID $owner）"
try {
  $path = $proc.Path
  Write-Host "路径：$path"
} catch {
  Write-Host "路径：读取不到（可能是受保护进程）" -ForegroundColor Yellow
}

if (-not $Force) {
  Write-Host ""
  Write-Host "如需结束它，请加 -Force 重跑本脚本：" -ForegroundColor Cyan
  Write-Host "  .\scripts\release-port.ps1 -Port $Port -Force"
  exit 0
}

Write-Host ""
Write-Host "正在结束进程树 PID $owner …" -ForegroundColor Yellow
taskkill /F /T /PID $owner 2>&1 | Out-Null
Start-Sleep -Milliseconds 800

$deadline = (Get-Date).AddSeconds(15)
while ((Get-Date) -lt $deadline -and (Test-PortOpen $Port)) {
  Start-Sleep -Milliseconds 500
}

if (Test-PortOpen $Port) {
  Write-Host "端口 $Port 仍未释放。" -ForegroundColor Red
  Write-Host "若为幽灵态（属主已消失），请换端口或重启电脑。" -ForegroundColor Yellow
  exit 1
}

Write-Host "端口 $Port 已释放 ✓" -ForegroundColor Green
exit 0
