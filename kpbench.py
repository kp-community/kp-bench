#!/usr/bin/env python3
"""kp-bench: compare two Kingpin: Life of Crime installs by playing a demo (frame rate and screenshots).

  kpbench.py run    --a DIR_A --b DIR_B --demo NAME.dm2 [--frames 100,200 | --every N] [--runs N] [--set CVAR VALUE ...]
  kpbench.py report OUTDIR
  kpbench.py diff   DIR_A DIR_B [--out DIR] [--tolerance N]
  kpbench.py restore --game DIR
  kpbench.py suite  check SUITE.yaml | script SUITE.yaml ID [--out DIR]
  kpbench.py suite  record SUITE.yaml --game RETAIL --store DIR
  kpbench.py suite  gamestate SUITE.yaml --game DIR --store DIR --name NAME --recorder DLL
  kpbench.py suite  bake SUITE.yaml --game DIR --store DIR --ref NAME --profile P [--recorder DLL]
  kpbench.py suite  run SUITE.yaml --game NEW --store DIR --out DIR [--quick] [--recorder DLL]
  kpbench.py suite  accept SUITE.yaml --game NEW --store DIR --profile P --only IDS --reason TEXT [--frames N,N]

Standard library only (Python 3.10+). Windows. If numpy is installed the picture comparison uses it (much faster, same numbers).
"""
import argparse
import glob
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from kpb import __version__, compare, imageio, report, session  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kpbench", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version="kp-bench " + __version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="play a demo on two installs and collect frame rates and screenshots")
    r.add_argument("--a", required=True, help="install folder A (kingpin.exe, ref_gl.dll, main/)")
    r.add_argument("--b", required=True, help="install folder B (may be the same folder as A)")
    r.add_argument("--demo", required=True, help="demo file name in main/demos, e.g. demo1.dm2")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--frames", help="world frames to capture, comma-separated, counted from 1 (e.g. 50,100,150)")
    g.add_argument("--every", type=int, help="capture every Nth frame (a first run without capture counts the frames)")
    r.add_argument("--runs", type=int, default=3, help="runs per side (default 3; the noise floor needs at least 2)")
    r.add_argument("--set", nargs=2, action="append", metavar=("CVAR", "VALUE"), help="pass +set CVAR VALUE to the game (repeatable)")
    r.add_argument("--config", help="a test settings file (lines `set NAME VALUE`), applied identically to both sides on top of each "
                                     "install's own config, before the renderer starts; --set values are applied after it")
    r.add_argument("--out", default="kpbench-out", help="result folder (default ./kpbench-out)")
    r.add_argument("--timeout", type=float, default=300, help="seconds allowed per run (default 300)")
    r.add_argument("--capture", choices=session.MODES, default="gl",
                   help="gl: OpenGL proxy via gl_driver, installs stay untouched (default); ref: replace the renderer with a "
                        "wrapper (exact frame counting, for installs without patches that check ref_gl.dll); window: experimental screen grabs")
    r.add_argument("--capture-a", choices=session.MODES, help="capture mode for side A only")
    r.add_argument("--capture-b", choices=session.MODES, help="capture mode for side B only")
    r.add_argument("--count", choices=("depth", "world", "swap"), default="depth",
                   help="gl mode: count frames that enable the depth test (default), frames that call glFrustum, or every buffer swap")
    r.add_argument("--wrap-gl", help="path of kpshot_opengl32.dll (default wrap/kpshot_opengl32.dll)")
    r.add_argument("--wrap-ref", help="path of kpshot.dll (default wrap/kpshot.dll)")
    r.add_argument("--window-interval", type=float, default=1.0, help="window mode: seconds between grabs")
    r.add_argument("--no-report", action="store_true", help="do not write report.html / report.json afterwards")

    p = sub.add_parser("report", help="write report.html and report.json for a result folder")
    p.add_argument("out")
    p.add_argument("--k", type=float, default=compare.K_DEFAULT, help="noise margin (default %g)" % compare.K_DEFAULT)
    p.add_argument("--mad-floor", type=float, default=compare.MAD_FLOOR_DEFAULT)
    p.add_argument("--changed-floor", type=float, default=compare.CHANGED_FLOOR_DEFAULT)
    p.add_argument("--align-gross", type=float, default=report.ALIGN_GROSS_DEFAULT)

    d = sub.add_parser("diff", help="compare two folders of kpshot_N.tga screenshots")
    d.add_argument("a")
    d.add_argument("b")
    d.add_argument("--out", help="write diff_N.png here")
    d.add_argument("--tolerance", type=int, default=0, help="channel difference counted as equal (default 0)")

    s = sub.add_parser("restore", help="restore an install from the manifest an interrupted run left behind")
    s.add_argument("--game", required=True, nargs="+", metavar="DIR", help="install folder(s)")
    s.add_argument("--accept", action="store_true", help="drop the manifest even if some files differ from before the session "
                                                         "(you changed them yourself)")

    u = sub.add_parser("suite", help="check a suite file, or write the console script that records a scenario's demo")
    usub = u.add_subparsers(dest="suite_cmd", required=True)
    uc = usub.add_parser("check", help="read and check a suite file; list its scenarios")
    uc.add_argument("file")
    us = usub.add_parser("script", help="write kpb_rec_ID.cfg, the console script that records scenario ID")
    us.add_argument("file")
    us.add_argument("id")
    us.add_argument("--out", default=".", help="folder to write the script to (default: here)")
    ur = usub.add_parser("record", help="record the suite's demos on a retail install and keep them in the store")
    ur.add_argument("file")
    ur.add_argument("--game", required=True, help="the retail install to record on")
    ur.add_argument("--store", required=True, help="folder for the suite's demos and references (keep it out of any repository)")
    ur.add_argument("--only", help="comma-separated scenario ids or group names")
    ug = usub.add_parser("gamestate", help="play the suite's scripts on any build with a recording game DLL in place of the "
                                           "install's own, and keep each scenario's game state log")
    ug.add_argument("file")
    ug.add_argument("--game", required=True, help="the install to play on (any build)")
    ug.add_argument("--store", required=True)
    ug.add_argument("--name", required=True, help="name of this recording, e.g. 1.21 or 1.22-rc2 (a folder in the store)")
    ug.add_argument("--recorder", required=True, help="the recording gamex86.dll (it loads the original as gamex86_real.dll "
                                                      "and writes its log to %%KPV_OUT%%)")
    ug.add_argument("--only", help="comma-separated scenario ids or group names")
    ug.add_argument("--force", action="store_true", help="record again over existing logs of the same name")
    ub = usub.add_parser("bake", help="capture an install's pictures as a named reference for one profile")
    ub.add_argument("file")
    ub.add_argument("--game", required=True)
    ub.add_argument("--store", required=True)
    ub.add_argument("--ref", required=True, help="reference name, e.g. retail or patch (profiles name it in `against`)")
    ub.add_argument("--profile", required=True)
    ub.add_argument("--only", help="comma-separated scenario ids or group names")
    ub.add_argument("--runs", type=int, default=2, help="sessions per scenario; each gives two pictures per frame (default 2)")
    ub.add_argument("--force", action="store_true", help="bake again over existing pictures")
    ub.add_argument("--capture", choices=session.MODES, default="gl")
    ub.add_argument("--recorder", help="a recording gamex86.dll: also record the reference's game state (each scenario "
                                       "played live twice; kept only when both plays are identical)")
    ua = usub.add_parser("accept", help="approve a build's differences from a reference: its own pictures of those frames "
                                        "become what later runs check (KNOWN while unchanged)")
    ua.add_argument("file")
    ua.add_argument("--game", required=True, help="the install whose pictures are approved")
    ua.add_argument("--store", required=True)
    ua.add_argument("--profile", required=True)
    ua.add_argument("--only", required=True, help="comma-separated scenario ids or group names")
    ua.add_argument("--reason", required=True, help="why these frames differ (shown in every report)")
    ua.add_argument("--frames", help="comma-separated frame numbers to approve (default: the frames that differ)")
    ua.add_argument("--capture", choices=session.MODES, default="gl")
    uu = usub.add_parser("run", help="capture a new build and compare it with the baked references")
    uu.add_argument("file")
    uu.add_argument("--game", required=True, help="the install to check")
    uu.add_argument("--store", required=True)
    uu.add_argument("--out", required=True, help="result folder (summary.html)")
    uu.add_argument("--profiles", help="comma-separated profiles (default: all)")
    uu.add_argument("--only", help="comma-separated scenario ids or group names")
    uu.add_argument("--runs", type=int, default=1, help="sessions per scenario (default 1: two pictures per frame)")
    uu.add_argument("--capture", choices=session.MODES, default="gl")
    uu.add_argument("--quick", action="store_true", help="the suite's quick group, one game run per scenario: a check "
                                                         "for after every change (the full run before publishing)")
    uu.add_argument("--jobs", type=int, help="comparison worker processes, run while the next scenario captures "
                                             "(default: CPU count less two)")
    uu.add_argument("--recorder", help="a recording gamex86.dll: also play each scenario live and compare its game state "
                                       "with the reference's (bake the reference with the same --recorder)")

    a = ap.parse_args(argv)
    if a.cmd == "suite":
        return cmd_suite(a)
    if a.cmd == "run":
        if os.path.exists(os.path.join(a.out, "meta.json")):
            raise SystemExit("%s already holds a result: choose another --out" % os.path.abspath(a.out))
        rc = session.run_session(a)
        if not a.no_report and os.path.exists(os.path.join(a.out, "meta.json")):
            res = report.write_reports(os.path.abspath(a.out))
            print("\n".join(res["headline"]))
            print("report: " + os.path.join(os.path.abspath(a.out), "report.html"))
        return rc
    if a.cmd == "report":
        res = report.write_reports(os.path.abspath(a.out), k=a.k, mad_floor=a.mad_floor, changed_floor=a.changed_floor,
                                   align_gross=a.align_gross)
        print("\n".join(res["headline"]))
        print("report: " + os.path.join(os.path.abspath(a.out), "report.html"))
        return 0
    if a.cmd == "diff":
        return cmd_diff(a)
    if a.cmd == "restore":
        from kpb import procs
        from kpb.install import InstallError, restore_from_state
        try:
            with procs.Lock():
                rc = 0
                for g in a.game:
                    try:
                        pr = restore_from_state(os.path.abspath(g), later=True, accept=a.accept)
                        print(g + (": restored" if not pr else ": restored with problems:\n  " + "\n  ".join(pr)))
                        rc |= bool(pr)
                    except InstallError as e:
                        print("error: %s" % e, file=sys.stderr)
                        rc = 1
                return rc
        except procs.BusyError as e:
            print("error: %s" % e, file=sys.stderr)
            return 1


