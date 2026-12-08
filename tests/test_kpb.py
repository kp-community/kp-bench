import os
import sys
import contextlib
import io
import json
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kpb import compare, cvars, imageio, install, report, session, stats  # noqa: E402
from kpb.imageio import Image  # noqa: E402


def gradient(w, h, shift=0):
    return Image(w, h, bytes(((x + shift) * 7 + y * 3 + c * 50) & 255 for y in range(h) for x in range(w) for c in range(3)))


class ImageIO(unittest.TestCase):
    def test_tga_roundtrip(self):
        img = gradient(13, 7)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.tga")
            imageio.write_tga(p, img)
            self.assertEqual(imageio.read_tga(p), img)

    def test_tga_top_down_and_32bit(self):
        # 2x2, 32-bit, top-left origin: pixels (B, G, R, A)
        hdr = bytearray(18)
        hdr[2], hdr[12], hdr[14], hdr[16], hdr[17] = 2, 2, 2, 32, 0x28
        px = bytes([1, 2, 3, 255, 4, 5, 6, 255, 7, 8, 9, 255, 10, 11, 12, 255])
        img = imageio.parse_tga(bytes(hdr) + px)
        self.assertEqual(img.rgb, bytes([3, 2, 1, 6, 5, 4, 9, 8, 7, 12, 11, 10]))

    def test_tga_refuses_other_types(self):
        hdr = bytearray(18)
        hdr[2], hdr[12], hdr[14], hdr[16] = 10, 1, 1, 24
        with self.assertRaises(imageio.ImageError):
            imageio.parse_tga(bytes(hdr) + b"\0" * 4)
        with self.assertRaises(imageio.ImageError):
            imageio.parse_tga(b"\0" * 10)

    def test_png_roundtrip_and_structure(self):
        img = gradient(17, 5)
        data = imageio.png_bytes(img)
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(imageio.read_png(data), img)

    def test_downscale_averages(self):
        img = Image(2, 2, bytes([0, 0, 0, 10, 10, 10, 20, 20, 20, 30, 30, 30]))
        self.assertEqual(imageio.downscale(img, 2).rgb, bytes([15, 15, 15]))


class Stats(unittest.TestCase):
    def test_t_quantiles(self):
        known = {1: 12.7062, 2: 4.3027, 5: 2.5706, 10: 2.2281, 30: 2.0423, 120: 1.9799}
        for df, q in known.items():
            self.assertAlmostEqual(stats.t_quantile(0.975, df), q, places=3)
        self.assertAlmostEqual(stats.t_quantile(0.995, 10), 3.1693, places=3)
        self.assertAlmostEqual(stats.t_quantile(0.025, 10), -2.2281, places=3)

    def test_p_value(self):
        self.assertAlmostEqual(stats.t_two_sided_p(2.228138852, 10), 0.05, places=6)
        self.assertAlmostEqual(stats.t_two_sided_p(0.0, 7), 1.0, places=9)

    def test_summary_ci(self):
        s = stats.summarize([10.0, 12.0, 14.0])
        self.assertAlmostEqual(s["mean"], 12.0)
        self.assertAlmostEqual(s["sd"], 2.0)
        self.assertAlmostEqual(s["ci_halfwidth"], 4.3027 * 2.0 / 3 ** 0.5, places=3)

    def test_welch(self):
        a, b = [10.0, 11.0, 12.0, 10.5], [20.0, 21.0, 19.0, 20.5]
        w = stats.welch(a, b)
        self.assertLess(w["p"], 0.001)
        self.assertLess(w["ci"][1], 0)
        w = stats.welch([10.0, 12.0, 11.0], [10.5, 11.5, 11.0])
        self.assertGreater(w["p"], 0.5)
        self.assertIsNone(stats.welch([1.0], [1.0, 2.0]))
        self.assertEqual(stats.welch([5.0, 5.0], [5.0, 5.0])["p"], 1.0)


class NoiseFloor(unittest.TestCase):
    def test_identical_runs_are_same(self):
        a = [gradient(32, 16)] * 3
        rec = compare.compare_frame(a, a)
        self.assertEqual(rec["verdict"], "SAME")
        self.assertEqual(rec["confidence"], "high")

    def test_difference_beyond_a_perfect_repeat_is_different(self):
        a = [gradient(32, 16)] * 2
        b = [gradient(32, 16, shift=1)] * 2
        self.assertEqual(compare.compare_frame(a, b)["verdict"], "DIFFERENT")

    def test_difference_inside_the_noise_is_same(self):
        base = gradient(32, 16)

        def noisy(delta):
            return Image(32, 16, bytes((v + delta * (i % 2)) & 255 for i, v in enumerate(base.rgb)))
        a = [noisy(0), noisy(8)]                   # repeat runs of one side differ by this much
        b = [noisy(0), noisy(8)]
        self.assertEqual(compare.compare_frame(a, b)["verdict"], "UNCLEAR")     # noise this large could hide something
        c = [noisy(40), noisy(48)]                 # clearly beyond it
        self.assertEqual(compare.compare_frame(a, c)["verdict"], "DIFFERENT")

    def test_invisible_difference_is_tiny(self):
        base = gradient(64, 64)
        off = Image(64, 64, bytes(v ^ 1 if i < 300 else v for i, v in enumerate(base.rgb)))
        self.assertEqual(compare.compare_frame([base] * 2, [off] * 2)["verdict"], "TINY")

    def test_single_run_has_low_confidence(self):
        rec = compare.compare_frame([gradient(8, 8)], [gradient(8, 8, 1)])
        self.assertEqual(rec["confidence"], "low")
        self.assertIsNone(rec["noise_mad"])

    def test_size_mismatch_and_missing(self):
        self.assertEqual(compare.compare_frame([gradient(8, 8)], [gradient(9, 8)])["verdict"], "DIFFERENT")
        self.assertEqual(compare.compare_frame([gradient(8, 8)], [])["verdict"], "MISSING")

    def test_judge_rule(self):
        self.assertEqual(compare.judge(1.0, 0.0, 0.6, 0.0)[0], "SAME")        # 1.0 <= 2 x 0.6
        self.assertEqual(compare.judge(1.3, 0.0, 0.6, 0.0)[0], "DIFFERENT")   # 1.3 > 1.2
        self.assertEqual(compare.judge(0.04, 0.0, 0.0, 0.0)[0], "SAME")       # under the floor
        self.assertEqual(compare.judge(0.06, 0.0, 0.0, 0.0)[0], "DIFFERENT")

    def test_alignment_gross_fraction(self):
        a = gradient(32, 16)
        shifted = gradient(32, 16, shift=20)
        m = compare.pair_metrics(a, shifted)
        self.assertGreater(m["gross_frac"], 0.3)
        self.assertEqual(compare.pair_metrics(a, a)["gross_frac"], 0.0)


