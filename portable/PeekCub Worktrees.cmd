@echo off
setlocal EnableExtensions DisableDelayedExpansion
if not exist "%~dp0PeekCub.pyz" (
  echo Extract both launcher and PeekCub.pyz into the same folder.
  pause
  exit /b 1
)
if not "%~1"=="" if not exist "%~1\." goto console
for %%P in (pythonw.exe) do if not "%%~$PATH:P"=="" (
  start "" "%%~$PATH:P" -I -S -B "%~dp0PeekCub.pyz" %*
  if not errorlevel 1 exit /b 0
)
:console
for %%P in (python.exe) do if not "%%~$PATH:P"=="" (
  "%%~$PATH:P" -I -S -B "%~dp0PeekCub.pyz" %*
  if errorlevel 1 pause
  exit /b
)
echo PeekCub needs Python 3.10 or newer and Git on PATH.
pause
exit /b 1
