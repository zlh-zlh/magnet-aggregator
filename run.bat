@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 没有在 PATH 里找到 python，请先安装 Python 3.10 或更高版本。
  pause
  exit /b 1
)
python main.py
if errorlevel 1 pause
