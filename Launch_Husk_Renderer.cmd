@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
set "PYTHON_EXE=C:\Users\BDWORKS\miniconda3\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=C:\Users\BDWORKS\AppData\Local\Programs\Python\Python314\python.exe"
if not exist "%PYTHON_EXE%" (
    echo Python executable was not found.
    echo Checked:
    echo   C:\Users\BDWORKS\miniconda3\python.exe
    echo   C:\Users\BDWORKS\AppData\Local\Programs\Python\Python314\python.exe
    pause
    exit /b 1
)

"%PYTHON_EXE%" "%SCRIPT_DIR%BD_HuskRendering_Adv.py"
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo Launcher exited with code %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