def cmd_suite(a):
    from kpb import suite
    try:
        st = suite.load(a.file)
        if a.suite_cmd == "check":
            print("%s v%s: %d scenarios, profiles %s" % (st["suite"], st["version"], len(st["scenarios"]),
                                                       ", ".join("%s (%dx%d vs %s)" % (k, p["width"], p["height"], p["against"])
                                                                 for k, p in st["profiles"].items())))
            for row in suite.describe(st):
                print(row)
            for name, g in st["groups"].items():
                print("group %s: %s" % (name, "; ".join("%s: %s" % (p, ", ".join(v)) for p, v in g.items())))
            todo = sorted(k for k, v in st["starts"].items() if not v["moves"])
            if todo:
                print("starts without moves (the map's spawn point is used): " + ", ".join(todo))
            return 0
        if a.suite_cmd in ("record", "gamestate", "bake", "run", "accept"):
            return cmd_suite_game(a, st)
        text = suite.record_script(st, a.id)
    except suite.SuiteError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, "kpb_rec_%s.cfg" % a.id)
    with open(path, "wb") as f:
        text = text.encode("ascii")
        f.write(text)
    print(path)
    return 0


def cmd_suite_game(a, st):
    from kpb import procs, suiterun
    try:
        if a.suite_cmd == "record":
            failed = suiterun.record(st, a.game, a.store, a.only)
        elif a.suite_cmd == "gamestate":
            failed = suiterun.gamestate(st, a.game, a.store, a.name, a.recorder, a.only, force=a.force)
            print("logs: " + suiterun.gamestate_dir(a.store, st, a.name))
        elif a.suite_cmd == "bake":
            failed = suiterun.bake(st, a.game, a.store, a.ref, a.profile, a.only, a.runs, a.force, a.capture, a.recorder)
        elif a.suite_cmd == "accept":
            done = suiterun.accept(st, a.game, a.store, a.profile, a.only, a.reason,
                                   a.frames.split(",") if a.frames else None, a.capture)
            print("approved: " + ("; ".join("%s %s" % (k, ",".join(map(str, v))) for k, v in done.items()) or "nothing"))
            return 0
        else:
            summary = suiterun.run(st, a.game, a.store, a.out, a.profiles, a.only, a.runs, a.capture, a.jobs, a.quick,
                                   a.recorder)
            for line in suiterun.headline(summary):
                print(line)
            print("report: " + os.path.join(os.path.abspath(a.out), "summary.html"))
            bad = [r for p in summary["profiles"].values() for r in p["scenarios"].values()
                   if r.get("error") or r.get("verdict") in ("DIFFERENT", "MISSING")]
            return 1 if bad or suiterun.gamestate_bad(summary) else 0
    except procs.BusyError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    for f in failed:
        print("FAILED: " + f, file=sys.stderr)
    return 1 if failed else 0


