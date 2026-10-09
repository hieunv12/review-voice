@echo off
rem Windows: rv web [port] [--local] ^| rv tpl list^|make^|redo ... ^| rv elgen file.txt
setlocal
set "HERE=%~dp0"
set "PY=%HERE%.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Chua cai dat. Chay: powershell -ExecutionPolicy Bypass -File "%HERE%scripts\setup-windows.ps1"
  exit /b 1
)
rem tieng Viet: Python doc/ghi UTF-8, cua so lenh hien dung dau
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
chcp 65001 >nul
set "CMD=%~1"
if /i "%CMD%"=="web"   ( "%PY%" "%HERE%web\app.py" %2 %3 %4 & exit /b )
if /i "%CMD%"=="tpl"   ( "%PY%" "%HERE%vtemplate.py" %2 %3 %4 %5 %6 %7 %8 %9 & exit /b )
if /i "%CMD%"=="elgen" ( "%PY%" "%HERE%el_gen.py" %2 %3 %4 %5 %6 %7 %8 %9 & exit /b )
if /i "%CMD%"=="render" ( "%PY%" "%HERE%render.py" %* & exit /b )
if /i "%CMD%"=="redo"  ( "%PY%" "%HERE%render.py" %* & exit /b )
"%PY%" "%HERE%voicebuild.py" %*
