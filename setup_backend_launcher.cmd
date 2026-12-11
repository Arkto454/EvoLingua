@echo off
chcp 65001 >nul
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if errorlevel 1 (
    echo 未找到可用的 Python 3.10 或以上。请安装 Python 并勾选 Add Python to PATH，然后重新运行此脚本。
    pause
    exit /b 1
)
python -B -X utf8 "%~dp0windows_launcher.py"
set "setup_result=%errorlevel%"
pause
exit /b %setup_result%