class NumpyPath(unittest.TestCase):
    """The numpy path and the standard-library path give the same numbers and the same diff picture."""

    @unittest.skipIf(compare._np is None, "numpy is not installed")
    def test_same_results(self):
        import random
        rnd = random.Random(7)
        a = Image(13, 11, bytes(rnd.randrange(256) for _ in range(13 * 11 * 3)))
        b = Image(13, 11, bytes(min(255, v + rnd.choice((0, 0, 1, 40))) for v in a.rgb))
        fast = (compare.pair_metrics(a, b), compare.pair_metrics(a, b, tol=1), compare.diff_image(a, b))
        saved, compare._np = compare._np, None
        try:
            slow = (compare.pair_metrics(a, b), compare.pair_metrics(a, b, tol=1), compare.diff_image(a, b))
        finally:
            compare._np = saved
        self.assertEqual(fast, slow)


class Cvars(unittest.TestCase):
    LIST = "\n".join(["noise", "KPB_CVARS_BEGIN", '*    gl_mode "3"', ' U   name "Player One"', '     s_volume "0.7"',
                      '*    gl_tex_clarity "1.4"', "4 cvars", "KPB_CVARS_END", 'x "y"'])

    def test_parse_cvarlist(self):
        c = cvars.parse_cvarlist(self.LIST)
        self.assertEqual(sorted(c), ["gl_mode", "gl_tex_clarity", "name", "s_volume"])
        self.assertEqual(c["gl_mode"], {"value": "3", "flags": "*"})
        self.assertEqual(c["name"]["value"], "Player One")
        self.assertEqual(c["s_volume"]["flags"], "")      # a name starting with a flag letter is not read as flags
        self.assertNotIn("x", c)

    def test_parse_config_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.cfg")
            with open(p, "w") as f:
                f.write('// test\nset gl_tex_clarity "0"\nseta gl_mode 3 // size\n\nr_shot 1\n')
            self.assertEqual(cvars.parse_config_file(p), [("gl_tex_clarity", "0"), ("gl_mode", "3"), ("r_shot", "1")])
            with open(p, "w") as f:
                f.write("bind a +attack\n")
            with self.assertRaises(ValueError):
                cvars.parse_config_file(p)

    def test_flagging(self):
        a = {"gl_mode": {"value": "3"}, "gl_ext": {"value": "1"}}
        b = {"gl_mode": {"value": "4"}, "gl_ext": {"value": "1"}, "gl_tex_clarity": {"value": "0"}}
        rows = cvars.flag_settings([("gl_tex_clarity", "0"), ("gl_mode", "3"), ("gl_ext", "1")], a, b,
                                   {"gl_mode", "gl_ext"}, {"gl_mode", "gl_ext", "gl_tex_clarity"})
        by = {r["name"]: r["notes"] for r in rows}
        self.assertEqual(by["gl_ext"], [])
        self.assertIn("values differ between sides", by["gl_mode"])
        self.assertIn("B value is 4, not the requested 3", by["gl_mode"])
        self.assertEqual(by["gl_tex_clarity"], ["A does not know this cvar (only created by a set command)"])
        d = cvars.differing(a, b)
        self.assertEqual([x["name"] for x in d], ["gl_mode", "gl_tex_clarity"])
        self.assertIn("only B has this cvar", d[1]["notes"])


