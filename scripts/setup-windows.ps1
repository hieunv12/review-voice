# Cài Review Voice làm máy chủ trên Windows 10/11.
#   powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1            # cài / cập nhật
#   powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1 -AutoStart # + tự chạy khi đăng nhập
# Chạy lại bao nhiêu lần cũng được: cái gì có rồi thì bỏ qua.
param([switch]$AutoStart, [int]$Port = 8765)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Step($t) { Write-Host "`n== $t" -ForegroundColor Cyan }
function Have($c) { [bool](Get-Command $c -ErrorAction SilentlyContinue) }
function RefreshPath {
  $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
function WingetInstall($id, $cmd) {
  if (Have $cmd) { Write-Host "  có sẵn: $cmd"; return }
  if (-not (Have "winget")) { throw "Không có winget. Cài 'App Installer' từ Microsoft Store rồi chạy lại." }
  Write-Host "  cài $id ..."
  winget install --id $id -e --accept-source-agreements --accept-package-agreements --silent | Out-Host
  RefreshPath
  if (-not (Have $cmd)) { Write-Warning "Đã cài $id nhưng chưa thấy lệnh '$cmd' — mở cửa sổ PowerShell MỚI rồi chạy lại script." }
}

Step "1/5 Công cụ: uv (Python), ffmpeg, adb"
WingetInstall "astral-sh.uv" "uv"
WingetInstall "Gyan.FFmpeg" "ffmpeg"
WingetInstall "Google.PlatformTools" "adb"

Step "2/5 Môi trường Python 3.12 (.venv)"
if (-not (Test-Path ".venv\Scripts\python.exe")) { uv venv -p 3.12 .venv | Out-Host }
uv pip install -r requirements-server.txt --python .venv\Scripts\python.exe | Out-Host

Step "3/5 Kiểm tra"
$env:PYTHONUTF8 = "1"
.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, 'web'); import app; print('  máy chủ nạp được: OK')"
ffmpeg -hide_banner -version | Select-Object -First 1
adb version | Select-Object -First 1

Step "4/5 Tường lửa: cho điện thoại / máy khác trong mạng vào cổng $Port"
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (Get-NetFirewallRule -DisplayName "Review Voice $Port" -ErrorAction SilentlyContinue) { Write-Host "  có sẵn" }
elseif ($isAdmin) {
  New-NetFirewallRule -DisplayName "Review Voice $Port" -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Private | Out-Null
  Write-Host "  đã mở cổng $Port (mạng Private)"
} else { Write-Warning "Chưa mở được tường lửa: chạy lại script bằng PowerShell 'Run as administrator' (hoặc bấm Allow khi Windows hỏi lúc chạy máy chủ)." }

Step "5/5 Tự chạy khi đăng nhập"
$lnk = Join-Path ([Environment]::GetFolderPath("Startup")) "Review Voice.lnk"
if ($AutoStart) {
  $sh = New-Object -ComObject WScript.Shell
  $s = $sh.CreateShortcut($lnk)
  $s.TargetPath = Join-Path $Root "start-server.cmd"
  $s.WorkingDirectory = $Root
  $s.WindowStyle = 7                     # thu nhỏ
  $s.Save()
  Write-Host "  đã bật: $lnk"
} elseif (Test-Path $lnk) { Write-Host "  đang bật (bỏ: xoá $lnk)" }
else { Write-Host "  chưa bật — muốn bật thì chạy lại với -AutoStart" }

$ip = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.PrefixOrigin -in "Dhcp", "Manual" -and $_.IPAddress -notlike "169.*" } | Select-Object -First 1).IPAddress
Write-Host "`nXONG. Chạy máy chủ:  start-server.cmd" -ForegroundColor Green
Write-Host "  máy này    → http://127.0.0.1:$Port"
if ($ip) { Write-Host "  điện thoại → http://${ip}:$Port   (cùng Wi-Fi)" }
