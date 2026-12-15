@echo off
cd /d %~dp0
where py >nul 2>nul
if errorlevel 1 (echo Python launcher not found. Install Python 3.11+ and enable Add Python to PATH.& pause & exit /b 1)
if not exist .venv py -3 -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
echo Setup complete. Run start.bat to launch the API.
pause
