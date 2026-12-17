@echo off
setlocal EnableExtensions
rem ===========================================================================================
rem  Start HydraParse after sign-in (Task Scheduler "At log on", e.g. after an automatic reboot).
rem  1. waits STARTUP_DELAY s (network, OneDrive, Outlook profile)
rem  2. stops if HydraParse is already running (two copies would parse into the same database)
rem  3. starts classic Outlook minimised if it is not running, waits OUTLOOK_WAIT s
rem  4. starts HydraParse (PROJECT below, else the last project it had open)
rem  Log: %LOCALAPPDATA%\HydraParse\startup.log      Test without starting anything: set DRYRUN=1
rem ===========================================================================================

rem ---- settings (edit these) ------------------------------------------------------------------
rem Full path to a project file (.bouyproj.json). Leave empty to open the last project.
set "PROJECT="
rem Seconds to wait after sign-in before doing anything.
set "STARTUP_DELAY=60"
rem Seconds to give Outlook to load the mailbox before HydraParse starts.
set "OUTLOOK_WAIT=45"
rem 1 = lock the screen once HydraParse is started (recommended with automatic sign-in).
set "LOCK_AFTER_START=0"
rem ----------------------------------------------------------------------------------------------

set "LOGDIR=%LOCALAPPDATA%\HydraParse"
if not exist "%LOGDIR%" mkdir "%LOGDIR%" >nul 2>&1
set "LOG=%LOGDIR%\startup.log"
call :log "---- start (user %USERNAME%, computer %COMPUTERNAME%)"

rem ---- which HydraParse: program next to this file / source repo (dev PC) / default install ----
set "MODE="
if exist "%~dp0HydraParse.exe" (
    set "MODE=exe" & set "APP=%~dp0HydraParse.exe" & set "APPDIR=%~dp0"
) else if exist "%~dp0..\gui.py" (
    set "MODE=source" & set "APP=%~dp0..\.venv\Scripts\pythonw.exe" & set "APPDIR=%~dp0..\"
) else if exist "%LOCALAPPDATA%\Programs\HydraParse\HydraParse.exe" (
    set "MODE=exe" & set "APP=%LOCALAPPDATA%\Programs\HydraParse\HydraParse.exe" & set "APPDIR=%LOCALAPPDATA%\Programs\HydraParse\"
)
if not defined MODE (
    call :log "ERROR: HydraParse not found (no HydraParse.exe here or in %%LOCALAPPDATA%%\Programs\HydraParse)"
    exit /b 2
)
call :log "program (%MODE%): %APP%"
if defined PROJECT if not exist "%PROJECT%" (
    call :log "ERROR: project file not found: %PROJECT%"
    exit /b 3
)

rem ---- wait for the session to settle ------------------------------------------------------
if not "%STARTUP_DELAY%"=="0" (
    call :log "waiting %STARTUP_DELAY% s"
    if not "%DRYRUN%"=="1" ping -n %STARTUP_DELAY% 127.0.0.1 >nul
)

rem ---- never start a second copy -------------------------------------------------------------
call :running
if "%IS_RUNNING%"=="1" (
    call :log "HydraParse is already running: nothing to do"
    exit /b 0
)

rem ---- Outlook (classic desktop Outlook; the parser reads it through COM) ---------------------
"%SystemRoot%\System32\tasklist.exe" /FI "IMAGENAME eq OUTLOOK.EXE" /NH 2>nul | "%SystemRoot%\System32\find.exe" /I "OUTLOOK.EXE" >nul
if errorlevel 1 (
    call :log "starting Outlook (minimised), then waiting %OUTLOOK_WAIT% s"
    if not "%DRYRUN%"=="1" (
        start "" /min outlook.exe /recycle
        ping -n %OUTLOOK_WAIT% 127.0.0.1 >nul
    )
) else (
    call :log "Outlook already running"
)

rem ---- HydraParse ----------------------------------------------------------------------------
set "ARGS="
if defined PROJECT set ARGS=--project "%PROJECT%"
if "%MODE%"=="source" set ARGS="%APPDIR%gui.py" %ARGS%
call :log "starting: %APP% %ARGS%"
if not "%DRYRUN%"=="1" start "" /D "%APPDIR%" "%APP%" %ARGS%

if "%LOCK_AFTER_START%"=="1" (
    call :log "locking the screen"
    if not "%DRYRUN%"=="1" rundll32.exe user32.dll,LockWorkStation
)
call :log "done"
exit /b 0

:running
set "IS_RUNNING=0"
"%SystemRoot%\System32\tasklist.exe" /FI "IMAGENAME eq HydraParse.exe" /NH 2>nul | "%SystemRoot%\System32\find.exe" /I "HydraParse.exe" >nul && set "IS_RUNNING=1"
if "%IS_RUNNING%"=="1" exit /b 0
rem source copy: pythonw/python running ...\gui.py
powershell -NoProfile -NonInteractive -Command "if (Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | Where-Object { $_.CommandLine -like '*gui.py*' -and $_.CommandLine -notlike '*--selftest*' }) { exit 0 } else { exit 1 }" >nul 2>&1
if not errorlevel 1 set "IS_RUNNING=1"
exit /b 0

:log
>>"%LOG%" echo %DATE% %TIME:~0,8%  %~1
echo %~1
exit /b 0
