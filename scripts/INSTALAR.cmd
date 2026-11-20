@echo off
cd /d "%~dp0.."
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0preparar_windows.ps1" -InstalarFerramentas
set EXIT_CODE=%ERRORLEVEL%
echo.
if not "%EXIT_CODE%"=="0" echo Verifique as mensagens de erro e o manual.
pause
exit /b %EXIT_CODE%
