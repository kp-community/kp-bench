"""Suite commands that run the game: record the demos, bake reference pictures, check a new build against them.

Store layout (--store DIR, one folder per suite):
  <store>/<suite>/demos/<demo>.dm2               recorded demos (and fixed ones copied from the recording install)
  <store>/<suite>/demos/demos.json               their hashes and where they were recorded
  <store>/<suite>/refs/<ref>/<profile>/<id>/     one capture session per scenario (meta.json, shots/A_n, B_n)
  <store>/<suite>/refs/<ref>/<profile>/bake.json what produced the pictures (install hashes, settings, demo hashes)
  <store>/<suite>/accepted/<profile>/<id>/      approved differences: the build's own pictures of frames that differ from
                                                 the reference on purpose (meta.json, shots/, approved/diff_N.png against
                                                 the reference); accepted.json lists the frames and the reason
  <store>/<suite>/gamestate/<name>/<id>.log     `suite gamestate`: the recording game DLL's log of a scenario played on
                                                 one build, with the demo it recorded and gamestate.json (install and
                                                 recorder hashes, per-scenario result)
A check writes <out>/<profile>/<id>/ (the new build's capture session), diff pictures and summary.json / summary.html.
An accepted frame is compared with the approved picture instead of the reference: KNOWN while it is unchanged.

The references hold pictures of the game: keep the store out of any repository.
"""
import argparse
import concurrent.futures
import html
import json
import os
import shutil
import time

from . import __version__, compare, imageio, procs, session, suite
from .install import sha256_file



def log(msg):
    print(msg, flush=True)


def suite_dir(store, st):
    return os.path.join(os.path.abspath(store), st["suite"])


def demos_dir(store, st):
    return os.path.join(suite_dir(store, st), "demos")


