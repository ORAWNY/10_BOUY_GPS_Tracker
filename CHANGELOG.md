# Changelog

All notable changes to BuoyTools are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
Version scheme: `MAJOR.MINOR` — MINOR increments for new features and significant fixes; MAJOR increments for breaking changes to the project database format or alert state schema.

---

## [2.0.0] — 2026-12-17

Major release: groups, availability, sharing, TXT export monitoring, long-running robustness and an
installer (details below, dated entries 2026-12-11 to 2026-12-16), plus a code tidy-up. The parser state DB
gains a `seen` column (old state DBs are migrated automatically on first run).

### Fixed (2026-12-17) — Parser queue piling up during a long run
- One queue entry per parser: while a parser is running or waiting, its timer ticks (and Run now) are
  skipped and logged ("Still running or waiting from before; this run is skipped.") instead of queueing
  another copy. Before, a 45-minute run let a 3-minute parser queue up ~15 times behind it. The queue now
  holds the parser itself, not its list position (safe if a parser is removed while others wait).
- "Reload all emails" (one-shot) is saved as off the moment the reset happens (`run_parser(...,
  on_state_reset=)`), not when the long reload finishes: closing the app mid-reload no longer makes the
  next start do the whole reload again.
- Test: `dev_tools/test_parser_queue.py`.

### Changed (2026-12-17) — Production parsers first; parser status kept on the cards
- **Production parsers (TXT / CSV exports) always go first.** They are queued ahead of monitoring
  (database) parsers, and a running monitoring parser gives way **between folders** when a production
  parser is waiting: it stops after the folder it is on (finished folders keep their checkpoints), the
  production parser runs, then the monitoring run carries on from the next folder. Never inside a folder
  (it is read newest-first; stopping half-way would leave a gap). `run_parser(should_yield=, start_folder=)`.
- **Parser cards show the real status** from the manager: waiting (amber), running · N min (start time on
  hover), ✓ ok / ✕ error (last run time and duration on hover). Before, the status was read from log
  lines and reset to "idle" whenever the cards were rebuilt (e.g. after Configure → OK), so a long run
  looked idle.
- Test: `dev_tools/test_parser_priority.py`.

### Added (2026-12-17) — Unattended start on monitoring PCs
- `Start_HydraParse.bat` (installed next to HydraParse.exe): waits after sign-in, starts classic Outlook
  minimised if needed, then HydraParse (optional fixed project), never a second copy; log in
  `%LOCALAPPDATA%\HydraParse\startup.log`; `DRYRUN=1` to test. Finds the program next to itself, the
  source repo (development PC) or the default install folder.
- `Register_HydraParse_Task.ps1`: creates the Task Scheduler entry (at sign-in, interactive, one instance).
- The installer's "start at sign-in" shortcut now runs the batch file (Outlook first, no duplicates).
- `packaging/README.md`: step-by-step setup of a monitoring PC (Outlook, install, project bundle,
  Task Scheduler, automatic sign-in for unattended reboots, upgrades).

### Fixed (2026-12-17) — Availability ignores stray early readings
- A tiny cluster of readings at the very start that is cut off from the rest by 30+ days (at most 1 % of the
  readings, minimum 3) is no longer counted as the start of the deployment (`availability.deployment_start`).
  Example: SEAI_L8 had one old RockBLOCK email from 17 Jul 2026, four months before the deployment began
  (19 Nov), so "since start" availability counted four empty months: 15 % -> 84 %. Applies to the Summary
  column, group pages, the project availability chart and the daily chart; the tooltip says how many early
  readings were ignored. Outages later in the data, and larger earlier blocks, still count.
- Test: `dev_tools/test_availability_stray.py [<db copy> [<old availability.py>]]`.

### Changed (2026-12-17) — Simpler parsers panel, short project names, visible panel edges
- **Email / Webhook Parsers panel:** header = Run All + a ⚙ menu (Add parser…, Export parsers…, Import
  parsers…, Remove parser ▸ with confirmation). One compact row per parser: name, status, "Auto · N min",
  ▶ Run now and ⚙ Configure. Source / output details, the name box and "Refresh tabs after run" moved into
  the parser's Configure dialog ("Refresh the project pages after each run").
- Renaming a parser in Configure now moves its state DB (checkpoint + processed ids, also -wal/-shm) using
  the same path rule as the parser (`state_db_path`), so it does not re-read old emails. Before, a rename in
  Configure left the state DB behind, and the old Rename button looked in the wrong folder for projects
  whose state DB is in the project folder.
- **Summary → Project column** shows the buoy's parent folder + its own folder (`Ecowende_L8`, `SEAI_L8`)
  instead of the full table name (full name in the tooltip; names that would clash stay in full).
  `project_context.short_names()`.
