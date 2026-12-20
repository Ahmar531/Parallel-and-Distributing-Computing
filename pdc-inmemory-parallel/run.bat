@echo off
rem One-click launcher for Windows: creates a virtual environment, installs deps, starts the app.
cd /d "%~dp0"
set PY=python
where python >nul 2>nul || set PY=py
if not exist .venv ( %PY% -m venv .venv )
call .venv\Scripts\activate.bat
pip install -q -r requirements.txt
python main.py
if errorlevel 1 pause