class Restore(unittest.TestCase):
    def make(self, d):
        for n, data in (("kingpin.exe", b"exe"), ("ref_gl.dll", b"ref"), ("wsock32.dll", b"patch"), ("opengl32.dll", b"wrapper")):
            with open(os.path.join(d, n), "wb") as f:
                f.write(data)
        os.makedirs(os.path.join(d, "main", "save", "game0"))
        for rel, data in (("main/config.cfg", b"cfg"), ("main/save/game0/a.sav", b"save")):
            with open(os.path.join(d, *rel.split("/")), "wb") as f:
                f.write(data)

    def test_session_restores_everything_and_blocks_a_second_one(self):
        with tempfile.TemporaryDirectory() as d:
            self.make(d)
            inst = install.Install(d)
            inst.begin()
            with self.assertRaises(install.InstallError):
                install.Install(d).begin()          # a manifest is present: refuse
            src = os.path.join(d, "ref_gl.dll")
            inst.add_file(src, "kpbench_real.dll")
            wrapper = os.path.join(d, "wrapper.tmp")
            with open(wrapper, "wb") as f:
                f.write(b"wrapper-in-place")
            inst.set_renderer(wrapper)
            os.remove(wrapper)
            with open(os.path.join(d, "ref_gl.dll"), "rb") as f:
                self.assertEqual(f.read(), b"wrapper-in-place")
            with open(os.path.join(d, "main", "config.cfg"), "wb") as f:
                f.write(b"changed by the game")
            with open(os.path.join(d, "main", "save", "game0", "b.sav"), "wb") as f:
                f.write(b"new save")
            self.assertEqual(inst.end(), [])
            with open(os.path.join(d, "ref_gl.dll"), "rb") as f:
                self.assertEqual(f.read(), b"ref")
            with open(os.path.join(d, "main", "config.cfg"), "rb") as f:
                self.assertEqual(f.read(), b"cfg")
            self.assertFalse(os.path.exists(os.path.join(d, "kpbench_real.dll")))
            self.assertFalse(os.path.exists(os.path.join(d, "main", "save", "game0", "b.sav")))
            self.assertFalse(os.path.exists(os.path.join(d, install.STATE_DIR)))
            with open(os.path.join(d, "wsock32.dll"), "rb") as f:        # never touched
                self.assertEqual(f.read(), b"patch")

    def test_replaced_file_comes_back(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as r:
            self.make(d)
            self.put(d, "main/gamex86.dll", b"game")
            self.put(r, "rec.dll", b"recorder")
            inst = install.Install(d)
            inst.begin()
            inst.add_file(os.path.join(d, "main", "gamex86.dll"), "main/gamex86_real.dll")
            inst.replace_file("main/gamex86.dll", os.path.join(r, "rec.dll"))
            self.assertEqual(self.get(d, "main", "gamex86.dll"), b"recorder")
            self.assertEqual(self.get(d, "main", "gamex86_real.dll"), b"game")
            with self.assertRaises(install.InstallError):
                inst.replace_file("main/nothere.dll", os.path.join(r, "rec.dll"))
            self.assertEqual(inst.end(), [])
            self.assertEqual(self.get(d, "main", "gamex86.dll"), b"game")
            self.assertFalse(os.path.exists(os.path.join(d, "main", "gamex86_real.dll")))

    def test_replaced_file_comes_back_after_an_interruption(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as r,                 contextlib.redirect_stderr(io.StringIO()):
            self.make(d)
            self.put(d, "main/gamex86.dll", b"game")
            self.put(r, "rec.dll", b"recorder")
            inst = install.Install(d)
            inst.begin()
            inst.replace_file("main/gamex86.dll", os.path.join(r, "rec.dll"))
            # killed here: the restore command puts the original back
            self.assertEqual(install.restore_from_state(d, later=True), [])
            self.assertEqual(self.get(d, "main", "gamex86.dll"), b"game")

    def test_unrestorable_change_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            self.make(d)
            inst = install.Install(d)
            inst.begin()
            with open(os.path.join(d, "opengl32.dll"), "wb") as f:
                f.write(b"someone changed this")
            problems = inst.end()
            self.assertTrue(any("opengl32.dll" in p for p in problems))

    def put(self, d, rel, data):
        p = os.path.join(d, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)

    def get(self, *parts):
        with open(os.path.join(*parts), "rb") as f:
            return f.read()

    def test_late_restore_keeps_what_the_user_did_since(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()):
            self.make(d)
            install.Install(d).begin()              # interrupted here; the user then plays and installs a mod
            self.put(d, "main/config.cfg", b"new config")
            self.put(d, "main/save/game1/new.sav", b"progress")
            self.put(d, "newmod.dll", b"mod")
            self.put(d, "install.log", b"log")
            self.assertEqual(install.restore_from_state(d, later=True), [])
            self.assertEqual(self.get(d, "main", "config.cfg"), b"cfg")
            kept = [n for n in os.listdir(d) if n.startswith("kpbench-kept-")]
            self.assertEqual(len(kept), 1)
            self.assertEqual(self.get(d, kept[0], "main", "config.cfg"), b"new config")
            self.assertEqual(self.get(d, kept[0], "main", "save", "game1", "new.sav"), b"progress")
            self.assertEqual(self.get(d, "newmod.dll"), b"mod")
            self.assertEqual(self.get(d, "install.log"), b"log")

    def test_session_end_removes_only_the_games_litter(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()):
            self.make(d)
            inst = install.Install(d)
            inst.begin()
            self.put(d, "main/extra.log", b"log")
            self.put(d, "notes.txt", b"mine")
            self.assertEqual(inst.end(), [])
            self.assertFalse(os.path.exists(os.path.join(d, "main", "extra.log")))
            self.assertEqual(self.get(d, "notes.txt"), b"mine")

    def test_restore_edge_cases(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()):
            self.make(d)
            with self.assertRaises(install.InstallError):
                install.restore_from_state(d)                   # no session
            os.makedirs(os.path.join(d, install.STATE_DIR))     # interrupted before the manifest was written
            self.assertEqual(install.restore_from_state(d), [])
            install.Install(d).begin()
            self.put(d, "opengl32.dll", b"upgraded by the user")
            self.assertTrue(install.restore_from_state(d, later=True))
            self.assertTrue(install.restore_from_state(d, later=True, accept=True))
            self.assertFalse(os.path.exists(os.path.join(d, install.STATE_DIR)))
            self.assertEqual(self.get(d, "opengl32.dll"), b"upgraded by the user")


class Plan(unittest.TestCase):
    def test_warmup_and_balanced_order(self):
        runs = session.plan_runs(2, True)
        self.assertEqual([r[2] for r in runs[:4]], ["warmup"] * 4)
        self.assertEqual("".join(r[0] for r in runs[4:8]), "ABBA")
        self.assertEqual([r[2] for r in runs[4:]], ["clean"] * 4 + ["capture"] * 4)

    def test_one_side(self):
        self.assertEqual(session.plan_runs(1, True, True, True), [("A", 1, "capture")])
        self.assertEqual(len(session.plan_runs(1, True, True)), 2)


class GlDriver(unittest.TestCase):
    def test_own_gl_driver(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "main"))
            self.assertIsNone(session.own_gl_driver(d))
            with open(os.path.join(d, "main", "config.cfg"), "w") as f:
                f.write('bind x "y"\nset gl_driver "opengl32"\n')
            self.assertEqual(session.own_gl_driver(d), "opengl32")
            with open(os.path.join(d, "main", "autoexec.cfg"), "w") as f:
                f.write("set gl_driver new.dll\n")
            self.assertEqual(session.own_gl_driver(d), "new.dll")


class Capped(unittest.TestCase):
    def test_refresh_rate_cap(self):
        def res(a, b, hz):
            return {"meta": {"refresh_hz": hz}, "fps": {"per_side": {"A": {"mean": a}, "B": {"mean": b}}}}
        self.assertEqual(report.capped_sides(res(60.0, 60.1, 59)), ["A", "B"])
        self.assertEqual(report.capped_sides(res(543.0, 60.0, 60)), ["B"])
        self.assertEqual(report.capped_sides(res(60.0, None, 0)), [])


class Privacy(unittest.TestCase):
    def test_private_cvars(self):
        for n in ("rcon_password", "password", "spectator_password", "name", "adr0", "ip", "hostname"):
            self.assertTrue(cvars.is_private(n), n)
        for n in ("gl_mode", "vid_ref", "skin", "gl_texturemode", "r_fullbright"):
            self.assertFalse(cvars.is_private(n), n)

    def test_report_of_an_old_result_folder_is_scrubbed(self):
        cv = {"rcon_password": {"value": "hunter2", "flags": ""}, "gl_mode": {"value": "3", "flags": "*"}}
        side = {"path": "C:\\Users\\somebody\\KP", "mode": "none",
                "hashes": {n: None for n in ("kingpin.exe", "ref_gl.dll", "wsock32.dll", "opengl32.dll")}}
        runs = [{"side": s, "index": i, "kind": "clean", "mode": "none", "ok": True, "error": "", "shots": 0, "shot_dir": None,
                 "fps": 100.0 + i, "frames_played": 10, "seconds": 1.0, "log_head": ["hunter2"]} for s in "AB" for i in (1, 2)]
        meta = {"demo": "d.dm2", "runs_per_side": 2, "frames": None, "clean_fps": False, "sides": {"A": side, "B": dict(side)},
                "runs": runs, "cvars": [["rcon_password", "hunter2"]], "settings": [["rcon_password", "hunter2"]],
                "effective": {"A": cv, "B": {"gl_mode": {"value": "4", "flags": "*"}}}, "baseline": {}}
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "meta.json"), "w") as f:
                json.dump(meta, f)
            report.write_reports(d)
            for n in ("report.html", "report.json"):
                with open(os.path.join(d, n), encoding="utf-8") as f:
                    text = f.read()
                self.assertNotIn("hunter2", text)
                self.assertNotIn("somebody", text)
                self.assertIn("gl_mode", text)


