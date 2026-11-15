"""The engine behind the .NET window of Disc Diffraction Studio (desktop/DiscDiffractStudio): one JSON request per line on stdin,
one answer per line on stdout. See dvdgrating/engine.py.

    python -u -B scripts/holo_engine.py
    DiscDiffractStudioEngine.exe                                   the packaged engine (scripts/build_engine.py), the same
    DiscDiffractStudioEngine.exe --verify-disc --iso x.iso --drive G: --out dir    read a burned disc back (scripts/verify_disc.py;
                                                     the burn steps start the packaged engine this way, burn.py)

Nothing may leave this script as an unhandled exception: the packaged engine has no console, and PyInstaller would
show its error dialog on the screen and wait there. The details go to stderr (the window's engine.log) instead.
"""
import multiprocessing
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(1, HERE)


def run():
    args = sys.argv[1:]
    if args and args[0] == "--verify-disc":
        import verify_disc
        sys.argv = ["verify_disc"] + args[1:]
        return verify_disc.main()
    from dvdgrating.engine import main
    return main()


def _say_crash():
    import traceback
    text = traceback.format_exc()
    try:
        sys.stderr.write(text)
        sys.stderr.flush()
        return
    except Exception:                                     # no stderr: a file where the window keeps its log
        pass
    try:
        folder = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "DiscDiffractStudio")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "engine_crash.log"), "a", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        multiprocessing.freeze_support()            # the ISO writer's worker processes start here in the packaged engine
        code = run()
    except SystemExit:
        raise
    except BaseException:                           # said in the log, never in a dialog
        _say_crash()
        code = 1
    sys.exit(code)
