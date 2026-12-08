"""Suite files (suites/*.yaml): load, check, and turn each scenario into the console script that records its demo."""
import os
import re

from . import yamlmini

# Recording settings. With fixedtime 10 every frame is 10 ms of game time; with cl_maxfps 1000 the client frame runs in
# every frame, and the console buffer is run twice per frame (main loop and client frame), so one `wait` is 5 ms:
# 200 waits per second. Measured on the retail 1.21 engine (2026-12-06): 1000 waits at 10 deg/s turned 49-50 degrees,
# the same in three runs; the mouse must be off (in_mouse 0) or it turns the view too.
RECORD_SET = [("fixedtime", "10"), ("cl_maxfps", "100"), ("in_mouse", "0"), ("vid_fullscreen", "0"),
              ("developer", "1"), ("logfile", "2"),
              ("fov", "90")]   # the game's give command works only with developer 1; fov: the original's (a newer engine's default can differ, and the game keeps it)
WAITS_PER_SECOND = 200
TAP = 0.05                 # seconds a tapped button is held
LOAD_SETTLE = 5            # seconds after +map before anything else (the client connects over several frames)
PRE_RECORD = 1             # seconds between the setup and the start of the recording
DONE = "KPBENCH_DONE"

_MOVES = {"forward": "forward", "back": "back", "up": "moveup", "down": "movedown",
          "left": "moveleft", "right": "moveright"}


class SuiteError(ValueError):
    pass


def _num(s, what):
    try:
        v = float(s)
    except (TypeError, ValueError):
        raise SuiteError("%s: %r is not a number" % (what, s))
    if v < 0:
        raise SuiteError("%s: %r is negative" % (what, s))
    return v


def parse_step(step, where):
    """One step -> ("hold", s) | ("turn", degrees, s) | ("look", degrees, s) | ("move", key, s) | ("tap", button) |
    ("cmd", text)."""
    if not isinstance(step, str) or not step.strip():
        raise SuiteError("%s: a step must be text, got %r" % (where, step))
    w = step.split()
    if w[0] == "hold":
        if len(w) != 2:
            raise SuiteError("%s: 'hold S' takes one number" % where)
        return ("hold", _num(w[1], where))
    if w[0] in ("turn", "look"):
        if len(w) != 4 or w[2] != "in":
            raise SuiteError("%s: write '%s D in S'" % (where, w[0]))
        try:
            d = float(w[1])
        except ValueError:
            raise SuiteError("%s: %r is not a number" % (where, w[1]))
        s = _num(w[3], where)
        if s == 0:
            raise SuiteError("%s: a %s needs a time above 0" % (where, w[0]))
        return (w[0], d, s)
    if w[0] == "tap":
        if len(w) != 2 or not re.match(r"^[a-z]+$", w[1]):
            raise SuiteError("%s: write 'tap BUTTON', e.g. 'tap attack'" % where)
        return ("tap", w[1])
    if w[0] in _MOVES and len(w) == 2 and re.match(r"^\d+(\.\d+)?$", w[1]):
        return ("move", _MOVES[w[0]], _num(w[1], where))
    if any(c in step for c in ';"\n'):
        raise SuiteError("%s: %r: one command per step, no ; or quotes" % (where, step))
    return ("cmd", step.strip())


def shot_times(spec, where):
    if isinstance(spec, list):
        times = [_num(t, where) for t in spec]
    elif isinstance(spec, dict):
        unknown = set(spec) - {"every", "from", "to"}
        if unknown or "every" not in spec:
            raise SuiteError("%s: shots as a mapping takes every, from and to" % where)
        every, start = _num(spec["every"], where), _num(spec.get("from", 0), where)
        if every <= 0:
            raise SuiteError("%s: every must be above 0" % where)
        if "to" not in spec:
            return {"every": every, "from": start}          # open end: up to the end of the demo
        end, times, k = _num(spec["to"], where), [], 0
        while start + k * every <= end + 1e-9:
            times.append(round(start + k * every, 4))
            k += 1
    else:
        raise SuiteError("%s: shots must be a list of times or {every, from, to}" % where)
    if not times:
        raise SuiteError("%s: no shots" % where)
    return sorted(set(times))


def steps_length(steps):
    t = 0.0
    for st in steps:
        if st[0] == "hold":
            t += st[1]
        elif st[0] in ("turn", "look", "move"):
            t += st[-1]
        elif st[0] == "tap":
            t += TAP
    return t


def load(path):
    try:
        doc = yamlmini.load(path)
    except yamlmini.YamlError as e:
        raise SuiteError("%s: %s" % (path, e))
    return check(doc, path)


