"""Handling of a game install as a black box that is touched as little as possible and put back exactly.

What a session does to an install:
  * adds files (the capture DLLs) and records them in a restore manifest;
  * in `ref` capture mode, replaces ref_gl.dll for the duration of a run;
  * `suite bake` / `run --recorder` put a recording game DLL in place of main/gamex86.dll (the original is backed up and also copied
    beside it as gamex86_real.dll, which the recording DLL loads);
  * backs up the files the game itself rewrites (config.cfg, autoexec.cfg, qconsole.log and the save folder) and puts
    them back after every run.
Nothing else is moved, renamed or edited: patches (wsock32.dll), OpenGL wrappers (opengl32.dll) and every other file stay
where they are. The manifest holds a SHA-256 of every file in the install folder, the .cfg / .dll files of the game folder
and the save folder, and the end of a session verifies them. A manifest left behind by an interrupted run blocks the next
run (`kpbench.py restore --game DIR` restores from it).
"""
import hashlib
import json
import os
import shutil
import sys
import time

STATE_DIR = ".kpbench-restore"
GAMEDIR = "main"
MUTABLE = (GAMEDIR + "/config.cfg", GAMEDIR + "/autoexec.cfg", GAMEDIR + "/qconsole.log")
SAVE = GAMEDIR + "/save"
LITTER = (".log", ".lock", ".lck", ".pid")     # new files with these endings are the game's own and are removed


class InstallError(Exception):
    pass


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _tree_hashes(root):
    out = {}
    if os.path.isdir(root):
        for dp, _dn, fn in os.walk(root):
            for n in fn:
                p = os.path.join(dp, n)
                out[os.path.relpath(p, root).replace("\\", "/")] = sha256_file(p)
    return out


def snapshot(root):
    """SHA-256 of the files the session promises to leave alone (relative path -> hash)."""
    snap = {}
    for n in os.listdir(root):
        p = os.path.join(root, n)
        if os.path.isfile(p):
            snap[n] = sha256_file(p)
    gd = os.path.join(root, GAMEDIR)
    if os.path.isdir(gd):
        for n in os.listdir(gd):
            p = os.path.join(gd, n)
            if os.path.isfile(p) and n.lower().endswith((".cfg", ".dll", ".log")):
                snap[GAMEDIR + "/" + n] = sha256_file(p)
    for rel, h in _tree_hashes(os.path.join(root, SAVE)).items():
        snap[SAVE + "/" + rel] = h
    return snap


def _p(root, rel):
    return os.path.join(root, *rel.split("/"))


def _set_aside(root, rel, keepdir):
    """Copies a file or folder of the install into keepdir (made on first use)."""
    src, dst = _p(root, rel), os.path.join(keepdir, *rel.split("/"))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isdir(src):
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)


def restore_from_state(root, later=False, accept=False):
    """Puts the install back from its restore manifest and verifies it. Returns a list of problems (empty = clean).

    later: the session was interrupted and time may have passed (the `restore` command). The user may have played since, so
    every file that is about to be replaced by an older one is first copied to a kpbench-kept-... folder, and new files
    are left alone. accept: drop the manifest even if files differ from before the session.
    """
    sd = os.path.join(root, STATE_DIR)
    if not os.path.isdir(root):
        raise InstallError("%s: no such folder" % root)
    if not os.path.isdir(sd):
        raise InstallError("%s: nothing to restore" % root)
    mp = os.path.join(sd, "manifest.json")
    if not os.path.isfile(mp):                    # interrupted while still backing up: the install was not changed yet
        shutil.rmtree(sd)
        return []
    with open(mp, encoding="utf-8") as f:
        man = json.load(f)
    keepdir = os.path.join(root, "kpbench-kept-" + time.strftime("%Y%m%d-%H%M%S"))
    for rel in man["created"]:
        p = _p(root, rel)
        if os.path.isfile(p):
            os.remove(p)
    for rel in man["backed_up"]:
        saved = os.path.join(sd, "files", rel.replace("/", "__"))
        dst = _p(root, rel)
        have, had = os.path.isfile(dst), os.path.isfile(saved)
        if have and had and sha256_file(dst) == sha256_file(saved):
            continue
        if have and later:
            _set_aside(root, rel, keepdir)
        if had:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(saved, dst)
        elif have:
            os.remove(dst)                        # it did not exist before
    savedir = _p(root, SAVE)
    saved = os.path.join(sd, "save")
    if os.path.isdir(savedir) != man["save_backed_up"] or _tree_hashes(savedir) != _tree_hashes(saved):
        if os.path.isdir(savedir):
            if later:
                _set_aside(root, SAVE, keepdir)
            shutil.rmtree(savedir)
        if man["save_backed_up"]:
            shutil.copytree(saved, savedir)
    problems = []
    now = snapshot(root)
    for rel, h in man["snapshot"].items():
        if now.get(rel) != h:
            problems.append("%s: %s" % (rel, "missing" if rel not in now else "differs from before the session"))
    # files that were not there before: the game's own logs and lock files go, anything else is not ours to delete
    for rel in now:
        if rel in man["snapshot"]:
            continue
        if rel.lower().endswith(LITTER) and not later:
            os.remove(_p(root, rel))
            print("removed a file the game created during the session: " + rel, file=sys.stderr)
        else:
            print("left in place, new since the session began: " + rel, file=sys.stderr)
    if os.path.isdir(keepdir):
        print("copies of the configs, logs and saves found before restoring are in %s (delete it if you do not need them)" % keepdir, file=sys.stderr)
    if not problems or accept:
        shutil.rmtree(sd)
    return problems


