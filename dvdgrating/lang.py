"""The engine's reports in the window's language (HOLO_LANG=en, set by the window when it starts the engine).

The texts are written in Chinese; in English the reports written next to an exported ISO (the layout and the check
reports) are translated line by line with the catalogue data/lang_en.json, the same way the window translates what
it shows (desktop/DiscDiffractStudio/Ui/Lang.cs): a line found whole, or as one of the catalogue's templates (an
interpolation of the sources is a {0}, {1}, ... in it), else sentence by sentence; what fills a placeholder is
translated in turn. Names and paths stay as they are.
"""
import json
import os
import re
import sys

CJK = re.compile(r"[　-〿㐀-鿿＀-￯]")
HOLE = re.compile(r"\{(\d+)(?:[,:][^{}]*)?\}")
_exact, _patterns, _cache = {}, [], {}
_loaded = False


def english():
    return os.environ.get("HOLO_LANG", "zh") == "en"


def _catalogue_path():
    here = getattr(sys, "_MEIPASS", None)
    for base in ([here] if here else []) + [os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]:
        p = os.path.join(base, "data", "lang_en.json")
        if os.path.exists(p):
            return p
    return None


def _unescape(s):
    return s.replace("{{", "{").replace("}}", "}")


def _load():
    global _loaded
    _loaded = True
    path = _catalogue_path()
    if not path:
        return
    with open(path, encoding="utf-8") as f:
        cat = json.load(f)
    for zh, en in cat.items():
        if not en:
            continue
        if not HOLE.search(zh):
            _exact[_unescape(zh)] = _unescape(en)
            continue
        literal = HOLE.sub("", zh)
        if not CJK.search(literal):
            continue
        parts, at, key = ["^"], 0, ""
        for m in HOLE.finditer(zh):
            part = _unescape(zh[at:m.start()])
            key = part if len(part) > len(key) else key
            parts.append(re.escape(part) + f"(?P<p{m.group(1)}>.*?)")
            at = m.end()
        tail = _unescape(zh[at:])
        key = tail if len(tail) > len(key) else key
        parts.append(re.escape(tail) + r"\Z")                  # \Z: $ would also match before a last line break
        try:
            _patterns.append((re.compile("".join(parts), re.S), en, key, len(CJK.findall(literal))))
        except re.error:
            pass
    _patterns.sort(key=lambda p: -p[3])


def _whole(s, depth, loose=False):
    if s in _exact:
        return _exact[s]
    t = s.strip()
    if t != s and t in _exact:
        return s[:len(s) - len(s.lstrip())] + _exact[t]
    m = CJK.search(s)
    if m:
        a, b = m.start(), len(s) - 1
        while b > a and not CJK.match(s[b]):
            b -= 1
        if (a > 0 or b < len(s) - 1) and s[a:b + 1] in _exact:
            return s[:a] + _exact[s[a:b + 1]] + s[b + 1:]
    if depth > 3:
        return None
    if len(s) > 2 and s[0] == "“" and s[-1] == "”" and "“" not in s[1:]:     # in quotation marks: the inside
        q = _whole(s[1:-1], depth + 1)
        return f'"{q}"' if q is not None else None
    lead = s[:len(s) - len(s.lstrip())]
    if lead and t and s.rstrip() == s:                                    # a template behind leading spaces
        w = _whole(t, depth + 1)
        return lead + w if w is not None else None
    for rx, en, key, weight in _patterns:
        if key and key not in s:
            continue
        mm = rx.match(s)
        if not mm:
            continue
        if weight <= 2 and (len(s) > 40 or any(c in v for v in mm.groupdict().values() if v for c in "。，；：（")):
            continue                                            # a short template ("{0} 到 {1}") for short texts only
        if not loose and any(v and ("。" in v or "\n" in v or "：" in v) for v in mm.groupdict().values()):
            continue                                            # a placeholder holds a value, not sentences
        def fill(h):
            v = mm.groupdict().get("p" + h.group(1))
            return h.group(0) if v is None else _value(v, depth + 1)
        return _unescape(HOLE.sub(fill, en))
    return None


def _value(v, depth):
    if not CJK.search(v):
        return v
    if "、" in v:                                           # a list of known items: item by item
        items = [(_whole(x, depth + 1) if CJK.search(x) else x) for x in v.split("、")]
        if all(x is not None and not CJK.search(x) for x in items):
            return ", ".join(items)
    en = _whole(v, depth)
    if en is None:
        en = _sentences(v) if depth < 3 else v
    if not CJK.search(en) or en != v:                       # translated (a name or a path may keep its Chinese)
        return en
    words = v.split(" ")
    return " ".join((_whole(w, depth + 1) or w) if CJK.search(w) else w for w in words) if len(words) > 1 else en


def _clauses(s):
    for sep in ("：", "，"):
        at = s.find(sep)
        if at <= 0 or at >= len(s) - 1:
            continue
        a, b = s[:at + 1], s[at + 1:]
        ea = _whole(a, 1) or _whole(a[:-1], 1)
        if ea is None and not CJK.search(a[:-1]):               # a name or a number before the colon ("A：...")
            ea = a[:-1]
        if ea is None:
            continue
        if not ea.endswith((":", ",")) and _whole(a, 1) is None:
            ea += ":" if sep == "：" else ","
        return ea + " " + (_whole(b, 1) or _sentences(b))
    for sep in ("，", "、"):                   # clause by clause at every comma, then item by item in a list
        parts = s.split(sep)
        if len(parts) > 1:
            ens = [(_whole(p, 1) or p) if p else p for p in parts]
            if any(e != p for e, p in zip(ens, parts)):
                return ", ".join(ens)
    return s


