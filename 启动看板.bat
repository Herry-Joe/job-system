@echo off
chcp 936 >nul
title 求职作战看板
cd /d "%~dp0"

rem ---- 探测可用的 Python 3 ----
rem 说明: 加上 version_info / sys.executable 双重判断, 是为了避开
rem       Microsoft Store 的 python.exe 占位符(它也会"成功"返回, 但会弹商店).
set "PYCMD="
python -c "import sys;sys.exit(0 if sys.version_info>=(3,7) and 'WindowsApps' not in (sys.executable or '') else 1)" >nul 2>nul && set "PYCMD=python"
if not defined PYCMD (
  py -3 -c "import sys;sys.exit(0 if sys.version_info>=(3,7) and 'WindowsApps' not in (sys.executable or '') else 1)" >nul 2>nul && set "PYCMD=py -3"
)
if not defined PYCMD (
  echo [错误] 未检测到可用的 Python 3
  echo        请先安装 Python 并勾选 "Add python.exe to PATH"
  echo        下载地址: https://www.python.org/downloads/
  pause
  exit /b 1
)

echo.
echo   求职作战看板
echo   ----------------------------------------
echo   启动后浏览器会自动打开看板页面
echo   若浏览器没有反应, 手动访问: http://127.0.0.1:8650
echo   关闭本窗口即停止服务
echo.

%PYCMD% scripts\jobhunter.py serve --open
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
  echo.
  echo [错误] 看板异常退出, 错误码 %RC%
  echo        可手动运行排查: %PYCMD% scripts\jobhunter.py serve --open
)
echo.
pause
