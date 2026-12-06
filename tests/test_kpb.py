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


if __name__ == "__main__":
    unittest.main()