def load_json(path, default=None):
    if not os.path.isfile(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def install_hashes(root):
    out = {}
    for rel in ("kingpin.exe", "ref_gl.dll", "main/gamex86.dll", "wsock32.dll"):
        p = os.path.join(root, rel)
        out[rel] = sha256_file(p) if os.path.isfile(p) else None
    return out


def frames_for(sc):
    """(frames list or None, every-N or None) for a scenario's shots."""
    sh = sc["shots"]
    if isinstance(sh, list):
        return sorted({suite.frame_for(t) for t in sh}), None
    return None, max(1, int(round(sh["every"] * suite.DEMO_RATE)))


def selected(st, only, profile=None):
    """The scenarios named in `only` (ids and group names, comma-separated), in suite order; all without it. A group
    gives its list for `profile` (all its lists without a profile)."""
    if not only:
        return st["scenarios"]
    want = set()
    for x in only.split(","):
        if x in st["groups"]:
            g = st["groups"][x]
            want |= set(g.get(profile, [])) if profile else {i for v in g.values() for i in v}
        else:
            want.add(x)
    unknown = want - {s["id"] for s in st["scenarios"]}
    if unknown:
        raise suite.SuiteError("unknown scenario(s): %s" % ", ".join(sorted(unknown)))
    return [s for s in st["scenarios"] if s["id"] in want]


# ---------------------------------------------------------------- record

def record(st, game, store, only=None, timeout=180):
    """Record the generated scenarios' demos on `game` (the retail install) and keep them in the store."""
    game = os.path.abspath(game)
    ddir = demos_dir(store, st)
    os.makedirs(ddir, exist_ok=True)
    index = load_json(os.path.join(ddir, "demos.json"), {})
    hashes = install_hashes(game)
    failed = []
    with procs.Lock():
        if procs.game_running():
            raise procs.BusyError("Kingpin is running: close it first")
        for sc in selected(st, only):
            if not sc["generated"]:
                src = os.path.join(game, "main", "demos", sc["demo"])
                if not os.path.isfile(src):
                    failed.append("%s: %s is not in %s" % (sc["id"], sc["demo"], game))
                    continue
                shutil.copyfile(src, os.path.join(ddir, sc["demo"]))
                index[sc["demo"]] = {"sha256": sha256_file(src), "scenario": sc["id"], "fixed": True,
                                     "copied_from": hashes, "date": time.strftime("%Y-%m-%d %H:%M:%S")}
                log("%s: copied %s" % (sc["id"], sc["demo"]))
                continue
            err = record_one(st, sc, game, ddir, timeout)
            if err:
                failed.append("%s: %s" % (sc["id"], err))
                log("%s: FAILED: %s" % (sc["id"], err))
                continue
            path = os.path.join(ddir, sc["demo"])
            index[sc["demo"]] = {"sha256": sha256_file(path), "scenario": sc["id"], "map": sc["map"],
                                 "length": sc["length"], "recorded_on": hashes, "suite_version": st["version"],
                                 "date": time.strftime("%Y-%m-%d %H:%M:%S")}
            save_json(os.path.join(ddir, "demos.json"), index)
            log("%s: recorded %s (%d bytes)" % (sc["id"], sc["demo"], os.path.getsize(path)))
    save_json(os.path.join(ddir, "demos.json"), index)
    return failed


def record_one(st, sc, game, ddir, timeout, env=None):
    import subprocess
    main = os.path.join(game, "main")
    cfg = os.path.join(main, "kpb_rec_%s.cfg" % sc["id"])
    made = os.path.join(main, "demos", sc["demo"])
    log_path = os.path.join(main, "qconsole.log")
    if os.path.exists(made):
        return "%s already exists in the install (not ours): move it away first" % made
    with open(cfg, "wb") as f:
        f.write(suite.record_script(st, sc["id"]).encode("ascii"))
    if os.path.exists(log_path):
        os.remove(log_path)
    proc = subprocess.Popen([os.path.join(game, "kingpin.exe")] + suite.record_args(st, sc["id"]), cwd=game, env=env)
    release = procs.die_with_us(proc)
    err = ""
    try:
        deadline = time.time() + max(timeout, sc["length"] + 60)
        while time.time() < deadline:
            if suite.DONE in procs.read_text(log_path):
                time.sleep(1.0)               # let `stop` close the file
                break
            if proc.poll() is not None:
                err = "the game exited (code %s) before the script finished" % proc.returncode
                break
            time.sleep(0.5)
        else:
            err = "timed out"
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        release()
        os.remove(cfg)
    if not err and not os.path.isfile(made):
        err = "no demo was written (the game's log: %s)" % log_path
    if err:
        if os.path.isfile(made):
            os.remove(made)
        return err
    shutil.move(made, os.path.join(ddir, sc["demo"]))
    return ""


# ---------------------------------------------------------------- game state recordings

RECORDER_REAL = "main/gamex86_real.dll"     # where the recording DLL expects the original game DLL
RECORDER_LOG_ENV = "KPV_OUT"                # the recording DLL writes its log to the path in this variable


def gamestate_dir(store, st, name):
    return os.path.join(suite_dir(store, st), "gamestate", name)


def gamestate(st, game, store, name, recorder, only=None, timeout=180, force=False):
    """Play the generated scenarios' scripts on `game` (any build) with a recording game DLL in place of the install's
    own, and keep each scenario's game state log and demo under <store>/<suite>/gamestate/<name>/.

    The recording DLL is not part of kp-bench: it is given with --recorder. kp-bench copies the install's gamex86.dll
    beside it as gamex86_real.dll, puts the recorder in its place, sets KPV_OUT to the log path for each scenario, and
    puts the install back afterwards (the restore manifest covers an interruption). Two recordings (two builds, or the
    same build twice) are then compared with the recorder's own tool.
    """
    game = os.path.abspath(game)
    recorder = os.path.abspath(recorder)
    if not os.path.isfile(recorder):
        raise suite.SuiteError("%s: no such file" % recorder)
    gdll = os.path.join(game, "main", "gamex86.dll")
    if not os.path.isfile(gdll):
        raise suite.SuiteError("%s has no main\\gamex86.dll to wrap" % game)
    out = gamestate_dir(store, st, name)
    os.makedirs(out, exist_ok=True)
    meta_path = os.path.join(out, "gamestate.json")
    meta = load_json(meta_path, {})
    todo = [sc for sc in selected(st, only) if sc["generated"]]
    skipped = [sc["id"] for sc in selected(st, only) if not sc["generated"]]
    if skipped:
        log("not recorded (fixed demos, no script to play): %s" % ", ".join(skipped))
    if not force:
        have = [sc["id"] for sc in todo if os.path.exists(os.path.join(out, sc["id"] + ".log"))]
        if have:
            raise suite.SuiteError("%s already holds %s: use another --name, or --force" % (out, ", ".join(have)))
    hashes = install_hashes(game)
    meta.update({"install": game, "install_hashes": hashes, "recorder": recorder,
                 "recorder_sha256": sha256_file(recorder), "suite_version": st["version"], "kpbench": __version__})
    meta.setdefault("scenarios", {})
    failed = []
    with procs.Lock():
        if procs.game_running():
            raise procs.BusyError("Kingpin is running: close it first")
        from .install import Install
        inst = Install(game)
        inst.begin()
        try:
            inst.add_file(gdll, RECORDER_REAL)
            inst.replace_file("main/gamex86.dll", recorder)
            for sc in todo:
                logp = os.path.join(out, sc["id"] + ".log")
                for p in (logp, os.path.join(out, sc["demo"])):
                    if os.path.exists(p):
                        os.remove(p)
                env = dict(os.environ)
                env[RECORDER_LOG_ENV] = logp
                for k in [k for k in env if k.startswith("KPV_") and k != RECORDER_LOG_ENV]:
                    del env[k]                  # no bot, frame limit or trace dump from the caller's environment
                err = record_one(st, sc, game, out, timeout, env=env)
                inst.reset_run_state()
                if not err and not os.path.isfile(logp):
                    err = "the recorder wrote no log (is it a recording game DLL?)"
                rec = {"ok": not err, "map": sc["map"], "length": sc["length"],
                       "date": time.strftime("%Y-%m-%d %H:%M:%S")}
                if err:
                    rec["error"] = err
                    failed.append("%s: %s" % (sc["id"], err))
                    log("%s: FAILED: %s" % (sc["id"], err))
                else:
                    rec["log_sha256"] = sha256_file(logp)
                    log("%s: recorded %s (%d bytes)" % (sc["id"], os.path.basename(logp), os.path.getsize(logp)))
                meta["scenarios"][sc["id"]] = rec
                save_json(meta_path, meta)
        finally:
            problems = inst.end()
        for p in problems:
            failed.append("install not restored: %s" % p)
    save_json(meta_path, meta)
    return failed


# ---------------------------------------------------------------- demos in an install

class DemoPlacer:
    """Copies the suite's demos into an install's main/demos for a session and removes the copies afterwards.
    A different file of the same name in the install is an error: it is never overwritten."""

    def __init__(self, st, store, game):
        self.ddir = demos_dir(store, st)
        self.index = load_json(os.path.join(self.ddir, "demos.json"), {})
        self.dest = os.path.join(os.path.abspath(game), "main", "demos")
        self.added = []

    def place(self, demo):
        src = os.path.join(self.ddir, demo)
        if demo not in self.index or not os.path.isfile(src):
            raise suite.SuiteError("%s is not in the store: run `suite record` first" % demo)
        want = self.index[demo]["sha256"]
        if sha256_file(src) != want:
            raise suite.SuiteError("%s in the store does not match demos.json" % demo)
        dst = os.path.join(self.dest, demo)
        if os.path.isfile(dst):
            if sha256_file(dst) != want:
                raise suite.SuiteError("%s holds a different %s: move it away first" % (self.dest, demo))
            return want
        os.makedirs(self.dest, exist_ok=True)
        shutil.copyfile(src, dst)
        self.added.append(dst)
        return want

    def remove(self):
        for p in self.added:
            if os.path.isfile(p):
                os.remove(p)
        self.added = []


# ---------------------------------------------------------------- one capture session

def capture(game, demo, sc, settings, out, runs, capture_mode="gl", timeout=300, one_side=False):
    frames, every = frames_for(sc)
    a = argparse.Namespace(a=game, b=game, demo=demo, frames=",".join(map(str, frames)) if frames else None,
                           every=every, runs=runs, set=[list(x) for x in settings], config=None, out=out,
                           timeout=timeout, capture=capture_mode, capture_a=None, capture_b=None, count="depth",
                           wrap_gl=None, wrap_ref=None, window_interval=1.0, no_report=True, pictures_only=True,
                           one_side=one_side)
    rc = session.run_session(a)
    return rc, load_json(os.path.join(out, "meta.json"), {})


def shot_images(out, meta, frame):
    imgs = []
    for r in meta.get("runs", []):
        if r.get("kind") == "capture" and r.get("ok") and r.get("shot_dir"):
            p = os.path.join(out, r["shot_dir"], "kpshot_%d.tga" % frame)
            if os.path.isfile(p):
                imgs.append(imageio.read_tga(p))
    return imgs


def captured_frames(meta):
    return list(meta.get("frames") or [])


# ---------------------------------------------------------------- bake

def bake(st, game, store, ref, profile, only=None, runs=2, force=False, capture_mode="gl"):
    """Capture `game` as reference `ref` for one profile: 2 x runs pictures per frame (both sides of a session)."""
    if profile not in st["profiles"]:
        raise suite.SuiteError("no profile %r" % profile)
    p = st["profiles"][profile]
    if p["against"] != ref:
        log("note: profile %s compares against %r, not %r" % (profile, p["against"], ref))
    game = os.path.abspath(game)
    base = os.path.join(suite_dir(store, st), "refs", ref, profile)
    bake_path = os.path.join(base, "bake.json")
    rec = load_json(bake_path, None) or {"suite": st["suite"], "suite_version": st["version"], "ref": ref,
                                         "profile": profile, "scenarios": {}}
    hashes = install_hashes(game)
    if rec.get("install") and rec["install"] != hashes and not force:
        raise suite.SuiteError("%s was baked from a different install; use --force to replace it" % bake_path)
    rec.update(install=hashes, install_path=game, settings=suite.capture_settings(st, profile, False),
               resolution=[p["width"], p["height"]], tool_version=__version__,
               date=time.strftime("%Y-%m-%d %H:%M:%S"))
    placer = DemoPlacer(st, store, game)
    problems = []
    try:
        for sc in selected(st, only):
            out = os.path.join(base, sc["id"])
            if os.path.exists(os.path.join(out, "meta.json")):
                if not force:
                    log("%s: already baked (use --force to bake again)" % sc["id"])
                    continue
                shutil.rmtree(out)
            demo_hash = placer.place(sc["demo"])
            log("== %s %s: %s" % (ref, profile, sc["id"]))
            rc, meta = capture(game, sc["demo"], sc, rec["settings"], out, runs, capture_mode)
            err = check_capture(meta, out, p)
            if rc or err:
                problems.append("%s: %s" % (sc["id"], err or "capture failed (exit %d)" % rc))
            rec["scenarios"][sc["id"]] = {"demo": sc["demo"], "demo_sha256": demo_hash, "frames": captured_frames(meta),
                                         "ok": not (rc or err), "error": err}
            save_json(bake_path, rec)
    finally:
        placer.remove()
    return problems


def check_capture(meta, out, profile):
    """'' or what is wrong with a capture session (no pictures, wrong size)."""
    frames = captured_frames(meta)
    if not frames:
        return "no frames were captured"
    imgs = shot_images(out, meta, frames[0])
    if not imgs:
        return "frame %d was not saved" % frames[0]
    w, h = imgs[0].w, imgs[0].h
    if (w, h) != (profile["width"], profile["height"]):
        return "pictures are %dx%d, the profile wants %dx%d (check the profile's settings)" % (
            w, h, profile["width"], profile["height"])
    return ""


# ---------------------------------------------------------------- run (check a new build)

def run(st, game, store, out, profiles=None, only=None, runs=1, capture_mode="gl", jobs=None, quick=False):
    """Capture every scenario back to back; the comparisons run meanwhile in worker processes (`jobs` of them, default:
    the CPU count less two), one job per frame. The summary is saved whenever a scenario's last frame comes back.
    quick: the suite's `quick` group (its profiles, each with its scenarios), one game run per scenario (the
    reference's own repeat runs give the noise floor)."""
    if quick:
        if "quick" not in st["groups"]:
            raise suite.SuiteError("the suite has no `quick` group")
        only = only or "quick"
        profiles = profiles or ",".join(st["groups"]["quick"])
        runs = 1
    game = os.path.abspath(game)
    out = os.path.abspath(out)
    if os.path.exists(os.path.join(out, "summary.json")):
        raise suite.SuiteError("%s already holds a result: choose another --out" % out)
    names = profiles.split(",") if profiles else list(st["profiles"])
    for name in names:
        if name not in st["profiles"]:
            raise suite.SuiteError("no profile %r" % name)
    summary = {"suite": st["suite"], "suite_version": st["version"], "tool_version": __version__,
               "install": install_hashes(game), "install_path": game, "date": time.strftime("%Y-%m-%d %H:%M:%S"),
               "quick": bool(quick), "profiles": {}}
    jobs = jobs or max(1, (os.cpu_count() or 2) - 2)
    placer = DemoPlacer(st, store, game)
    pending = []                          # (label, row, [future per frame])
    with concurrent.futures.ProcessPoolExecutor(max_workers=jobs) as pool:
        try:
            for name in names:
                p = st["profiles"][name]
                base = os.path.join(suite_dir(store, st), "refs", p["against"], name)
                bake_rec = load_json(os.path.join(base, "bake.json"))
                if not bake_rec:
                    raise suite.SuiteError("profile %s: no baked reference %r (run `suite bake` first)" % (name, p["against"]))
                settings = suite.capture_settings(st, name, True)
                acc_base = accepted_dir(store, st, name)
                acc_rec = load_json(os.path.join(acc_base, "accepted.json"), {"scenarios": {}})
                prof = {"against": p["against"], "reference_install": bake_rec.get("install"), "settings": settings,
                        "scenarios": {}}
                summary["profiles"][name] = prof
                for sc in selected(st, only, name):
                    ref_sc = bake_rec["scenarios"].get(sc["id"])
                    row = {"demo": sc["demo"], "frames": []}
                    prof["scenarios"][sc["id"]] = row
                    if not ref_sc or not ref_sc.get("ok"):
                        row["error"] = "no usable reference for this scenario"
                        continue
                    demo_hash = placer.place(sc["demo"])
                    if demo_hash != ref_sc["demo_sha256"]:
                        row["error"] = "the reference was baked from another version of %s: bake again" % sc["demo"]
                        continue
                    sout = os.path.join(out, name, sc["id"])
                    log("== %s vs %s: %s" % (name, p["against"], sc["id"]))
                    rc, meta = capture(game, sc["demo"], sc, settings, sout, runs, capture_mode, one_side=quick)
                    if rc:
                        row["error"] = "capture failed (exit %d)" % rc
                    ref_dir = os.path.join(base, sc["id"])
                    ref_meta = load_json(os.path.join(ref_dir, "meta.json"), {})
                    diff_dir = os.path.join(out, name, sc["id"], "diff")
                    acc = acc_rec["scenarios"].get(sc["id"])
                    if acc and acc.get("demo_sha256") != demo_hash:
                        row["note"] = "approved differences ignored: they were made with another version of the demo"
                        acc = None
                    acc_dir = os.path.join(acc_base, sc["id"])
                    acc_meta = load_json(os.path.join(acc_dir, "meta.json"), {}) if acc else {}
                    futs = []
                    for f in ref_sc["frames"]:
                        known = acc["frames"].get(str(f)) if acc else None
                        if known:
                            futs.append(pool.submit(compare_one, acc_dir, acc_meta, sout, meta, f, diff_dir, known,
                                                    os.path.join(acc_dir, "approved", "diff_%d.png" % f)))
                        else:
                            futs.append(pool.submit(compare_one, ref_dir, ref_meta, sout, meta, f, diff_dir))
                    pending.append(("%s %s" % (name, sc["id"]), row, futs))
                    pending = collect(pending, summary, out, wait=False)
        finally:
            placer.remove()
        if pending:
            log("captures done; waiting for %d scenario comparisons" % len(pending))
        collect(pending, summary, out, wait=True)
    save_json(os.path.join(out, "summary.json"), summary)
    write_html(out, summary)
    return summary


def collect(pending, summary, out, wait):
    """Fills in the scenarios whose frames have all been compared (all of them with wait) and saves the summary.
    Returns the ones still running."""
    left = []
    for label, row, futs in pending:
        if not wait and not all(f.done() for f in futs):
            left.append((label, row, futs))
            continue
        row["frames"] = [f.result() for f in futs]
        row["verdict"] = worst([f["verdict"] for f in row["frames"]])
        log("   %s: %s" % (label, row["verdict"]))
        save_json(os.path.join(out, "summary.json"), summary)
    return left


def accepted_dir(store, st, profile):
    return os.path.join(suite_dir(store, st), "accepted", profile)


def accept(st, game, store, profile, only, reason, frames=None, capture_mode="gl"):
    """Approve the differences of `game` from the profile's reference: capture the scenarios (two pictures per frame),
    compare them with the reference and keep the frames that differ (or the given frames) as approved pictures, with
    the reason. Without `frames` a scenario's earlier approval is replaced; with `frames` those frames are added to it
    (each frame keeps its own reason). Returns {id: [frames]}."""
    if profile not in st["profiles"]:
        raise suite.SuiteError("no profile %r" % profile)
    if not only:
        raise suite.SuiteError("name the scenarios to accept (--only)")
    if not reason or not reason.strip():
        raise suite.SuiteError("give the reason for the difference (--reason)")
    p = st["profiles"][profile]
    game = os.path.abspath(game)
    base = os.path.join(suite_dir(store, st), "refs", p["against"], profile)
    bake_rec = load_json(os.path.join(base, "bake.json"))
    if not bake_rec:
        raise suite.SuiteError("profile %s: no baked reference %r" % (profile, p["against"]))
    acc_base = accepted_dir(store, st, profile)
    acc_path = os.path.join(acc_base, "accepted.json")
    acc_rec = load_json(acc_path, {"suite": st["suite"], "profile": profile, "scenarios": {}})
    settings = suite.capture_settings(st, profile, True)
    placer = DemoPlacer(st, store, game)
    done = {}
    try:
        for sc in selected(st, only, profile):
            ref_sc = bake_rec["scenarios"].get(sc["id"])
            if not ref_sc or not ref_sc.get("ok"):
                raise suite.SuiteError("%s: no usable reference" % sc["id"])
            demo_hash = placer.place(sc["demo"])
            if demo_hash != ref_sc["demo_sha256"]:
                raise suite.SuiteError("%s: the reference was baked from another version of %s" % (sc["id"], sc["demo"]))
            out = os.path.join(acc_base, sc["id"])
            tmp = out + ".new"
            if os.path.exists(tmp):
                shutil.rmtree(tmp)
            log("== accept %s %s" % (profile, sc["id"]))
            rc, meta = capture(game, sc["demo"], sc, settings, tmp, 1, capture_mode)
            if rc:
                raise suite.SuiteError("%s: capture failed (exit %d)" % (sc["id"], rc))
            ref_dir = os.path.join(base, sc["id"])
            ref_meta = load_json(os.path.join(ref_dir, "meta.json"), {})
            want = {int(x) for x in frames} if frames else None
            keep = []
            for f in ref_sc["frames"]:
                rec = compare_one(ref_dir, ref_meta, tmp, meta, f, os.path.join(tmp, "approved"))
                if (want is not None and f in want) or (want is None and rec["verdict"] == "DIFFERENT"):
                    keep.append(f)
            if os.path.exists(out):
                shutil.rmtree(out)
            if not keep:
                shutil.rmtree(tmp)
                acc_rec["scenarios"].pop(sc["id"], None)
                log("   %s: no frame differs from the reference; nothing approved" % sc["id"])
                continue
            os.replace(tmp, out)
            old = acc_rec["scenarios"].get(sc["id"], {})
            fr = dict(old.get("frames", {})) if want is not None and old.get("demo_sha256") == demo_hash else {}
            fr.update({str(f): reason.strip() for f in keep})
            acc_rec["scenarios"][sc["id"]] = {"demo_sha256": demo_hash, "frames": fr,
                                              "install": install_hashes(game), "date": time.strftime("%Y-%m-%d %H:%M:%S")}
            done[sc["id"]] = keep
            log("   %s: approved frames %s" % (sc["id"], ", ".join(map(str, keep))))
            save_json(acc_path, acc_rec)
    finally:
        placer.remove()
    save_json(acc_path, acc_rec)
    return done


ORDER = ["DIFFERENT", "MISSING", "UNALIGNED", "UNCLEAR", "KNOWN", "TINY", "SAME"]


def worst(verdicts):
    if not verdicts:
        return "MISSING"
    return min(verdicts, key=lambda v: ORDER.index(v) if v in ORDER else 0)


def compare_one(ref_dir, ref_meta, new_dir, new_meta, f, diff_dir, known=None, approved_diff=None):
    """One frame's comparison record (runs in a worker process during `suite run`). known: the reason of an approved
    difference; ref_dir is then the approved pictures, and an unchanged frame is KNOWN."""
    ref_imgs = shot_images(ref_dir, ref_meta, f)
    new_imgs = shot_images(new_dir, new_meta, f)
    rec = compare.compare_frame(ref_imgs, new_imgs)
    rec["frame"] = f
    rec["time"] = round((f - 1) / suite.DEMO_RATE, 3)
    if known:
        rec["known"] = known
        if approved_diff and os.path.isfile(approved_diff):
            rec["approved_diff"] = approved_diff
        if rec["verdict"] in ("SAME", "TINY"):
            rec["verdict"] = "KNOWN"
            return rec
        if rec["verdict"] == "DIFFERENT":
            rec["changed_from"] = "the approved picture"
    if rec["verdict"] in ("DIFFERENT", "TINY") and ref_imgs and new_imgs and "note" not in rec:
        os.makedirs(diff_dir, exist_ok=True)
        p = os.path.join(diff_dir, "diff_%d.png" % f)
        with open(p, "wb") as fh:
            fh.write(imageio.png_bytes(compare.diff_image(ref_imgs[0], new_imgs[0]), level=1))
        rec["diff"] = os.path.relpath(p, os.path.dirname(os.path.dirname(os.path.dirname(diff_dir))))
    return rec


def headline(summary):
    lines = []
    for name, prof in summary["profiles"].items():
        counts = {}
        for sid, row in prof["scenarios"].items():
            v = "ERROR" if row.get("error") and not row.get("frames") else row.get("verdict", "MISSING")
            counts.setdefault(v, []).append(sid)
        bad = counts.get("DIFFERENT", []) + counts.get("ERROR", []) + counts.get("MISSING", [])
        lines.append("%s vs %s: %s" % (name, prof["against"], ", ".join(
            "%d %s" % (len(v), k) for k, v in sorted(counts.items(), key=lambda kv: ORDER.index(kv[0]) if kv[0] in ORDER else -1))))
        if bad:
            lines.append("  look at: " + ", ".join(bad))
    return lines


def write_html(out, summary):
    e = html.escape
    parts = ["<!doctype html><meta charset='utf-8'><title>kp-bench suite %s</title>" % e(summary["suite"]),
             "<style>body{font:14px system-ui,sans-serif;margin:16px;background:#fff;color:#111}"
             "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:3px 6px;text-align:left}"
             ".DIFFERENT,.ERROR,.MISSING{background:#fdd}.UNCLEAR,.UNALIGNED{background:#ffd}.SAME,.TINY{background:#dfd}"
             ".KNOWN{background:#def}"
             "img{max-width:480px}</style>",
             "<h1>kp-bench suite %s</h1><p>%s, %s</p>" % (e(summary["suite"]), e(summary["install_path"]), e(summary["date"])),
             "<pre>%s</pre>" % e("\n".join(headline(summary)))]
    for name, prof in summary["profiles"].items():
        parts.append("<h2>%s vs %s</h2><table><tr><th>scenario</th><th>verdict</th><th>frames</th></tr>" % (
            e(name), e(prof["against"])))
        for sid, row in prof["scenarios"].items():
            v = "ERROR" if row.get("error") and not row.get("frames") else row.get("verdict", "MISSING")
            cells = " ".join("<span class='%s'%s>%.2fs %s</span>%s%s" % (
                e(f["verdict"]), " title='%s'" % e(f["known"]) if f.get("known") else "", f["time"], e(f["verdict"]),
                " <a href='%s'>diff</a>" % e(f["diff"].replace(os.sep, "/")) if f.get("diff") else "",
                " <a href='file:///%s'>approved</a>" % e(f["approved_diff"].replace(os.sep, "/")) if f.get("approved_diff") else "")
                for f in row.get("frames", []))
            parts.append("<tr><td>%s</td><td class='%s'>%s%s</td><td>%s</td></tr>" % (
                e(sid), e(v), e(v), "<br>" + e(row["error"]) if row.get("error") else "", cells))
        parts.append("</table>")
    with open(os.path.join(out, "summary.html"), "w", encoding="utf-8") as f:
        f.write("\n".join(parts))
