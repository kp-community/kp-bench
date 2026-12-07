"""The `run` command: play a demo on two installs, alternating runs, collect frame rates and screenshots."""
import json
import os
import re
import shutil
import sys
import time

from . import __version__, cvars, procs
from .install import Install, InstallError, sha256_file
from .winshot import WindowGrabber

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GL_NAME = "kpshot_opengl32"
MODES = ("gl", "ref", "window")
PACE = 60                # frames per second of the capture runs (see wrap/kppace.h)


def parse_frames(spec):
    out = []
    for part in spec.replace(" ", "").split(","):
        if part:
            n = int(part)
            if n < 1:
                raise ValueError("frame numbers start at 1")
            out.append(n)
    if not out:
        raise ValueError("no frame numbers")
    return sorted(set(out))


def find_wrap(name, override=None):
    cands = [override] if override else [os.path.join(HERE, "wrap", name), os.path.join(HERE, name)]
    for c in cands:
        if c and os.path.isfile(c):
            return os.path.abspath(c)
    raise SystemExit("%s not found (looked in %s). Build it with wrap\\build.cmd or download a release." % (name, cands))


# The engine keeps at most 50 words of its command line (the program name included); with more, some builds crash.
MAX_ARGV = 50
RUN_CFG = "kpbench_run.cfg"      # the run's fixed console commands, placed in main/ for the session (keeps the command line short)
BASE_CFG = "kpbench_base.cfg"    # the same without the swap interval toggles, for the baseline runs (the install's own settings)


STARTUP = ("gl_mode", "gl_driver", "gl_multisample", "gl_swapinterval", "r_mode",   # and vid_*: needed when the window opens
           "logfile", "con_loglevel", "log_level", "log_file")                        # logging: start-up lines are logged before any config runs


def is_startup(name):
    """Settings the game must have on its command line (the video mode and window); the others are set in the run's
    config, just before the demo loads, which keeps the command line short and wins over the install's own configs."""
    return name.lower().startswith("vid_") or name.lower() in STARTUP


def run_cfg_text(swap, sets=()):
    """swap: the gl_swapinterval value asked for, or None. It is changed twice after start-up, or the renderer may not
    apply it; the cvarlist between the markers records the effective settings. sets: (name, value) of the settings that
    are not start-up settings."""
    lines = ['set %s "%s"' % (n, v) for n, v in sets]
    lines += ["set timedemo 1"]                      # here, not on the command line: it only has to be set before +map
    if swap is not None:
        lines += ["gl_swapinterval %s" % ("1" if swap == "0" else "0"), "gl_swapinterval %s" % swap]
    lines += ["echo " + cvars.BEGIN, "cvarlist", "echo " + cvars.END]
    return "".join(line + "\n" for line in lines)


def check_argv(args):
    if len(args) + 1 > MAX_ARGV:
        raise InstallError("the game's command line would have %d words; the engine takes %d. Use fewer --set settings "
                           "(or put them in the install's own config)" % (len(args) + 1, MAX_ARGV))


KINDS = {"warmup": "warm-up", "clean": "timing", "capture": "pictures, held at %d fps" % PACE}


def log(msg):
    print(msg, flush=True)


def plan_runs(n, capturing, pictures_only=False, one_side=False):
    """Warm-up runs (not counted: the first runs are slow), then A, B, B, A, A, B... so that neither side always goes first.
    The timing runs first, then the picture runs, which are held at a fixed frame rate. pictures_only (the suite's
    bake and run): the picture runs alone, no warm-up and no timing. one_side (the suite's quick check, where the
    reference already gives the noise floor): side A's picture runs only."""
    if pictures_only and one_side:
        return [("A", i, "capture") for i in range(1, n + 1)]
    if pictures_only:
        return [(side, i, "capture") for i in range(1, n + 1) for side in ("AB" if i % 2 else "BA")]
    runs = [(side, i, "warmup") for i in (1, 2) for side in "AB"]
    for kind in ("clean", "capture") if capturing else ("clean",):
        for i in range(1, n + 1):
            runs += [(side, i, kind) for side in ("AB" if i % 2 else "BA")]
    return runs


def own_gl_driver(root):
    """The gl_driver an install's own configuration selects (None: it has none)."""
    found = None
    for n in ("config.cfg", "autoexec.cfg"):
        for m in re.finditer(r'(?im)^\s*(?:set[asu]?\s+)?gl_driver\s+"?([^"\s]+)', procs.read_text(os.path.join(root, "main", n))):
            found = m.group(1)
    return found


