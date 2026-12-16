#!/usr/bin/env python3
"""Create or remove Windows Start Menu and Desktop shortcuts for MiBuds Windows."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
APP_NAME = "MiBuds Windows"
ICON_PATH = ROOT_DIR / "assets" / "icon.ico"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def resolve_launch_target(root_dir: Path = ROOT_DIR) -> tuple[Path, str, Path]:
    """Return (target_exe, arguments, working_dir) preferring a built .exe over .venv pythonw."""
    built_exe = root_dir / "dist" / APP_NAME / f"{APP_NAME}.exe"
    if built_exe.is_file():
        return built_exe, "", built_exe.parent

    onefile_exe = root_dir / "dist" / f"{APP_NAME}.exe"
    if onefile_exe.is_file():
        return onefile_exe, "", onefile_exe.parent

    venv_pyw = root_dir / ".venv" / "Scripts" / "pythonw.exe"
    if venv_pyw.is_file():
        return venv_pyw, f'"{root_dir / "mibuds_app.pyw"}"', root_dir

    py_exe = Path(sys.executable)
    pyw_exe = py_exe.with_name("pythonw.exe")
    launcher = pyw_exe if pyw_exe.is_file() else py_exe
    return launcher, f'"{root_dir / "mibuds_app.pyw"}"', root_dir


def _shortcut_dirs() -> tuple[Path, Path]:
    appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    start_menu = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    userprofile = Path(os.environ.get("USERPROFILE") or Path.home())
    desktop = userprofile / "Desktop"
    return start_menu, desktop


def build_shortcut_script(
    lnk_path: Path,
    target_path: Path,
    arguments: str,
    working_dir: Path,
    icon_path: Path,
) -> str:
    """Build a PowerShell script that writes a standard Windows .lnk file."""
    lines = [
        "$ErrorActionPreference = 'Stop'",
        "$ws = New-Object -ComObject WScript.Shell",
        f"$sc = $ws.CreateShortcut({_ps_quote(str(lnk_path))})",
        f"$sc.TargetPath = {_ps_quote(str(target_path))}",
        f"$sc.Arguments = {_ps_quote(arguments)}",
        f"$sc.WorkingDirectory = {_ps_quote(str(working_dir))}",
        "$sc.Description = 'Unofficial Windows desktop companion for Xiaomi & Redmi earbuds'",
    ]
    if icon_path.is_file():
        lines.append(f"$sc.IconLocation = {_ps_quote(str(icon_path) + ',0')}")
    lines.append("$sc.Save()")
    return "\n".join(lines)


def create_shortcut(lnk_path: Path, *, root_dir: Path = ROOT_DIR) -> Path:
    if sys.platform != "win32":
        raise OSError("Windows .lnk shortcuts can only be created on Windows")
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    target, arguments, working_dir = resolve_launch_target(root_dir)
    script = build_shortcut_script(lnk_path, target, arguments, working_dir, root_dir / "assets" / "icon.ico")
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        check=True,
        creationflags=0x08000000,
    )
    return lnk_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Install Windows Start Menu / Desktop shortcuts for MiBuds Windows")
    parser.add_argument("--desktop", action="store_true", help="Also create a Desktop shortcut")
    parser.add_argument("--uninstall", action="store_true", help="Remove existing Start Menu & Desktop shortcuts")
    args = parser.parse_args()

    start_menu, desktop = _shortcut_dirs()
    targets = [start_menu / f"{APP_NAME}.lnk"]
    if args.desktop or args.uninstall:
        targets.append(desktop / f"{APP_NAME}.lnk")

    if args.uninstall:
        for lnk in targets:
            if lnk.exists():
                lnk.unlink()
                print(f"Removed shortcut: {lnk}")
        return

    for lnk in targets:
        create_shortcut(lnk)
        print(f"Created shortcut: {lnk}")


if __name__ == "__main__":
    main()
