@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts\python.exe" (
    set "EVOLINGUA_PYTHON_COMMAND="%~dp0.venv\Scripts\python.exe""
    goto run_setup
)
call :try_python py -3.15
call :try_python py -3.14
call :try_python py -3.13
call :try_python py -3.12
call :try_python py -3.11
call :try_python py -3.10
call :try_python python
if defined EVOLINGUA_PYTHON_COMMAND goto run_setup
echo 未找到 Python 3.10 或以上。请从 https://www.python.org/downloads/ 安装后重试。
pause
exit /b 1

:run_setup
%EVOLINGUA_PYTHON_COMMAND% -B -X utf8 "%~dp0install_backend.py" %*
set "EVOLINGUA_SETUP_RESULT=%errorlevel%"
if "%EVOLINGUA_SETUP_RESULT%"=="0" echo 设置完成后，请回到阅读工作台点击“启动本机后端”。
pause
exit /b %EVOLINGUA_SETUP_RESULT%

:try_python
if defined EVOLINGUA_PYTHON_COMMAND exit /b 0
%* -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 set "EVOLINGUA_PYTHON_COMMAND=%*"
exit /b 0
