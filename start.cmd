@echo off
REM 使用局部环境，避免批处理变量影响调用方。
setlocal
REM 将全部原始参数转交给同目录下的 PowerShell 启动脚本。
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
REM 保留原版：失败时暂停，便于双击启动后查看错误；不新增退出码处理。
if errorlevel 1 pause
