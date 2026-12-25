@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    start "Discord Mod Bot" /min ".venv\Scripts\python.exe" main.py
) else (
    start "Discord Mod Bot" /min python main.py
)
timeout /t 3
