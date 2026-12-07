@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
title TURATH-SWARM OS — مصنع غزو التراث الساخر

cd /d "%~dp0"
echo ========================================================================
echo   TURATH-SWARM OS — Autonomous High-Throughput Heritage Satire Factory
echo ========================================================================

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [ERROR] Python 3.11+ is required. Please install Python 3.11+ and add it to PATH.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Creating isolated Python virtual environment (.venv)...
    python -m venv .venv
)

call ".venv\Scripts\activate.bat"

if not exist ".venv\.deps_installed" (
    echo [2/4] Installing TURATH-SWARM OS dependencies and Playwright Chromium...
    python -m pip install --upgrade pip
    python -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cpu
    python -m pip install -r requirements.txt
    python -m playwright install chromium
    echo installed > ".venv\.deps_installed"
)

echo [3/4] Verifying FFmpeg, Arabic Fonts (Cairo/Tajawal/Changa), and Comedic SFX...
python core\setup_env.py

if not exist ".env" (
    if exist "config\.env.example" (
        copy "config\.env.example" ".env" >nul
    )
)

echo [4/4] Starting TURATH-SWARM OS Command Center at http://localhost:8080 ...
start "" http://localhost:8080
python main.py %*
pause
