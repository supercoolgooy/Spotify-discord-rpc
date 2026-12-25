@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto run

echo [1/2] Creating Python virtual environment...
where python >nul 2>nul
if errorlevel 1 goto try_py
python -m venv .venv
goto check_venv

:try_py
where py >nul 2>nul
if errorlevel 1 goto no_python
py -3 -m venv .venv

:check_venv
if not exist ".venv\Scripts\python.exe" goto venv_error

echo [2/2] Installing dependencies...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto pip_error

:run
".venv\Scripts\python.exe" main.py %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" pause
exit /b %EXIT_CODE%

:no_python
echo Error: Python not found. Install Python 3.10+ and check "Add Python to PATH".
pause
exit /b 1

:venv_error
echo Error: Failed to create .venv virtual environment.
pause
exit /b 1

:pip_error
echo Error: Failed to install dependencies from requirements.txt.
pause
exit /b 1
