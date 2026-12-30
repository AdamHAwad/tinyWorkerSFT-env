@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Run only the embedded interpreter. No PowerShell policy or system setup.
set "PATH=%SystemRoot%\System32;%SystemRoot%"
set "PYTHONHOME="
set "PYTHONPATH="
set "NODE_OPTIONS="
set "NODE_PATH="
set "PI_CODING_AGENT_DIR="
if not exist "%~dp0engine\python\python.exe" goto incomplete
if not exist "%~dp0engine\node.exe" goto incomplete
if not exist "%~dp0app\launch.py" goto incomplete
if not exist "%~dp0CONTENTS.json" goto incomplete
"%~dp0engine\python\python.exe" -I -S -B -X utf8 "%~dp0app\launch.py" %*
if errorlevel 1 goto failed
exit /b 0

:incomplete
echo Extract the complete tinyWorker zip to a local folder first.
:failed
echo Check that this Windows package matches your processor and can run locally.
if "%~1"=="" pause
exit /b 1
