@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo Dashboard: http://127.0.0.1:8000
echo Keep this window open. Automatic collection runs every 30 minutes.
".venv\Scripts\python.exe" -m utmn_parser serve %*
if errorlevel 1 echo Server stopped with an error. See logs\errors.log
pause
