# 한 번에 다 켜기 (start_all.bat): the watchdog (web app 8010, UDP server 9999, ComfyUI, Ollama) as a Windows scheduled
# task, then wait until everything answers, check every connection and open the site.
# The watchdog used to be started from a terminal or a Claude tab: when that tab or the Claude session closed, Windows
# closed the watchdog, the app and the UDP server with it (2026-10-30, 10-31). A scheduled task belongs to no window:
# it starts at logon and every 5 minutes starts the watchdog again if it is gone (a second copy exits at once).
param([switch]$NoBrowser)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$taskName = "AIVideo Watchdog"
$app = "http://127.0.0.1:8010"

function Say($ok, $what, $detail) {
    $mark = if ($ok) { "[ 켜짐 ]" } else { "[ 꺼짐 ]" }
    Write-Host ("{0} {1,-14} {2}" -f $mark, $what, $detail) -ForegroundColor $(if ($ok) { "Green" } else { "Red" })
}

# 1. the watchdog as a scheduled task (made again every time, so a moved folder or a changed script is picked up)
$user = "$env:USERDOMAIN\$env:USERNAME"
$ps = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$action = New-ScheduledTaskAction -Execute $ps -WorkingDirectory $root `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$root\app_watchdog.ps1`""
$every5 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
# no time limit (the default 3 days would stop the watchdog), and a run is skipped while the watchdog still runs
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -Hidden
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$desc = "AI 영상 파이프라인: 영상 앱(8010)·UDP 서버(9999)·ComfyUI·Ollama가 꺼지면 다시 켭니다 ($root\app_watchdog.ps1)"
$taskOk = $true
try {
    Register-ScheduledTask -TaskName $taskName -Action $action -Settings $settings -Principal $principal -Description $desc `
        -Trigger @((New-ScheduledTaskTrigger -AtLogOn -User $user), $every5) -Force -ErrorAction Stop | Out-Null
} catch {
    # a logon trigger can need administrator rights; every 5 minutes also covers a fresh logon (within 5 minutes)
    try {
        Register-ScheduledTask -TaskName $taskName -Action $action -Settings $settings -Principal $principal -Description $desc `
            -Trigger $every5 -Force -ErrorAction Stop | Out-Null
    } catch { $taskOk = $false }
}

function Get-Watchdog {
    @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object { $_.CommandLine -match 'app_watchdog\.ps1' })
}
if (-not (Get-Watchdog)) {
    if ($taskOk) { Start-ScheduledTask -TaskName $taskName }
    else { Start-Process -FilePath $ps -WindowStyle Hidden -WorkingDirectory $root `
               -ArgumentList "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$root\app_watchdog.ps1`"" }
}

# 2. wait until everything answers (ComfyUI takes a few minutes when it has to be started)
$cfg = Get-Content (Join-Path $root "udp_server\server_config.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$udpPort = if ($cfg.port) { [int]$cfg.port } else { 9999 }

function Test-UdpPing {
    # the clients' path: UDP server -> web app -> ComfyUI / Ollama
    $udp = New-Object System.Net.Sockets.UdpClient
    try {
        $udp.Client.ReceiveTimeout = 15000
        $msg = @{ v = 1; id = 1; cmd = "ping"; pw = "$($cfg.password)" } | ConvertTo-Json -Compress
        $bytes = [Text.Encoding]::UTF8.GetBytes($msg)
        [void]$udp.Send($bytes, $bytes.Length, "127.0.0.1", $udpPort)
        $ep = New-Object System.Net.IPEndPoint([Net.IPAddress]::Any, 0)
        return [Text.Encoding]::UTF8.GetString($udp.Receive([ref]$ep)) | ConvertFrom-Json
    } catch { return $null } finally { $udp.Close() }
}

Write-Host "AI 영상 파이프라인을 켜는 중이에요. 처음엔 몇 분 걸릴 수 있어요..."
$deadline = (Get-Date).AddMinutes(6)
do {
    $health = try { Invoke-RestMethod "$app/api/health" -TimeoutSec 5 } catch { $null }
    $ping = Test-UdpPing
    $ready = $health -and $health.comfyui -and $health.ollama -and $ping -and $ping.ok -and $ping.app
    if (-not $ready) { Start-Sleep -Seconds 5 }
} until ($ready -or (Get-Date) -gt $deadline)

# 3. what is on and connected
Write-Host ""
Say ([bool](Get-Watchdog)) "감시 프로그램" $(if ($taskOk) { "작업 스케줄러 '$taskName' (꺼져도 5분 안에 다시 켜짐)" }
    else { "작업 스케줄러에 등록하지 못함: 이 창을 연 프로그램이 닫히면 같이 꺼질 수 있어요" })
Say ([bool]$health) "영상 앱" $app
Say ($health -and $health.comfyui) "ComfyUI" "영상 앱과 연결"
Say ($health -and $health.ollama) "Ollama" "영상 앱과 연결"
Say ($ping -and $ping.ok -and $ping.app) "UDP 서버" "포트 $udpPort, 영상 앱까지 연결 확인"
$ips = @(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' } |
         ForEach-Object { $_.IPAddress })
Write-Host ""
Write-Host "클라이언트 접속: IP $($ips -join ', ') / 포트 $udpPort / 비밀번호는 udp_server\server_config.json"
if (-not $ready) {
    Write-Host "아직 다 켜지지 않았어요. 감시 프로그램이 계속 켜고 있으니 1~2분 뒤 이 파일을 다시 실행해 보세요." -ForegroundColor Yellow
    Write-Host "기록: $root\app_server.log, app_server.err.log, udp_server.log"
}
if ($health -and -not $NoBrowser) { Start-Process $app }
