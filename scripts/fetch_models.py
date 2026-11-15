"""Download the depth model that makes one photograph into a stereo pair (dvdgrating/depth3d.py), and check it.

The model is Depth Anything V2 Small in ONNX form, published by onnx-community on Hugging Face under Apache-2.0
(onnx/model.onnx, 99,060,839 bytes). It is not kept in the repository (it is large); this script puts it where
depth3d.py and scripts/build_engine.py look for it:

    tools/downloads/depth_anything_v2_small/model.onnx

and refuses a file whose SHA-256 is not the published one. Without the model everything else works; only
"立体 from one photograph" says that the model is missing.

Usage: python scripts/fetch_models.py [--check]     (--check: only check a file that is already there)
"""
import hashlib
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDER = os.path.join(ROOT, "tools", "downloads", "depth_anything_v2_small")
FILES = {
    "model.onnx": ("https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx",
                   "afb6a5c28f3b6bf1618c6e43f02073ef9dfdc70e937502d51603e57b0a1df10c", 99_060_839),
}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def fetch(name, url, digest, size):
    target = os.path.join(FOLDER, name)
    if os.path.exists(target) and sha256(target) == digest:
        print(f"{name}: already here, SHA-256 matches")
        return True
    os.makedirs(FOLDER, exist_ok=True)
    part = target + ".part"
    print(f"{name}: downloading {size / 1e6:.0f} MB from {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "DiscDiffractStudio-fetch-models"})
    with urllib.request.urlopen(request, timeout=60) as answer, open(part, "wb") as out:
        done = 0
        while True:
            block = answer.read(1 << 20)
            if not block:
                break
            out.write(block)
            done += len(block)
            print(f"\r  {done / 1e6:6.1f} MB", end="", flush=True)
    print()
    got = sha256(part)
    if got != digest:
        os.remove(part)
        print(f"{name}: SHA-256 {got} is not the published {digest}: not kept")
        return False
    os.replace(part, target)
    print(f"{name}: kept, SHA-256 matches")
    return True


def main():
    only_check = "--check" in sys.argv[1:]
    ok = True
    for name, (url, digest, size) in FILES.items():
        target = os.path.join(FOLDER, name)
        if only_check:
            good = os.path.exists(target) and sha256(target) == digest
            print(f"{name}: {'present, SHA-256 matches' if good else 'missing or different'}")
            ok &= good
        else:
            ok &= fetch(name, url, digest, size)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