def check(doc, path="suite"):
    if not isinstance(doc, dict):
        raise SuiteError("%s: the file must be a mapping" % path)
    for k in ("suite", "version", "profiles", "scenarios"):
        if k not in doc:
            raise SuiteError("%s: missing %r" % (path, k))
    unknown = set(doc) - {"suite", "version", "classic_look", "profiles", "starts", "weapon_setup", "scenarios", "groups"}
    if unknown:
        raise SuiteError("%s: unknown keys %s" % (path, sorted(unknown)))
    out = {"suite": str(doc["suite"]), "version": doc["version"], "classic_look": {}, "profiles": {}, "starts": {},
           "setup": [], "scenarios": [], "groups": {}}
    for k, v in (doc.get("classic_look") or {}).items():
        out["classic_look"][str(k)] = str(v)
    for name, p in doc["profiles"].items():
        where = "profile %s" % name
        if (not isinstance(p, dict) or set(p) - {"resolution", "against", "ref_set", "new_set"}
                or "resolution" not in p or "against" not in p):
            raise SuiteError("%s: needs resolution and against (and optionally ref_set, new_set)" % where)
        m = re.match(r"^(\d+)x(\d+)$", str(p["resolution"]))
        if not m:
            raise SuiteError("%s: resolution must look like 1600x1200" % where)
        sets = {}
        for key in ("ref_set", "new_set"):
            v = p.get(key) or {}
            if not isinstance(v, dict):
                raise SuiteError("%s: %s must be a mapping of settings" % (where, key))
            sets[key] = [(str(k), str(x)) for k, x in v.items()]
        out["profiles"][str(name)] = {"width": int(m.group(1)), "height": int(m.group(2)), "against": str(p["against"]),
                                      "ref_set": sets["ref_set"], "new_set": sets["new_set"]}
    for name, s in (doc.get("starts") or {}).items():
        where = "start %s" % name
        if not isinstance(s, dict) or "map" not in s:
            raise SuiteError("%s: needs a map" % where)
        out["starts"][str(name)] = {"map": str(s["map"]),
                                    "moves": [parse_step(x, where) for x in (s.get("moves") or [])]}
    out["setup"] = [parse_step(x, "weapon_setup") for x in (doc.get("weapon_setup") or [])]
    seen = set()
    for i, sc in enumerate(doc["scenarios"]):
        where = "scenario %d" % (i + 1)
        if not isinstance(sc, dict) or "id" not in sc:
            raise SuiteError("%s: needs an id" % where)
        sid = str(sc["id"])
        where = "scenario %s" % sid
        if not re.match(r"^[a-z0-9_]+$", sid):
            raise SuiteError("%s: ids use a-z, 0-9 and _ only" % where)
        if sid in seen:
            raise SuiteError("%s: duplicate id" % where)
        seen.add(sid)
        if "demo" in sc:                                   # an existing demo, not generated
            if set(sc) - {"id", "demo", "shots"}:
                raise SuiteError("%s: a fixed demo takes only id, demo and shots" % where)
            out["scenarios"].append({"id": sid, "demo": str(sc["demo"]), "generated": False,
                                     "shots": shot_times(sc.get("shots"), where)})
            continue
        if set(sc) - {"id", "start", "setup", "do", "shots"} or "start" not in sc or "do" not in sc:
            raise SuiteError("%s: needs start and do (and optionally setup, shots)" % where)
        if sc["start"] not in out["starts"]:
            raise SuiteError("%s: unknown start %r" % (where, sc["start"]))
        steps = [parse_step(x, where) for x in sc["do"]]
        # no shots: a game state scene (played live with --recorder; no pictures, no recorded demo needed)
        shots = shot_times(sc["shots"], where) if sc.get("shots") is not None else None
        length = steps_length(steps)
        if isinstance(shots, list) and shots[-1] > length:
            raise SuiteError("%s: shot at %g s is after the end of the demo (%g s)" % (where, shots[-1], length))
        setup = None
        if "setup" in sc:                                  # replaces the suite's weapon_setup for this scene
            if not isinstance(sc["setup"], list):
                raise SuiteError("%s: setup must be a list of steps ([] for none)" % where)
            setup = [parse_step(x, where) for x in sc["setup"]]
        out["scenarios"].append({"id": sid, "demo": "kpb_%s.dm2" % sid, "generated": True, "start": str(sc["start"]),
                                 "map": out["starts"][sc["start"]]["map"], "steps": steps, "shots": shots,
                                 "length": length, "setup": setup})
    for name, g in (doc.get("groups") or {}).items():
        where = "group %s" % name
        if not re.match(r"^[a-z0-9_]+$", str(name)) or str(name) in seen:
            raise SuiteError("%s: a name of a-z, 0-9 and _ that is not also a scenario id" % where)
        if not isinstance(g, dict) or not g or not all(isinstance(v, list) and v for v in g.values()):
            raise SuiteError("%s: needs a list of scenario ids per profile" % where)
        bad = [str(p) for p in g if str(p) not in out["profiles"]]
        bad += [str(x) for v in g.values() for x in v if str(x) not in seen]
        if bad:
            raise SuiteError("%s: unknown %s" % (where, ", ".join(bad)))
        out["groups"][str(name)] = {str(p): [str(x) for x in v] for p, v in g.items()}
    return out


