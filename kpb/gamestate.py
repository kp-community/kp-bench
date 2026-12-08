"""Comparing two game state logs written by a recording game DLL (see `suite gamestate` in the README).

The log is text, one record per line, written by the recorder after every server frame:
  E num k=v ...   an entity whose state changed this frame (quantised to what the network carries)
  C num k=v ...   a client's player state that changed this frame
  X num           the entity went away
  T ...           one trace (only when the recorder was asked to list them)
  F frame k=v ... the end of a frame: q = hash of the whole quantised state, raw = hash of the raw float bits,
                  ev = hash of the frame's events, tr = traces count/hash, msg = unsent message bytes
  SPAWN ...       a map was loaded (the state starts again)
  anything else   an event of the frame (sounds, prints, configstrings, multicasts with a hash of their bytes...)

Verdicts, as for pictures:
  SAME       the same state, events and traces in every frame both logs have
  TINY       the state and events are the same; only raw float bits or traces differ (x87 against SSE2 maths: a
             last-bit difference that never reaches what the game does)
  DIFFERENT  the game state or its events differ: the first such frame is reported, with what differs
  MISSING    a log is missing or holds no frames
"""
import os

CATEGORIES = ("state", "events", "raw", "traces", "msg")
SERIOUS = ("state", "events")


def parse(path):
    """-> (header lines, [frame]) with frame = {n, F: {k: v}, events: [..], traces: [..], ents: {num: line},
    clients: {num: line}}. Entity and client lines are deltas; each frame holds the full state after it."""
    header, frames = [], []
    ents, clients, events, traces = {}, {}, [], []
    started = False
    with open(path, encoding="latin-1") as f:
        for raw in f:
            line = raw.rstrip("\r\n")
            if not line:
                continue
            tag = line.split(" ", 1)[0]
            if tag == "SPAWN":
                started = True
                ents, clients = {}, {}
                header.append(line)
            elif not started or tag in ("QUIT", "SHUTDOWN"):
                header.append(line)
            elif tag == "E":
                ents[line.split()[1]] = line
            elif tag == "C":
                clients[line.split()[1]] = line
            elif tag == "X":
                n = line.split()[1]
                ents.pop(n, None)
                clients.pop(n, None)
            elif tag == "T":
                traces.append(line)
            elif tag == "F":
                parts = line.split()
                fd = {}
                for p in parts[2:]:
                    k, _, v = p.partition("=")
                    fd[k] = v
                try:
                    n = int(parts[1])
                except (IndexError, ValueError):
                    continue
                frames.append({"n": n, "F": fd, "events": events, "traces": traces, "ents": dict(ents),
                               "clients": dict(clients)})
                events, traces = [], []
            else:
                events.append(line)
    return header, frames


def fields(line):
    out = {}
    for i, w in enumerate(line.split()):
        k, eq, v = w.partition("=")
        out[k if eq else "#%d" % i] = v if eq else w
    return out


def field_diff(a, b):
    """[(field, a, b)] of two record lines."""
    fa, fb = fields(a), fields(b)
    return [(k, fa.get(k, "-"), fb.get(k, "-")) for k in dict.fromkeys(list(fa) + list(fb)) if fa.get(k) != fb.get(k)]


def _first_list_diff(la, lb):
    for i in range(max(len(la), len(lb))):
        a = la[i] if i < len(la) else None
        b = lb[i] if i < len(lb) else None
        if a != b:
            return i, a, b
    return None


def _frame_cats(A, B):
    fa, fb = A["F"], B["F"]
    cats = []
    if fa.get("q") != fb.get("q") or fa.get("inuse") != fb.get("inuse") or A["ents"] != B["ents"] or A["clients"] != B["clients"]:
        cats.append("state")
    if A["events"] != B["events"] or fa.get("ev") != fb.get("ev"):
        cats.append("events")
    if fa.get("raw") != fb.get("raw"):
        cats.append("raw")
    if fa.get("tr") != fb.get("tr") or A["traces"] != B["traces"]:
        cats.append("traces")
    if fa.get("msg") != fb.get("msg"):
        cats.append("msg")
    return cats


