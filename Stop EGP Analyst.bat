@echo off
rem VDT EGP Analyst: stops the offline engine and closes the app window.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Stop EGP Analyst.ps1"
if errorlevel 1 (
  echo Could not stop it automatically.
  pause
)
