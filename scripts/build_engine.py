"""Package the engine of the .NET window (dvdgrating/engine.py) as dist/DiscDiffractStudio/engine/DiscDiffractStudioEngine.exe:
PyInstaller, one folder, no console window. The window starts it with its standard input and output as pipes
(one JSON request per line in, one answer per line out); a program without a console still has them when it is
started that way, which `--check` tries on the packaged engine.

It carries the EFMPlus tables, the cache of carrier strings, the burn script and the read-back script (the burn
steps read a disc back by starting DiscDiffractStudioEngine.exe --verify-disc, burn.py), the depth model for one photograph made
into a stereo pair (scripts/fetch_models.py puts it in tools/downloads) with onnxruntime, and imageio-ffmpeg's
ffmpeg for importing video. GUI toolkits and matplotlib are left out.

Usage: python scripts/build_engine.py [--check]       (needs PyInstaller)
"""
import json
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "DiscDiffractStudioEngine"
OUT = os.path.join(ROOT, "dist", "DiscDiffractStudio", "engine")
WORK = os.path.join(ROOT, "build", "engine")


def build():
    try:
        import PyInstaller.__main__ as pyinstaller
    except ImportError:
        raise SystemExit("PyInstaller is not installed: pip install pyinstaller")

    def data(src, dest):
        return ["--add-data", os.path.join(ROOT, src) + os.pathsep + dest]

    dist = os.path.join(WORK, "dist")
    model = os.path.join("tools", "downloads", "depth_anything_v2_small", "model.onnx")
    if not os.path.exists(os.path.join(ROOT, model)):
        raise SystemExit(f"{model} is not here: run python scripts/fetch_models.py first")
    args = [os.path.join(ROOT, "scripts", "holo_engine.py"), "--name", NAME, "--noconfirm", "--clean", "--onedir",
            "--windowed", "--icon", os.path.join(ROOT, "desktop", "DiscDiffractStudio", "app.ico"),
            "--distpath", dist, "--workpath", os.path.join(WORK, "work"), "--specpath", WORK,
            "--paths", ROOT, "--paths", os.path.join(ROOT, "scripts"),
            "--hidden-import", "verify_disc",
            *data(os.path.join("data", "efmplus_tables.json"), "data"),
            *data(os.path.join("data", "string_carriers.json"), "data"),
            *data(os.path.join("data", "lang_en.json"), "data"),            # the reports in English (dvdgrating/lang.py)
            *data(os.path.join("scripts", "burn_iso.ps1"), "scripts"),
            *data(os.path.join("scripts", "verify_disc.py"), "scripts"),
            # one photograph made into a stereo pair: the depth model (dvdgrating/depth3d.py) and its runtime
            *data(model, os.path.join("models", "depth_anything_v2_small")),
            "--collect-all", "onnxruntime"]
    for unused in ("tkinter", "_tkinter", "matplotlib", "IPython", "pytest", "PyQt5", "PyQt6", "PySide2", "PySide6",
                   "notebook", "pandas"):
        args += ["--exclude-module", unused]
    try:
        import imageio_ffmpeg                              # noqa: F401
        args += ["--collect-all", "imageio_ffmpeg"]
    except ImportError:
        print("imageio-ffmpeg is not installed: the packaged engine will not import video")
    pyinstaller.run(args)
    # into the window's folder: dist/DiscDiffractStudio/engine (only this folder is replaced)
    if os.path.exists(OUT):
        shutil.rmtree(OUT)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    shutil.move(os.path.join(dist, NAME), OUT)
    exe = os.path.join(OUT, NAME + ".exe")
    print("built", exe)
    return exe


def check(exe):
    """Start the packaged engine as the window does (pipes, no window) and ask it a few things."""
    import tempfile
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = dict(os.environ, HOLO_ENGINE_SETTINGS=tempfile.mkdtemp(prefix="holo_engine_check_"))
    p = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags, env=env)
    t = time.perf_counter()
    p.stdin.write(json.dumps({"id": 1, "cmd": "ping"}).encode() + b"\n")
    p.stdin.flush()
    first = json.loads(p.stdout.readline().decode("utf-8"))
    started = time.perf_counter() - t
    p.stdin.write(json.dumps({"id": 2, "cmd": "arrow_for", "centre": [38.0, -25.0], "preset": "color"}, ensure_ascii=False).encode("utf-8") + b"\n")
    p.stdin.flush()
    second = json.loads(p.stdout.readline().decode("utf-8"))
    p.stdin.close()
    code = p.wait(30)
    ok = (first.get("ok") and first["result"]["frozen"] and second.get("ok") and second["result"]["arrow"] == 326.7 and code == 0)
    print(f"packaged engine: ping {first.get('ok')} ({started:.2f} s to start), arrow_for {second.get('result', {}).get('note')}, "
          f"exit code {code}: {'ok' if ok else 'FAILED'}")
    return ok


def main():
    exe = build()
    if "--check" in sys.argv[1:]:
        return 0 if check(exe) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
