@echo off
chcp 65001 >nul
REM One-click backend launcher.
REM %~dp0 = this script's own folder (server), so no hard-coded path (avoids Chinese path issues).
cd /d "%~dp0"

REM Add uv to PATH (installed at D:\python\Scripts, no Chinese chars).
set "PATH=D:\python\Scripts;%PATH%"

echo ============================================
echo  Starting aizhushou backend...
echo  Working dir: %CD%
echo  Server will run at http://localhost:3001
echo  Keep this window OPEN. Close it to stop the server.
echo ============================================
echo.

uv run rag-aigc-demo

echo.
echo Backend stopped.
pause
