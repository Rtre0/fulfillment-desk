@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "ORDER_PORT=18726"
set "ORDER_DB=%LOCALAPPDATA%\FulfillmentDesk"
set "ORDER_DISABLE_WORKER="
set "PY=%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
if not exist "%PY%" set "PY=python.exe"
if "%~1"=="" (
 echo 请将备份文件拖到此脚本上
) else (
 "%PY%" -B order_transfer.py restore "%~f1"
)
pause