class Install:
    """One game folder under a session."""

    def __init__(self, root):
        self.root = os.path.abspath(root)
        for need in ("kingpin.exe", "ref_gl.dll", GAMEDIR):
            if not os.path.exists(os.path.join(self.root, need)):
                raise InstallError("%s is not a Kingpin install: %s is missing" % (self.root, need))
        self.state = os.path.join(self.root, STATE_DIR)
        self.created = []
        self.began = False
        self.renderer_replaced = False

    def _manifest(self, **extra):
        self.man.update(extra)
        with open(os.path.join(self.state, "manifest.json"), "w") as f:
            json.dump(self.man, f, indent=1)

    def begin(self):
        if os.path.exists(self.state):
            raise InstallError("%s holds a restore manifest from an interrupted run. Restore it first: "
                               "python kpbench.py restore --game \"%s\"" % (self.state, self.root))
        os.makedirs(os.path.join(self.state, "files"))
        backed = [r for r in MUTABLE if os.path.isfile(_p(self.root, r))] + ["ref_gl.dll"]
        for rel in backed:
            shutil.copy2(_p(self.root, rel), os.path.join(self.state, "files", rel.replace("/", "__")))
        save = _p(self.root, SAVE)
        has_save = os.path.isdir(save)
        if has_save:
            shutil.copytree(save, os.path.join(self.state, "save"))
        self.man = {"created": [], "backed_up": list(dict.fromkeys(backed + list(MUTABLE))),
                    "save_backed_up": has_save, "snapshot": snapshot(self.root)}
        self._manifest()
        self.began = True

    def hashes(self):
        """Hashes of the files that identify this install's setup (for the report)."""
        out = {}
        for n in ("kingpin.exe", "ref_gl.dll", "wsock32.dll", "opengl32.dll", GAMEDIR + "/gamex86.dll"):
            p = _p(self.root, n)
            out[n] = self.man["snapshot"].get(n) or (sha256_file(p) if os.path.isfile(p) else None)
        return out

    def add_file(self, src, name):
        dst = _p(self.root, name)
        if os.path.exists(dst):
            raise InstallError("%s already exists in the install: not overwriting it" % dst)
        self.created.append(name)                 # recorded first: an interruption cannot leave an unknown file behind
        self._manifest(created=self.created)
        shutil.copy2(src, dst)

    def replace_file(self, rel, src):
        """Puts src in place of the install's own file rel for the session. The original is backed up and listed in the
        manifest first, so end() (or `restore` after an interruption) puts it back."""
        dst = _p(self.root, rel)
        if not os.path.isfile(dst):
            raise InstallError("%s is not in the install" % dst)
        saved = os.path.join(self.state, "files", rel.replace("/", "__"))
        if not os.path.exists(saved):
            shutil.copy2(dst, saved)
        if rel not in self.man["backed_up"]:
            self.man["backed_up"].append(rel)
            self._manifest()
        shutil.copyfile(src, dst)

    def set_renderer(self, src):
        """Installs src as ref_gl.dll (None puts the install's own back)."""
        if src is None and not self.renderer_replaced:
            return                                # never touched
        self.renderer_replaced = src is not None
        dst = _p(self.root, "ref_gl.dll")
        saved = os.path.join(self.state, "files", "ref_gl.dll")
        shutil.copyfile(src if src else saved, dst)

    def reset_run_state(self):
        """Between runs: the game's own mutable files back to their starting content."""
        for rel in MUTABLE:
            saved = os.path.join(self.state, "files", rel.replace("/", "__"))
            dst = _p(self.root, rel)
            if os.path.isfile(saved):
                shutil.copyfile(saved, dst)
            elif os.path.isfile(dst):
                os.remove(dst)
        savedir = _p(self.root, SAVE)
        if self.man["save_backed_up"]:
            if _tree_hashes(savedir) != _tree_hashes(os.path.join(self.state, "save")):
                shutil.rmtree(savedir, ignore_errors=True)
                shutil.copytree(os.path.join(self.state, "save"), savedir)
        elif os.path.isdir(savedir):
            shutil.rmtree(savedir)

    def end(self):
        if not self.began:
            return []
        self.began = False
        return restore_from_state(self.root)
