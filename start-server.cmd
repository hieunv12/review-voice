@echo off
rem Chay may chu Review Voice, tu khoi dong lai neu bi tat dot ngot.
cd /d "%~dp0"
title Review Voice server
:loop
call "%~dp0rv.cmd" web %*
echo.
echo May chu da dung - khoi dong lai sau 5 giay (Ctrl+C de thoat han)...
timeout /t 5 /nobreak >nul
goto loop
