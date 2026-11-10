@echo off
rem BestSpace (Windows) - run from source. First run installs the libraries into .venv (needs Python 3.9+ from python.org).
title BestSpace
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"

rem .venv\ready is written only after a complete install (an interrupted install is redone)
if not exist ".venv\ready" (
  echo First run: installing libraries into .venv - this can take a few minutes, keep this window open.
  if exist ".venv" rmdir /s /q ".venv"
  %PY% -m venv .venv || goto nopy
  ".venv\Scripts\python.exe" -m pip install --upgrade pip || goto fail
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
  echo ok> ".venv\ready"
)

rem check that everything loads, so errors are shown here instead of the app silently not opening
".venv\Scripts\python.exe" -c "import tkinter, PIL, cryptography, bestspace_core" || goto broken
start "" ".venv\Scripts\pythonw.exe" bestspace.py
exit /b 0

:nopy
echo.
echo Python was not found. Install Python 3 from https://www.python.org/downloads/
echo (tick "Add python.exe to PATH" during setup), then double-click this file again.
pause
exit /b 1
:fail
echo.
echo Installing the libraries failed (see the messages above). Check the internet connection and try again.
if exist ".venv" rmdir /s /q ".venv"
pause
exit /b 1
:broken
echo.
echo BestSpace could not start (see the error above). Delete the .venv folder and double-click this file again.
pause
exit /b 1
