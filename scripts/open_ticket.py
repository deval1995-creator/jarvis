"""Open Jarvis's small entry ticket as an always-on-top window in the bottom-right corner of the
screen TradingView is on, so the ticket stays in view while you watch the chart.

The "Jarvis Ticket" shortcuts on the desktop and in the Start menu run this (with pythonw, no window).
The page is http://127.0.0.1:8765/ticket in a Chrome (else Edge) app window (no tabs, no address bar) with its own
profile. Run again: the open window is brought back to the corner and pinned on top, not opened twice.
"""

import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

URL = "http://127.0.0.1:8765/ticket"
TITLE = "Jarvis Ticket"  # the page's <title>; the browser uses it as the window title
SIZE = (340, 460)  # logical pixels; scaled by the screen's DPI
MARGIN = 12
BROWSERS = [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]
PROFILE = Path(os.environ.get("LOCALAPPDATA", "")) / "Jarvis" / "ticket-window"

user32 = ctypes.windll.user32
HWND_TOPMOST = wintypes.HWND(-1)
SWP_SHOWWINDOW = 0x0040
SW_RESTORE = 9
MONITOR_DEFAULTTONEAREST = 2


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


def windows() -> list[tuple[int, str, int]]:
    """Every visible top-level window: (handle, title, process id)."""
    out = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            out.append((hwnd, buf.value, pid.value))
        return True

    user32.EnumWindows(each, 0)
    return out


def find_ticket() -> int | None:
    # by its title, or by its address while the page hasn't loaded (e.g. Jarvis still starting)
    names = (TITLE, URL.split("//", 1)[1])
    return next((h for h, t, _ in windows() if t in names or t.startswith(TITLE + " ")), None)


def exe_name(pid: int) -> str:
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        ok = ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
        return Path(buf.value).name.lower() if ok else ""
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


def tradingview_window() -> int | None:
    """TradingView's main window (the largest one its process shows)."""
    def area(hwnd: int) -> int:
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        return (r.right - r.left) * (r.bottom - r.top)

    found = [h for h, t, pid in windows() if t and exe_name(pid) == "tradingview.exe"]
    return max(found, key=area) if found else None


def work_area(near: int | None) -> wintypes.RECT:
    """The work area (screen minus taskbar) of the monitor `near` is on, else the primary one."""
    mon = user32.MonitorFromWindow(near or user32.GetDesktopWindow(), MONITOR_DEFAULTTONEAREST)
    info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    user32.GetMonitorInfoW(mon, ctypes.byref(info))
    return info.rcWork


def place(hwnd: int) -> None:
    """Bottom-right corner of TradingView's screen, pinned above other windows."""
    area = work_area(tradingview_window())
    scale = user32.GetDpiForWindow(hwnd) / 96 or 1
    w, h, m = int(SIZE[0] * scale), int(SIZE[1] * scale), int(MARGIN * scale)
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetWindowPos(hwnd, HWND_TOPMOST, area.right - w - m, area.bottom - h - m, w, h, SWP_SHOWWINDOW)


def main() -> int:
    user32.SetProcessDpiAwarenessContext(wintypes.HANDLE(-4))  # per-monitor aware: real pixels
    hwnd = find_ticket()
    if hwnd is None:
        browser = next((p for p in BROWSERS if Path(p).exists()), None)
        if browser is None:
            return 1
        PROFILE.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([browser, f"--app={URL}", f"--user-data-dir={PROFILE}", "--no-first-run",
                          f"--window-size={SIZE[0]},{SIZE[1]}"], close_fds=True)
        for _ in range(60):  # up to 15 s for the window to show
            time.sleep(0.25)
            hwnd = find_ticket()
            if hwnd:
                break
        if hwnd is None:
            return 1
    place(hwnd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
