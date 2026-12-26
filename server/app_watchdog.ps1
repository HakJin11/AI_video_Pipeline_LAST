# Keeps the web app (port 8010) AND the ComfyUI backend running. If either stops answering, start
# it again. Started hidden by start_app.bat; safe to run twice (the second copy exits).
$ErrorActionPreference = "SilentlyContinue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $root ".venv\Scripts\python.exe"
$log = Join-Path $root "app_server.log"
$lockFile = Join-Path $root "app_watchdog.lock"

# ComfyUI: portable ComfyUI or Comfy Desktop
$portableDir = Join-Path $env:USERPROFILE "Desktop\ComfyUI_windows_portable"
$comfyDir = if ($env:COMFYUI_DIR) { $env:COMFYUI_DIR } elseif (Test-Path "$portableDir\ComfyUI") { "$portableDir\ComfyUI" } else { Join-Path $root "ComfyUI (1)\ComfyUI" }
$comfyPy = if (Test-Path "$portableDir\python_embeded\python.exe") { "$portableDir\python_embeded\python.exe" } else { Join-Path $comfyDir ".venv\Scripts\python.exe" }
$shared = if (Test-Path "$comfyDir\input") { $comfyDir } else { Join-Path $env:LOCALAPPDATA "Comfy-Desktop\ComfyUI-Shared" }
$desktopExe = "C:\Program Files\Comfy Desktop\Comfy Desktop.exe"

# one watchdog at a time. The PID in the lock file must still be a watchdog: Windows hands a dead process's number to
# new ones, and a lock naming some other program would have kept every later watchdog from starting (2026-10-31).
if (Test-Path $lockFile) {
    $old = Get-Content $lockFile
    $holder = if ($old) { Get-CimInstance Win32_Process -Filter "ProcessId=$old" -ErrorAction SilentlyContinue }
    if ($holder -and $holder.CommandLine -match 'app_watchdog\.ps1') { exit }
}
Set-Content $lockFile $PID

function Test-Url($url) {
    try { (Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5).StatusCode -eq 200 }
    catch { $false }
}

function Test-Comfy {
    foreach ($port in 8188, 8189, 8190, 8191) {
        if (Test-Url "http://127.0.0.1:$port/queue") { return $true }
    }
    return $false
}

# Ollama must run gemma on the graphics card. On 2026-09-22 an Ollama auto-update started its server
# while the installer was still copying files; it found no GPU and ran gemma on the CPU all day (every
# line / translation 30s+, runs stuck at "대기"). If its log says the compute device is the CPU, restart it.
$ollamaLog = Join-Path $env:LOCALAPPDATA "Ollama\server.log"
$ollamaApp = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama app.exe"
$lastOllamaFix = [datetime]::MinValue
function Test-OllamaOnCpu {
    if (-not (Test-Path $ollamaLog)) { return $false }
    $line = Select-String -Path $ollamaLog -Pattern 'msg="inference compute"' | Select-Object -Last 1
    return ($line -and $line.Line -match 'library=cpu')
}

# UDP server for the clients (port 9999): kept running hidden, so there is no cmd window to close by accident.
# It used to run in a cmd window; started from a Claude terminal tab it died whenever that tab closed (2026-10-21).
$udpDir = Join-Path $root "udp_server"
$udpExe = Join-Path $udpDir "AIVideoServer.exe"
$udpPy = Join-Path $udpDir "udp_server.py"
function Test-Udp { [bool](netstat -ano -p udp | Select-String -Pattern ':9999\s') }

# The app's own processes: the instance roots, oldest first (the venv's python.exe is a launcher, so each copy is a
# launcher + a python + its worker; a root is one whose parent is not itself an app process).
function Get-AppRoots {
    $all = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match 'uvicorn app\.main:app' })
    $ids = $all | ForEach-Object { $_.ProcessId }
    @($all | Where-Object { $ids -notcontains $_.ParentProcessId } | Sort-Object CreationDate)
}
function Stop-AppTree($proc) { taskkill /PID $proc.ProcessId /T /F | Out-Null }
function Start-App {
    # no --reload: a code change restarted the app in the middle of a render (2026-10-25)
    Start-Process -FilePath $py -ArgumentList @("-m", "uvicorn", "app.main:app", "--port", "8010", "--host", "127.0.0.1") `
        -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $root "app_server.out.log") `
        -RedirectStandardError (Join-Path $root "app_server.err.log")
}

