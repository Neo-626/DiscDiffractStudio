"""Burning an exported ISO.

Nothing new touches the drive: this runs scripts/burn_iso.ps1 (which writes through Windows IMAPI2) and
scripts/verify_disc.py, step by step, and reports what they say.

    check   reads only: the recorder, the disc in it, the image's SHA-256, the calibration the image was made with
    start   one attempt at 4x, after the person at the page has confirmed it; never repeated by itself
    verify  reads a sample of ECC blocks back from the disc and compares them with the image

Each attempt has its own log folder next to the image (burn-log-<name>, burn-log-<name>-2, ...), with the
files the script writes: preflight.json, burn-attempt.json, progress.log, burn-result.json, readback.json.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time

from .export import calibration_id, calibration_is_stale, calibration_notes
from .geometry import preset_from_meta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# the packaged engine (scripts/build_engine.py) carries both scripts in its own folder, and reads a disc
# back by starting itself with --verify-disc (it has no Python of its own to run verify_disc.py with)
BUNDLED = bool(getattr(sys, "frozen", False)) and os.path.exists(os.path.join(getattr(sys, "_MEIPASS", ROOT), "scripts", "burn_iso.ps1"))
if BUNDLED:
    ROOT = getattr(sys, "_MEIPASS", ROOT)
SCRIPT = os.path.join(ROOT, "scripts", "burn_iso.ps1")
VERIFY = os.path.join(ROOT, "scripts", "verify_disc.py")
SPEED_X = 4.0
CHECK_GOOD_FOR_S = 900                      # a check older than this is done again before a burn
ACTIONS = {2: "准备", 3: "准备", 4: "写入", 5: "写完，正在收尾", 6: "完成", 7: "封盘"}
# An image made with another calibration than DiscImageStudio's newest. One pack of blank discs can hold two kinds,
# each with a calibration of its own, so the newest may be the wrong one: the person at the page says which
# calibration this disc goes with, and that is written into the burn's record.
STALE_STOP = ("这个镜像不是用 DiscImageStudio 里最新的那份标定生成的。要刻的盘如果是按最新那份标定的那种，刻出来的画面会被旋转并斜切。"
              "这张空白盘配的确实是镜像用的这份标定，就勾上“这张盘配的就是这份标定”再刻；不是的话，先用最新的标定重新生成 ISO。")
OTHER_CALIBRATION = "已确认这张盘配的是镜像用的这份标定，不是 DiscImageStudio 里最新的那份"
_WRITTEN = re.compile(r"action=(\d+)\s+written=(\d+)/(\d+)")
# what the burn script says (scripts/burn_iso.ps1, English, kept so in its records) in the window's words
_PLAIN = (("whole number of ECC blocks", "ISO 文件不完整：重新生成一次。"),
          ("is not a DVD-R", "光驱里的盘不是单层 DVD-R：换一张空白的单层 DVD-R。"),
          ("single-layer DVD-R", "光驱里的盘不是单层 DVD-R：换一张空白的单层 DVD-R。"),
          ("is not blank", "光驱里的盘不是空白的：换一张空白盘。"),
          ("free sectors", "盘上的空间不够放这个 ISO：换一张空白的单层 DVD-R。"),
          ("write speed", "这张盘不支持软件用的刻录速度：换一张别的盘试试。"),
          ("SHA-256 of the image", "ISO 文件和生成时的不一样了：重新生成一次。"),
          ("not supported", "光驱不支持这张盘：换一张空白的单层 DVD-R。"),
          ("no IMAPI2 recorder", "没有找到光驱：插好光驱再试。"),
          ("more than one recorder", "接了不止一个光驱：只留要用的那一个。"))


def plain_problem(text):
    """A problem of the burn script in the words the window shows (unknown ones as they are)."""
    t = str(text)
    for key, words in _PLAIN:
        if key in t:
            return words
    return t


def unavailable():
    """Why burning cannot be done from here (None when it can)."""
    if os.name != "nt":
        return "刻录用的是 Windows 自带的 IMAPI2，只能在 Windows 上做。"
    if (getattr(sys, "frozen", False) and not BUNDLED) or not (os.path.exists(SCRIPT) and os.path.exists(VERIFY)):
        return "这个版本里没有刻录脚本，刻不了盘。"          # (scripts\burn_iso.ps1, scripts\verify_disc.py)
    return None


def log_dir_for(iso):
    """The log folder of the next attempt for an image: the first one that records no attempt yet."""
    base = os.path.join(os.path.dirname(iso), "burn-log-" + os.path.splitext(os.path.basename(iso))[0])
    path, n = base, 1
    while os.path.exists(os.path.join(path, "burn-attempt.json")):
        n += 1
        path = f"{base}-{n}"
    return path


def _text(raw):
    for enc in ("utf-8", "mbcs"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def _read_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _log_note(log_dir, step, text):
    """What went wrong in the program's own terms (an exception's name, the script's English): into the burn's
    record folder, not the window."""
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "engine-notes.txt"), "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{step}\t{text}\n")
    except OSError:
        pass


def _run(cmd, on_line=None):
    """Run a console program without a window; returns (exit code, lines)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags)
    lines = []
    for raw in proc.stdout:
        line = _text(raw).rstrip()
        lines.append(line)
        if on_line:
            on_line(line)
    return proc.wait(), lines


