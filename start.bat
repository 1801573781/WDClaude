@echo off
rem 启动 WDClaude CLI（交互式终端应用）
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONPATH=%~dp0src
python -m wdclaude %*
