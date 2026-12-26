@echo off
rem Starts everything at once: web app (8010), UDP server (9999), ComfyUI, Ollama -- through the watchdog, which runs
rem as the Windows scheduled task "AIVideo Watchdog" (starts at logon, brought back within 5 minutes if it stops).
rem Then waits until all of them answer, checks the connections and opens the site. See start_all.ps1.
cd /d "%~dp0"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_all.ps1"
pause
