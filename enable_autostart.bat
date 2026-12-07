@echo off
chcp 65001 >nul
setlocal
title TURATH-SWARM OS — Windows 24/7 Boot Autostart Installer

set "PROJECT_DIR=%~dp0"
if "%PROJECT_DIR:~-1%"=="\" set "PROJECT_DIR=%PROJECT_DIR:~0,-1%"
set "LAUNCHER=%PROJECT_DIR%\LAUNCH_TURATH_SWARM.bat"
set "STARTUP_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "VBS_PATH=%STARTUP_DIR%\TURATH_SWARM_OS_Autostart.vbs"

echo ========================================================================
echo   Installing TURATH-SWARM OS 24/7 Automatic Startup on Windows Boot
echo ========================================================================

echo [1/2] Creating silent Windows Startup launcher: "%VBS_PATH%"
(
  echo Set WshShell = CreateObject("WScript.Shell"^)
  echo WshShell.CurrentDirectory = "%PROJECT_DIR%"
  echo WshShell.Run """%LAUNCHER%"" --autopilot", 1, False
) > "%VBS_PATH%"

echo [2/2] Registering Windows Scheduled Task (TURATH_SWARM_OS_AUTOPILOT)...
schtasks /Create /TN "TURATH_SWARM_OS_AUTOPILOT" /TR "\"%LAUNCHER%\" --autopilot" /SC ONLOGON /RL HIGHEST /F >nul 2>nul
if %errorlevel% equ 0 (
    echo [OK] Scheduled Task registered successfully with Highest Privileges.
) else (
    echo [INFO] Scheduled Task skipped ^(non-admin shell^); Startup Folder launcher is active and ready!
)

echo.
echo [DONE] TURATH-SWARM OS will now automatically start in 24/7 FULL AUTOPILOT mode on Windows boot.
echo        Crash-recovery will automatically resume any interrupted SQLite WAL jobs after power/internet outages.
pause
