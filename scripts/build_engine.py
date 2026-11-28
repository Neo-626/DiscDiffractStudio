"""Package the engine of the .NET window (dvdgrating/engine.py) as dist/DiscDiffractStudio/engine/DiscDiffractStudioEngine.exe:
PyInstaller, one folder, no console window. The window starts it with its standard input and output as pipes
(one JSON request per line in, one answer per line out); a program without a console still has them when it is
started that way, which `--check` tries on the packaged engine.

It carries the EFMPlus tables, the cache of carrier strings, the burn script and the read-back script (the burn
steps read a disc back by starting DiscDiffractStudioEngine.exe --verify-disc, burn.py), the depth model for one photograph made
into a stereo pair (scripts/fetch_models.py puts it in tools/downloads) with onnxruntime, and imageio-ffmpeg's
ffmpeg for importing video. GUI toolkits and matplotlib are left out.

The three models that cut a figure out of a picture (人物浮动, dvdgrating/cutout.py; 1.2 GB) go in too when they are in
tools/downloads/cutout_onnx; without them the engine is built all
the same and says so when 人物浮动 is asked for. onnxruntime is packed as it is installed: the graphics-card build
brings its CUDA provider (185 MB), which is used when the computer has CUDA 13 and cuDNN 9 (they are not packed).

Usage: python scripts/build_engine.py [--check] [--out <folder>] [--no-models]       (needs PyInstaller)
       --out: where the engine folder goes (default dist/DiscDiffractStudio/engine; only this folder is replaced)
       --no-models: leave the models out (the release: they are downloaded and installed from the window)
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
# libraries of an installed CUDA / cuDNN (not onnxruntime's own onnxruntime_providers_cuda.dll, which is packed)
CUDA_LIBRARIES = ("cublas", "cudnn", "cufft", "curand", "cusolver", "cusparse", "cudart", "cupti", "nvrtc", "nvjitlink", "nvinfer")


def build():
    try:
        import PyInstaller.__main__ as pyinstaller
    except ImportError:
        raise SystemExit("PyInstaller is not installed: pip install pyinstaller")

    def data(src, dest):
        return ["--add-data", os.path.join(ROOT, src) + os.pathsep + dest]

    dist = os.path.join(WORK, "dist")
    # --no-models: the models are not packed; the window downloads and installs them next to the program when a
    # feature that needs them is used (Ui/ModelGate.cs)
    with_models = "--no-models" not in sys.argv[1:]
    model = os.path.join("tools", "downloads", "depth_anything_v2_small", "model.onnx")
    if with_models and not os.path.exists(os.path.join(ROOT, model)):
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
            "--collect-all", "onnxruntime"]
    # one photograph made into a stereo pair: the depth model (dvdgrating/depth3d.py)
    if with_models:
        args += data(model, os.path.join("models", "depth_anything_v2_small"))
    # a figure cut out by painting (dvdgrating/cutout.py): SAM 2.1 large (encoder, decoder) and InSPyReNet
    cut = os.path.join("tools", "downloads", "cutout_onnx")
    names = ("sam2.1_large_encoder.onnx", "sam2.1_large_decoder.onnx", "inspyrenet_base.onnx")
    if with_models and all(os.path.exists(os.path.join(ROOT, cut, n)) for n in names):
        for n in names:
            args += data(os.path.join(cut, n), os.path.join("models", "cutout"))
    elif with_models:
        print(f"{cut} does not hold the three cut-out models: the packaged engine will not do 人物浮动")
    for unused in ("tkinter", "_tkinter", "matplotlib", "IPython", "pytest", "PyQt5", "PyQt6", "PySide2", "PySide6",
                   "notebook", "pandas"):
        args += ["--exclude-module", unused]
    try:
        import imageio_ffmpeg                              # noqa: F401
        args += ["--collect-all", "imageio_ffmpeg"]
    except ImportError:
        print("imageio-ffmpeg is not installed: the packaged engine will not import video")
    # the graphics card for writing images (dvdgrating/gpu.py): CuPy (57 MB) is packed, CUDA is not (it is
    # the computer's own, found through CUDA_PATH as for the models); without CUDA the engine writes on the processor
    import importlib.util
    if importlib.util.find_spec("cupy") is not None:
        # cupyx: 描边平涂 (dvdgrating/model3d/toon.py) draws its lines with cupyx.scipy.ndimage, whose distance
        # transform reads its kernels from header files in the package (cupyx/scipy/ndimage/cuda/*.h)
        args += ["--collect-all", "cupy", "--collect-all", "cupyx", "--collect-all", "cupy_backends", "--collect-all", "fastrlock",
                 "--collect-all", "cuda.pathfinder",
                 "--hidden-import", "graphlib"]                    # CuPy imports it at start; PyInstaller does not see it
    else:
        print("CuPy is not installed: the packaged engine writes images on the processor only")
    # CUDA is not packed (the computer's own installation is used). PyInstaller follows the
    # imports of onnxruntime's CUDA provider along the PATH and would take cuBLAS and cuDNN with it (half a gigabyte)
    # when this computer has them: they are kept off the PATH while it runs, and whatever still came along is removed.
    path = os.environ.get("PATH", "")
    os.environ["PATH"] = os.pathsep.join(d for d in path.split(os.pathsep) if "cuda" not in d.lower() and "cudnn" not in d.lower())
    try:
        pyinstaller.run(args)
    finally:
        os.environ["PATH"] = path
    removed = []
    for folder, _, files in os.walk(os.path.join(dist, NAME)):
        for f in files:
            if f.lower().endswith(".dll") and f.lower().startswith(CUDA_LIBRARIES):
                os.remove(os.path.join(folder, f))
                removed.append(f)
    if removed:
        print("left out (CUDA is not packed):", ", ".join(sorted(removed)))
    # into the window's folder: dist/DiscDiffractStudio/engine, or --out (only this folder is replaced)
    out = OUT
    if "--out" in sys.argv[1:]:
        out = os.path.abspath(sys.argv[sys.argv.index("--out") + 1])
    if os.path.exists(out):
        shutil.rmtree(out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    shutil.move(os.path.join(dist, NAME), out)
    exe = os.path.join(out, NAME + ".exe")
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
