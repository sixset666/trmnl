@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Запуск TRMNL 7.5" E-Ink Server и веб-эмулятора...
start "" "http://localhost:8090"
python run.py
pause