- **Themes:** docked panels (Projects, Database Selector, Email Parsers, Log) get an outline and title bar,
  and the resize handles between panels are visible and turn the button colour on hover (dark.qss /
  light.qss). The ⚙ buttons are drawn in the theme text colour (the ⚙ emoji was grey on Windows).
- Test: `dev_tools/test_parser_panel.py <scratch> [<db copy> <project file>]`.

### Changed (2026-12-17) — Each parser has its own auto-run interval
- Parser **Configure** dialog: "Auto-run: ☑ Run automatically every [N] min" (1–1440 min) per parser
  (`EmailParserConfig.auto_run_interval_min`). Each parser's timer runs on its own interval.
- Removed the panel-wide "Auto-run every" interval from the Email / Webhook Parsers panel; the card's
  "Auto · N min" tick box still switches that parser's schedule on/off.
- Projects saved before 2.0 (one `global_interval_min` for all parsers) are migrated on open: every parser
  gets the old interval, so nothing changes until you edit it. The project file no longer stores the global value.
- Test: `dev_tools/test_parser_schedule.py [<project file>]` (never runs a parser).

### Added (2026-12-17) — Daily availability chart on the production pages
- Production summary and each production group page (TXT exports): click an export type's
  **Availability** cell, or select it and press **Daily availability…**, for the same daily chart as the
  monitoring Summary (bars per day, 85 / 75 % lines, mean ± 1σ, 7 d … All, table, CSV, Expected
  interval…). It reads that export type's whole kept history (export log: 400 days) and uses the same
  expected interval as the table (set per type, else auto-detected); the chart counts files.
- `AvailabilityViewDialog(unit=, now=callable)`: "one file every …", and "now" follows file data times
  that run ahead of this PC's clock. Default CSV file name made file-safe.
- Test: `dev_tools/test_export_availability.py <scratch> [<project file>]`.

### Added (2026-12-17) — Daily availability chart
- Clicking a project's **Availability** cell on the Summary page opens a daily-availability chart
  (`utils/availability_view.py`): one bar per calendar day coloured green ≥ 85 % / amber ≥ 75 % / red, the
  85 % and 75 % lines, the mean with a ±1σ band (day-to-day variation), range 7 d / 14 d / 30 d / 90 d / All.
  Header shows mean, σ, worst day and days ≥ 85 % (complete days; today is drawn hatched as a partial day).
  Table per day (received / expected / % / status), CSV export, and "⚙ Expected interval…" (the old click
  action) on the chart. Y axis zooms to the data so small variations are visible.
- `availability.daily_detail()` (received, expected, pct per day); `daily()` now uses it with a binary search
  on the sorted timestamps (same results, verified against the old implementation).
- Test: `dev_tools/test_availability_view.py <scratch> [<db copy>]`.

### Fixed (2026-12-17)
- Battery voltage and "Since last" charts (Summary page pop-ups) now scale the time axis to the selected
  range (6 h / 12 h / … / All); before, a smaller range kept the previous wider axis. Changing the range
  redraws at once (no Refresh needed).
- The alerts flag dump no longer prints to the console on every refresh (`quiet_refresh_logs`).

### Removed (2026-12-17) — code tidy-up (no behaviour change)
- Unused modules: `utils/chart_builder.py` (replaced by `chart_board.py`), `utils/db_schema_overrides.py`,
  `utils/charts/Wind_Wave_Compass.py` (stand-alone demo), old build scripts `scripts/build/`
  (replaced by `packaging/build_release.py`).
- About 900 lines of functions nothing called (old email-parser dialog hook, Summary stale helpers,
  chart helpers, Host protocol stubs, …) and about 60 unused imports in 25 files.
- Fixed two undefined type names (`List` in the email parser dialog, `Widget` in the gauge chart).
- Verified with the dev_tools suite on a copy of the 09_Hydraparse project: 13/13 pass, outputs identical
  to before the tidy-up.


### Changed (2026-12-16) — Long-running robustness (months / years unattended)
- **Memory window:** project pages keep only the last 90 days in memory (Settings > Long-running health,
  0 = all). Availability "since start" and "Start date" still use the full history (one timestamp column,
  cached). Choosing an older start date loads the older rows on demand. Tables with no ISO time column or
  no recent rows load in full as before. `Create_tabs`: `memory_days`, `_window_column`, `TableTab.load_data`,
  `_history_times`, `refresh_incremental`, `_trim_window`, `_extend_window_to`.
