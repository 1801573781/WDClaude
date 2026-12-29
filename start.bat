@echo off
chcp 65001 >nul
rem 启动 WDClaude CLI（交互式终端应用）
cd /d "%~dp0"
set PYTHONPATH=%~dp0src
python -m wdclaude %*