def _waits(seconds):
    """Wait aliases for a time, as kpw1 / kpw10 / kpw100 / kpw1000 calls (one wait = one fixedtime frame)."""
    n = int(round(seconds * WAITS_PER_SECOND))
    out = []
    for unit in (1000, 100, 10, 1):
        out += ["kpw%d" % unit] * (n // unit)
        n %= unit
    return out


def _emit(step):
    kind = step[0]
    if kind == "hold":
        return _waits(step[1])
    if kind == "turn":
        d, s = step[1], step[2]
        key = "right" if d >= 0 else "left"
        return ["set cl_yawspeed %g" % (abs(d) / s), "+" + key] + _waits(s) + ["-" + key, "set cl_yawspeed 140"]
    if kind == "look":
        d, s = step[1], step[2]
        key = "lookdown" if d >= 0 else "lookup"
        return ["set cl_pitchspeed %g" % (abs(d) / s), "+" + key] + _waits(s) + ["-" + key, "set cl_pitchspeed 150"]
    if kind == "tap":
        return ["+" + step[1]] + _waits(TAP) + ["-" + step[1]]
    if kind == "move":
        return ["+" + step[1]] + _waits(step[2]) + ["-" + step[1]]
    return [step[1]]


def record_args(suite, sid):
    """Command line for kingpin.exe that records scenario sid (its script must be in main/ as kpb_rec_ID.cfg)."""
    sc = next(s for s in suite["scenarios"] if s["id"] == sid)
    args = []
    for k, v in RECORD_SET:
        args += ["+set", k, v]
    return args + ["+map", sc["map"], "+exec", "kpb_rec_%s.cfg" % sid]


def capture_settings(suite, profile, new_build):
    """Settings for a picture run: the profile's reference settings, or for the new build the classic look and then
    the profile's new_set (which wins)."""
    p = suite["profiles"][profile]
    if not new_build:
        return list(p["ref_set"])
    return list(suite["classic_look"].items()) + list(p["new_set"])


def record_script(suite, sid):
    """The console script that records one scenario's demo (see record_args for the command line)."""
    sc = next((s for s in suite["scenarios"] if s["id"] == sid), None)
    if sc is None:
        raise SuiteError("no scenario %r" % sid)
    if not sc["generated"]:
        raise SuiteError("scenario %s plays %s, which is not generated" % (sid, sc["demo"]))
    lines = ["// kp-bench: records demos/%s (suite %s, scenario %s, map %s). Generated; do not edit."
             % (sc["demo"], suite["suite"], sid, sc["map"]),
             "// Run with %s: %d waits per second." % (" ".join("+set %s %s" % kv for kv in RECORD_SET), WAITS_PER_SECOND),
             'alias kpw1 "wait"',
             'alias kpw10 "wait;wait;wait;wait;wait;wait;wait;wait;wait;wait"',
             'alias kpw100 "kpw10;kpw10;kpw10;kpw10;kpw10;kpw10;kpw10;kpw10;kpw10;kpw10"',
             'alias kpw1000 "kpw100;kpw100;kpw100;kpw100;kpw100;kpw100;kpw100;kpw100;kpw100;kpw100"']
    body = _waits(LOAD_SETTLE)
    for st in suite["starts"][sc["start"]]["moves"]:
        body += _emit(st)
    for st in (sc["setup"] if sc.get("setup") is not None else suite["setup"]):
        body += _emit(st)
    body += _waits(PRE_RECORD)
    body.append("record %s" % sc["demo"][:-4])
    for st in sc["steps"]:
        body += _emit(st)
    # no quit: the recorder kills the game after DONE, so it never rewrites config.cfg
    body += ["stop", "echo " + DONE]
    return "\n".join(lines + body) + "\n"


DEMO_RATE = 10             # a demo holds one server frame per 100 ms, and a timedemo draws one picture per server frame


def frame_for(t):
    """World frame (counted from 1) that shows demo time t in a timedemo: one frame per 100 ms server frame.
    Measured 2026-12-06: an 8 s recording plays 81 frames, a 23 s one 231."""
    return int(round(t * DEMO_RATE)) + 1


def describe(suite):
    rows = []
    for sc in suite["scenarios"]:
        sh = sc["shots"]
        n = len(sh) if isinstance(sh, list) else ("every %gs" % sh["every"]) if sh else "none (game state only)"
        where = "%s @ %s, %.1f s" % (sc["map"], sc["start"], sc["length"]) if sc["generated"] else "fixed demo"
        rows.append("%-22s %-20s %-32s shots: %s" % (sc["id"], sc["demo"], where, n))
    return rows
