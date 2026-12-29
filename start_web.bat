@echo off
chcp 65001 >nul
rem ===== 启动 WDClaude Web 后端（FastAPI + WebSocket）=====
rem 默认地址：http://127.0.0.1:8765（前端静态资源来自 frontend/dist，无需另起前端）
rem 可选参数直接透传，例如：
rem   start_web.bat --port 8765
rem   start_web.bat --host 0.0.0.0 --port 8765
rem   start_web.bat --web-password 新口令
cd /d "%~dp0"
set PYTHONPATH=%~dp0src
python -m wdclaude --web %*
