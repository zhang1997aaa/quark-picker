@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"

echo ============================================
echo  QuarkPicker - local dev
echo  http://127.0.0.1:5010
echo ============================================
echo.

python app.py

echo.
echo [exited] press any key to close
pause >nul