class RunScript(unittest.TestCase):
    def test_run_cfg_and_argv_limit(self):
        self.assertEqual(session.run_cfg_text("0").splitlines(),
                         ["set timedemo 1", "gl_swapinterval 1", "gl_swapinterval 0", "echo " + cvars.BEGIN, "cvarlist",
                          "echo " + cvars.END])
        self.assertNotIn("gl_swapinterval", session.run_cfg_text(None))
        session.check_argv(["w"] * (session.MAX_ARGV - 1))           # 49 words + the program name: allowed
        with self.assertRaises(install.InstallError):
            session.check_argv(["w"] * session.MAX_ARGV)


class YamlMini(unittest.TestCase):
    def test_subset(self):
        from kpb import yamlmini
        doc = yamlmini.loads(
            "# c\n"
            "a: 1\n"
            "b: x y  # trailing comment\n"
            "c: [give all, use Heavy machinegun, 2.5]\n"
            "d: {every: 2.5, from: 3}\n"
            "e:\n"
            "  f: '#not a comment'\n"
            "  g: true\n"
            "h:\n"
            "  - id: one\n"
            "    k: [1, 2]\n"
            "  - {id: two}\n"
            "  - plain\n")
        self.assertEqual(doc, {"a": 1, "b": "x y", "c": ["give all", "use Heavy machinegun", 2.5],
                               "d": {"every": 2.5, "from": 3}, "e": {"f": "#not a comment", "g": True},
                               "h": [{"id": "one", "k": [1, 2]}, {"id": "two"}, "plain"]})

    def test_refuses(self):
        from kpb import yamlmini
        for bad in ("a: [1, 2\n", "a: 1\n   b: 2\n", "a: &x 1\n", "a: 1\na: 2\n", "\ta: 1\n"):
            with self.assertRaises(yamlmini.YamlError, msg=bad):
                yamlmini.loads(bad)


class Suite(unittest.TestCase):
    DOC = ("suite: t\nversion: 1\n"
           "profiles:\n  retail: {resolution: 1600x1200, against: retail}\n"
           "starts:\n  s: {map: sr1, moves: [noclip, forward 1.5, noclip]}\n"
           "weapon_setup: [give all]\n"
           "scenarios:\n"
           "  - {id: w_x, start: s, do: [use Pistol, hold 3, +attack, turn -90 in 2, -attack], shots: [3.1, 5]}\n"
           "  - {id: m_x, start: s, do: [hold 1, turn 360 in 4], shots: {every: 1, from: 1, to: 5}}\n"
           "  - {id: g_x, demo: poison.dm2, shots: {every: 5, from: 1}}\n")

    def load(self, text=None):
        from kpb import suite, yamlmini
        return suite.check(yamlmini.loads(text or self.DOC))

    def test_load_and_script(self):
        from kpb import suite
        st = self.load()
        self.assertEqual([s["id"] for s in st["scenarios"]], ["w_x", "m_x", "g_x"])
        self.assertEqual(st["scenarios"][1]["shots"], [1, 2, 3, 4, 5])
        self.assertEqual(st["scenarios"][0]["length"], 5)
        text = suite.record_script(st, "w_x")
        cmds = [ln for ln in text.splitlines() if not ln.startswith(("//", "alias"))]
        waits = sum(int(c[3:]) for c in cmds if c.startswith("kpw"))
        # load 5 s + move 1.5 s + pre-record 1 s, then hold 3 s + turn 2 s, at 200 waits per second
        self.assertEqual(waits, (5 + 1.5 + 1 + 3 + 2) * suite.WAITS_PER_SECOND)
        before = cmds[:cmds.index("record kpb_w_x")]
        self.assertEqual(sum(int(c[3:]) for c in before if c.startswith("kpw")), 7.5 * suite.WAITS_PER_SECOND)
        self.assertIn("set cl_yawspeed 45", cmds)
        self.assertIn("+left", cmds)
        self.assertLess(cmds.index("give all"), cmds.index("record kpb_w_x"))
        self.assertEqual(cmds[-2:], ["stop", "echo " + suite.DONE])
        self.assertNotIn("quit", cmds)
        args = suite.record_args(st, "w_x")
        self.assertEqual(args[-4:], ["+map", "sr1", "+exec", "kpb_rec_w_x.cfg"])
        for k, v in (("fixedtime", "10"), ("cl_maxfps", "100"), ("in_mouse", "0")):
            self.assertIn(["+set", k, v], [args[i:i + 3] for i in range(0, len(args) - 2, 3)])
        with self.assertRaises(suite.SuiteError):
            suite.record_script(st, "g_x")

    def test_errors(self):
        from kpb import suite
        for bad in (self.DOC.replace("start: s, do: [use", "start: nowhere, do: [use"),
                    self.DOC.replace("[use Pistol,", "[tap two words,"),
                    self.DOC.replace("shots: [3.1, 5]", "shots: [3.1, 9]"),
                    self.DOC.replace("turn -90 in 2", "turn -90 2"),
                    self.DOC.replace("use Pistol", "use Pistol; quit"),
                    self.DOC.replace("1600x1200", "big")):
            with self.assertRaises(suite.SuiteError, msg=bad):
                self.load(bad)

    def test_standard_suite_loads(self):
        from kpb import suite
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        st = suite.load(os.path.join(here, "suites", "standard.yaml"))
        self.assertEqual(len(st["scenarios"]), 23)
        for sc in st["scenarios"]:
            if sc["generated"]:
                suite.record_script(st, sc["id"])

    def test_game_state_scenes(self):
        from kpb import suite
        doc = self.DOC + ("  - {id: c_x, start: s, setup: [], do: [spawn cast_punk, look -15 in 0.5, look 30 in 1, hold 2]}\n"
                          "  - {id: d_x, start: s, setup: [give Pistol], do: [hold 1]}\n")
        st = self.load(doc)
        c, d = st["scenarios"][3], st["scenarios"][4]
        self.assertIsNone(c["shots"], "no shots: a game state scene")
        self.assertEqual(c["length"], 3.5)
        cmds = suite.record_script(st, "c_x").splitlines()
        self.assertNotIn("give all", cmds, "setup: [] replaces the suite's weapon_setup")
        self.assertIn("+lookup", cmds)
        self.assertIn("set cl_pitchspeed 30", cmds)
        self.assertIn("+lookdown", cmds)
        dc = suite.record_script(st, "d_x").splitlines()
        self.assertIn("give Pistol", dc)
        self.assertNotIn("give all", dc)
        self.assertIn("give all", suite.record_script(st, "w_x").splitlines(), "scenes without setup keep weapon_setup")
        self.assertIn("none (game state only)", "\n".join(suite.describe(st)))
        with self.assertRaises(suite.SuiteError):
            self.load(self.DOC + "  - {id: e_x, start: s, setup: give all, do: [hold 1]}\n")
        with self.assertRaises(suite.SuiteError):
            self.load(self.DOC + "  - {id: e_x, start: s, do: [look 10 0.5]}\n")

    def test_gamestate_suite_loads(self):
        from kpb import suite
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        st = suite.load(os.path.join(here, "suites", "gamestate.yaml"))
        self.assertTrue(st["scenarios"])
        for sc in st["scenarios"]:
            self.assertIsNone(sc["shots"])
            suite.record_script(st, sc["id"])

    def test_frame_for(self):
        from kpb import suite
        self.assertEqual(suite.frame_for(0), 1)
        self.assertEqual(suite.frame_for(3.2), 33)
        self.assertEqual(suite.frame_for(23), 231)