$comfyMisses = 0
$appMisses = 0
while ($true) {
    if (-not (Test-Udp) -and ((Test-Path $udpExe) -or (Test-Path $udpPy))) {
        Add-Content $log "[watchdog $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] UDP server not running, starting it (hidden)"
        $env:PYTHONIOENCODING = "utf-8"   # its Korean banner goes to a log file, not a console
        if (Test-Path $udpExe) {
            Start-Process -FilePath $udpExe -WorkingDirectory $udpDir -WindowStyle Hidden `
                -RedirectStandardOutput (Join-Path $root "udp_server.log") -RedirectStandardError (Join-Path $root "udp_server.err.log")
        } else {
            Start-Process -FilePath $py -ArgumentList @($udpPy) -WorkingDirectory $udpDir -WindowStyle Hidden `
                -RedirectStandardOutput (Join-Path $root "udp_server.log") -RedirectStandardError (Join-Path $root "udp_server.err.log")
        }
        Start-Sleep -Seconds 5
    }
    if ((Test-OllamaOnCpu) -and ((Get-Date) - $lastOllamaFix).TotalMinutes -gt 10 -and (Test-Path $ollamaApp)) {
        Add-Content $log "[watchdog $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Ollama is running on the CPU, restarting it"
        Get-Process -Name "ollama app", "ollama" -ErrorAction SilentlyContinue | Stop-Process -Force
        Start-Sleep -Seconds 2
        Start-Process -FilePath $ollamaApp -WindowStyle Hidden
        $lastOllamaFix = Get-Date
        Start-Sleep -Seconds 15
    }
    # 2026-09-23: a Claude app update closed Ollama along with everything else; start it if it is gone
    if (-not (Get-Process -Name "ollama" -ErrorAction SilentlyContinue) -and (Test-Path $ollamaApp) -and
        ((Get-Date) - $lastOllamaFix).TotalMinutes -gt 2) {
        Add-Content $log "[watchdog $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Ollama not running, starting it"
        Start-Process -FilePath $ollamaApp -WindowStyle Hidden
        $lastOllamaFix = Get-Date
        Start-Sleep -Seconds 15
    }
    # 2026-10-25: the app was alive but slow to answer (its database held by another program) and every miss started
    # ANOTHER copy -- Windows let all four listen on port 8010, each with its own render queue and GPU order. Now a
    # copy that is still running gets ~3 minutes before it is replaced, and extra copies are stopped (oldest kept).
    $roots = Get-AppRoots
    if ($roots.Count -gt 1) {
        Add-Content $log "[watchdog $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $($roots.Count) app copies running, keeping the oldest"
        $roots | Select-Object -Skip 1 | ForEach-Object { Stop-AppTree $_ }
        $roots = @($roots[0])
    }
    if (Test-Url "http://127.0.0.1:8010/") {
        $appMisses = 0
    } elseif ($roots.Count -eq 0) {
        Add-Content $log "[watchdog $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] app not running, starting it"
        Start-App
        $appMisses = 0
        Start-Sleep -Seconds 20
    } else {
        $appMisses++
        if ($appMisses -ge 8) {
            Add-Content $log "[watchdog $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] app not answering for ~3 min, restarting it"
            Stop-AppTree $roots[0]
            Start-Sleep -Seconds 3
            Start-App
            $appMisses = 0
            Start-Sleep -Seconds 20
        }
    }

    # ComfyUI takes ~1 minute to boot, so only act after several misses in a row
    if (Test-Comfy) { $comfyMisses = 0 } else { $comfyMisses++ }
    # ComfyUI runs as the Comfy Desktop app (user's choice, 2026-09-22). Only if the app is up but its
    # server still has not answered after several more minutes, start the same backend by hand.
    if ($comfyMisses -ge 4) {
        $running = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*ComfyUI*main.py*" }
        $desktop = Get-Process -Name "Comfy Desktop" -ErrorAction SilentlyContinue
        if (-not $running -and -not $desktop -and (Test-Path $desktopExe)) {
            Add-Content $log "[watchdog $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] ComfyUI not answering, opening Comfy Desktop"
            Start-Process -FilePath $desktopExe
            $comfyMisses = 0
            Start-Sleep -Seconds 90
        } elseif (-not $running -and $comfyMisses -ge 4 -and (Test-Path $comfyPy)) {
            Add-Content $log "[watchdog $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] ComfyUI not running, starting backend directly"
            # no --reserve-vram: tried 1.5 on 2026-11-17 (stopped the 3-person VRAM stalls) but every LTX clip got ~40%
            # slower, user chose speed; stalls are re-run with the same seed by the story runner instead
            $comfyArgs = if ($comfyPy -like "*python_embeded*") {
                @("-s", "main.py", "--windows-standalone-build", "--listen", "127.0.0.1", "--port", "8189", "--input-directory", (Join-Path $shared "input"), "--output-directory", (Join-Path $shared "output"))
            } else {
                @("-s", "main.py", "--enable-manager", "--listen", "127.0.0.1", "--port", "8189", "--input-directory", (Join-Path $shared "input"), "--output-directory", (Join-Path $shared "output"))
            }
            Start-Process -FilePath $comfyPy -ArgumentList $comfyArgs `
                -WorkingDirectory $comfyDir -WindowStyle Hidden `
                -RedirectStandardOutput (Join-Path $root "comfy_manual.log") `
                -RedirectStandardError (Join-Path $root "comfy_manual.log.err")
            $comfyMisses = 0
            Start-Sleep -Seconds 90
        } elseif ($running) {
            $comfyMisses = 0
        }
    }
    Start-Sleep -Seconds 15
}
