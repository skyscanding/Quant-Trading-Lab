@echo off
rem News_agent desktop app launcher (W4-L3).
rem The monitor starts automatically; use --no-autostart to launch paused:
rem     start.bat --no-autostart
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo .venv missing - run: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    exit /b 1
)
".venv\Scripts\python.exe" -m news_agent.cli ui %*
