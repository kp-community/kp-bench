"""Analysis of a `run` result folder and the report.json / report.html writers."""
import base64
import html
import json
import ntpath
import os

from . import compare, cvars, stats
from .imageio import downscale, png_bytes, read_tga

ALIGN_GROSS_DEFAULT = 0.30       # repeat runs of one side with gross changes on more than this share of pixels are not the same frame
ALIGN_FAIL_FRACTION = 0.25       # more than this share of checkable frames not aligned: the image comparison is not valid
THUMB_WIDTH = 480


def load_meta(out):
    """meta.json without anything private (result folders of older versions may hold it)."""
    with open(os.path.join(out, "meta.json")) as f:
        meta = json.load(f)
    for s in meta["sides"].values():
        s["path"] = ntpath.basename(s["path"].rstrip("\\/"))
    for r in meta["runs"]:
        r.pop("log_head", None)
        r.pop("proxy_log", None)
        r.pop("cvars", None)
    meta.pop("cvars", None)
    meta["settings"] = [x for x in meta.get("settings") or [] if not cvars.is_private(x[0])]
    for key in ("baseline", "effective"):
        meta[key] = {s: cvars.without_private(v) for s, v in (meta.get(key) or {}).items()}
    return meta


def timing_runs(meta, side):
    kind = "clean" if meta["clean_fps"] or not meta.get("frames") else "capture"
    return [r for r in meta["runs"] if r["side"] == side and r["kind"] == kind and r["ok"]]


def fps_section(meta):
    fps = {s: [r["fps"] for r in timing_runs(meta, s)] for s in "AB"}
    sec = {"per_side": {s: stats.summarize(v) for s, v in fps.items()}, "samples": fps, "compare": None}
    w = stats.welch(fps["A"], fps["B"])
    if w:
        mb = sec["per_side"]["B"]["mean"]
        w["diff_pct_of_b"] = 100.0 * w["diff"] / mb if mb else None
        w["significance"] = stats.describe_significance(w["p"])
        sec["compare"] = w
    return sec


def frame_runs(out, meta, side, frame):
    imgs = []
    for r in meta["runs"]:
        if r["side"] == side and r["kind"] == "capture" and r["ok"] and r["shot_dir"]:
            p = os.path.join(out, r["shot_dir"], "kpshot_%d.tga" % frame)
            if os.path.isfile(p):
                imgs.append(read_tga(p))
    return imgs


