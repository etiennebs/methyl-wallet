@echo off
rem Methyl Wallet - starts with the capsule intro (any key skips).
rem Maximize the window for the molecule side panel.
cd /d "%~dp0"
".venv\Scripts\python.exe" -m methyl_wallet.app %*
pause
