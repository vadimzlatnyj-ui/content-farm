@echo off
chcp 65001 >nul
cd /d "%~dp0"
where ffmpeg >nul 2>nul || (echo Нет ffmpeg. Установи: winget install Gyan.FFmpeg  и перезапусти & pause & exit /b)
if not exist .venv (
  echo Первый запуск: ставлю библиотеки, это займёт пару минут...
  py -3 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install --upgrade pip
  .venv\Scripts\python -m pip install -r requirements.txt
)
if not exist .env copy .env.example .env >nul
.venv\Scripts\python run.py %*
if "%~1"=="" pause
