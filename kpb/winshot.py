"""Experimental fallback capture: grabs the client area of the game window from outside (Windows, ctypes).

A grab is a screen-copy of the window (BitBlt), taken every `interval` seconds from the moment the window appears. It
needs no cooperation from the game's renderer but is neither frame-exact nor repeatable: the grabs of two runs do not
show the same demo moment, and the window must be visible and not covered. Use it only when the OpenGL proxy
(gl_driver) is ignored and the renderer wrapper cannot be used; the alignment check in the report will tell you whether
the grabs of repeat runs happen to line up.
"""
import ctypes
import os
import threading
import time
from ctypes import wintypes

from .imageio import Image, write_tga


class _BIH(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def _find_window(pid):
    user32 = ctypes.windll.user32
    found = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        p = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(hwnd):
            r = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(r))
            if r.right > 64 and r.bottom > 64:
                found.append(hwnd)
        return True

    user32.EnumWindows(proto(cb), 0)
    return found[0] if found else None


def grab(hwnd):
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    r = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    w, h = r.right, r.bottom
    wdc = user32.GetDC(hwnd)
    mdc = gdi32.CreateCompatibleDC(wdc)
    bmp = gdi32.CreateCompatibleBitmap(wdc, w, h)
    old = gdi32.SelectObject(mdc, bmp)
    gdi32.BitBlt(mdc, 0, 0, w, h, wdc, 0, 0, 0x00CC0020)       # SRCCOPY
    bih = _BIH(ctypes.sizeof(_BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bih), 0)
    gdi32.SelectObject(mdc, old)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mdc)
    user32.ReleaseDC(hwnd, wdc)
    raw = buf.raw
    rgb = bytearray(w * h * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
    return Image(w, h, bytes(rgb))


class WindowGrabber:
    """Start with start(proc); stop() after the run. Saves kpshot_<n>.tga for the wanted grab numbers (all if None)."""

    def __init__(self, outdir, wanted, interval):
        self.outdir, self.wanted, self.interval = outdir, wanted, interval
        self.stop_flag = threading.Event()
        self.thread = None
        self.count = 0

    def start(self, proc):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except OSError:
            pass
        self.thread = threading.Thread(target=self._run, args=(proc,), daemon=True)
        self.thread.start()

    def _run(self, proc):
        hwnd = None
        while not self.stop_flag.is_set() and proc.poll() is None and hwnd is None:
            hwnd = _find_window(proc.pid)
            time.sleep(0.2)
        nxt = time.time()
        while hwnd and not self.stop_flag.is_set() and proc.poll() is None:
            self.count += 1
            if self.wanted is None or self.count in self.wanted:
                try:
                    write_tga(os.path.join(self.outdir, "kpshot_%d.tga" % self.count), grab(hwnd))
                except Exception:           # window gone or minimised: skip the grab
                    pass
            nxt += self.interval
            self.stop_flag.wait(max(0.0, nxt - time.time()))

    def stop(self):
        self.stop_flag.set()
        if self.thread:
            self.thread.join(5)
