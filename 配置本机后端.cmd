@echo off
call "%~dp0setup_backend_launcher.cmd" %*
exit /b %errorlevel%