def analyze(out, k=compare.K_DEFAULT, mad_floor=compare.MAD_FLOOR_DEFAULT, changed_floor=compare.CHANGED_FLOOR_DEFAULT,
            align_gross=ALIGN_GROSS_DEFAULT, make_images=True):
    meta = load_meta(out)
    res = {"meta": {k_: v for k_, v in meta.items() if k_ != "runs"}, "runs": meta["runs"], "fps": fps_section(meta),
           "thresholds": {"k": k, "mad_floor": mad_floor, "changed_floor": changed_floor, "align_gross": align_gross,
                          "align_fail_fraction": ALIGN_FAIL_FRACTION},
           "frames": [], "alignment": None}
    res["settings"] = settings_section(meta)
    imgdir = os.path.join(out, "report_images")
    for f in meta.get("frames") or []:
        a_runs, b_runs = frame_runs(out, meta, "A", f), frame_runs(out, meta, "B", f)
        rec = compare.compare_frame(a_runs, b_runs, k, mad_floor, changed_floor)
        rec["frame"] = f
        nf = rec.get("noise_gross_frac")
        rec["aligned"] = None if nf is None else nf <= align_gross
        if rec["aligned"] is False:
            rec["verdict_raw"] = rec["verdict"]
            rec["verdict"] = "UNALIGNED"
        if make_images and a_runs and b_runs and (a_runs[0].w, a_runs[0].h) == (b_runs[0].w, b_runs[0].h):
            os.makedirs(imgdir, exist_ok=True)
            d = compare.diff_image(a_runs[0], b_runs[0])
            fac = max(1, -(-a_runs[0].w // THUMB_WIDTH))
            rec["images"] = {}
            for tag, img in (("a", a_runs[0]), ("b", b_runs[0]), ("diff", d)):
                name = "frame_%d_%s.png" % (f, tag)
                data = png_bytes(img)
                with open(os.path.join(imgdir, name), "wb") as fh:
                    fh.write(data)
                rec["images"][tag] = {"file": "report_images/" + name,
                                      "thumb": base64.b64encode(png_bytes(downscale(img, fac), 3)).decode("ascii")}
        res["frames"].append(rec)
    checked = [r for r in res["frames"] if r.get("aligned") is not None]
    bad = [r for r in checked if r["aligned"] is False]
    al = {"checked": len(checked), "unaligned": len(bad), "checkable": bool(checked)}
    al["valid"] = (not checked) or (len(bad) / len(checked) <= ALIGN_FAIL_FRACTION)
    res["alignment"] = al
    if not al["valid"]:
        for r in res["frames"]:
            r["verdict_raw"] = r.get("verdict_raw", r["verdict"])
            r["verdict"] = "NOT VALID"
    cnt = {}
    for r in res["frames"]:
        cnt[r["verdict"]] = cnt.get(r["verdict"], 0) + 1
    res["verdict_counts"] = cnt
    res["headline"] = headline(res)
    return res


def settings_section(meta):
    """Requested settings and effective cvars of both sides, with the flags described in cvars.flag_settings."""
    eff = meta.get("effective") or {}
    base = meta.get("baseline") or {}
    sec = {"source": ("config file %s" % meta["config_file"] if meta.get("config_file") else
                      ("command line" if meta.get("settings") else "none: each install's own configuration")),
           "requested": [], "differing": [], "available": bool(eff.get("A") and eff.get("B")), "flagged": 0}
    if not sec["available"]:
        return sec
    # a cvar that only exists because a config line created it has no flags; the game's own cvars have some (heuristic)
    known = {s: {n for n, v in base[s].items() if v["flags"]} if s in base else None for s in "AB"}
    sec["requested"] = cvars.flag_settings([tuple(x) for x in meta.get("settings") or []], eff["A"], eff["B"],
                                           known["A"], known["B"])
    asked = {r["name"] for r in sec["requested"]}
    sec["differing"] = cvars.differing(eff["A"], eff["B"], skip=asked)
    sec["flagged"] = sum(1 for r in sec["requested"] if r["notes"])
    return sec


def fmt_p(p):
    return "p < 0.0001" if p < 0.0001 else "p = %.4f" % p


def capped_sides(res):
    """The sides whose mean frame rate is within 2% of the monitor's refresh rate."""
    hz = res["meta"].get("refresh_hz") or 0
    means = {s: res["fps"]["per_side"][s]["mean"] for s in "AB"}
    return [s for s in "AB" if hz > 1 and means[s] and abs(means[s] - hz) <= 0.02 * hz]


def headline(res):
    lines = []
    f = res["fps"]
    c = f["compare"]
    hz = res["meta"].get("refresh_hz")
    capped = capped_sides(res)
    if capped:
        lines.append("SPEED NOT MEASURED: the frame rate of %s matches the monitor's refresh rate (%d Hz), so vertical sync is "
                     "limiting it. Turn it off in the graphics driver's settings too, and run again." % (" and ".join(capped), hz))
    elif c:
        ma, mb = f["per_side"]["A"]["mean"], f["per_side"]["B"]["mean"]
        if c["p"] < 0.05:
            what = "%s is %.1f%% faster" % ("A" if ma > mb else "B", 100.0 * (max(ma, mb) / min(ma, mb) - 1))
        else:
            what = "no measurable difference in speed"
        lines.append("Speed: %s. A %.1f fps, B %.1f fps; A - B = %+.1f fps (95%% CI %+.1f to %+.1f), %s: %s." % (
            what, ma, mb, c["diff"], c["ci"][0], c["ci"][1], fmt_p(c["p"]), c["significance"]))
        if max(ma, mb) > 800:
            lines.append("Warning: the game cannot run much faster than 1000 fps, so a side near that limit may really be faster than "
                         "shown: read the difference as 'at least this much'.")
    else:
        lines.append("Speed: fewer than two timing runs on a side, no comparison.")
    st = res.get("settings") or {}
    lines.append("Settings: %s%s." % (st.get("source", "unknown"), "; requested settings with a flag: %d" % st["flagged"] if st.get("flagged") else ""))
    pace = res["meta"].get("pace")
    slow = [s for s in "AB" if pace and f["per_side"][s]["mean"] and f["per_side"][s]["mean"] < 1.1 * pace and s not in capped]
    if res["frames"] and slow:
        lines.append("Warning: %s cannot hold the %d fps of the picture runs, so moving effects may be out of step between the "
                     "sides. Use a smaller picture." % (" and ".join(slow), pace))
    al = res["alignment"]
    if res["frames"]:
        if not al["valid"]:
            lines.append("Frames do not align across runs: image comparison not valid (%d of %d checkable frames differ "
                         "between repeat runs of the same side by over %d levels on more than %.0f%% of their pixels)." % (
                             al["unaligned"], al["checked"], compare.GROSS_LEVEL, 100 * res["thresholds"]["align_gross"]))
        else:
            n = res["verdict_counts"]
            size = sorted({"%dx%d" % (r["width"], r["height"]) for r in res["frames"] if "width" in r})
            lines.append("Pictures: %d frames%s: %s." % (len(res["frames"]), " (%s)" % ", ".join(size) if size else "", ", ".join(
                "%d %s" % (n[v], v) for v in ("DIFFERENT", "TINY", "SAME", "UNCLEAR", "UNALIGNED", "MISSING") if n.get(v))))
            if not al["checkable"]:
                lines.append("Only one run per side: alignment and the noise floor could not be measured (low confidence).")
    return lines


# ---- HTML ----

CSS = """
:root{--bg:#14161a;--fg:#d8dce2;--dim:#8b93a0;--card:#1d2026;--line:#2b3038;--ok:#5fb878;--bad:#e5665f;--warn:#e0b04a;--acc:#6aa7e8}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,Segoe UI,sans-serif}
main{max-width:1280px;margin:0 auto;padding:24px 16px 64px}h1{font-size:24px;margin:0 0 4px}h3{font-size:15px;margin:18px 0 6px}h2{font-size:18px;margin:32px 0 10px;border-bottom:1px solid var(--line);padding-bottom:6px}
.dim{color:var(--dim)}.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:14px 16px;margin:12px 0}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:5px 10px;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}
th{color:var(--dim);font-weight:600}td.n,th.n{text-align:right}
.v{font-weight:700}.DIFFERENT,.NOTVALID,.UNALIGNED{color:var(--bad)}.SAME{color:var(--ok)}.MISSING,.UNCLEAR{color:var(--warn)}.TINY{color:var(--ok)}
.head p{margin:6px 0}.bad{color:var(--bad)}.warn{color:var(--warn)}
.frame{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}.frame figure{margin:0}.frame img{width:100%;height:auto;display:block;border:1px solid var(--line);border-radius:4px}
.frame figcaption{color:var(--dim);font-size:13px;margin-top:2px}code{background:#0f1114;padding:1px 5px;border-radius:3px}
@media(max-width:700px){.frame{grid-template-columns:1fr}}
"""


def esc(x):
    return html.escape(str(x))


def short(h):
    return h[:12] if h else "none"


def render_html(res, out, title="kp-bench report"):
    m = res["meta"]
    p = ["<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
         "<title>%s</title><style>%s</style></head><body><main>" % (esc(title), CSS)]
    p.append("<h1>%s</h1><div class=dim>demo %s, %d runs per side, gl frame counting: %s, %s</div>" % (
        esc(title), esc(m["demo"]), m["runs_per_side"], esc(m.get("count", "")), esc(m.get("started", ""))))
    p.append("<div class='card head'>%s</div>" % "".join("<p>%s</p>" % esc(l) for l in res["headline"]))
    if m.get("restore_problems"):
        p.append("<div class='card bad'>The install was not restored cleanly: %s</div>" % esc("; ".join(m["restore_problems"])))
    # setups
    p.append("<h2>Setups</h2><table><tr><th></th><th>folder</th><th>capture</th><th>kingpin.exe</th><th>ref_gl.dll</th>"
             "<th>wsock32.dll</th><th>opengl32.dll</th></tr>")
    for s in "AB":
        d = m["sides"][s]
        h = d["hashes"]
        p.append("<tr><td>%s</td><td><code>%s</code></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            s, esc(d["path"]), esc(d["mode"]), short(h["kingpin.exe"]), short(h["ref_gl.dll"]),
            short(h["wsock32.dll"]), short(h["opengl32.dll"])))
    p.append("</table><div class=dim>SHA-256 prefixes of the installed files.</div>")
    st = res["settings"]
    p.append("<h2>Effective settings</h2><div class=dim>Source: %s. Values are what the game's own cvarlist says after start-up, taken "
             "from the first run of each side.</div>" % esc(st["source"]))
    if not st["available"]:
        p.append("<div class='card warn'>No cvar list could be read for one of the sides.</div>")
    else:
        if st["requested"]:
            p.append("<table><tr><th>setting</th><th>requested</th><th>A</th><th>B</th><th>flags</th></tr>")
            for x in st["requested"]:
                p.append("<tr><td><code>%s</code></td><td>%s</td><td>%s</td><td>%s</td><td class='%s'>%s</td></tr>" % (
                    esc(x["name"]), esc(x["requested"]), esc(x["a"] if x["a"] is not None else "-"),
                    esc(x["b"] if x["b"] is not None else "-"), "warn" if x["notes"] else "", esc("; ".join(x["notes"]))))
            p.append("</table>")
        d = st["differing"]
        p.append("<h3>Other settings that differ between A and B (%d)</h3>" % len(d))
        if d:
            p.append("<div class=dim>Each install's own configuration, patches and renderer register different cvars; a "
                     "difference here is a setting, not necessarily a defect.</div><table><tr><th>cvar</th><th>A</th><th>B</th><th></th></tr>")
            for x in d[:300]:
                p.append("<tr><td><code>%s</code></td><td>%s</td><td>%s</td><td class=dim>%s</td></tr>" % (
                    esc(x["name"]), esc(x["a"] if x["a"] is not None else "-"), esc(x["b"] if x["b"] is not None else "-"),
                    esc("; ".join(x["notes"]))))
            p.append("</table>")
            if len(d) > 300:
                p.append("<div class=dim>%d more in report.json.</div>" % (len(d) - 300))
    # fps
    f = res["fps"]
    p.append("<h2>Frame rate</h2><table><tr><th></th><th class=n>runs</th><th class=n>mean fps</th><th class=n>sd</th>"
             "<th class=n>95% CI</th></tr>")
    for s in "AB":
        x = f["per_side"][s]
        ci = "%.1f to %.1f" % tuple(x["ci"]) if x["ci"] else "n/a"
        p.append("<tr><td>%s</td><td class=n>%d</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td></tr>" % (
            s, x["n"], "%.2f" % x["mean"] if x["mean"] is not None else "n/a",
            "%.2f" % x["sd"] if x["sd"] is not None else "n/a", ci))
    p.append("</table>")
    c = f["compare"]
    if c and not capped_sides(res):
        p.append("<div class=card>A - B = <b>%+.2f fps</b>, 95%% CI %+.2f to %+.2f. Welch t = %.2f, df = %.1f, "
                 "%s: <b>%s</b>.<br><span class=dim>p is how often a difference at least this large would appear by chance if "
                 "both sides ran at the same speed. With few runs the interval is wide.</span></div>" % (
                     c["diff"], c["ci"][0], c["ci"][1], c["t"], c["df"], fmt_p(c["p"]),
                     esc(c["significance"])))
    if m.get("clean_fps") is False and m.get("frames"):
        p.append("<div class=dim>These frame rates come from the runs that also saved screenshots, so they include the "
                 "cost of the capture on both sides.</div>")
    p.append("<table><tr><th>run</th><th>kind</th><th>capture</th><th class=n>fps</th><th class=n>frames</th><th class=n>shots</th><th>note</th></tr>")
    for r in res["runs"]:
        if r["kind"] in ("baseline", "probe") and r["ok"]:
            continue
        p.append("<tr><td>%s%d</td><td>%s</td><td>%s</td><td class=n>%s</td><td class=n>%d</td><td class=n>%d</td><td>%s</td></tr>" % (
            r["side"], r["index"], r["kind"], r["mode"], "%.1f" % r["fps"] if r["ok"] else "failed", r["frames_played"],
            r["shots"], esc(r.get("error") or r.get("note") or "")))
    p.append("</table>")
    # images
    if res["frames"]:
        t = res["thresholds"]
        al = res["alignment"]
        p.append("<h2>Screenshots</h2>")
        if not al["valid"]:
            p.append("<div class='card bad'><b>Frames do not align across runs: image comparison not valid.</b> "
                     "%d of %d checkable frames differ between repeat runs of the same side by over %d levels on more than %.0f%% of their pixels, "
                     "so frame N is not the same demo moment in every run. The numbers below are shown for reference only.</div>" % (
                         al["unaligned"], al["checked"], compare.GROSS_LEVEL, 100 * t["align_gross"]))
        elif not al["checkable"]:
            p.append("<div class='card warn'>One run per side: alignment and the noise floor cannot be measured. "
                     "Verdicts use only the absolute floors and have low confidence.</div>")
        p.append("<div class=dim>Rule: a frame is DIFFERENT when the A-vs-B mean absolute difference exceeds max(%.1f x noise, %.3g) "
                 "or the A-vs-B share of changed pixels exceeds max(%.1f x noise, %.3g%%); noise is the largest difference between two "
                 "runs of the same side. A frame whose repeat runs differ grossly (over %d levels) on more than %.0f%% of pixels is UNALIGNED. TINY: beyond the noise, but too small to see. UNCLEAR: too noisy to tell. The pictures are from the first run of each side.</div>" % (
                     t["k"], t["mad_floor"], t["k"], 100 * t["changed_floor"], compare.GROSS_LEVEL, 100 * t["align_gross"]))
        p.append("<table><tr><th class=n>frame</th><th>verdict</th><th>confidence</th><th class=n>A-B mean diff</th>"
                 "<th class=n>A-B pixels changed</th><th class=n>noise mean diff</th><th class=n>noise pixels changed</th>"
                 "<th class=n>x threshold</th></tr>")

        def pct(v):
            return "n/a" if v is None else "%.3f%%" % (100 * v)

        def num(v):
            return "n/a" if v is None else "%.4f" % v
        for r in res["frames"]:
            p.append("<tr><td class=n><a href='#f%d'>%d</a></td><td class='v %s'>%s</td><td>%s</td><td class=n>%s</td><td class=n>%s</td>"
                     "<td class=n>%s</td><td class=n>%s</td><td class=n>%s</td></tr>" % (
                         r["frame"], r["frame"], r["verdict"].replace(" ", ""), r["verdict"], r["confidence"],
                         num(r.get("cross_mad")), pct(r.get("cross_changed_frac")), num(r.get("noise_mad")),
                         pct(r.get("noise_changed_frac")), "%.1f" % r["ratio"] if "ratio" in r else "n/a"))
        p.append("</table>")
        for r in res["frames"]:
            p.append("<div class=card id=f%d><b>Frame %d</b> <span class='v %s'>%s</span> %s" % (
                r["frame"], r["frame"], r["verdict"].replace(" ", ""), r["verdict"], esc(r.get("note", ""))))
            if "images" in r:
                p.append("<div class=frame>")
                for tag, cap in (("a", "A"), ("b", "B"), ("diff", "difference (black = identical, brighter = larger)")):
                    im = r["images"][tag]
                    p.append("<figure><a href='%s'><img alt='%s' src='data:image/png;base64,%s'></a><figcaption>%s</figcaption></figure>" % (
                        esc(im["file"]), cap, im["thumb"], cap))
                p.append("</div>")
            p.append("</div>")
    p.append("<h2>Notes</h2><div class=dim>kp-bench is not affiliated with the makers of Kingpin: Life of Crime. "
             "Full-size images are in the report_images folder next to this file.</div></main></body></html>")
    with open(os.path.join(out, "report.html"), "w", encoding="utf-8") as fh:
        fh.write("".join(p))


def write_reports(out, **kw):
    res = analyze(out, **kw)
    slim = json.loads(json.dumps(res, default=str))
    for r in slim["frames"]:
        for im in r.get("images", {}).values():
            im.pop("thumb", None)
    with open(os.path.join(out, "report.json"), "w") as f:
        json.dump(slim, f, indent=1)
    render_html(res, out)
    return res
