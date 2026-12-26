@echo off
rem Start the UDP server (settings in server_config.json next to this file: port, password).
cd /d "%~dp0"
if not exist server_config.json copy server_config.example.json server_config.json >nul
rem full path: with NoDefaultCurrentDirectoryInExePath set (some launchers set it) a bare name is "not recognized"
if exist "%~dp0AIVideoServer.exe" ("%~dp0AIVideoServer.exe") else (python "%~dp0udp_server.py")
pause
