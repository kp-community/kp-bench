"""Reading a game's `cvarlist` output and comparing the effective settings of two installs."""
import re

BEGIN = "KPB_CVARS_BEGIN"
END = "KPB_CVARS_END"

# Quake II prints "<flag columns> <name> "<value>"": the flag columns are '*' (archived), 'U', 'S', '-' or 'L' or a space.
_LINE = re.compile(r'^(?P<flags>[*USL\- ]{0,6}?)\s*(?P<name>[A-Za-z_][A-Za-z0-9_.\-]*) "(?P<value>.*)"\s*$')


def parse_cvarlist(text):
    """name -> {"value": str, "flags": str} for the lines between the begin and end markers (or the whole text if the
    markers are missing). Lines that do not look like a cvar are ignored."""
    lines = text.splitlines()
    start, stop = 0, len(lines)
    for i, ln in enumerate(lines):
        if BEGIN in ln and not ln.lstrip().startswith("+"):
            start = i + 1
        elif END in ln and start:
            stop = i
            break
    out = {}
    for ln in lines[start:stop]:
        m = _LINE.match(ln.rstrip("\r"))
        if not m:
            continue
        name = m.group("name")
        # a name's own first letters can look like flag letters: the flag columns are fixed width, so re-split on width
        flags = ln[:ln.index(name)] if name in ln else ""
        out[name] = {"value": m.group("value"), "flags": flags.strip()}
    return out


_PRIVATE = re.compile(r"password|^(name|ip|hostname|basedir|cddir|adr\d+|userinfo)$", re.I)


def is_private(name):
    """Cvars that identify a player or a server, or hold a password: never stored or reported."""
    return bool(_PRIVATE.search(name))


def without_private(cv):
    return {n: v for n, v in cv.items() if not is_private(n)}


def parse_config_file(path):
    """The settings of a test config file: lines `set NAME VALUE`, `seta NAME VALUE` or `NAME VALUE`; // comments and
    blank lines are skipped. Anything else (aliases, binds, commands) is refused: the settings are applied on the
    command line, before the renderer starts, and only plain settings can be."""
    out = []
    with open(path, "r", errors="replace") as f:
        for n, raw in enumerate(f, 1):
            ln = raw.split("//", 1)[0].strip()
            if not ln:
                continue
            parts = ln.split(None, 3 if ln.split(None, 1)[0].lower() in ("set", "seta", "sets", "setu") else 1)
            if parts[0].lower() in ("set", "seta", "sets", "setu"):
                parts = parts[1:3]
            if len(parts) != 2:
                raise ValueError("%s line %d: expected 'set NAME VALUE' or 'NAME VALUE', got %r" % (path, n, raw.strip()))
            name, value = parts
            if name.lower() in ("alias", "bind", "exec", "unbind", "echo", "map", "vid_restart"):
                raise ValueError("%s line %d: only cvar settings are supported (%r)" % (path, n, name))
            out.append((name, value.strip().strip('"')))
    return out


def flag_settings(requested, eff_a, eff_b, known_a, known_b):
    """requested: [(name, value)]; eff_*: effective cvars of each side (parse_cvarlist); known_*: names the side's
    own game registers without our settings (None = unknown, no baseline). Returns one row per requested setting."""
    rows = []
    seen = set()
    for name, value in requested:
        if name in seen:
            rows = [r for r in rows if r["name"] != name]
        seen.add(name)
        a = eff_a.get(name, {}).get("value")
        b = eff_b.get(name, {}).get("value")
        notes = []
        for side, eff, known in (("A", a, known_a), ("B", b, known_b)):
            if known is not None and name not in known:
                notes.append("%s does not know this cvar (only created by a set command)" % side)
            if eff is not None and not _same(eff, value):
                notes.append("%s value is %s, not the requested %s" % (side, eff, value))
        if a is not None and b is not None and not _same(a, b):
            notes.append("values differ between sides")
        rows.append({"name": name, "requested": value, "a": a, "b": b, "notes": notes})
    return rows


def _same(x, y):
    try:
        return float(x) == float(y)
    except ValueError:
        return x == y


def differing(eff_a, eff_b, skip=()):
    """Cvars whose value differs between the sides, or that only one side lists (value None on the other)."""
    rows = []
    for name in sorted(set(eff_a) | set(eff_b)):
        if name in skip:
            continue
        a = eff_a.get(name, {}).get("value")
        b = eff_b.get(name, {}).get("value")
        if a is None or b is None:
            rows.append({"name": name, "a": a, "b": b, "notes": ["only %s has this cvar" % ("A" if b is None else "B")]})
        elif not _same(a, b):
            rows.append({"name": name, "a": a, "b": b, "notes": ["values differ between sides"]})
    return rows
