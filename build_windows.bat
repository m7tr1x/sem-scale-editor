@echo off
setlocal
cd /d "%~dp0" || exit /b 1

if not exist ".venv\Scripts\python.exe" (
    py -3.14 -m venv .venv || exit /b 1
)

set "SEM_PYTHON=.venv\Scripts\python.exe"
"%SEM_PYTHON%" -c "import sys, sysconfig; sys.exit(0 if sys.version_info[:2] == (3, 14) and sysconfig.get_platform() == 'win-amd64' else 1)"
if errorlevel 1 (
    echo Use Python 3.14 x64 to create .venv.
    exit /b 1
)

"%SEM_PYTHON%" -m pip install -r requirements.txt "PyInstaller==6.22.3" || exit /b 1
"%SEM_PYTHON%" -m unittest discover -s tests || exit /b 1
"%SEM_PYTHON%" -m PyInstaller --onefile --windowed --name "SEM Scale Editor" --specpath build app.py
exit /b %errorlevel%
