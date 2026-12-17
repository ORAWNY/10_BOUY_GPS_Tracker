# Building and installing HydraParse on other PCs

## Build (on the development PC)

1. Bump `APP_VERSION` in `utils/version.py`.
2. Run from the repo root:

       .venv\Scripts\python.exe packaging\build_release.py

   - `packaging\dist\HydraParse\` — the app folder (PyInstaller one-folder build)
   - `packaging\Output\HydraParse-Setup-<version>.exe` — the setup to share

   The script self-tests the built app (`HydraParse.exe --selftest`) and stops if it fails.
   The setup is made with Windows' built-in **IExpress** (nothing to install). If Inno Setup is
   ever installed (`HydraParse.iss`), it is used instead. Build output is git-ignored.

## Setting up a monitoring PC (step by step)

1. **Outlook.** Install / sign in to **classic Outlook** (desktop) with the mailbox the parsers read
   ("metocean configuration"). The parser reads it through Outlook's COM interface; the *new Outlook*
   app does not have one. Open Outlook once and let the mailbox finish syncing.
2. **Install HydraParse.** Run `HydraParse-Setup-<version>.exe` (no admin rights needed). It installs
   to `%LOCALAPPDATA%\Programs\HydraParse`, adds Start-menu + desktop shortcuts and a *Settings > Apps*
   entry. Not code-signed: if SmartScreen says "Windows protected your PC", click *More info > Run anyway*.
   When asked "Start HydraParse automatically when you sign in?" answer **No** if you will use Task
   Scheduler (step 5), **Yes** otherwise (that shortcut runs `Start_HydraParse.bat`, same as step 5).
3. **Check the install:** `"%LOCALAPPDATA%\Programs\HydraParse\HydraParse.exe" --selftest` writes
   `%TEMP%\hydraparse_selftest.txt` (PASS/FAIL per check; it does not open a project).
4. **Bring the project over.** On the development PC: *Project > Export project bundle…* (`.hpproject`:
   project, database snapshot, lookups, alerts, parser state). On the new PC: open HydraParse, *Project > Import project bundle…*
   into a local folder (not a synced/network folder for the database), open it, then for each
   parser press ⚙ Configure, check the Outlook folders and output folders, and press ▶ Run now once.
   Only the parsers: *⚙ > Export parsers…* (`.hpparsers`) and *⚙ > Import parsers…*.
   Close HydraParse with the project open: it reopens the last project on the next start.
5. **Start automatically after a reboot (Task Scheduler).**
   - `Start_HydraParse.bat` (in the program folder) waits 60 s after sign-in, starts Outlook minimised
     if needed, waits 45 s, then starts HydraParse — and does nothing if HydraParse is already running
     (two copies would parse into the same database). Settings at the top of the file: `PROJECT`
     (a fixed project file; empty = last project), `STARTUP_DELAY`, `OUTLOOK_WAIT`, `LOCK_AFTER_START`.
     Log: `%LOCALAPPDATA%\HydraParse\startup.log`.
   - Create the task, in PowerShell in the program folder:

         cd "$env:LOCALAPPDATA\Programs\HydraParse"
         powershell -ExecutionPolicy Bypass -File .\Register_HydraParse_Task.ps1

     ("Access is denied" → run the same in PowerShell *as administrator*; the task still runs as you.)
     Test it: `Start-ScheduledTask -TaskName "HydraParse - start at sign-in"`, then read the log.
     Remove it: add `-Remove`.
   - By hand instead (Task Scheduler > Create Task): *General*: your account, **Run only when user is
     logged on**; *Triggers*: **At log on** of your account, delay 30 s; *Actions*: Start a program
     `cmd.exe`, arguments `/c "C:\Users\<you>\AppData\Local\Programs\HydraParse\Start_HydraParse.bat"`;
     *Settings*: **Do not start a new instance**, allow on battery.
   - **The task needs a signed-in desktop.** HydraParse and Outlook are desktop programs: they cannot
     run under "Run whether user is logged on or not" (session 0, no Outlook profile). For unattended
     reboots (Windows Update) turn on **automatic sign-in** for this account — Sysinternals *Autologon*
     (stores the password encrypted) or `netplwiz` — and set `LOCK_AFTER_START=1` in the batch file so
     the screen locks once HydraParse is running. Agree this with IT: automatic sign-in is a security
     trade-off; use a dedicated monitoring account where possible.
   - Power options: no sleep / hibernate on the monitoring PC (*Settings > System > Power*); optionally
     *Windows Update > Advanced options > Active hours* so reboots happen outside working hours.
6. **Upgrade:** close HydraParse, run the newer setup. Projects, databases, lookups, settings and the
   scheduled task are kept (the task points at the program folder, which keeps its path).

Settings (theme, window layout, last project, long-running health) are per Windows user.

## Development PC

The desktop / Start-menu / Startup shortcuts run the source (`.venv\Scripts\pythonw.exe gui.py`), not
the installed exe. `packaging\Start_HydraParse.bat` run from the repo also starts the source copy (it
looks for `HydraParse.exe` next to itself, then `..\gui.py`, then the default install folder). Test it
without starting anything: `set DRYRUN=1` then run the batch file (decisions are written to the log).
Do not run the 2.0 setup on the development PC unless you want the shortcuts back on the installed exe.
