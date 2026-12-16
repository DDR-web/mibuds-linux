#!/usr/bin/env python3
"""MiBuds Windows Desktop Application (Edge WebView2 + DWM Themed Titlebar)."""

from __future__ import annotations

import sys

# Ultra-fast helper path for isolated Windows Winsock SDP lookups (used when frozen by PyInstaller)
if len(sys.argv) == 4 and sys.argv[1] == "--sdp-resolve":
    from controllers.bluetooth.sdp import run_sdp_cli

    raise SystemExit(run_sdp_cli(sys.argv[2], sys.argv[3]))

import argparse
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Optional
import webbrowser

from controllers.bluetooth.redmi_buds_8_pro import RedmiBuds8ProService
from mibuds_server import get_bundle_root, start_background_server

APP_TITLE = "MiBuds Windows"
APP_USER_MODEL_ID = "io.github.mibuds_windows"
ROOT_DIR = get_bundle_root()

# Windows DWM window attributes (Windows 10 20H1+ & Windows 11)
DWMWA_USE_IMMERSIVE_DARK_MODE_PRE20H1 = 19
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMSBT_NONE = 1

# Win32 icon messages & LoadImage flags
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040


def hex_to_colorref(hex_color: str) -> int:
    """Convert '#RRGGBB' into a Win32 COLORREF integer (0x00BBGGRR)."""
    cleaned = (hex_color or "").strip().lstrip("#")
    if len(cleaned) != 6:
        return 0x00000000
    try:
        r = int(cleaned[0:2], 16)
        g = int(cleaned[2:4], 16)
        b = int(cleaned[4:6], 16)
    except ValueError:
        return 0x00000000
    return (b << 16) | (g << 8) | r


def resolve_win32_titlebar_colors(theme: dict[str, Any]) -> dict[str, Any]:
    """Resolve Windows DWM dark-mode flag, caption/text/border COLORREFs, and bg hex."""
    mode = (theme or {}).get("mode", "dark")
    if mode == "light":
        bg = "#F5F6F8"
        fg = "#141418"
        border = "#E5E7EB"
        is_dark = False
    elif mode == "custom":
        bg = str(theme.get("bg") or "#0A0E17")
        is_light = theme.get("custom_base") == "light"
        fg = "#141418" if is_light else "#F5F5F7"
        border = "#D4D8E0" if is_light else "#222228"
        is_dark = not is_light
    else:
        bg = "#000000"
        fg = "#F5F5F7"
        border = "#161618"
        is_dark = True

    return {
        "is_dark": is_dark,
        "bg_hex": bg,
        "caption_colorref": hex_to_colorref(bg),
        "text_colorref": hex_to_colorref(fg),
        "border_colorref": hex_to_colorref(border),
    }


