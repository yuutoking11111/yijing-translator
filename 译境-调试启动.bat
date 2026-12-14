@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
set "TRANSLATOR_PYTHONW=%~dp0.venv\Scripts\pythonw.exe"
set "TRANSLATOR_PYTHON=%~dp0.venv\Scripts\python.exe"

if not exist "%TRANSLATOR_PYTHON%" (
    echo 找不到 .venv\Scripts\python.exe。请先按照 README 准备好项目目录内的 .venv 环境。
    pause
    exit /b 1
)

if exist "%TRANSLATOR_PYTHONW%" (
    "%TRANSLATOR_PYTHON%" -c "from local_llm_translator.desktop.app import run" >nul 2>&1
    if not errorlevel 1 (
        start "" "%TRANSLATOR_PYTHONW%" -m local_llm_translator gui %*
        if not errorlevel 1 exit /b 0
    )
)

"%TRANSLATOR_PYTHON%" -m local_llm_translator gui %*
set "TRANSLATOR_EXIT=%ERRORLEVEL%"
if not "%TRANSLATOR_EXIT%"=="0" (
    echo 译境启动失败，请查看上方错误信息。
    pause
)
exit /b %TRANSLATOR_EXIT%
