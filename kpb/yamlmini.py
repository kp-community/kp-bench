"""A small YAML reader for kp-bench's suite files, so that nothing has to be installed.

It reads the subset the suite files use and refuses everything else with the line number:
block mappings (`key: value`), block sequences (`- item`, including `- key: value` mappings), flow sequences
(`[a, b c, 1]`), flow mappings (`{a: 1, b: x}`), `#` comments, single- or double-quoted strings, integers, floats,
true / false / null. Not supported: anchors, tags, multi-line strings, multiple documents, tabs for indentation.
"""
import re


class YamlError(ValueError):
    pass


_INT = re.compile(r"^[-+]?\d+$")
_FLOAT = re.compile(r"^[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?$")


def _strip_comment(s):
    out, q = [], None
    for i, c in enumerate(s):
        if q:
            if c == q:
                q = None
        elif c in "'\"":
            q = c
        elif c == "#" and (i == 0 or s[i - 1] in " \t"):
            break
        out.append(c)
    return "".join(out).rstrip()


def _scalar(tok, ln):
    t = tok.strip()
    if t == "":
        return None
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"":
        return t[1:-1]
    if t[0] in "'\"":
        raise YamlError("line %d: unterminated string %r" % (ln, t))
    if t in ("true", "True"):
        return True
    if t in ("false", "False"):
        return False
    if t in ("null", "~"):
        return None
    if _INT.match(t):
        return int(t)
    if _FLOAT.match(t):
        return float(t)
    if t[0] in "&*!|>":
        raise YamlError("line %d: unsupported YAML feature in %r" % (ln, t))
    return t


def _split_top(s, ln):
    """Split a flow body on commas that are not inside brackets or quotes."""
    parts, depth, q, cur = [], 0, None, []
    for c in s:
        if q:
            cur.append(c)
            if c == q:
                q = None
            continue
        if c in "'\"":
            q = c
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth < 0:
                raise YamlError("line %d: unbalanced brackets" % ln)
        if c == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
    if q or depth:
        raise YamlError("line %d: unbalanced brackets or quotes" % ln)
    parts.append("".join(cur))
    return parts


def _key_split(s, ln):
    """'key: value' -> (key, value-text) or None when s is not a mapping entry."""
    q = None
    for i, c in enumerate(s):
        if q:
            if c == q:
                q = None
        elif c in "'\"":
            q = c
        elif c in "[{":
            return None
        elif c == ":" and (i + 1 == len(s) or s[i + 1] == " "):
            key = s[:i].strip()
            if not key:
                raise YamlError("line %d: empty key" % ln)
            return _scalar(key, ln), s[i + 1:].strip()
    return None


def _value(text, ln):
    t = text.strip()
    if t.startswith("["):
        if not t.endswith("]"):
            raise YamlError("line %d: flow sequence must close on the same line" % ln)
        return [_value(p, ln) for p in _split_top(t[1:-1], ln) if p.strip() != ""]
    if t.startswith("{"):
        if not t.endswith("}"):
            raise YamlError("line %d: flow mapping must close on the same line" % ln)
        out = {}
        for p in _split_top(t[1:-1], ln):
            if not p.strip():
                continue
            kv = _key_split(p.strip(), ln)
            if kv is None:
                raise YamlError("line %d: %r is not 'key: value'" % (ln, p.strip()))
            out[kv[0]] = _value(kv[1], ln)
        return out
    return _scalar(t, ln)


def loads(text):
    lines = []
    for n, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise YamlError("line %d: tabs are not allowed for indentation" % n)
        s = _strip_comment(raw)
        if s.strip() in ("---", "..."):
            continue
        if s.strip():
            lines.append((n, len(s) - len(s.lstrip()), s.strip()))
    if not lines:
        return None
    val, i = _block(lines, 0, lines[0][1])
    if i != len(lines):
        raise YamlError("line %d: unexpected indentation" % lines[i][0])
    return val


def _block(lines, i, indent):
    if lines[i][2].startswith("- ") or lines[i][2] == "-":
        return _seq(lines, i, indent)
    return _map(lines, i, indent)


def _map(lines, i, indent, first=None):
    out = {}
    while i < len(lines) or first is not None:
        if first is not None:
            # the "- key: value" line of a sequence item: the caller has already moved i past it
            ln, ind, s = first
            first = None
            i -= 1
        else:
            ln, ind, s = lines[i]
        if ind < indent:
            break
        elif ind > indent:
            raise YamlError("line %d: unexpected indentation" % ln)
        if s.startswith("- "):
            break
        kv = _key_split(s, ln)
        if kv is None:
            raise YamlError("line %d: expected 'key: value', got %r" % (ln, s))
        k, rest = kv
        if k in out:
            raise YamlError("line %d: duplicate key %r" % (ln, k))
        i += 1
        if rest:
            out[k] = _value(rest, ln)
        elif i < len(lines) and (lines[i][1] > ind or (lines[i][1] == ind and lines[i][2].startswith("-"))):
            out[k], i = _block(lines, i, lines[i][1])
        else:
            out[k] = None
    return out, i


def _seq(lines, i, indent):
    out = []
    while i < len(lines):
        ln, ind, s = lines[i]
        if ind < indent or not (s.startswith("- ") or s == "-"):
            if ind > indent:
                raise YamlError("line %d: unexpected indentation" % ln)
            break
        if ind > indent:
            raise YamlError("line %d: unexpected indentation" % ln)
        item = s[1:].strip()
        i += 1
        if not item:
            if i < len(lines) and lines[i][1] > ind:
                v, i = _block(lines, i, lines[i][1])
            else:
                v = None
            out.append(v)
            continue
        kv = _key_split(item, ln)
        if kv is not None:
            # "- key: value" starts a mapping whose further keys sit at the item's column
            col = ind + (len(s) - len(item))
            v, i = _map(lines, i, col, first=(ln, col, item))
            out.append(v)
        else:
            out.append(_value(item, ln))
    return out, i


def load(path):
    with open(path, encoding="utf-8") as f:
        return loads(f.read())
