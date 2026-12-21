@echo off
setlocal
rem Yarn writes UTF-8 shims for Node paths that may contain non-ASCII characters.
chcp 65001 >nul
cd /d "%~dp0" || goto failed
rem Prefer the same runtime as web/start-dev.bat on this machine.
set "NODE22=%USERPROFILE%\.workbuddy\binaries\node\versions\22.23.4-6"
if exist "%NODE22%\node.exe" set "PATH=%NODE22%;%PATH%"
call yarn.cmd dev
set "DEV_EXIT_CODE=%ERRORLEVEL%"
if not "%DEV_EXIT_CODE%"=="0" echo yarn dev exited with code %DEV_EXIT_CODE%.
pause
exit /b %DEV_EXIT_CODE%

:failed
echo Could not open the project directory.
pause
exit /b 1
