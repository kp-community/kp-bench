"""Process helpers (Windows): is the game running, a machine-wide lock, running one game and reading its result."""
import ctypes
import json
import os
import re
import subprocess
import tempfile
import time

FPS_RE = re.compile(r"(\d+) frames, ([\d.]+) seconds: ([\d.]+) fps")
LOCK_PATH = os.path.join(tempfile.gettempdir(), "kpbench.lock")


def refresh_rate():
    """The primary monitor's refresh rate in Hz (0 = unknown)."""
    try:
        dc = ctypes.windll.user32.GetDC(None)
        hz = ctypes.windll.gdi32.GetDeviceCaps(dc, 116)       # VREFRESH
        ctypes.windll.user32.ReleaseDC(None, dc)
        return hz
    except (AttributeError, OSError):
        return 0


class BusyError(Exception):
    pass


def _tasklist(*flt):
    try:
        out = subprocess.run(["tasklist", "/NH"] + list(flt), capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    return out


def game_running():
    return "kingpin.exe" in _tasklist("/FI", "IMAGENAME eq kingpin.exe").lower()


def _pid_alive(pid):
    return str(pid) in _tasklist("/FI", "PID eq %d" % pid).split()


class Lock:
    """One benchmark at a time on this machine."""

    def __enter__(self):
        for _ in range(2):
            try:
                fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, json.dumps({"pid": os.getpid()}).encode())
                os.close(fd)
                break
            except FileExistsError:
                try:
                    with open(LOCK_PATH) as f:
                        pid = json.load(f)["pid"]
                except (OSError, ValueError, KeyError):
                    pid = 0
                if pid and _pid_alive(pid):
                    raise BusyError("another kpbench session (pid %d) holds %s" % (pid, LOCK_PATH))
                os.remove(LOCK_PATH)          # stale
        else:
            raise BusyError("could not take %s" % LOCK_PATH)
        if game_running():
            os.remove(LOCK_PATH)
            raise BusyError("kingpin.exe is already running: close it first (kpbench never stops a game it did not start)")
        return self

    def __exit__(self, *exc):
        try:
            os.remove(LOCK_PATH)
        except OSError:
            pass


class _JobLimits(ctypes.Structure):          # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", ctypes.c_uint32), ("ws", ctypes.c_size_t * 2),
                ("active", ctypes.c_uint32), ("affinity", ctypes.c_size_t), ("prio", ctypes.c_uint32 * 2),
                ("io", ctypes.c_uint64 * 6), ("mem", ctypes.c_size_t * 4)]


def die_with_us(proc):
    """Ties the game to this process: Windows stops it if kp-bench is killed. Best effort."""
    try:
        k = ctypes.WinDLL("kernel32")
        k.CreateJobObjectW.restype = ctypes.c_void_p
        k.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        job = k.CreateJobObjectW(None, None)
        lim = _JobLimits(flags=0x2000)        # KILL_ON_JOB_CLOSE
        if job and k.SetInformationJobObject(job, 9, ctypes.byref(lim), ctypes.sizeof(lim)):
            k.AssignProcessToJobObject(job, int(proc._handle))
        return lambda: k.CloseHandle(job)
    except (AttributeError, OSError):
        return lambda: None


def read_text(path):
    try:
        with open(path, "r", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def play_demo(root, args, env, timeout, log_path, on_start=None):
    """Starts kingpin.exe, waits for the timedemo result line in the log, then kills the game.

    Returns (result dict or None, error text or "", log text). The game is killed (not closed) so it never rewrites
    config.cfg.
    """
    if os.path.exists(log_path):
        os.remove(log_path)
    proc = subprocess.Popen([os.path.join(root, "kingpin.exe")] + args, cwd=root, env=env)
    release = die_with_us(proc)
    if on_start:
        on_start(proc)
    text = ""
    result = None
    err = ""
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            text = read_text(log_path)
            ms = FPS_RE.findall(text)
            if ms:
                m = ms[-1]
                result = {"frames": int(m[0]), "seconds": float(m[1]), "fps": float(m[2])}
                break
            if proc.poll() is not None:
                err = "the game exited (code %s) before the timedemo result appeared" % proc.returncode
                break
            time.sleep(0.5)
        else:
            err = "timed out after %.0f s" % timeout
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        release()
    time.sleep(0.3)
    return result, err, read_text(log_path) or text
