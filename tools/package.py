"""Builds the release zip. Standard library only; build the DLLs first (wrap\\build.cmd).

    python tools/package.py [--out dist]

The zip holds kpbench.py, the kpb package, the tests, the suite files, the two prebuilt capture DLLs with their source, README.md and LICENSE, all in a
folder named kp-bench-VERSION. The version comes from kpb/__init__.py.
"""
import argparse
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from kpb import __version__  # noqa: E402

FILES = ["README.md", "LICENSE", "kpbench.py"]
FOLDERS = {"kpb": (".py",), "tests": (".py",), "suites": (".yaml",), "wrap": (".dll", ".c", ".h", ".def", ".inc", ".py", ".cmd")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "dist"))
    a = ap.parse_args()
    names = list(FILES)
    for folder, exts in FOLDERS.items():
        names += [folder + "/" + n for n in sorted(os.listdir(os.path.join(ROOT, folder))) if n.endswith(exts)]
    for need in ("wrap/kpshot.dll", "wrap/kpshot_opengl32.dll"):
        if need not in names:
            sys.exit("package: %s is missing (run wrap\\build.cmd)" % need)
    os.makedirs(a.out, exist_ok=True)
    base = "kp-bench-" + __version__
    path = os.path.join(a.out, base + ".zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n in names:
            z.write(os.path.join(ROOT, *n.split("/")), base + "/" + n)
    print("%s: %d files" % (path, len(names)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