- **Incremental refresh:** after a parser run only new rows are added (full windowed reload every 6 h).
  Alerts tables are rebuilt only when the alert definitions change (`AlertsTab._specs_signature`); before,
  every refresh re-evaluated every alert, also those not due. Refresh cycle on the 09_Hydraparse copy:
  12-18 s -> ~2.5 s; memory ~1.25 GB -> ~1.1 GB; widgets flat.
- **Parser bookkeeping pruned:** export keys and processed-email ids get a `seen` date (old state DBs are
  migrated) and are deleted after 120 days, export-log rows after 400 days, at most once a day
  (`_prune_state_db`). They are loaded into memory on every run and grew for ever.
- **Memory safety net:** every 5 min; above the limit (default 3000 MB) the app saves the project and restarts
  once no parser is running; never twice within 6 h for this reason (logs a warning instead).
- **Nightly tidy-up:** 02:00-05:00, once a day, no parser running: ANALYZE, PRAGMA optimize and a WAL
  checkpoint on a worker thread.
- A table that cannot be read no longer opens a blocking error dialog (logged instead).
- Test: `dev_tools/test_long_run.py <db copy> <scratch>` (all pass).

### Changed (2026-12-16) — Setup without Inno Setup
- `packaging/build_release.py` builds `HydraParse-Setup-<version>.exe` with Windows' built-in IExpress when
  Inno Setup is not installed: app zip + `packaging/install.ps1` (per-user install, shortcuts, optional
  start at sign-in, Settings > Apps entry, refuses while HydraParse runs) + `packaging/uninstall.ps1`.

### Added / fixed (2026-12-16) — Charts, map, dark + light readability, long-run check
- Group page charts (battery, availability, compare) scroll: with many projects the chart grows taller
  instead of squashing (`ChartPanel.set_content_height`), and every chart has "⛶ Full size" (maximised
  window, close to return). Group page period controls moved to their own row (buttons were cut off).
- Monitoring Summary: "Group locations" map above the table (`utils/groups_map.py`): one marker per group at
  the median of its projects' latest GPS fixes (`location_view.last_fix`, re-read every 5 min), colour =
  worst of availability / since-last, hover for details, click to open the group, "Whole world" toggle.
  Land = Natural Earth 1:50m outlines as vector shapes (`resource/maps/world_land_50m.json`, public domain,
  offline), so it is sharp at any zoom; markers close together share one label.
- Light theme: outline buttons (Email Parsers Add / Export / Import / Rename / Configure, dashboard menu /
  refresh / full-size) were white on white. They now carry `ghost=true` and both QSS files give them a
  readable text colour. Alerts list (project alerts window) follows the theme instead of fixed white.
  Checked: 29 screens + dialogs captured in both themes on a project copy.
- Long-run check (60 refresh cycles on a copy of the 09_Hydraparse project): no widget leak (5,519 widgets
  throughout), memory levels off at ~1.25-1.29 GB after warm-up. A refresh cycle takes 12-18 s on the GUI
  thread (full table reloads) and grows with the data: see "Possible next improvements" in CLAUDE.md.

### Changed (2026-12-16) — Availability traffic light
- Availability levels everywhere: green >= 85 %, amber >= 75 %, red below (`availability.GREEN_MIN_PCT` /
  `AMBER_MIN_PCT`; was 90 / 70). Shown as filled cells (Summary column via `AvailabilityDelegate`, group page
  member table, TXT exports table) and filled pills on the project page instead of coloured text only.

### Changed (2026-12-16) — Projects list: Monitoring / Production sections
- The Projects list now has two sections. **MONITORING**: Summary, then one entry per folder group
  (SEAI, Ecowende, …) for the database projects. **PRODUCTION** (only when a parser writes TXT files):
  Summary of all TXT exports, then one entry per folder group that has TXT exports. A group that is both
  stored in the database and exported as TXT appears in both sections.
- The per-project entries and "All projects" are gone from the list. A project's own page (alerts, charts,
  data) opens by double-clicking it on its group page; it shows as "↳ L1" under the group until another
  entry is chosen (click the group to go back).
- Production entries use the same flag icons, coloured by status over the last 24 h: red = no file for
  more than 3 expected intervals, a silent email folder or availability < 70 %; amber = late or < 90 %;
  grey = no issues (tooltip lists the issues). The section is rebuilt when a parser starts or stops
  writing TXT files for a group. List stripes removed (unreadable in the dark theme with section headers).
- `Create_tabs.ProjectsView`: list entries map to pages by (kind, name) instead of row = page index
  (`_item_pages`, `show_widget`, `select_table`, `current_table_name` from the current page);
  `export_monitor`: `ExportMonitorPage(group=…)`, `production_groups`, `health_by_group` (cached 60 s).
