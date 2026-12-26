@echo off
title Velvi Installer
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
if %ERRORLEVEL% neq 0 (
    echo.
    echo Installation failed. Check the message above.
    pause
)
