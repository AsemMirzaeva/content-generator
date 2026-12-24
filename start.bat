@echo off
rem Double-click to start the Telegram bot. Close this window (or press Ctrl+C) to stop it.
title Content Generator bot
cd /d "%~dp0"

if not exist ".env" (
    echo The .env file is missing. Create it in this folder first: see README.md.
    pause
    exit /b 1
)

rem Redis holds the job queue; start the Windows service if it isn't running.
sc query Redis | find "RUNNING" >nul || net start Redis

rem RabbitMQ carries Telegram messages from the gateway to the bot, so none are lost while the bot restarts.
sc query RabbitMQ | find "RUNNING" >nul || net start RabbitMQ

rem Ollama (the local backup AI) normally starts at login; start it if it isn't running.
tasklist /fi "imagename eq ollama.exe" | find /i "ollama.exe" >nul || start "" "C:\AI\Ollama\ollama app.exe"

rem ComfyUI makes the videos on this PC's graphics card; start it minimized if it isn't running.
rem The bot notices it within 30 s; until then videos use the online service.
curl -s -o nul http://127.0.0.1:8188/system_stats || start "ComfyUI (local GPU)" /min cmd /c "cd /d C:\AI\ComfyUI_windows_portable && python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build --enable-manager --listen 127.0.0.1 --port 8188"

rem The gateway reads Telegram and queues the messages in RabbitMQ. It runs in its own minimized window
rem and keeps running when the bot stops; a second copy exits by itself. Not used with TELEGRAM_VIA=polling.
start "Content Generator gateway" /min ".venv\Scripts\python.exe" -u gateway.py

echo Starting the bot. Keep this window open while you use it.
".venv\Scripts\python.exe" -u main.py

echo.
echo The bot has stopped.
pause