def _script(iso, sha256, log_dir, extra=(), on_line=None):
    return _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", SCRIPT,
                 "-Iso", iso, "-ExpectedSha256", sha256, "-SpeedX", str(SPEED_X), "-LogDir", log_dir, *extra], on_line)


def image_record(iso):
    """What the layout file next to an image says about it: {"sha256", "calibration", "numbers", "stale"}.
    Raises ValueError when the image was not made by this tool or its layout file is gone."""
    layout = os.path.splitext(iso)[0] + "_layout.json"
    if not os.path.exists(iso):
        raise ValueError(f"没有这个文件：{iso}")
    if not os.path.exists(layout):
        raise ValueError("镜像旁边没有同名的 _layout.json 布局文件，不知道它是用哪份标定生成的，不能刻。")
    meta = _read_json(layout)
    if not meta.get("iso_sha256"):
        raise ValueError("这个 ISO 的生成没有做完：重新生成一次。")
    g = meta["geometry"]
    preset = preset_from_meta(meta)
    notes, _ = calibration_notes(preset)                   # which calibration the numbers are
    numbers = [g["inner_mm"], g["outer_mm"], g["total_sectors"], g["pitch_linear"], g["pitch_quadratic"], g["pitch_cubic"]]
    # id: as the engine's "calibration" gives it for a project, so that the window sees an image of another calibration
    # than the project's
    return {"sha256": str(meta["iso_sha256"]).upper(), "calibration": meta.get("calibration", ""), "numbers": numbers,
            "id": calibration_id(preset),
            "lines": [f"标定：{meta.get('calibration', '')}",
                      f"  内径 {g['inner_mm']!r} mm，外径 {g['outer_mm']!r} mm，{g['total_sectors']} 扇区",
                      f"  轨距系数 {g['pitch_linear']!r}、{g['pitch_quadratic']!r}、{g['pitch_cubic']!r}"] + notes,
            "stale": bool(calibration_is_stale(preset)), "layout": layout}


