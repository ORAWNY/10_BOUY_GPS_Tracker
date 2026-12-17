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

## Install (on each PC)

- Run `HydraParse-Setup-<version>.exe`. No admin rights needed. It installs to
  `%LOCALAPPDATA%\Programs\HydraParse`, adds Start-menu and desktop shortcuts, asks whether to
  start HydraParse when you sign in (recommended for a monitoring PC) and adds an entry to
  *Settings > Apps* (uninstall). It refuses to overwrite while HydraParse is running.
- The setup is not code-signed: Windows SmartScreen may say "Windows protected your PC" —
  click *More info > Run anyway*.
- To upgrade, run the newer setup. Projects, databases, lookups and settings are never touched.
- Check an install: `"%LOCALAPPDATA%\Programs\HydraParse\HydraParse.exe" --selftest`
  writes `%TEMP%\hydraparse_selftest.txt` (PASS/FAIL per check). It does not open a project.

## Per-PC setup (not in the installer)

- **Classic Outlook desktop** signed in to the monitored mailbox (the parser uses Outlook's
  COM interface; the "new Outlook" app does not provide it).
- Open the project: copy a project bundle made with *Project > Export project bundle…*
  (`.hpproject`), or import parsers from a `.hpparsers` file. Paths to the database, lookup
  files and output folders are re-linked on open; check each parser's folders and press Run once.
- Settings (theme, window layout, last project, long-running health) are per Windows user.
