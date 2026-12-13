@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist "node_modules\electron\dist\electron.exe" goto missing
if not exist "out\main\index.js" goto missing
if not exist ".runtime\manifest.json" goto missing
if not defined LOCALAPPDATA exit /b 1
set "ELECTRON_RUN_AS_NODE="
set "ELECTRON_RENDERER_URL="
set "POE_DESKTOP_DATA=%LOCALAPPDATA%\PoePricePatch-Maintenance"
start "" "node_modules\electron\dist\electron.exe" .
exit /b %errorlevel%
:missing
echo Local build not found. See desktop\README.md for setup.
pause
exit /b 1
