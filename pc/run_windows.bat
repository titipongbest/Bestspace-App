@echo off
rem BestSpace (Windows) - run from source. First run installs the libraries (needs Python 3.9+ from python.org).
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
if not exist ".venv\Scripts\pythonw.exe" (
  echo First run: installing libraries, please wait...
  %PY% -m venv .venv || goto nopy
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
)
start "" ".venv\Scripts\pythonw.exe" bestspace.py
exit /b 0
:nopy
echo Python not found. Install it from https://www.python.org/downloads/ (tick "Add python.exe to PATH") and try again.
pause
exit /b 1
:fail
echo Installing libraries failed. Check the internet connection and try again.
rmdir /s /q .venv
pause
exit /b 1
