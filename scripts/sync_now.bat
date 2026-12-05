@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
".venv\Scripts\python.exe" scripts\service_manager.py sync-now
set "sync_result=%ERRORLEVEL%"
if "%sync_result%"=="0" echo Coordinated refresh completed successfully.
if "%sync_result%"=="75" echo Refresh already running or not ready to retry.
if not "%sync_result%"=="0" if not "%sync_result%"=="75" echo Coordinated refresh failed or was incomplete.
exit /b %sync_result%
