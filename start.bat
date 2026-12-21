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

rem Ollama (the local backup AI) normally starts at login; start it if it isn't running.
tasklist /fi "imagename eq ollama.exe" | find /i "ollama.exe" >nul || start "" "C:\AI\Ollama\ollama app.exe"

echo Starting the bot. Keep this window open while you use it.
".venv\Scripts\python.exe" -u main.py

echo.
echo The bot has stopped.
pause