def run_session(a):
    sides = {"A": {"path": os.path.abspath(a.a), "mode": a.capture_a or a.capture},
             "B": {"path": os.path.abspath(a.b), "mode": a.capture_b or a.capture}}
    demo = a.demo if a.demo.lower().endswith(".dm2") else a.demo + ".dm2"
    for s in sides.values():
        if not os.path.isfile(os.path.join(s["path"], "main", "demos", demo)):
            raise SystemExit("%s: main/demos/%s not found (demos are looked up in the game folder)" % (s["path"], demo))
    capturing = bool(a.frames or a.every)
    frames = parse_frames(a.frames) if a.frames else None
    if a.every is not None and a.every < 1:
        raise SystemExit("--every needs a positive number")
    out = os.path.abspath(a.out)
    if os.path.exists(os.path.join(out, "meta.json")):
        raise SystemExit("%s already holds a result: choose another --out" % out)
    if a.runs < 1:
        raise SystemExit("--runs must be at least 1")
    wrappers = {}
    if capturing:
        for s in sides.values():
            if s["mode"] == "gl":
                wrappers["gl"] = find_wrap("kpshot_opengl32.dll", a.wrap_gl)
            elif s["mode"] == "ref":
                wrappers["ref"] = find_wrap("kpshot.dll", a.wrap_ref)
    os.makedirs(out, exist_ok=True)
    settings = []
    if a.config:
        try:
            settings += cvars.parse_config_file(a.config)
        except (OSError, ValueError) as e:
            raise SystemExit("--config: %s" % e)
    settings += [tuple(x) for x in a.set or []]
    if "gl_swapinterval" not in [n for n, _ in settings]:
        settings.append(("gl_swapinterval", "0"))     # vertical sync off, or every setup measures the monitor
    extra = []
    for name, value in settings:
        if is_startup(name):
            extra += ["+set", name, value]
    cfg_sets = [(n, v) for n, v in settings if not is_startup(n)]
    for n, v in cfg_sets:
        if '"' in v or ";" in v or "\n" in v:
            raise SystemExit("setting %s: a value with quotes, ';' or a line break cannot be passed" % n)

    meta = {"tool": "kp-bench", "version": __version__, "demo": demo, "runs_per_side": a.runs, "frames": frames,
            "every": a.every, "config_file": os.path.basename(a.config) if a.config else None,
            "settings": [x for x in settings if not cvars.is_private(x[0])], "baseline": {}, "effective": {}, "clean_fps": True, "pace": PACE if capturing else None, "count": a.count,
            "sides": {}, "runs": [], "refresh_hz": procs.refresh_rate(), "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    installs = {}
    problems = []
    try:
        with procs.Lock():
            left = sorted({s["path"] for s in sides.values() if os.path.isdir(os.path.join(s["path"], ".kpbench-restore"))})
            if left:
                raise InstallError("an earlier run was interrupted. Restore first:\n  python kpbench.py restore --game %s" % (
                    " ".join('"%s"' % p for p in left)))
            for k, s in sides.items():
                drv = own_gl_driver(s["path"])
                if drv and "opengl32" not in drv.lower() and capturing and s["mode"] == "gl":
                    log("note: %s selects the OpenGL driver %s, but the picture runs use opengl32.dll" % (k, drv))
                key = os.path.normcase(s["path"])
                if key not in installs:
                    inst = Install(s["path"])
                    inst.begin()
                    installs[key] = inst
                s["inst"] = installs[key]
            for k, s in sides.items():
                inst = s["inst"]
                if capturing and s["mode"] == "gl" and GL_NAME + ".dll" not in inst.created:
                    inst.add_file(wrappers["gl"], GL_NAME + ".dll")
                if capturing and s["mode"] == "ref" and "kpbench_real.dll" not in inst.created:
                    inst.add_file(os.path.join(inst.root, "ref_gl.dll"), "kpbench_real.dll")
                meta["sides"][k] = {"path": os.path.basename(s["path"]), "mode": s["mode"] if capturing else "none",
                                    "hashes": inst.hashes()}
                swap = [v for n, v in settings if n == "gl_swapinterval"]
                for name, text in ((RUN_CFG, run_cfg_text(swap[-1] if swap else None, cfg_sets)), (BASE_CFG, run_cfg_text(None))):
                    if "main/" + name not in inst.created:
                        tmp = os.path.join(out, name)
                        with open(tmp, "w", encoding="ascii", newline="") as f:
                            f.write(text)
                        inst.add_file(tmp, "main/" + name)
                        os.remove(tmp)
            if capturing and frames is None:
                frames = probe_frames(sides["A"], demo, extra, a, out)
                meta["frames"] = frames
            meta["probe_ok"] = True
            pictures_only = bool(getattr(a, "pictures_only", False))
            if settings and not pictures_only:
                for k in "AB":
                    rec = one_run(sides[k], k, 0, "baseline", demo, [], None, a, out, wrappers)
                    meta["runs"].append(rec)
                    if rec["ok"]:
                        meta["baseline"][k] = rec.pop("cvars", {})
                    log("%s baseline run (the install's own settings): %s" % (k, "ok" if rec["ok"] else "FAILED: " + rec["error"]))
                save_meta(out, meta)
            plan = plan_runs(a.runs, capturing, pictures_only, bool(getattr(a, "one_side", False)))
            for num, (side, idx, kind) in enumerate(plan, 1):
                rec = one_run(sides[side], side, idx, kind, demo, extra, frames, a, out, wrappers)
                meta["runs"].append(rec)
                if rec["ok"] and kind != "warmup" and side not in meta["effective"] and "cvars" in rec:
                    meta["effective"][side] = rec["cvars"]
                rec.pop("cvars", None)
                save_meta(out, meta)
                log("[%d/%d] %s run %d (%s): %s" % (num, len(plan), side, idx, KINDS[kind], "%.1f fps (%d frames, %d shots)" % (
                    rec["fps"], rec["frames_played"], rec["shots"]) if rec["ok"] else "FAILED: " + rec["error"]))
    except (InstallError, procs.BusyError) as e:
        print("error: %s" % e, file=sys.stderr)
        meta["error"] = str(e)
    finally:
        for inst in installs.values():
            try:
                pr = inst.end()
            except OSError as e:
                pr = ["restore failed (%s): run kpbench.py restore --game \"%s\"" % (e, inst.root)]
            problems += ["%s: %s" % (os.path.basename(inst.root), p) for p in pr]
        meta["restore_problems"] = problems
        if meta["runs"]:
            save_meta(out, meta)
    if problems:
        print("WARNING: the install was not restored cleanly:", file=sys.stderr)
        for p in problems:
            print("  " + p, file=sys.stderr)
        return 3
    if installs:
        log("install(s) restored and verified")
    if not os.listdir(out):
        os.rmdir(out)
    return 0 if any(r["ok"] and r["kind"] in ("capture", "clean") for r in meta["runs"]) else 1


def save_console_log(out, label, idx, kind, text):
    """Keeps the run's console log as logs/<side>_<n>_<kind>.log, without the cvarlist block (that holds private
    settings such as passwords; meta.json keeps the filtered settings)."""
    if not text:
        return
    lines, skip = [], False
    for line in text.splitlines():
        if cvars.BEGIN in line:
            skip = True
        if not skip:
            lines.append(line)
        if cvars.END in line:
            skip = False
            lines.append("(cvarlist removed: see meta.json)")
    os.makedirs(os.path.join(out, "logs"), exist_ok=True)
    with open(os.path.join(out, "logs", "%s_%d_%s.log" % (label, idx, kind)), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def save_other_logs(root, out, label, idx, kind, started):
    """Copies the other .log files the game wrote in main/ during the run (an engine's own log file, set with its
    settings) as logs/<side>_<n>_<kind>.<name>; the install's restore removes the originals afterwards."""
    main = os.path.join(root, "main")
    for name in sorted(os.listdir(main)):
        p = os.path.join(main, name)
        if (name.lower().endswith(".log") and name.lower() != "qconsole.log" and os.path.isfile(p)
                and os.path.getmtime(p) >= started):
            os.makedirs(os.path.join(out, "logs"), exist_ok=True)
            shutil.copyfile(p, os.path.join(out, "logs", "%s_%d_%s.%s" % (label, idx, kind, name)))


def save_meta(out, meta):
    tmp = os.path.join(out, "meta.json.tmp")
    with open(tmp, "w") as f:
        json.dump(meta, f, indent=1)
    os.replace(tmp, os.path.join(out, "meta.json"))


def probe_frames(side, demo, extra, a, out):
    """A first run without capture, to learn how many frames the demo plays."""
    log("probe run on A to count the demo's frames ...")
    rec = one_run(side, "A", 0, "probe", demo, extra, None, a, out, {})
    if not rec["ok"]:
        raise InstallError("the probe run failed: " + rec["error"])
    total = rec["frames_played"]
    frames = list(range(a.every, total, a.every))
    if not frames:
        raise InstallError("--every %d leaves no frames in a %d-frame demo" % (a.every, total))
    if len(frames) > 500:
        raise InstallError("--every %d would capture %d frames (limit 500)" % (a.every, len(frames)))
    log("demo has %d frames: capturing %d" % (total, len(frames)))
    return frames


def one_run(side, label, idx, kind, demo, extra, frames, a, out, wrappers):
    inst = side["inst"]
    mode = side["mode"] if kind == "capture" else "none"
    shotdir = os.path.join(out, "shots", "%s_%d" % (label, idx)) if kind == "capture" else None
    if shotdir:
        os.makedirs(shotdir, exist_ok=True)
    inst.reset_run_state()
    args = ["+set", "logfile", "2"] + extra
    env = dict(os.environ)
    grabber = None
    if mode != "gl" and not own_gl_driver(inst.root):
        args += ["+set", "gl_driver", "opengl32"]     # a never-configured game first tries drivers that fail, losing settings
    if mode in ("gl", "ref"):
        env["KPSHOT_FPS"] = str(PACE)
    if mode == "gl":
        args += ["+set", "gl_driver", GL_NAME]
        env.update(KPSHOT_DIR=shotdir, KPSHOT_FRAMES=",".join(map(str, frames)), KPSHOT_COUNT=a.count)
    elif mode == "ref":
        inst.set_renderer(wrappers["ref"])
        env.update(KPSHOT_REAL=os.path.join(inst.root, "kpbench_real.dll"), KPSHOT_DIR=shotdir,
                   KPSHOT_FRAMES=",".join(map(str, frames)))
    elif mode == "window":
        grabber = WindowGrabber(shotdir, set(frames), a.window_interval)
    if mode != "ref":
        inst.set_renderer(None)
    args += ["+exec", BASE_CFG if kind == "baseline" else RUN_CFG, "+map", demo]   # settings, swap toggles, cvarlist markers
    check_argv(args)
    log_path = os.path.join(inst.root, "main", "qconsole.log")
    started = time.time() - 2           # files the game writes from now on (2 s for coarse file times)
    try:
        result, err, text = procs.play_demo(inst.root, args, env, a.timeout, log_path,
                                            grabber.start if grabber else None)
    finally:
        if grabber:
            grabber.stop()
        inst.set_renderer(None)
    cv = cvars.without_private(cvars.parse_cvarlist(text))
    save_console_log(out, label, idx, kind, text)
    save_other_logs(inst.root, out, label, idx, kind, started)
    shots = len([n for n in os.listdir(shotdir) if n.endswith(".tga")]) if shotdir else 0
    rec = {"side": label, "index": idx, "kind": kind, "mode": mode, "ok": bool(result), "error": err,
           "shots": shots, "shot_dir": os.path.relpath(shotdir, out) if shotdir else None,
           "fps": result["fps"] if result else None, "frames_played": result["frames"] if result else 0,
           "seconds": result["seconds"] if result else None}
    if not result:
        log("last lines of the game's log:\n  " + "\n  ".join(text.splitlines()[-15:]))
    if cv and kind != "probe":
        rec["cvars"] = cv
    if mode == "gl" and shotdir:
        pl = procs.read_text(os.path.join(shotdir, "kpshot_gl.log"))
        if "chain" not in pl and not err:
            rec["ok"] = False
            rec["error"] = ("the OpenGL proxy was not loaded: this install's renderer ignores gl_driver "
                            "(try --capture ref for an unpatched install, or --capture window)")
    if not result and mode == "ref" and os.path.isfile(os.path.join(inst.root, "wsock32.dll")):
        rec["error"] += " (this install has a wsock32.dll patch, which may refuse a changed ref_gl.dll: use --capture gl)"
    if kind == "capture" and result and shots < len(frames or []):
        rec["note"] = "%d of %d wanted frames were saved" % (shots, len(frames))
    return rec
