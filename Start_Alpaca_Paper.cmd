@echo off
setlocal
title Alpaca Paper Trading v1.1.0

where python >nul 2>nul
if not errorlevel 1 (
    python -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>nul
    if not errorlevel 1 (
        set "ALPACA_PYTHON=python"
        goto menu
    )
)
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>nul
    if not errorlevel 1 (
        set "ALPACA_PYTHON=py -3"
        goto menu
    )
)
echo Python 3.8 or newer is required.
pause
exit /b 1

:menu
if not exist "%~dp0alpaca_paper_task.py" (
    echo Keep this launcher and alpaca_paper_task.py in the same folder.
    pause
    exit /b 1
)
echo.
echo Alpaca Paper Trading v1.1.0
echo [1] Run or resume 100 filled Paper orders and export report
echo     When stocks are closed, the program checks for tradable crypto first.
echo [2] Read account, trade history, PnL, and 10 prices only
echo [3] Exit
echo [4] Show saved results in this terminal without API keys
echo [5] Open interactive Paper console (account, orders, prices)
choice /n /c 12345 /m "Select 1, 2, 3, 4, or 5: "
if errorlevel 255 exit /b 1
if errorlevel 5 (
    set "ALPACA_MODE=console"
    goto run
)
if errorlevel 4 (
    set "ALPACA_MODE=saved"
    goto run
)
if errorlevel 3 exit /b 0
if errorlevel 2 (
    set "ALPACA_MODE=report"
) else (
    if not errorlevel 1 exit /b 1
    set "ALPACA_MODE=trade"
)

:run
echo.
%ALPACA_PYTHON% -B "%~dp0alpaca_paper_task.py" %ALPACA_MODE%
set "ALPACA_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %ALPACA_EXIT%
