@echo off
title Hanoi Spatial LLM Server
cd /d "%~dp0"
echo =======================================================
echo   KHOI DONG MAY CHU BAN DO TIM KIEM HA NOI (TEXT-TO-SQL)
echo =======================================================
echo.
echo Dang kiem tra va khoi dong...
echo.
echo Hay truy cap dia chi: http://localhost:8000
echo.
..\venv\Scripts\python.exe -u app.py
pause