class Burner:
    """One burn at a time: check, then (confirmed) start, then verify. state() is what the page shows."""

    def __init__(self):
        self.lock = threading.Lock()
        self.s = {"state": "idle"}
        self.checked = None                 # the last good check: {"iso", "sha256", "log_dir", "time"}

    def state(self):
        s = dict(self.s)
        if s.get("state") == "burning" and s.get("log_dir"):
            s.update(self._progress(s["log_dir"]))
        s["unavailable"] = unavailable()
        return s

    @staticmethod
    def _progress(log_dir):
        try:
            with open(os.path.join(log_dir, "progress.log"), encoding="utf-8-sig", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            return {}
        for line in reversed(lines):
            m = _WRITTEN.search(line)
            if m:
                action, done, total = int(m.group(1)), int(m.group(2)), int(m.group(3))
                return {"phase": ACTIONS.get(action, f"步骤 {action}"), "progress": done / max(total, 1), "written": done, "total": total}
        return {}

    def _busy(self):
        return self.s.get("state") in ("checking", "burning", "verifying")

    def _begin(self, state, **more):
        with self.lock:
            if self._busy():
                raise ValueError("光驱正在忙：等当前这一步结束。")
            why = unavailable()
            if why:
                raise ValueError(why)
            self.s = {"state": state, "started": time.time(), **more}

    # ---- check (reads only) ---------------------------------------------------------------------
    def check(self, iso, other_calibration=False):
        """other_calibration: the person at the page has said that this blank disc goes with the calibration the
        image was made with, though DiscImageStudio holds a newer one (see OTHER_CALIBRATION)."""
        iso = os.path.abspath(iso)
        self._begin("checking", iso=iso, phase="读布局文件")
        self.checked = None
        threading.Thread(target=self._check, args=(iso, other_calibration is True), daemon=True).start()
        return self.state()

    def _check(self, iso, other_calibration=False):
        s = self.s
        try:
            rec = image_record(iso)
            log_dir = log_dir_for(iso)
            s.update(phase="检查光驱和盘，核对镜像，约半分钟", log_dir=log_dir, image=rec)
            code, lines = _script(iso, rec["sha256"], log_dir)
            pre_path = os.path.join(log_dir, "preflight.json")
            pre = _read_json(pre_path) if os.path.exists(pre_path) and os.path.getmtime(pre_path) >= s["started"] - 1 else None
            problems = pre.get("problems") or [] if pre else []
            problems = [plain_problem(p) for p in ([problems] if isinstance(problems, str) else problems)]
            if rec["stale"] and not other_calibration:
                problems.append(STALE_STOP)
            if pre is None:
                # the script's own last lines (English, with its line numbers) stay in its log
                raw = " ".join(lines[-3:])
                said = plain_problem(raw)
                problems.append(said if said != raw else "没有读到光驱和盘的状态：光驱没接好，或者正被别的程序占着。")
                _log_note(log_dir, "check", raw)
            s.update(state="checked", ok=not problems and code == 0, problems=problems, preflight=pre, seconds=time.time() - s["started"],
                     other_calibration=bool(rec["stale"] and other_calibration))
            if s["ok"]:
                self.checked = {"iso": iso, "sha256": rec["sha256"], "log_dir": log_dir, "time": time.time(),
                                "other_calibration": s["other_calibration"]}
        except (ValueError, OSError, KeyError) as e:
            # our own ValueErrors are in the window's words; a key missing or a file unreadable is said plainly
            said = (str(e) if isinstance(e, ValueError)
                    else "ISO 旁边的布局文件不完整，不知道这个 ISO 是怎么生成的：重新生成一次。" if isinstance(e, KeyError)
                    else f"读不了文件：{e.strerror or e}")
            s.update(state="checked", ok=False, problems=[said], seconds=time.time() - s["started"])

    # ---- the one attempt -----------------------------------------------------------------------
    def start(self, iso, confirmed, who=None):
        """who: who asked for this burn, when it was not the person at the page ticking the box (it goes into
        burn-attempt.json as the authorization)."""
        iso = os.path.abspath(iso)
        c = self.checked
        if confirmed is not True:
            raise ValueError("刻录要在窗口里勾选确认以后才开始。")
        if not c or c["iso"] != iso or time.time() - c["time"] > CHECK_GOOD_FOR_S:
            raise ValueError("先做一次检查，检查通过后 15 分钟内开始刻录。")
        if os.path.exists(os.path.join(c["log_dir"], "burn-attempt.json")):
            raise ValueError("这个记录文件夹里已经有一次刻录：重新检查后再开始。")
        self._begin("burning", iso=iso, log_dir=c["log_dir"], sha256=c["sha256"], phase="准备", progress=0.0)
        self.checked = None
        who = re.sub(r'["\r\n]+', " ", str(who)).strip()[:200] if who else "在编辑器的刻录对话框里勾选确认后点击开始"
        if c.get("other_calibration"):                     # it goes into burn-attempt.json with the authorization
            who += "；" + OTHER_CALIBRATION
        who += "，" + time.strftime("%Y-%m-%d %H:%M:%S")
        threading.Thread(target=self._burn, args=(iso, c["sha256"], c["log_dir"], who), daemon=True).start()
        return self.state()

    def _burn(self, iso, sha256, log_dir, who):
        s = self.s
        result = os.path.join(log_dir, "burn-result.json")
        failure = os.path.join(log_dir, "failure.json")
        try:
            code, lines = _script(iso, sha256, log_dir, ("-Burn", "-Authorization", who))
            burned = code == 0 and os.path.exists(result)
            if burned:
                s.update(burned=True, burn_seconds=_read_json(result).get("result", {}).get("ElapsedSeconds"), progress=1.0)
            else:
                detail = _read_json(failure).get("result", {}) if os.path.exists(failure) else {}
                s.update(state="failed", burned=False, seconds=time.time() - s["started"],
                         error=plain_problem((detail.get("Error") or " ".join(lines[-3:]))[-500:]), stage=detail.get("Stage"))
        except Exception as e:                  # whatever went wrong here: say what the script's own files say
            burned = os.path.exists(result)
            _log_note(log_dir, "burn", f"{type(e).__name__}: {e}")       # (the exception's name: the log, not the window)
            s.update(burned=burned, error="刻录程序中途出了意外，盘可能没有写完。")
            if not burned:
                s.update(state="failed", seconds=time.time() - s["started"])
        if burned:
            self._verify(iso, log_dir, first=True)

    # ---- read-back (reads only) ------------------------------------------------------------------
    def verify(self, iso, log_dir):
        iso, log_dir = os.path.abspath(iso), os.path.abspath(log_dir)
        if not os.path.exists(os.path.join(log_dir, "burn-result.json")):
            raise ValueError("这个文件夹里没有一次成功的刻录记录。")
        self._begin("verifying", iso=iso, log_dir=log_dir, burned=True, phase="回读抽检")
        threading.Thread(target=self._verify, args=(iso, log_dir), daemon=True).start()
        return self.state()

    def _verify(self, iso, log_dir, first=False):
        s = self.s
        s.update(state="verifying", phase="回读抽检，约半分钟")
        try:
            drive = None                       # never guessed: only the letter the check saw
            pre = os.path.join(log_dir, "preflight.json")
            if os.path.exists(pre):
                volumes = (_read_json(pre).get("device") or {}).get("Volumes") or []
                volumes = [volumes] if isinstance(volumes, str) else volumes
                if volumes:
                    drive = str(volumes[0]).rstrip("\\")
            if not drive:
                s.update(state="done", readback=None, readback_ok=False, seconds=time.time() - s["started"],
                         readback_note="没有回读：不知道光驱的盘符。")
                return
            if first:
                time.sleep(6)                  # the drive takes a moment to show the closed disc
            n = 1
            while os.path.exists(os.path.join(log_dir, "readback.json" if n == 1 else f"readback-{n}.json")):
                n += 1
            name = "readback.json" if n == 1 else f"readback-{n}.json"
            reader = [sys.executable, "--verify-disc"] if BUNDLED else [sys.executable, VERIFY]
            code, lines = _run(reader + ["--iso", iso, "--drive", drive, "--out", log_dir, "--name", name])
            path = os.path.join(log_dir, name)
            rb = _read_json(path) if os.path.exists(path) else None
            ok = bool(rb) and code == 0 and rb.get("blocks_read", 0) > 0 and not rb.get("different") and not rb.get("read_errors")
            s.update(state="done", readback=rb, readback_ok=ok, readback_file=path if rb else None, seconds=time.time() - s["started"],
                     readback_note=None if ok else ("没有读到盘：盘不在光驱里，或者光驱还没认出它。" if not rb or not rb.get("blocks_read")
                                                    else "读回来的块和镜像不一样，或者有读错。"))
        except Exception as e:                  # the burn itself is over: only the read-back is in doubt
            _log_note(log_dir, "readback", f"{type(e).__name__}: {e}")
            s.update(state="done", readback=None, readback_ok=False, readback_note="回读中途出了意外，没有读完。",
                     seconds=time.time() - s["started"])