# a text put together from several pieces is split line by line, then sentence by sentence, then at semicolons; each
# piece is looked up whole before it is split further (a catalogue sentence may hold a semicolon)
_LEVELS = (r"(?<=\n)", r"(?<=[。！？])", r"(?<=；)")
_ENDS = ("\n", "。！？", "；")


def _sentences(s, level=0):
    if level >= len(_LEVELS):
        return _clauses(s)
    pieces = [p for p in re.split(_LEVELS[level], s) if p]
    if len(pieces) <= 1:
        return _sentences(s, level + 1)
    out, i = "", 0
    while i < len(pieces):
        en = None
        for j in range(len(pieces) - 1, i, -1):    # the longest run of pieces from here that the catalogue has whole
            if i == 0 and j == len(pieces) - 1:
                continue                            # the whole text: already tried
            en = _whole("".join(pieces[i:j + 1]), 1)
            if en is not None:
                i = j
                break
        piece = pieces[i]
        i += 1
        if en is None:
            en = _whole(piece, 1)
        if en is None:
            body = piece.rstrip(_ENDS[level])         # only this level's mark: the next level splits the rest
            end = piece[len(body):]
            en = ((_whole(body, 1) or _sentences(body, level + 1)) + end) if body else end
        if out and not out.endswith(("\n", " ")) and not en.startswith("\n"):
            out += " "
        out += en
    return out


# a line the code put together from pieces ("…" + "，箭头{0}" + "：…"): the catalogue has each piece, starting with its
# mark. The last resort, where the rest leaves Chinese: the line is cut before every comma, colon, semicolon, list comma
# and opening bracket and before and after every sentence end, and the longest runs of cuts the catalogue has whole are
# taken.
_JOIN_CUT = re.compile(r"(?=[，：；、（。！？])|(?<=[。！？])")
_JOIN_MARKS = "，：；、（"


def _joined(s):
    pieces = [p for p in _JOIN_CUT.split(s) if p]
    out, i = "", 0
    while i < len(pieces):
        en = None
        for j in range(len(pieces) - 1, i - 1, -1):
            if i == 0 and j == len(pieces) - 1:
                continue                                    # the whole line: already tried
            en = _whole("".join(pieces[i:j + 1]), 1)
            if en is not None and not CJK.search(en):         # a template half filled with Chinese is no match
                i = j + 1
                break
            en = None
        if en is None:
            piece = pieces[i]
            i += 1
            en = _whole(piece, 1)                               # (a user's Chinese name in it)
            if en is None:
                mark = piece[0] if piece[0] in _JOIN_MARKS else ""
                body = piece[len(mark):]
                en = mark + ((_whole(body, 1) or _sentences(body)) if body else "")
        if out and out[-1] in ".!?" and en and en[0] not in " \n":
            out += " "
        out += en
    return out


def _line_joined(line):
    core = line.rstrip("\n")
    std = _whole(line, 0) or _sentences(line)
    if not CJK.search(std) or not core:
        return std
    j = _joined(core) + line[len(core):]
    return j if len(CJK.findall(j)) < len(CJK.findall(std)) else std


PUNCT = [("。", ". "), ("，", ", "), ("：", ": "), ("；", "; "), ("！", "! "), ("？", "? "), ("（", " ("), ("）", ") "),
         ("、", ", "), ("“", '"'), ("”", '"'), ("‘", "'"), ("’", "'"), ("《", '"'), ("》", '"'), ("～", "~"), ("　", " ")]


def _tidy(s):
    if not CJK.search(s):
        return s
    for zh, en in PUNCT:
        s = s.replace(zh, en)
    s = re.sub(r" {2,}", " ", s)
    s = re.sub(r" +([.,:;!?)])", r"\1", s)
    return s.replace(" \n", "\n").rstrip(" ")


def t(s):
    """A text in the language of the window that started the engine (unchanged in Chinese)."""
    if not s or not english() or not CJK.search(s):
        return s
    if not _loaded:
        _load()
    if s in _cache:
        return _cache[s]
    out = _whole(s, 0) or _sentences(s)
    if CJK.search(out):                                     # a template over several sentences only as the last resort
        wide = _whole(s, 0, loose=True)
        if wide is not None and len(CJK.findall(wide)) < len(CJK.findall(out)):
            out = wide
    if CJK.search(out):                                     # a line put together from pieces
        joined = "".join(_line_joined(line) for line in re.split(r"(?<=\n)", s) if line)
        if len(CJK.findall(joined)) < len(CJK.findall(out)):
            out = joined
    out = _tidy(out)
    _cache[s] = out
    return out


def lines(text_lines):
    """A report's lines, each in the window's language (Markdown lines translated one by one; table rows cell by cell)."""
    if not english():
        return list(text_lines)
    out = []
    for line in text_lines:
        whole = t(line)
        if not CJK.search(whole):
            out.append(whole)
        elif "|" in line and line.strip().startswith("|"):
            out.append("|".join((" " + t(cell.strip()) + " ") if CJK.search(cell) else cell for cell in line.split("|")))
        else:
            prefix = re.match(r"^(\s*(?:#+\s|[-*]\s|\d+\.\s)?)", line).group(1)
            out.append(prefix + t(line[len(prefix):]))
    return out
