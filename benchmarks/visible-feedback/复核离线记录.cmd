@echo off
setlocal
where py.exe >nul 2>nul
if errorlevel 1 goto python
py.exe -3 -B "%~dp0replay.py"
goto done
:python
python.exe -B "%~dp0replay.py"
:done
set "replay_rc=%errorlevel%"
pause
exit /b %replay_rc%