def cmd_diff(a):
    frames = {}
    for pth in glob.glob(os.path.join(a.a, "kpshot_*.tga")):
        n = int(re.search(r"kpshot_(\d+)\.tga$", pth).group(1))
        q = os.path.join(a.b, os.path.basename(pth))
        if os.path.exists(q):
            frames[n] = (pth, q)
    if not frames:
        print("no kpshot_N.tga frames in common", file=sys.stderr)
        return 2
    if a.out:
        os.makedirs(a.out, exist_ok=True)
    bad = 0
    for n in sorted(frames):
        ia, ib = imageio.read_tga(frames[n][0]), imageio.read_tga(frames[n][1])
        m = compare.pair_metrics(ia, ib, a.tolerance)
        if m is None:
            print("frame %d: sizes differ (%dx%d vs %dx%d)" % (n, ia.w, ia.h, ib.w, ib.h))
            bad += 1
            continue
        print("frame %d: %d of %d pixels differ (%.3f%%), max %d, mean %.4f" % (
            n, m["changed"], m["pixels"], 100 * m["changed_frac"], m["max"], m["mad"]))
        if m["changed"]:
            bad += 1
        if a.out:
            imageio.write_png(os.path.join(a.out, "diff_%d.png" % n), compare.diff_image(ia, ib))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
