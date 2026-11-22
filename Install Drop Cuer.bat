@echo off
setlocal
cd /d "%~dp0"
title Install Drop Cuer

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto nopython

%PY% dropcuer.py --install
echo.
pause
exit /b

:nopython
echo Python isn't installed.
echo Get Python 3.12 from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" in the installer, then run this again.
pause
exit /b 1
