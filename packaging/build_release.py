r"""
packaging/build_release.py — build HydraParse for other PCs.

    .venv\Scripts\python.exe packaging\build_release.py            # app folder + installer
    .venv\Scripts\python.exe packaging\build_release.py --no-installer

Steps
1. PyInstaller "one folder" build  -> packaging\dist\HydraParse\HydraParse.exe
2. Self-test of the built app        (HydraParse.exe --selftest; no project is opened)
3. Setup .exe                        -> packaging\Output\HydraParse-Setup-<version>.exe
   Inno Setup if ISCC.exe is installed, otherwise Windows' built-in IExpress (nothing to install):
   the app folder is zipped and packed with install.ps1 / uninstall.ps1 (per-user install,
   shortcuts, optional start at sign-in, entry in Settings > Apps).

Only resource\ (icons, splash, styles) is bundled as data. Lookup files, parser settings
and projects are NOT included: they belong to each project (share them with
Project > Export project bundle / Export email parsers).
The version comes from utils\version.py — bump it before a release.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from utils.version import APP_NAME, APP_VERSION, APP_PUBLISHER  # noqa: E402

DIST = HERE / "dist"
WORK = HERE / "build"
OUT = HERE / "Output"


def find_iscc() -> str | None:
    cands = [shutil.which("iscc")]
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if base:
            cands.append(os.path.join(base, "Inno Setup 6", "ISCC.exe"))
    return next((c for c in cands if c and os.path.isfile(c)), None)


def build_app() -> Path:
    import PyInstaller.__main__ as pyi
    sep = os.pathsep
    args = [
        "--noconfirm", "--clean", "--windowed", "--onedir",
        f"--name={APP_NAME}",
        f"--icon={ROOT / 'resource' / 'icons' / 'app_icon.ico'}",
        f"--paths={ROOT}",
        f"--distpath={DIST}", f"--workpath={WORK}", f"--specpath={WORK}",
        f"--add-data={ROOT / 'resource'}{sep}resource",
        # matplotlib Qt backend, Outlook COM, time zones, map projections
        "--hidden-import=matplotlib.backends.backend_qtagg",
        "--collect-submodules=win32com",
        "--collect-data=tzdata",
        "--collect-data=pyproj",
        # not used by the app: keep the build smaller
        "--exclude-module=tkinter", "--exclude-module=PyQt5", "--exclude-module=PySide6",
        "--exclude-module=PySide2", "--exclude-module=IPython", "--exclude-module=pytest",
        str(ROOT / "gui.py"),
    ]
    print("PyInstaller", " ".join(args), flush=True)
    pyi.run(args)
    exe = DIST / APP_NAME / f"{APP_NAME}.exe"
    if not exe.is_file():
        sys.exit(f"Build failed: {exe} not found")
    # start-up helpers for monitoring PCs (Task Scheduler at sign-in), installed next to the program
    for f in ("Start_HydraParse.bat", "Register_HydraParse_Task.ps1"):
        shutil.copy2(HERE / f, DIST / APP_NAME / f)
    return exe


def selftest(exe: Path) -> None:
    print("\nSelf-test of the built app…", flush=True)
    r = subprocess.run([str(exe), "--selftest"], timeout=300)
    report = Path(os.environ.get("TEMP", ".")) / "hydraparse_selftest.txt"
    if report.is_file():
        print(report.read_text(encoding="utf-8"))
    if r.returncode != 0:
        sys.exit("Self-test FAILED (see above): the installer was not built.")


def build_iexpress() -> Path:
    """Setup .exe with Windows' IExpress: payload = app zip + install / uninstall scripts."""
    import json
    iexpress = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "iexpress.exe"
    if not iexpress.is_file():
        sys.exit("IExpress not found (Windows component): cannot build the setup .exe.")
    payload = WORK / "setup_payload"
    shutil.rmtree(payload, ignore_errors=True)
    payload.mkdir(parents=True)
    print("\nZipping the app folder…", flush=True)
    shutil.make_archive(str(payload / "HydraParse"), "zip", root_dir=str(DIST / APP_NAME))
    for f in ("install.ps1", "uninstall.ps1"):
        shutil.copy2(HERE / f, payload / f)
    (payload / "setup_info.json").write_text(json.dumps(
        {"name": APP_NAME, "version": APP_VERSION, "publisher": APP_PUBLISHER}), encoding="utf-8")
    OUT.mkdir(exist_ok=True)
    target = OUT / f"{APP_NAME}-Setup-{APP_VERSION}.exe"
    if target.exists():
        target.unlink()
    files = ["install.ps1", "uninstall.ps1", "HydraParse.zip", "setup_info.json"]
    sed = "\r\n".join([
        "[Version]", "Class=IEXPRESS", "SEDVersion=3",
        "[Options]", "PackagePurpose=InstallApp", "ShowInstallProgramWindow=1", "HideExtractAnimation=0",
        "UseLongFileName=1", "InsideCompressed=0", "CAB_FixedSize=0", "CAB_ResvCodeSigning=0", "RebootMode=N",
        "InstallPrompt=%InstallPrompt%", "DisplayLicense=%DisplayLicense%", "FinishMessage=%FinishMessage%",
        "TargetName=%TargetName%", "FriendlyName=%FriendlyName%", "AppLaunched=%AppLaunched%",
        "PostInstallCmd=%PostInstallCmd%", "AdminQuietInstCmd=%AdminQuietInstCmd%",
        "UserQuietInstCmd=%UserQuietInstCmd%", "SourceFiles=SourceFiles",
        "[Strings]", "InstallPrompt=", "DisplayLicense=", "FinishMessage=",
        f"TargetName={target}", f"FriendlyName={APP_NAME} {APP_VERSION} setup",
        "AppLaunched=powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File install.ps1",
        "PostInstallCmd=<None>", "AdminQuietInstCmd=", "UserQuietInstCmd=",
        *[f'FILE{i}="{f}"' for i, f in enumerate(files)],
        "[SourceFiles]", f"SourceFiles0={payload}\\",
        "[SourceFiles0]", *[f"%FILE{i}%=" for i in range(len(files))], ""])
    sed_path = WORK / "hydraparse_setup.sed"
    sed_path.write_text(sed, encoding="ascii")
    print(f"IExpress: {sed_path}", flush=True)
    subprocess.run([str(iexpress), "/N", "/Q", str(sed_path)], check=False)
    if not target.is_file():
        sys.exit("IExpress did not produce the setup .exe")
    print(f"\nSetup: {target}  ({target.stat().st_size / 1e6:.0f} MB)")
    return target


def build_installer() -> None:
    iscc = find_iscc()
    if not iscc:
        build_iexpress()
        return
    OUT.mkdir(exist_ok=True)
    cmd = [iscc, f"/DAppVersion={APP_VERSION}", f"/DAppName={APP_NAME}", f"/DAppPublisher={APP_PUBLISHER}",
           f"/DSourceDir={DIST / APP_NAME}", f"/DOutputDir={OUT}", f"/DIconFile={ROOT / 'resource' / 'icons' / 'app_icon.ico'}",
           str(HERE / "HydraParse.iss")]
    print("\n" + " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)
    print(f"\nInstaller: {OUT / f'{APP_NAME}-Setup-{APP_VERSION}.exe'}")


if __name__ == "__main__":
    exe = build_app()
    selftest(exe)
    size = sum(f.stat().st_size for f in (DIST / APP_NAME).rglob("*") if f.is_file())
    print(f"App folder: {DIST / APP_NAME}  ({size / 1e6:.0f} MB)")
    if "--no-installer" not in sys.argv:
        build_installer()
