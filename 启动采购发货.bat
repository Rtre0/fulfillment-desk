@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "ORDER_PORT=18726"
set "ORDER_DB=%LOCALAPPDATA%\FulfillmentDesk"
set "ORDER_DISABLE_WORKER="
set "PY=%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
if not exist "%PY%" set "PY=python.exe"
echo 采购发货服务运行期间请保留此窗口，可最小化。
"%PY%" -B launch_desk.py %1
if errorlevel 1 pause