- `dev_tools/test_groups_gui.py` updated for the new list (sections, production pages + flags, open a
  project from its group page and back). Passes on a copy of the 09_Hydraparse project.

### Added (2026-12-16) — TXT exports monitor
- New "⇪ TXT exports" page in the Projects list (shown when a parser writes TXT files): one row per
  parser / email folder / export type (file-name prefix, e.g. SBC1 -> MA and MW) with last data time,
  last export + age, files in the period, expected interval (auto-detected, or set per type), availability %,
  export delay (email received -> file written), empty emails and FTP failures. Email folders that wrote
  nothing in the period are listed in red. Below: availability chart (hourly / daily) and the recent files
  of the selected type. Refreshes every minute while shown. `utils/export_monitor.py`.
- The parser now logs every TXT file it writes in its state DB (`export_log`: folder, type, data time from
  the line, write time, lines, empty email, FTP ok/failed). Files written before this version are read from
  the output folder (type and time from the file name; folder from the log, or the folder named like the type).
  `email_parser_core`: `export_log` table, `split_output_name`, `resolve_state_dir` / `state_db_path` (the
  run and the monitor use the same state DB rules).
- Test: `dev_tools/test_export_monitor.py <scratch> [--shots]` (offline, fake emails + fake FTP): all pass.

### Added (2026-12-16) — Installer for other PCs
- `packaging/build_release.py`: PyInstaller one-folder build (428 MB, was 869 MB; only `resource/` is bundled,
  no lookup files or settings), self-test of the built app, then the Inno Setup installer
  `packaging/Output/HydraParse-Setup-<version>.exe` (per-user install, no admin, upgrade in place,
  optional start at sign-in). `packaging/HydraParse.iss`, `packaging/README.md`.
- `HydraParse.exe --selftest` checks an install (assets, data modules, Outlook COM, maps, time zones, pages)
  without opening a project; writes `%TEMP%\hydraparse_selftest.txt`.
- `utils/version.py` (1.2.0) is used for the window title and the installer.
- `.gitignore`: Claude Code files (`.claude/`, `CLAUDE.md`, `.mcp.json`) and installer output excluded;
  `scripts/build/` no longer hidden by the `build/` rule.

### Added (2026-12-15) — Folder groups, data availability, sharing between computers

- **Folder groups** (`utils/project_context.py`, `utils/group_page.py`): the Projects list now shows *All projects* and one group per Outlook parent folder (Inbox › Logger Data › **SEAI** › L1 → group SEAI), each followed by its projects. A group page has a members table (last data, since last, availability for the period and since start, expected interval, latest battery voltages, latest position) and auto-built charts: **battery voltages** of every project on one axis (or a panel per project), **data availability** (% per project + daily heat-strip), **positions** (tracks + latest fix) and **Compare** (tick any numeric column from any project, any group). Period: 24 h / 7 d / 30 d / 90 d / since parsing began / custom. Data is read only when the page is shown. **Groups…** (Projects list) moves a project to another group; saved in the project file (`groups`).
- **Export data…** on a group page: one combined CSV (row per reading with group/project columns), a time-aligned CSV (averaged to a common interval), one CSV per project, or an Excel workbook when `openpyxl` is installed (it is not in the .venv yet).
- **Data availability %** = readings received / expected, from the first reading ("since parsing began") or the chosen start to now or the chosen end (`utils/availability.py`). Expected interval auto-detected (median gap snapped to 1/2/5/10/15/20/30 min, 1–24 h) or set per project by clicking the Summary page's new **📶 Availability** cell (saved in the project file, `availability`). Re-sends within half an interval count once. Shown on the Summary page (new **Availability** and **Group** columns, added once to existing projects), on each group page, and on the project page: overview *Data availability (since start)* and an *Availability* label in the Charts filters that follows the date/time sliders. New chart type **Availability** (daily or weekly bars, follows the sliders).
- **Auto-build charts**: an empty *Project overview* gets battery voltages (XY), data availability and position (GIS) charts — per project (button on the overview) or for a whole group (group page).
- **Share set-ups between computers** (`utils/project_bundle.py`, `utils/sharing_dialogs.py`, Project menu + ⇪/⇩ buttons on the Email Parsers dock):
  - *Export / Import email parsers* → `.hpparsers` file with the parsers and their lookup JSON (header mapping). Import copies the lookups into `<project>/lookups` (never overwrites a different file), points DB parsers at the open project's DB, makes names unique and leaves auto-run off unless ticked.
  - *Export / Import project bundle* → `.hpproject` file: project file (charts, summary, groups, availability, alerts, time settings, parsers), a consistent snapshot of the DB (SQLite backup API, waits at most 15 s for a writer), lookups, alert state and the parsers' checkpoint DBs. Paths are stored as `{PROJECT}/…` and resolved on import into an empty folder. Passwords are left out unless ticked.
  - Opening a project copied by hand: a missing lookup/CSV-config file is looked up by name in the project folder (and `lookups/`), a missing DB path with the project DB's name is pointed at the project DB (logged; only missing paths change).
