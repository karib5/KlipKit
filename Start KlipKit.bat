@echo off
cd /d "%~dp0"
if exist "Video Editor.exe" (
    start "" "%~dp0Video Editor.exe"
    exit /b 0
)
where pyw >nul 2>&1
if %errorlevel%==0 (
    start "" pyw -3 "%~dp0videotool.py"
    exit /b 0
)
where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw "%~dp0videotool.py"
    exit /b 0
)
where py >nul 2>&1
if %errorlevel%==0 (
    start "" py -3 "%~dp0videotool.py"
    exit /b 0
)
where python >nul 2>&1
if %errorlevel%==0 (
    start "" python "%~dp0videotool.py"
    exit /b 0
)
echo Python was not found on this PC.
echo.
echo For the easiest setup (no Python required), download "Video Editor.exe" from:
echo https://github.com/karib5/KlipKit/releases/latest
pause