class SuiteRun(unittest.TestCase):
    """bake / run with the game replaced by a fake capture that writes pictures."""
    DOC = ("suite: t\nversion: 1\nclassic_look: {r_post: 0}\n"
           "profiles:\n  small: {resolution: 8x6, against: retail, ref_set: {gl_mode: 6}, new_set: {vid_size: 8x6}}\n"
           "starts:\n  s: {map: sr1, moves: []}\n"
           "scenarios:\n"
           "  - {id: a, start: s, do: [hold 1], shots: [0.5, 1]}\n"
           "  - {id: b, start: s, do: [hold 1], shots: [1]}\n"
           "groups:\n  quick: {small: [b]}\n")

    def setUp(self):
        from kpb import suite, suiterun, yamlmini
        self.suite, self.run_mod = suite, suiterun
        self.st = suite.check(yamlmini.loads(self.DOC))
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.store = os.path.join(t, "store")
        self.game = os.path.join(t, "game")
        os.makedirs(os.path.join(self.game, "main", "demos"))
        for n in ("kingpin.exe", "ref_gl.dll"):
            with open(os.path.join(self.game, n), "wb") as f:
                f.write(n.encode())
        ddir = suiterun.demos_dir(self.store, self.st)
        os.makedirs(ddir)
        index = {}
        for sid in ("a", "b"):
            p = os.path.join(ddir, "kpb_%s.dm2" % sid)
            with open(p, "wb") as f:
                f.write(b"demo " + sid.encode())
            index["kpb_%s.dm2" % sid] = {"sha256": install.sha256_file(p)}
        suiterun.save_json(os.path.join(ddir, "demos.json"), index)
        self.shift = {}                 # scenario id -> pixel shift of the fake capture
        self.calls = []
        self.one_side = []
        self.orig_capture = suiterun.capture
        suiterun.capture = self.fake_capture
        # the tests never take the machine's real lock nor look for a running game: a benchmark may be running meanwhile
        from kpb import procs
        self.procs = procs
        self.orig_lock, self.orig_running = procs.LOCK_PATH, procs.game_running
        procs.LOCK_PATH = os.path.join(t, "kpbench.lock")
        procs.game_running = lambda: False

    def tearDown(self):
        self.run_mod.capture = self.orig_capture
        self.procs.LOCK_PATH, self.procs.game_running = self.orig_lock, self.orig_running
        self.tmp.cleanup()

    def fake_capture(self, game, demo, sc, settings, out, runs, capture_mode="gl", timeout=300, one_side=False):
        self.calls.append((sc["id"], list(settings)))
        self.one_side.append(one_side)
        self.assertTrue(os.path.isfile(os.path.join(game, "main", "demos", demo)), "demo placed in the install")
        frames, _ = self.run_mod.frames_for(sc)
        meta = {"frames": frames, "runs": []}
        for i in range(runs):
            for side in ("A" if one_side else "AB"):
                d = os.path.join(out, "shots", "%s_%d" % (side, i + 1))
                os.makedirs(d, exist_ok=True)
                for f in frames:
                    imageio.write_tga(os.path.join(d, "kpshot_%d.tga" % f), gradient(8, 6, self.shift.get(sc["id"], 0)))
                meta["runs"].append({"side": side, "kind": "capture", "ok": True, "shot_dir": os.path.relpath(d, out)})
        self.run_mod.save_json(os.path.join(out, "meta.json"), meta)
        return 0, meta

    def test_recorder_is_in_place_during_the_plays_only(self):
        sr = self.run_mod
        main = os.path.join(self.game, "main")
        with open(os.path.join(main, "gamex86.dll"), "wb") as f:
            f.write(b"game")
        rec = os.path.join(self.tmp.name, "recorder.dll")
        with open(rec, "wb") as f:
            f.write(b"recorder")
        seen = []

        def fake_record_one(st, sc, game, ddir, timeout, env=None):
            with open(os.path.join(game, "main", "gamex86.dll"), "rb") as f:
                dll = f.read()
            with open(os.path.join(game, "main", "gamex86_real.dll"), "rb") as f:
                real = f.read()
            seen.append((dll, real, env.get("KPV_BOT")))
            with open(env["KPV_OUT"], "w") as f:
                f.write(gs_log(2))
            return ""

        orig = sr.record_one
        sr.record_one = fake_record_one
        os.environ["KPV_BOT"] = "1"                 # the caller's recorder settings must not leak into the plays
        try:
            self.assertEqual(sr.bake_gamestate(self.st, self.game, self.store, "retail", rec, only="a"), [])
        finally:
            sr.record_one = orig
            del os.environ["KPV_BOT"]
        self.assertEqual(seen, [(b"recorder", b"game", None)] * 2)
        with open(os.path.join(main, "gamex86.dll"), "rb") as f:
            self.assertEqual(f.read(), b"game", "the install's own game DLL is back")
        self.assertFalse(os.path.exists(os.path.join(main, "gamex86_real.dll")))
        self.assertFalse(os.path.exists(os.path.join(self.game, install.STATE_DIR)))

    def test_a_recorder_that_writes_no_log_is_reported(self):
        sr = self.run_mod
        with open(os.path.join(self.game, "main", "gamex86.dll"), "wb") as f:
            f.write(b"game")
        rec = os.path.join(self.tmp.name, "recorder.dll")
        with open(rec, "wb") as f:
            f.write(b"not a recorder")
        orig = sr.record_one
        sr.record_one = lambda st, sc, game, ddir, timeout, env=None: ""
        try:
            failed = sr.bake_gamestate(self.st, self.game, self.store, "retail", rec, only="a")
        finally:
            sr.record_one = orig
        self.assertEqual(len(failed), 1)
        self.assertIn("no log", failed[0])

    def test_frames(self):
        self.assertEqual(self.run_mod.frames_for(self.st["scenarios"][0]), ([6, 11], None))
        self.assertEqual(self.run_mod.worst(["SAME", "UNCLEAR", "TINY"]), "UNCLEAR")
        self.assertEqual(self.run_mod.worst(["SAME", "DIFFERENT"]), "DIFFERENT")

    def test_bake_then_run(self):
        sr = self.run_mod
        self.assertEqual(sr.bake(self.st, self.game, self.store, "retail", "small"), [])
        self.assertEqual(self.calls[0], ("a", [("gl_mode", "6")]))
        self.assertEqual(os.listdir(os.path.join(self.game, "main", "demos")), [], "demo copies removed afterwards")
        bake_rec = sr.load_json(os.path.join(sr.suite_dir(self.store, self.st), "refs", "retail", "small", "bake.json"))
        self.assertTrue(bake_rec["scenarios"]["a"]["ok"])
        self.assertEqual(bake_rec["scenarios"]["a"]["frames"], [6, 11])
        self.calls.clear()
        self.shift["b"] = 5                                    # the new build draws scenario b differently
        out = os.path.join(self.tmp.name, "out")
        summary = sr.run(self.st, self.game, self.store, out)
        self.assertEqual(self.calls[0][1], [("r_post", "0"), ("vid_size", "8x6")], "classic look, then new_set")
        sc = summary["profiles"]["small"]["scenarios"]
        self.assertEqual(sc["a"]["verdict"], "SAME")
        self.assertEqual(sc["b"]["verdict"], "DIFFERENT")
        self.assertTrue(os.path.isfile(os.path.join(out, sc["b"]["frames"][0]["diff"])))
        self.assertTrue(os.path.isfile(os.path.join(out, "summary.html")))
        self.assertIn("look at: b", "\n".join(sr.headline(summary)))
        with self.assertRaises(self.suite.SuiteError):
            sr.run(self.st, self.game, self.store, out)        # --out already used

    def test_quick(self):
        sr = self.run_mod
        self.assertEqual(sr.bake(self.st, self.game, self.store, "retail", "small"), [])
        self.calls.clear()
        self.one_side.clear()
        self.shift["b"] = 5
        summary = sr.run(self.st, self.game, self.store, os.path.join(self.tmp.name, "q"), quick=True)
        self.assertEqual([c[0] for c in self.calls], ["b"], "only the quick group")
        self.assertEqual(self.one_side, [True], "one game run per scenario")
        rec = summary["profiles"]["small"]["scenarios"]["b"]
        self.assertEqual((rec["verdict"], rec["frames"][0]["n_b"]), ("DIFFERENT", 1))
        self.assertTrue(summary["quick"])
        self.assertEqual([s["id"] for s in sr.selected(self.st, "quick,a")], ["a", "b"], "groups and ids mix")
        self.assertEqual(sr.selected(self.st, "quick", "other"), [], "a profile the group does not list")

    def test_accept_known_differences(self):
        sr = self.run_mod
        self.assertEqual(sr.bake(self.st, self.game, self.store, "retail", "small"), [])
        self.shift["a"] = 5                                    # the build differs on purpose in scenario a
        with self.assertRaises(self.suite.SuiteError):
            sr.accept(self.st, self.game, self.store, "small", "a", " ")       # a reason is required
        done = sr.accept(self.st, self.game, self.store, "small", "a,b", "view kick kept as the original game")
        self.assertEqual(done, {"a": [6, 11]}, "only frames that differ are approved; b matches and is not")
        summary = sr.run(self.st, self.game, self.store, os.path.join(self.tmp.name, "k1"))
        rows = summary["profiles"]["small"]["scenarios"]
        self.assertEqual(rows["a"]["verdict"], "KNOWN")
        self.assertEqual(rows["a"]["frames"][0]["known"], "view kick kept as the original game")
        self.assertTrue(os.path.isfile(rows["a"]["frames"][0]["approved_diff"]), "the approved difference is kept")
        self.assertEqual(rows["b"]["verdict"], "SAME")
        self.assertNotIn("look at", "\n".join(sr.headline(summary)))
        sr.accept(self.st, self.game, self.store, "small", "a", "second reason", frames=["11"])
        rows = sr.load_json(os.path.join(sr.accepted_dir(self.store, self.st, "small"), "accepted.json"))["scenarios"]
        self.assertEqual(rows["a"]["frames"], {"6": "view kick kept as the original game", "11": "second reason"},
                         "--frames adds to the approval")
        self.shift["a"] = 9                                    # the approved picture changed: report it
        summary = sr.run(self.st, self.game, self.store, os.path.join(self.tmp.name, "k2"))
        rec = summary["profiles"]["small"]["scenarios"]["a"]
        self.assertEqual(rec["verdict"], "DIFFERENT")
        self.assertEqual(rec["frames"][0]["changed_from"], "the approved picture")
        self.shift["a"] = 0                                    # back like the reference: approving again clears it
        self.assertEqual(sr.accept(self.st, self.game, self.store, "small", "a", "x"), {})
        summary = sr.run(self.st, self.game, self.store, os.path.join(self.tmp.name, "k3"))
        self.assertEqual(summary["profiles"]["small"]["scenarios"]["a"]["verdict"], "SAME")

    def test_bad_groups(self):
        y = __import__("kpb.yamlmini", fromlist=["x"])
        base = self.DOC.split("groups:")[0]
        for g in ("groups:\n  quick: {small: [nope]}\n", "groups:\n  a: {small: [b]}\n",
                  "groups:\n  quick: {huge: [b]}\n", "groups:\n  quick: [b]\n", "groups:\n  quick: {small: []}\n"):
            with self.assertRaises(self.suite.SuiteError, msg=g):
                self.suite.check(y.loads(base + g))

    def test_wrong_size_and_changed_demo(self):
        sr = self.run_mod
        st = self.suite.check(__import__("kpb.yamlmini", fromlist=["x"]).loads(self.DOC.replace("8x6", "16x12")))
        probs = sr.bake(st, self.game, self.store, "retail", "small", only="a")
        self.assertTrue(probs and "8x6" in probs[0], probs)
        # a demo that changed after the bake must not be compared
        self.assertEqual(sr.bake(self.st, self.game, self.store, "retail", "small", force=True), [])
        ddir = sr.demos_dir(self.store, self.st)
        p = os.path.join(ddir, "kpb_a.dm2")
        with open(p, "wb") as f:
            f.write(b"recorded again")
        idx = sr.load_json(os.path.join(ddir, "demos.json"))
        idx["kpb_a.dm2"]["sha256"] = install.sha256_file(p)
        sr.save_json(os.path.join(ddir, "demos.json"), idx)
        summary = sr.run(self.st, self.game, self.store, os.path.join(self.tmp.name, "out2"), only="a")
        self.assertIn("bake again", summary["profiles"]["small"]["scenarios"]["a"]["error"])

    def test_placer_never_overwrites(self):
        sr = self.run_mod
        with open(os.path.join(self.game, "main", "demos", "kpb_a.dm2"), "wb") as f:
            f.write(b"someone else's demo")
        pl = sr.DemoPlacer(self.st, self.store, self.game)
        with self.assertRaises(self.suite.SuiteError):
            pl.place("kpb_a.dm2")
        with self.assertRaises(self.suite.SuiteError):
            pl.place("kpb_missing.dm2")

    def recorder_setup(self, logs):
        """A game DLL in the install, a recorder file, and record_one replaced by a fake that writes the next log of
        `logs` (each a function of the scenario id) to KPV_OUT."""
        sr = self.run_mod
        with open(os.path.join(self.game, "main", "gamex86.dll"), "wb") as f:
            f.write(b"game")
        rec = os.path.join(self.tmp.name, "recorder.dll")
        with open(rec, "wb") as f:
            f.write(b"recorder")
        plays = []

        def fake_record_one(st, sc, game, ddir, timeout, env=None):
            text = logs[len(plays) % len(logs)](sc["id"])
            plays.append(sc["id"])
            with open(env["KPV_OUT"], "w") as f:
                f.write(text)
            with open(os.path.join(ddir, sc["demo"]), "wb") as f:
                f.write(b"demo")
            return ""

        orig = sr.record_one
        sr.record_one = fake_record_one
        self.addCleanup(setattr, sr, "record_one", orig)
        return rec, plays

    def test_bake_and_run_with_a_recorder(self):
        sr = self.run_mod
        rec, plays = self.recorder_setup([lambda sid: gs_log(5)])
        self.assertEqual(sr.bake(self.st, self.game, self.store, "retail", "small", recorder=rec), [])
        self.assertEqual(plays, ["a", "a", "b", "b"], "each scenario played twice for the reference")
        gdir = sr.gamestate_ref_dir(self.store, self.st, "retail")
        self.assertTrue(os.path.isfile(os.path.join(gdir, "a.log")))
        self.assertFalse(os.path.exists(os.path.join(gdir, "repeat", "a.log")), "the repeat is not kept")
        self.assertEqual(sr.bake(self.st, self.game, self.store, "retail", "small", recorder=rec), [])
        self.assertEqual(len(plays), 4, "an existing reference game state is not recorded again")
        # the new build: scenario b's state differs from frame 3
        rec_logs = {"a": gs_log(5), "b": gs_log(5, change_at=3)}
        self.recorder_setup([lambda sid: rec_logs[sid]])
        out = os.path.join(self.tmp.name, "out")
        summary = sr.run(self.st, self.game, self.store, out, recorder=rec)
        g = summary["gamestate"]["scenarios"]
        self.assertEqual(g["a"]["verdict"], "SAME")
        self.assertEqual(g["b"]["verdict"], "DIFFERENT")
        self.assertEqual(g["b"]["refs"]["retail"]["categories"]["state"]["first"], 3)
        self.assertIn("game state vs retail: 1 DIFFERENT, 1 SAME", "\n".join(sr.headline(summary)))
        self.assertEqual(sr.gamestate_bad(summary), ["b"])
        with open(os.path.join(out, "summary.html"), encoding="utf-8") as f:
            self.assertIn("game state vs retail", f.read())
        with open(os.path.join(self.game, "main", "gamex86.dll"), "rb") as f:
            self.assertEqual(f.read(), b"game", "the install's own game DLL is back")

    def test_reference_game_state_must_repeat(self):
        sr = self.run_mod
        rec, plays = self.recorder_setup([lambda sid: gs_log(5), lambda sid: gs_log(5, change_at=2)])
        problems = sr.bake(self.st, self.game, self.store, "retail", "small", only="a", recorder=rec)
        self.assertEqual(len(problems), 1)
        self.assertIn("two plays on the same install differ", problems[0])
        rr = sr.load_json(os.path.join(sr.gamestate_ref_dir(self.store, self.st, "retail"), "gamestate.json"))
        self.assertFalse(rr["scenarios"]["a"]["ok"])
        # a run then reports the scenario as MISSING rather than comparing against it
        self.recorder_setup([lambda sid: gs_log(5)])
        summary = sr.run(self.st, self.game, self.store, os.path.join(self.tmp.name, "o"), only="a", recorder=rec)
        self.assertEqual(summary["gamestate"]["scenarios"]["a"]["verdict"], "MISSING")

    def test_saves_are_kept_and_compared(self):
        sr = self.run_mod
        save = os.path.join(self.game, "main", "save")
        title = [b"10:01 01/01 sy1".ljust(32, b"\0")]
        body = {"a": b"game state"}

        def writes_a_save(sid):
            os.makedirs(os.path.join(save, "kpbgs"), exist_ok=True)
            with open(os.path.join(save, "kpbgs", "server.ssv"), "wb") as f:
                f.write(title[0] + b"sy1 map")
            with open(os.path.join(save, "kpbgs", "game.ssv"), "wb") as f:
                f.write(body["a"])
            return gs_log(3)

        rec, plays = self.recorder_setup([writes_a_save])
        self.assertEqual(sr.bake(self.st, self.game, self.store, "retail", "small", only="a", recorder=rec), [])
        gdir = sr.gamestate_ref_dir(self.store, self.st, "retail")
        self.assertTrue(os.path.isfile(os.path.join(gdir, "a.save", "kpbgs", "game.ssv")))
        self.assertFalse(os.path.exists(os.path.join(gdir, "repeat", "a.save")))
        self.assertFalse(os.path.exists(save), "the install's saves are put back (it had none)")
        title[0] = b"10:02 01/01 sy1".ljust(32, b"\0")             # another time in the title only: still the same
        out = os.path.join(self.tmp.name, "o1")
        summary = sr.run(self.st, self.game, self.store, out, only="a", recorder=rec)
        self.assertEqual(summary["gamestate"]["scenarios"]["a"]["verdict"], "SAME")
        body["a"] = b"game stat3"                                   # the game's own save file differs
        summary = sr.run(self.st, self.game, self.store, os.path.join(self.tmp.name, "o2"), only="a", recorder=rec)
        row = summary["gamestate"]["scenarios"]["a"]
        self.assertEqual(row["verdict"], "DIFFERENT")
        self.assertIn("kpbgs/game.ssv differs at byte 9", row["refs"]["retail"]["saves"][0])

    def test_game_state_scenes_take_no_pictures(self):
        sr = self.run_mod
        st = self.suite.check(yamlmini_loads(self.DOC.replace("groups:", "  - {id: g, start: s, setup: [], do: [hold 1]}\ngroups:")))
        rec, plays = self.recorder_setup([lambda sid: gs_log(3)])
        self.assertEqual(sr.bake(st, self.game, self.store, "retail", "small", only="g", recorder=rec), [])
        self.assertEqual(self.calls, [], "no picture capture for a scene without shots")
        self.assertEqual(plays, ["g", "g"])
        summary = sr.run(st, self.game, self.store, os.path.join(self.tmp.name, "o"), only="g", recorder=rec)
        self.assertEqual(self.calls, [])
        self.assertEqual(summary["profiles"], {})
        self.assertEqual(summary["gamestate"]["scenarios"]["g"]["verdict"], "SAME")
        self.assertEqual(sr.record(st, self.game, self.store, only="g"), [], "nothing to record for it")

    def test_run_needs_the_same_recorder(self):
        sr = self.run_mod
        rec, plays = self.recorder_setup([lambda sid: gs_log(3)])
        sr.bake(self.st, self.game, self.store, "retail", "small", only="a", recorder=rec)
        with open(rec, "wb") as f:
            f.write(b"another recorder")
        summary = sr.run(self.st, self.game, self.store, os.path.join(self.tmp.name, "o"), only="a", recorder=rec)
        row = summary["gamestate"]["scenarios"]["a"]
        self.assertEqual(row["verdict"], "MISSING")
        self.assertIn("another recorder", row["refs"]["retail"]["detail"][0])


