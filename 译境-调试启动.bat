@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYTHONHOME="

if exist "%~dp0runtime\python.exe" (
    set "PYTHONPATH="
    set "PYTHONNOUSERSITE=1"
    "%~dp0runtime\python.exe" -s -m local_llm_translator gui %*
    goto :done
)

if exist "%~dp0.venv\Scripts\python.exe" (
    set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
    "%~dp0.venv\Scripts\python.exe" -m local_llm_translator gui %*
    goto :done
)

echo 找不到内置运行环境 (runtime\python.exe) 或开发环境 (.venv\Scripts\python.exe)。
echo 请完整解压绿色整合包，或按照 README 准备好 .venv 环境后再重试。
pause
exit /b 1

:done
set "TRANSLATOR_EXIT=%ERRORLEVEL%"
if not "%TRANSLATOR_EXIT%"=="0" (
    echo 译境启动失败，请查看上方错误信息。
    pause
)
exit /b %TRANSLATOR_EXIT%