- Tests: `dev_tools/test_groups_bundle.py` (groups + both file types, offline on copies) and `dev_tools/test_groups_gui.py` (headless; group pages, exports, summary, auto-build, save/reopen; redirects QSettings so the user's *last project* is not changed).

### Changed (2026-12-15) — New parser / new sender setup
- Configure headers: **Save is enabled for a new sender** as soon as an email is shown, even when every header name is kept as it arrives (it used to stay greyed out until a name was edited).
- Configure headers: **changing Folder now switches Sender** to that folder's sender (first unmapped one), instead of keeping the previous folder's sender.
- A **new parser starts on the lookup file the other parsers use** (one JSON holds every sender). If a parser has no lookup file, Save offers that shared file or "New file…" instead of going straight to a Save-as box.
- Section 4 Output no longer edits the file name pattern or "One file for"; it shows the resulting name with a "Change in Configure headers…" button (values still saved with the parser).
- **File name per folder**: in Configure headers the File name / One file for apply to the selected Folder, so one parser can write e.g. `(prefix)(transmit_ts12)` for Ecowende L1 and `(M2)(payload_datetime)` for SBC1. Stored in the parser as `folder_outputs` (folders without one use the parser default); the run and the preview use the same rule (`email_parser_core.folder_output`). Section 4 lists the name for each folder.
- Configure headers **Save also saves output / file-name changes** (Save turns on when only the file name changed) and, for an existing parser, stores the parser and the project file straight away. Adding or editing a parser now saves the project file too (it used to wait for a manual project save).
- Test: `dev_tools/test_new_sender_save.py <scratch>`.

### Changed (2026-12-15) — Email Parsers panel + window layout
- **Interval display fixed**: the "Auto-run every" box now shows the project's interval (it was built before the project loaded and stayed at 15 min while the timers used the saved value). Changing it saves the project; typing no longer restarts the timers per digit.
- Each parser card shows its interval ("Auto · 5 min" in the header, "Auto-run: every 5 min" in the body); ticking Auto saves the project.
- Panel controls no longer cut off: no fixed button heights, header in three rows (title + Run All/Add, interval, Export/Import), long names and output paths shortened with "…" (full text in the tooltip), no sideways scrolling; the panel never gets narrower than its controls.
- **Panels scale with the window**: Email Parsers keeps ~27% of the width, the Log ~20% of the height, and the Projects / Database panels take the rest. Dragging a divider sets a new share (remembered in settings).

### Fixed
- **Summary "Since last" blank for a project whose parser maps a `TimeStamp` header** (e.g. SEAI_L1). The time column was chosen as `timestamp` before `received_time`, case-insensitively, so the logger's own compact `YYMMDDhhmm` field (unparseable, and on SEAI_L1 a wrong clock) was used. The summary page, stale/missing-data/distance alerts, alerts panel and project tabs now prefer `received_time` (email arrival) and fall back to timestamp/datetime/time/date only when it is absent.

- **Parser slower after a reload / long lookback**: emails already in the database were never marked as read, so every run re-read their bodies for the whole lookback window (24 h = every folder's last day, on every 3-min run). They are now marked, and later runs skip them.
- **'Reload all emails' ran again after reopening the project**: the one-shot option was switched off in memory but the project file kept it on. The project is now saved after that run.
- **Location window showed old positions as 'Latest' when the GPS had no fix** (OceanWinds B3 L8: -9999 since 12 Dec 16:07). It now says *No GPS fix since …* and lists the newer readings as NO FIX above the last good fixes.
- **New database only got the newest emails** (found on the 09_Hydraparse project, 14 Dec): the parser's checkpoints are stored per parser, not per database, so pointing a parser at a new `.db` carried the old checkpoint over and most tables got 1–2 rows. The state now records which database / output folder each folder's checkpoint belongs to; a new output back-fills that folder (from **From**, else the whole folder). Rows already in the database are never duplicated (`_dedupe_index`).
- **Rows lost after a header change ('duplicate column name: COL5')**: SQLite column names are case-insensitive, but the parser compared them case-sensitively, so renaming `COL5`→`col5` failed every write for that buoy (SEAI L3/L9, Magnora L9 on 14 Dec: ~600 emails). Column matching is now case-insensitive, so a case-only rename reuses the column.
- **Failed writes no longer advance the checkpoint**: an email that fails to write holds the checkpoint at its time, so it is retried next run instead of being skipped for good.
- **'Reset state before the next run' reset on every run** until unticked. It is now one-shot (unticks itself) and reads *Reload all emails on the next run*.
- **Location pill showed an old position as current**: when the newest reading has no position the pill now says amber **No fix 2d** (buoy sends -9999: check the GPS) or **No position 2d** (columns empty: check the header mapping), with the last good fix in the tooltip.

### Changed

- **Configure headers names every sender by its folder**: `SEAI_L1_logger@…` (the folder the email is in and its parent), in the sender list, the folder list and *Start from a similar sender*.

### Fixed (earlier)

- **UI freezing for ~30 s after every parser run**: after each auto-update (every 3 min) every project tab reloaded its data and tried to parse *every* column as a date to pick the time column (~1.5–4 s per table, on the UI thread). The preferred time column (`received_time`, `timestamp`, …) is now used directly when it parses for most rows. Measured on the monitoring DB (22 tables, 110k rows): refresh after a parser run 29.2 s → 1.2 s; opening the project 44 s → 9.4 s.
- **Parser de-duplication table shown as a project**: `_dedupe_index` (the parser's internal table, ~100k rows) appeared as a row on the Summary dashboard and as a project tab. Internal tables are now hidden everywhere (`utils.constants.INTERNAL_TABLES`).

### Added (2026-12-14) — Summary page Location column + watch circles

- **📍 Location column** (enable via Columns…): one traffic-light pill per buoy. Lat/lon columns are found from the header names the parser's lookup produced (`utils.constants.find_latlon_columns`: Lat/Latitude/GPS_Lat/Lon/Long/Lng/Longitude/X/Y, any case). Pill = distance of the latest valid fix from the watch-circle centre (green/amber/red), or the latest position (grey) when no circle is set, or "No GPS fix".
- **Click → map** (`utils/location_view.py`): last 50 positions (adjustable), readings table with distance/status, and the watch circle set by the user (centre from latest / average / typed, amber + red radius, alert on/off, recipients). Saved as the table's existing Distance alert (reused, not duplicated), so the alert engine evaluates and e-mails it; first-day/week/month centres are shown and can be fixed.
- **Coordinates**: `geo_utils.clean_latlon` reads NMEA ddmm.mmmm (Ecowende L1/L2/DP: 5246.1195 -> 52.7687) and N/S/E/W text; -9999/0 skipped. The Distance alert uses it too (NMEA tables previously had no valid positions).
- **GIS viewer**: rings stay in view and are drawn with equal ground scale (circles were ovals away from the equator); optional fixed centre.

### Changed (2026-12-14) — Configure Email/Webhook Parser dialog + header mapping

- **Configure dialog reorganised**: every setting is visible in numbered sections (Parser, Source, Header mapping, Output, Timestamps, FTP, Scan range). The empty "Advanced" section is gone; "Re-check before checkpoint (h)" (`lookback_hours`) is now editable. Plain-language labels, tooltips, live example file name, an "Insert token" menu, and OK checks required fields before closing. Settings the dialog does not show (IMAP, state folder) are now kept when editing a parser.
- **New "Configure headers…" window** (`header_mapping_dialog.py`): pick a sender ("Find senders" lists who sent the newest emails, read-only), see the latest email(s) from it, name each incoming value next to its real value (#S by position, #D by label), choose the outgoing format, file name and headers (TXT: build of the #D line; CSV/DB: which headers and in what order), and see the exact file name + content the parser would write. Warnings for unnamed values, empty file-name tokens, empty XYZ/TAG, bad timestamps. New senders can be mapped from the latest email or a pasted sample, or copied from another sender.
- **Configure headers simplified (v2)**: pick 1 Folder (only this parser's folders, shown with their two parent folders; locked when there is one) then 2 Sender (only senders found in that folder, with mapped / not-mapped status). One table now does both jobs: value from the latest email, header name, and a Write tick for the output. #D line fields are one compact row (pick a header or type fixed text). Removed: separate Incoming/Outgoing tabs, Find senders / Load latest buttons (automatic), Change lookup, Save as, ordering buttons, the separate #D-label column. Colour cues: blue = editable name, amber = not named yet, green/amber status pills; Save only enabled when something changed.
- **Dark theme**: both parser dialogs now follow the app theme (`ui_theme.py`); the first version hard-coded light panels that were unreadable in dark mode.
- **Lookup JSON is still the source of truth**: "Save" writes only that sender's entry (`lookup_store.py`), keeps other senders/_meta, writes `<file>.bak` first. The parser re-reads the file every run.
- **Parser**: optional per-sender `output_columns` (CSV/DB headers and order) and `formats.D.timestamp_field`; absent = unchanged behaviour. File-name / empty-email timestamp / payload decoding moved into shared helpers used by both the run loop and the new `preview_message_output()`. Verified on 51 real emails (L9 + SBC1): preview identical to what `run_parser` wrote for TXT, CSV and DB.

### Added (2026-12-14, NOT YET TESTED AGAINST A WORKING OUTLOOK)

- **Outlook connection lifetime** (`email_parser_outlook.py`, `run_parser`): each run now initialises COM on the worker thread and releases every Outlook object at the end (`outlook_com_session()`); emails already processed are skipped before their body is read. Aimed at "Outlook has exhausted all shared resources".
- **No more Outlook-per-run**: if Outlook is closed the parser starts it once as a normal process and attaches to it, instead of COM starting a hidden Outlook that exits after each run. Each Outlook start writes a trace file to `%TEMP%\Outlook Logging`; one PC logged 288 files/day (one per 5-min run, ~15 MB each, ~4 GB/day) in April 2026.
- **Outlook Logging housekeeping**: hourly, `.etl` files older than 2 days in `%TEMP%\Outlook Logging` are deleted (in-use files skipped).
- **Auto-delete local exports**: new per-parser setting "Auto-delete local files older than N days" (`local_retention_days`, default 0 = keep). Deletes top-level `.txt/.csv/.vrf` in the output folder, at most hourly; never when the output folder is a BDC/CSV source folder.
- Outlook restart guard now quits Outlook gracefully before `taskkill`, and also triggers on the "shared resources" / MAPI_E_NOT_ENOUGH_RESOURCES errors.

### Changed

- **Summary dashboard — Battery column click opens the battery chart**: clicking a voltage pill now opens the chart for that sensor (the Threshold viewer: voltage over time with the red/amber lines, 7-day range by default, "Edit thresholds" and export still available) instead of the table's alert-management dialog. With several pills in one cell, the clicked pill is the one charted. The alert dialog still opens from the Alerts column, and from Battery only if the table has no battery alert to chart.
- `parse_series_to_local_naive()` parses ISO timestamps (`YYYY-MM-DD HH:MM:SS`, as written by the parser) in one vectorised call and only falls back to the slower per-value parse for non-ISO values. ISO dates can no longer be read day-first.
- Alerts state store: `os.makedirs` and `PRAGMA journal_mode=WAL` now run once per process instead of on every connection.

### Note — "data is ~2 months old"

- The dashboard times match the database, and the database matches Outlook: on 2026-12-11 the newest item in the `metocean configuration` mailbox (Inbox and every logger folder) was received 2026-10-15 09:08. New emails are not reaching that mailbox in Outlook, so no code change here can show newer data.

---

## [1.2] — 2026-03-12

### Added

- **Alert email chart — threshold type**: Threshold alert emails now include a PNG chart showing the monitored column's value over the last 12 hours with the configured RED and AMBER threshold lines overlaid. Previously, all alert email attachments used the stale-data gap timeline regardless of alert type.
- **Alert tooltip — latest observed value**: Hovering over an alert badge (S/T/M/D) in the Summary dashboard now shows the alert name and the last observed sensor value alongside the status level (e.g., `Water Temp Alert: ON (amber) — Latest: 23.4`). Requires at least one completed evaluation cycle.
- **`alert_chart_colors()` helper** (`utils/charts/base.py`): Centralised dark/light colour palette for alert viewer charts. Both the threshold and stale viewers now use this shared helper to ensure consistent theming.
- **`read_last_observed()`** (`utils/alerts/store.py`): New function to retrieve the last persisted observed sensor value from the alert state database, used by the summary page tooltip enrichment.

### Fixed

- **Battery column N/A false positive**: The Summary dashboard Battery column was showing "No reading for this sensor" even when a valid voltage reading existed in the database. Root cause: the lookup query retrieved the most recent row by timestamp, which could have a NULL value for the battery column if the latest transmission did not include that sensor. The query now uses `WHERE column IS NOT NULL` to find the most recent non-null reading.
- **Alert list table white background in dark mode**: The Alerts and Alert History tables in the Alerts tab displayed white cell backgrounds when the dark theme was active. Root cause: Qt's QSS sets the table widget background but not individual item cell backgrounds, which default to the system palette (white on Windows). Fixed by programmatically setting `QPalette::Base`, `AlternateBase`, and `Text` on both tables at initialisation. The coloured Status column cells (red/amber/green) are unaffected as explicit `setBackground()` calls take precedence over the palette.
- **Threshold viewer chart light background in dark mode**: The threshold alert inspector dialog rendered its matplotlib chart with a hardcoded white background, figure patch, axis background, spine colours, grid lines, tick labels, axis labels, title, legend background, and status band colours regardless of the active theme. All colours are now sourced from `alert_chart_colors()`.
- **Stale viewer chart light background in dark mode**: Same issue and same fix as the threshold viewer.

### Changed

- `_load_alerts_status()` in `summary_page.py` now returns a 5-tuple `(kind_char, level, enabled, spec_name, observed_str)` instead of a 3-tuple, enabling richer tooltip display. The `AlertsDelegate` paint method updated to use `*_` unpacking for forward compatibility.
- Battery N/A reason text updated from `"Latest transmission had no reading for this sensor"` to `"No readings found for this sensor"` to reflect the updated query semantics (no non-null reading has ever been stored, rather than the most recent row being null).

---

## [1.1] — 2025-11-18

### Added

- **Threshold alert viewer** (`_ThresholdViewer`): Dedicated chart dialog for inspecting threshold alert history. Shows the monitored column plotted against time with coloured GREEN/AMBER/RED background bands, threshold lines, time-weighted status percentages, and a scrollable data table. Accessible via the "View selected" button in the Alerts tab.
- **Stale alert viewer** (`StaleViewDialog`): Equivalent viewer for stale data alerts. Plots transmission gap (minutes) against time with status-coloured line segments and threshold bands.
- **Distance alert** type: Monitors GPS drift from a configured deployment point using geodetic distance (pyproj WGS84). Supports manual deployment coordinates or automatic detection from the first day, week, or month of data. Includes GIS map preview with radius rings.
- **Missing data alert** type: Detects systematic absence of expected data columns across recent transmissions.
- **Alert history log**: Persistent per-table audit log stored in the state database. All status transitions, flag events, email sends, and email skips are recorded with UTC timestamp, observed value, threshold, and notes. Displayed in the history table at the bottom of the Alerts tab.
- **Alert CSV export**: Generate a CSV report from the alert history log via the toolbar "Generate report" button.
- **Alert copy / paste**: Alert configurations can be copied and pasted between tables using the toolbar clipboard buttons.
- **Multi-table stale monitoring**: Stale alerts can monitor multiple tables simultaneously using the `Also monitor` field. Status is RED only when all monitored tables are RED (best-of-all-sources logic).
- **Battery auto-registration**: Any column whose name matches the battery/voltage pattern (e.g., `BattA`, `Voltage`, `bat_1`) is automatically registered as a threshold alert with sensible 12 V defaults (RED ≤ 11.0 V, AMBER ≤ 11.8 V) if not already configured.
- **Dark / light theme**: Full QSS-based application theming switchable from Settings → Appearance without restarting.
- **Drag-and-drop chart board**: Chart cards can be reordered by dragging. Hover overlays expose configure, clone, remove, and move controls per card.
- **Wind rose chart** type.
- **GIS chart** type with Cartopy-based rendering.
- **Gauge chart** type.

### Changed

- Alert state migrated from JSON files to SQLite (`.alerts` side-car database) for reliability and concurrent read access.
- Alert evaluation now runs on a background timer (configurable interval, default 15 minutes) rather than on-demand only.
- Email cooldown tracked per alert key to prevent notification storms after extended outages.

### Fixed

- Timezone-naive datetime comparisons causing incorrect staleness calculations when the host system clock was UTC-offset.
- Memory leak in chart cards when switching projects: canvas and figure objects now explicitly closed on removal.

---

## [1.0] — 2025-06-04

### Initial Release

- **Project management**: create and open SQLite project databases; multiple projects supported via File menu.
- **Data grid**: tabular view of all records in each database table with column sorting and filtering.
- **XY chart**: time-series line chart with dual Y-axis support, multiple series, configurable colours and line styles.
- **Pie chart**: category breakdown visualisation.
- **Stale data alert**: basic configurable AMBER/RED threshold on time since last transmission, with Outlook email notification.
- **Threshold alert**: basic R/A/G value threshold on any numeric column.
- **Email parser**: ingestion of incoming buoy transmission emails into the database.
- **Webhook API**: HTTP endpoint for direct data push from buoys with JWT authentication.
- **Summary dashboard**: overview table showing all database tables with record counts and time since last data.
- **Settings dialog**: timezone selection, Outlook account name, sample limit.
- **Watchdog runner**: script to restart the application process if it exits unexpectedly.
