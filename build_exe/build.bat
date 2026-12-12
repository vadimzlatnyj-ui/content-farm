@echo off
chcp 65001 >nul
rem Сборка ContentFarm.exe. Нужен Python 3.12 (python.org, галочка "Add Python to PATH").
cd /d "%~dp0\.."
if not exist .buildvenv (
  py -3.12 -m venv .buildvenv || python -m venv .buildvenv
)
.buildvenv\Scripts\python -m pip install --upgrade pip
.buildvenv\Scripts\python -m pip install -r requirements.txt pyinstaller
.buildvenv\Scripts\python -m PyInstaller --noconfirm --clean build_exe\ContentFarm.spec
if exist ffmpeg.exe copy /y ffmpeg.exe dist\ContentFarm\ >nul
echo.
echo Готово: dist\ContentFarm\ContentFarm.exe
echo Не забудь положить рядом ffmpeg.exe, если его там нет.
pause
