@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" goto setup_required
".venv\Scripts\python.exe" -c "import PySide6.QtWidgets" >nul 2>&1
if errorlevel 1 goto setup_required
start "" ".venv\Scripts\pythonw.exe" "%~dp0wordbender_gui.py"
exit /b

:setup_required
echo Wordbender needs its Python environment. Run these commands in this folder:
echo.
echo   python -m venv .venv
echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
echo.
pause