def _configure_windows_process() -> None:
    """Set Windows taskbar AppUserModelID and HiDPI awareness before opening any UI."""
    if sys.platform != "win32":
        return
    try:
        shell32 = ctypes.windll.shell32
        shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
        shell32.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == (HANDLE)-4
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if not user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            user32.SetProcessDPIAware()
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _apply_win32_dwm_theme(hwnd: int, theme: dict[str, Any]) -> None:
    """Sync Windows 10/11 native DWM titlebar colors with the active app theme."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        spec = resolve_win32_titlebar_colors(theme)
        dark_val = ctypes.c_int(1 if spec["is_dark"] else 0)
        hr = dwmapi.DwmSetWindowAttribute(
            hwnd,
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark_val),
            ctypes.sizeof(dark_val),
        )
        if hr != 0:
            dwmapi.DwmSetWindowAttribute(
                hwnd,
                DWMWA_USE_IMMERSIVE_DARK_MODE_PRE20H1,
                ctypes.byref(dark_val),
                ctypes.sizeof(dark_val),
            )

        # Disable Mica/Acrylic backdrop set by pywebview so solid DWM caption colors render crisply
        backdrop = ctypes.c_int(DWMSBT_NONE)
        dwmapi.DwmSetWindowAttribute(
            hwnd,
            DWMWA_SYSTEMBACKDROP_TYPE,
            ctypes.byref(backdrop),
            ctypes.sizeof(backdrop),
        )

        # Windows 11 Build 22000+ custom titlebar caption/text/border colors (safe no-op on Win10)
        for attr, color_val in (
            (DWMWA_CAPTION_COLOR, spec["caption_colorref"]),
            (DWMWA_TEXT_COLOR, spec["text_colorref"]),
            (DWMWA_BORDER_COLOR, spec["border_colorref"]),
        ):
            c_val = wintypes.DWORD(color_val)
            dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(c_val), ctypes.sizeof(c_val))
    except Exception:
        pass


def _apply_win32_window_icon(hwnd: int, icon_path: Path) -> tuple[int, int]:
    """Apply the multi-resolution .ico file to both titlebar (small) and taskbar (big) icons."""
    if sys.platform != "win32" or not hwnd or not icon_path.is_file():
        return (0, 0)
    try:
        user32 = ctypes.windll.user32
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.SendMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        icon_str = str(icon_path)
        h_small = int(user32.LoadImageW(None, icon_str, IMAGE_ICON, 16, 16, LR_LOADFROMFILE) or 0)
        h_big = int(user32.LoadImageW(None, icon_str, IMAGE_ICON, 48, 48, LR_LOADFROMFILE) or 0)
        if not h_big:
            h_big = int(
                user32.LoadImageW(None, icon_str, IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE) or 0
            )
        if h_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_small)
        if h_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)
        return (h_small, h_big)
    except Exception:
        return (0, 0)


def _destroy_win32_icons(handles: tuple[int, int]) -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        for h in handles:
            if h:
                user32.DestroyIcon(h)
    except Exception:
        pass


def _resolve_pywebview_hwnd(window: Any) -> int:
    """Extract the native Win32 HWND from a pywebview Window instance."""
    try:
        native = getattr(window, "native", None)
        if native is not None:
            handle = getattr(native, "Handle", None)
            if handle is not None:
                if hasattr(handle, "ToInt64"):
                    return int(handle.ToInt64())
                if hasattr(handle, "ToInt32"):
                    return int(handle.ToInt32())
                return int(handle)
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND
            hwnd = user32.FindWindowW(None, APP_TITLE)
            if hwnd:
                return int(hwnd)
        except Exception:
            pass
    return 0


def _local_app_data_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else (Path.home() / "AppData" / "Local")
        return root / APP_TITLE
    return Path.home() / ".cache" / "mibuds-windows"


def find_chromium_app_browser() -> Optional[Path]:
    """Locate Microsoft Edge or Google Chrome on Windows for zero-dependency --app mode."""
    candidates: list[Path] = []
    if sys.platform == "win32":
        for env_var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = os.environ.get(env_var)
            if not base:
                continue
            candidates.extend([
                Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe",
            ])
    for exe_name in ("msedge.exe", "msedge", "chrome.exe", "google-chrome", "chromium"):
        found = shutil.which(exe_name)
        if found:
            candidates.append(Path(found))

    for path in candidates:
        if path.is_file():
            return path
    return None


def _run_browser_app_mode(url: str, width: int, height: int) -> None:
    """Fallback launcher using Microsoft Edge / Chrome --app window (zero pip dependencies)."""
    browser = find_chromium_app_browser()
    if browser is not None:
        profile_dir = _local_app_data_dir() / "EdgeAppProfile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(browser),
            f"--app={url}",
            f"--window-size={width},{height}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=TranslateUI",
        ]
        proc = subprocess.Popen(cmd)
        try:
            proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
        return

    print(f"MiBuds Windows running at {url} (press Ctrl+C to quit)")
    webbrowser.open(url)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass


def _run_pywebview_app(
    url: str,
    width: int,
    height: int,
    service: RedmiBuds8ProService,
    *,
    debug: bool = False,
) -> bool:
    """Launch native Edge WebView2 window via pywebview. Returns False if unavailable."""
    try:
        import webview  # type: ignore[import-not-found]
    except ImportError:
        return False

    hwnd_holder: dict[str, int] = {"hwnd": 0}
    icon_handles: list[tuple[int, int]] = []
    icon_path = ROOT_DIR / "assets" / "icon.ico"
    initial_theme = service.get_state().get("theme", {})
    initial_bg = resolve_win32_titlebar_colors(initial_theme)["bg_hex"]

    def _sync_native_chrome(theme: dict[str, Any]) -> None:
        hwnd = hwnd_holder["hwnd"]
        if hwnd:
            _apply_win32_dwm_theme(hwnd, theme)

    def on_theme_changed(theme: dict[str, Any]) -> None:
        _sync_native_chrome(theme)

    # Wire live DWM titlebar sync to service theme changes
    service._theme_callback = on_theme_changed

    window = webview.create_window(
        APP_TITLE,
        url=url,
        width=width,
        height=height,
        min_size=(400, 620),
        resizable=True,
        background_color=initial_bg,
    )

    def apply_initial_chrome() -> None:
        hwnd = hwnd_holder["hwnd"] or _resolve_pywebview_hwnd(window)
        if not hwnd:
            return
        hwnd_holder["hwnd"] = hwnd
        if not icon_handles:
            handles = _apply_win32_window_icon(hwnd, icon_path)
            if handles != (0, 0):
                icon_handles.append(handles)
        _apply_win32_dwm_theme(hwnd, service.get_state().get("theme", {}))

    if hasattr(window.events, "before_show"):
        window.events.before_show += apply_initial_chrome
    window.events.shown += apply_initial_chrome

    storage_dir = _local_app_data_dir() / "WebView2"
    storage_dir.mkdir(parents=True, exist_ok=True)
    start_kwargs: dict[str, Any] = {
        "debug": debug,
        "private_mode": False,
        "storage_path": str(storage_dir),
    }
    if sys.platform == "win32":
        start_kwargs["gui"] = "edgechromium"
        if icon_path.is_file():
            start_kwargs["icon"] = str(icon_path)

    try:
        try:
            webview.start(**start_kwargs)
        except TypeError:
            # Older pywebview versions may not accept 'icon' or 'storage_path' in start()
            start_kwargs.pop("icon", None)
            webview.start(**start_kwargs)
    finally:
        for handles in icon_handles:
            _destroy_win32_icons(handles)
    return True


def main() -> None:
    if sys.platform.startswith("linux"):
        from mibuds_linux_gtk import main as linux_main

        linux_main()
        return

    parser = argparse.ArgumentParser(description="MiBuds Desktop (Windows)")
    parser.add_argument("--no-bt-scan", action="store_true", help="Skip initial Windows Bluetooth scan")
    parser.add_argument("--width", type=int, default=1080)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--browser", action="store_true", help="Use Edge/Chrome --app mode instead of pywebview")
    parser.add_argument("--debug", action="store_true", help="Enable WebView2 developer tools")
    args = parser.parse_args()

    _configure_windows_process()

    service = RedmiBuds8ProService(enable_bluetooth_auto=not args.no_bt_scan)
    httpd, _srv_thread, port = start_background_server(
        host="127.0.0.1",
        port=0,
        service=service,
    )
    url = f"http://127.0.0.1:{port}/index.html"

    try:
        launched_native = False
        if not args.browser:
            launched_native = _run_pywebview_app(
                url,
                args.width,
                args.height,
                service,
                debug=args.debug,
            )
        if not launched_native:
            _run_browser_app_mode(url, args.width, args.height)
    finally:
        service.shutdown()
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    main()