def yamlmini_loads(text):
    from kpb import yamlmini
    return yamlmini.loads(text)


def gs_log(frames, change_at=None, raw_at=None, event_at=None):
    """A recorder log of `frames` frames on one map; from frame change_at an entity's state differs, from raw_at only
    the raw float hash, at event_at one event."""
    lines = ["KPV api=3", "INIT", "SPAWN m ents=1 len=1 spawn="]
    for n in range(frames + 1):
        if n == 0:
            lines.append("E 1 o=0,0,0 m=1")
        if change_at is not None and n == change_at:
            lines.append("E 1 o=8,0,0 m=1")
        if event_at is not None and n == event_at:
            lines.append("S 1 0 3 255 64 0")
        q = "q%d" % (2 if change_at is not None and n >= change_at else 1)
        raw = "r%d" % (2 if raw_at is not None and n >= raw_at else 1)
        lines.append("F %d n=2 inuse=1 %s raw=%s ev=e msg=m tr=0/t" % (n, "q=" + q, raw))
    return "\n".join(lines) + "\n"


class GameState(unittest.TestCase):
    def write(self, d, name, text):
        p = os.path.join(d, name)
        with open(p, "w") as f:
            f.write(text)
        return p

    def test_verdicts(self):
        from kpb import gamestate
        with tempfile.TemporaryDirectory() as d:
            ref = self.write(d, "ref.log", gs_log(6))
            self.assertEqual(gamestate.compare(ref, self.write(d, "same.log", gs_log(6)))["verdict"], "SAME")
            self.assertEqual(gamestate.compare(ref, self.write(d, "short.log", gs_log(5)))["verdict"], "SAME",
                             "a log stopped a frame earlier is compared over the frames both have")
            r = gamestate.compare(ref, self.write(d, "raw.log", gs_log(6, raw_at=2)))
            self.assertEqual(r["verdict"], "TINY")
            self.assertEqual(r["categories"]["raw"], {"first": 2, "count": 5})
            r = gamestate.compare(ref, self.write(d, "state.log", gs_log(6, change_at=4)))
            self.assertEqual(r["verdict"], "DIFFERENT")
            self.assertEqual(r["categories"]["state"]["first"], 4)
            self.assertTrue(any("entity 1: o 0,0,0 -> 8,0,0" in x for x in r["detail"]), r["detail"])
            r = gamestate.compare(ref, self.write(d, "event.log", gs_log(6, event_at=3)))
            self.assertEqual(r["verdict"], "DIFFERENT")
            self.assertEqual(r["categories"]["events"]["first"], 3)
            self.assertTrue(any("S 1 0 3" in x for x in r["detail"]), r["detail"])
            self.assertEqual(gamestate.compare(ref, os.path.join(d, "none.log"))["verdict"], "MISSING")
            self.assertEqual(gamestate.compare(ref, self.write(d, "empty.log", "KPV api=3\n"))["verdict"], "MISSING")

    def test_a_game_that_stopped_early_is_different(self):
        from kpb import gamestate
        with tempfile.TemporaryDirectory() as d:
            ref = self.write(d, "ref.log", gs_log(60))
            r = gamestate.compare(ref, self.write(d, "new.log", gs_log(20)))
            self.assertEqual(r["verdict"], "DIFFERENT")
            self.assertIn("stopped early", r["detail"][0])

    def test_trace_detail_and_command_line(self):
        from kpb import gamestate
        with tempfile.TemporaryDirectory() as d:
            base = gs_log(3)
            ref = self.write(d, "ref.log", base.replace("F 2 ", "T 2 1 2 3 | aa\nF 2 "))
            new = self.write(d, "new.log", base.replace("F 2 ", "T 2 1 2 4 | aa\nF 2 ").replace("F 2 n=2 inuse=1 q=q1 raw=r1 ev=e msg=m tr=0/t",
                                                                                         "F 2 n=2 inuse=1 q=q1 raw=r1 ev=e msg=m tr=1/u"))
            r = gamestate.compare(ref, new)
            self.assertEqual(r["verdict"], "TINY")
            self.assertTrue(any("trace 1: T 2 1 2 3 | T 2 1 2 4" in x for x in r["detail"]), r["detail"])
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(gamestate.main([ref, new]), 0)
            self.assertIn("TINY", out.getvalue())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(gamestate.main([ref, os.path.join(d, "none.log")]), 1)

    def test_a_removed_entity_is_a_state_difference(self):
        from kpb import gamestate
        with tempfile.TemporaryDirectory() as d:
            ref = self.write(d, "ref.log", gs_log(3))
            new = self.write(d, "new.log", gs_log(3).replace("F 2 ", "X 1\nF 2 "))
            r = gamestate.compare(ref, new)
            self.assertEqual(r["verdict"], "DIFFERENT")
            self.assertTrue(any("exists only in the reference" in x for x in r["detail"]), r["detail"])


if __name__ == "__main__":
    unittest.main()
