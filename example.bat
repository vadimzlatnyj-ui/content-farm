@echo off
chcp 65001 >nul
cd /d "%~dp0"
call start.bat example
start "" clips\example.mp4
