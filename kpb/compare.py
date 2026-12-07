"""Image comparison and the noise-floor rule.

Per frame, with n_a runs of side A and n_b runs of side B:

  noise     the largest difference between two runs of the same side (all A-A and B-B pairs), measured as
              mad      mean absolute channel difference (0..255)
              changed  fraction of pixels with any channel differing
  cross     the mean of the same two measures over all A-B pairs (n_a * n_b of them)

  The frame is DIFFERENT when  cross_mad > max(K * noise_mad, MAD_FLOOR)  or
                               cross_changed > max(K * noise_changed, CHANGED_FLOOR)
  otherwise SAME. K is the margin (default 2); the floors keep a perfectly repeatable renderer (noise 0) from turning
  one stray pixel into a verdict. With a single run per side there is no noise measurement and only the floors apply.
  DIFFERENT becomes TINY when nobody could see it (mean difference under 0.25 of 255 and fewer than 0.05% of pixels off by
  more than 32 levels). SAME becomes UNCLEAR when the runs of one side already differ so much (mean over 1) that a real
  difference could hide in it.
  A size mismatch is DIFFERENT; a frame missing on either side is MISSING.

Alignment: runs of one side must show the same demo moment at the same frame number. Effects that use random numbers
(sparks, smoke) and dithering make two correct runs differ, but only in part of the picture. If two runs of one side differ
by more than GROSS_LEVEL (32) in any channel on more than 30% of the pixels, the frame is UNALIGNED (a moving camera shows
this when the frame numbers are off). If more than a quarter of the checkable frames are unaligned, the whole comparison is
reported as not valid.

Confidence is about the evidence, not the picture: "low" with one run per side (no noise floor), "medium" with two,
"high" with three or more. A DIFFERENT verdict also carries its ratio to the threshold.
"""
import itertools

from .imageio import Image

try:
    import numpy as _np
except ImportError:            # the standard-library path below gives the same numbers, slowly
    _np = None

K_DEFAULT = 2.0
MAD_FLOOR_DEFAULT = 0.05
CHANGED_FLOOR_DEFAULT = 0.001


GROSS_LEVEL = 32           # a channel difference above this is a gross change (not grain or rounding)


def pair_metrics(a, b, tol=0):
    """Compares two images. Returns None for a size mismatch, else changed pixel count and fraction, mean absolute
    channel difference and the largest channel difference. tol: a channel difference at most this counts as equal."""
    if (a.w, a.h) != (b.w, b.h):
        return None
    npix = a.w * a.h
    if a.rgb == b.rgb:
        return {"pixels": npix, "changed": 0, "changed_frac": 0.0, "gross_frac": 0.0, "mad": 0.0, "max": 0}
    if _np is not None:
        d = _absdiff(a, b)
        m = _pixel_max(d)
        changed = int(_np.count_nonzero(m > tol))
        return {"pixels": npix, "changed": changed, "changed_frac": changed / npix,
                "gross_frac": int(_np.count_nonzero(m > GROSS_LEVEL)) / npix,
                "mad": int(d.sum(dtype=_np.int64)) / (3.0 * npix), "max": int(m.max())}
    d = [abs(x - y) for x, y in zip(a.rgb, b.rgb)]
    total = sum(d)
    mx = max(d)
    changed = sum(1 for p, q, r in zip(d[0::3], d[1::3], d[2::3]) if p > tol or q > tol or r > tol)
    gross = sum(1 for p, q, r in zip(d[0::3], d[1::3], d[2::3]) if p > GROSS_LEVEL or q > GROSS_LEVEL or r > GROSS_LEVEL)
    return {"pixels": npix, "changed": changed, "changed_frac": changed / npix, "gross_frac": gross / npix, "mad": total / (3.0 * npix), "max": mx}