def _state_detail(A, B, limit):
    out = []
    for kind, key in (("entity", "ents"), ("client", "clients")):
        da, db = A[key], B[key]
        for n in sorted(set(da) | set(db), key=lambda x: int(x) if x.lstrip("-").isdigit() else 0):
            a, b = da.get(n), db.get(n)
            if a == b:
                continue
            if a is None or b is None:
                out.append("%s %s exists only in %s" % (kind, n, "the new log" if a is None else "the reference"))
            else:
                out.append("%s %s: %s" % (kind, n, ", ".join("%s %s -> %s" % d for d in field_diff(a, b)[:6])))
            if len(out) >= limit:
                return out
    return out


def compare(ref_path, new_path, limit=5):
    """Compare a reference log with a new one. -> {verdict, frames, frames_ref, frames_new, categories: {cat:
    {first, count}}, detail: [lines], header: str or None}"""
    res = {"verdict": "MISSING", "frames": 0, "categories": {}, "detail": [], "header": None}
    for p, side in ((ref_path, "reference"), (new_path, "new")):
        if not p or not os.path.isfile(p):
            res["detail"].append("no %s log" % side)
            return res
    ha, fa = parse(ref_path)
    hb, fb = parse(new_path)
    res["frames_ref"], res["frames_new"] = len(fa), len(fb)
    if not fa or not fb:
        res["detail"].append("a log holds no frames (reference %d, new %d)" % (len(fa), len(fb)))
        return res
    n = min(len(fa), len(fb))       # the game is stopped when the script ends: the last frame or two may be missing
    res["frames"] = n
    hd = _first_list_diff([h for h in ha if not h.startswith(("KPV", "QUIT", "SHUTDOWN"))],
                          [h for h in hb if not h.startswith(("KPV", "QUIT", "SHUTDOWN"))])
    if hd:
        res["header"] = "start differs at line %d: %s | %s" % (hd[0] + 1, hd[1], hd[2])
    cats = {c: {"first": None, "count": 0} for c in CATEGORIES}
    first = {}
    for i in range(n):
        if fa[i]["n"] != fb[i]["n"]:
            res["detail"].append("frame numbering differs at record %d (%d vs %d)" % (i, fa[i]["n"], fb[i]["n"]))
            break
        for c in _frame_cats(fa[i], fb[i]):
            if cats[c]["first"] is None:
                cats[c]["first"] = fa[i]["n"]
                first[c] = i
            cats[c]["count"] += 1
    res["categories"] = {c: v for c, v in cats.items() if v["count"]}
    serious = [c for c in SERIOUS if c in res["categories"]]
    if res["header"] or serious or res["detail"]:
        res["verdict"] = "DIFFERENT"
    elif res["categories"]:
        res["verdict"] = "TINY"
    else:
        res["verdict"] = "SAME"
    if res["header"]:
        res["detail"].append(res["header"])
    if "state" in first:
        i = first["state"]
        res["detail"].append("first state difference at frame %d:" % fa[i]["n"])
        res["detail"] += ["  " + x for x in _state_detail(fa[i], fb[i], limit)]
    if "events" in first:
        i = first["events"]
        d = _first_list_diff(fa[i]["events"], fb[i]["events"])
        if d:
            res["detail"].append("first event difference at frame %d: %s | %s" % (fa[i]["n"], d[1], d[2]))
        else:
            res["detail"].append("first event difference at frame %d: the hashed part (player commands, movement)"
                                 % fa[i]["n"])
    for c in ("raw", "traces", "msg"):
        if c in first and not serious:
            res["detail"].append("%s differ from frame %d (%d frames)" % (c, cats[c]["first"], cats[c]["count"]))
    return res
