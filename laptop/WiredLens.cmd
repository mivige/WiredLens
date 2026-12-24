@echo off
rem Starts WiredLens. The first start creates the Python environment and downloads the libraries.
cd /d "%~dp0"
if not exist .venv\ready (
  echo Setting up WiredLens, this happens only once...
  python -m venv .venv || goto failed
  .venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt || goto failed
  echo ok> .venv\ready
)
start "" .venv\Scripts\pythonw -m wiredlens
exit /b
:failed
echo Setup failed. WiredLens needs Python 3.11 or newer and an internet connection.
pause