def diff_image(a, b, gain=8):
    """Difference picture: identical pixels black, others dark grey plus the per-channel difference times gain."""
    if (a.w, a.h) != (b.w, b.h):
        raise ValueError("sizes differ")
    out = bytearray(len(a.rgb))
    if a.rgb == b.rgb:
        return Image(a.w, a.h, bytes(out))
    if _np is not None:
        d = _absdiff(a, b)
        o = _np.minimum(255, 64 + d.astype(_np.uint32) * gain).astype(_np.uint8).reshape(-1, 3)
        o[_pixel_max(d) == 0] = 0
        return Image(a.w, a.h, o.tobytes())
    d = [abs(x - y) for x, y in zip(a.rgb, b.rgb)]
    for c in range(3):
        out[c::3] = bytes(min(255, 64 + v * gain) for v in d[c::3])
    for i, (p, q, r) in enumerate(zip(d[0::3], d[1::3], d[2::3])):
        if not (p or q or r):
            out[3 * i:3 * i + 3] = b"\0\0\0"
    return Image(a.w, a.h, bytes(out))


def _absdiff(a, b):
    """|a - b| per channel as a flat uint8 array (numpy path)."""
    x = _np.frombuffer(a.rgb, _np.uint8)
    y = _np.frombuffer(b.rgb, _np.uint8)
    return _np.maximum(x, y) - _np.minimum(x, y)


def _pixel_max(d):
    """The largest channel difference of each pixel (numpy path)."""
    return _np.maximum(_np.maximum(d[0::3], d[1::3]), d[2::3])


def judge(cross_mad, cross_changed, noise_mad, noise_changed, k=K_DEFAULT, mad_floor=MAD_FLOOR_DEFAULT,
          changed_floor=CHANGED_FLOOR_DEFAULT):
    """The noise-floor rule. noise_* may be None (no repeat runs). Returns (verdict, ratio)."""
    thr_mad = max(k * noise_mad, mad_floor) if noise_mad is not None else mad_floor
    thr_chg = max(k * noise_changed, changed_floor) if noise_changed is not None else changed_floor
    ratio = max(cross_mad / thr_mad, cross_changed / thr_chg)
    return ("DIFFERENT" if ratio > 1.0 else "SAME"), ratio


def confidence_for(n_a, n_b):
    n = min(n_a, n_b)
    return "low" if n < 2 else ("medium" if n == 2 else "high")


def compare_frame(runs_a, runs_b, k=K_DEFAULT, mad_floor=MAD_FLOOR_DEFAULT, changed_floor=CHANGED_FLOOR_DEFAULT):
    """runs_a / runs_b: lists of Images of one frame. Returns the frame's comparison record (plain dict)."""
    if not runs_a or not runs_b:
        return {"verdict": "MISSING", "confidence": "none", "n_a": len(runs_a), "n_b": len(runs_b)}
    rec = {"n_a": len(runs_a), "n_b": len(runs_b), "confidence": confidence_for(len(runs_a), len(runs_b))}
    cross = [pair_metrics(a, b) for a in runs_a for b in runs_b]
    if any(m is None for m in cross):
        rec.update(verdict="DIFFERENT", note="image sizes differ", size_a=[runs_a[0].w, runs_a[0].h],
                   size_b=[runs_b[0].w, runs_b[0].h])
        return rec
    within = []
    for runs in (runs_a, runs_b):
        for x, y in itertools.combinations(runs, 2):
            m = pair_metrics(x, y)
            if m is None:
                rec.update(verdict="DIFFERENT", note="image sizes differ between runs of one side")
                return rec
            within.append(m)
    cross_mad = sum(m["mad"] for m in cross) / len(cross)
    cross_chg = sum(m["changed_frac"] for m in cross) / len(cross)
    noise_mad = max(m["mad"] for m in within) if within else None
    noise_chg = max(m["changed_frac"] for m in within) if within else None
    noise_gross = max(m["gross_frac"] for m in within) if within else None
    verdict, ratio = judge(cross_mad, cross_chg, noise_mad, noise_chg, k, mad_floor, changed_floor)
    cross_gross = sum(m["gross_frac"] for m in cross) / len(cross)
    if verdict == "DIFFERENT" and cross_mad < 0.25 and cross_gross < 0.0005:
        verdict = "TINY"
    elif verdict == "SAME" and noise_mad is not None and noise_mad > 1.0:
        verdict = "UNCLEAR"
    rec.update(verdict=verdict, ratio=ratio, cross_mad=cross_mad, cross_changed_frac=cross_chg,
               cross_max=max(m["max"] for m in cross), noise_mad=noise_mad, noise_gross_frac=noise_gross,
               cross_gross_frac=cross_gross, noise_changed_frac=noise_chg,
               width=runs_a[0].w, height=runs_a[0].h)
    return rec
