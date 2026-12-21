@echo off
REM Start AIGC frontend using Node 22 (path without Chinese characters)
REM This avoids the postinstall/shell failures caused by a non-ASCII install path.
set "NODE22=C:\Users\ASUS\.workbuddy\binaries\node\versions\22.23.4-6"
if not exist "%NODE22%\node.exe" (
  echo ERROR: Node 22 not found at %NODE22%
  pause
  exit /b 1
)
set "PATH=%NODE22%;%PATH%"
cd /d "%~dp0"
echo Using node:
node --version
echo Starting frontend dev server at http://localhost:3000 ...
yarn start
pause
