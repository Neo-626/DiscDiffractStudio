"""Read sectors back from a burned disc and compare them with the ISO.

This checks the data layer only: that the drive can read the disc and gets the bytes of the image.
It says nothing about how the disc looks.

By default a spread of ECC blocks is read (the first and last few, an even spread over the disc and
a random sample). --full reads every block (about ten minutes for a full DVD).

Usage: python scripts/verify_disc.py --iso output/my_disc.iso --drive G: --out output/burn-log-my_disc
"""
import argparse
import json
import os
import random
import sys
import time

BLOCK = 16 * 2048


def open_drive(letter):
    """Raw handle on the optical drive: \\\\.\\G: (reads must be whole 2048-byte sectors)."""
    return open("\\\\.\\" + letter.rstrip("\\"), "rb", buffering=0)


def sample_blocks(n_blocks, count, seed=1):
    """Choose a reproducible spread of complete ECC blocks for a read-back sample."""
    if n_blocks <= 0:
        return []

    rng = random.Random(seed)
    even_count = max(1, count // 2)
    if even_count == 1:
        even = [0]
    else:
        even = [round(k * (n_blocks - 1) / (even_count - 1)) for k in range(even_count)]
    edge = list(range(min(8, n_blocks))) + list(range(max(0, n_blocks - 8), n_blocks))
    random_count = count // 2
    return sorted(set(edge + even + [rng.randrange(n_blocks) for _ in range(random_count)]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iso", required=True)
    ap.add_argument("--drive", default="G:")
    ap.add_argument("--out", default=None, help="directory for readback.json")
    ap.add_argument("--blocks", type=int, default=600, help="ECC blocks in the sample")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--from-lba", type=int, default=None, help="scan from this sector instead of sampling")
    ap.add_argument("--to-lba", type=int, default=None)
    ap.add_argument("--step", type=int, default=1, help="with --from-lba: read every N-th ECC block")
    ap.add_argument("--name", default="readback.json", help="file name of the result inside --out")
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()

    size = os.path.getsize(args.iso)
    n_blocks = size // BLOCK
    if args.full:
        picks = list(range(n_blocks))
    elif args.from_lba is None:
        if args.blocks < 1:
            ap.error("--blocks must be at least 1")
        picks = sample_blocks(n_blocks, args.blocks, args.seed)
    else:
        picks = []
    if args.from_lba is not None:                       # dense scan of one stretch, e.g. to see where reading stops
        lo, hi = args.from_lba // 16, min(n_blocks, (args.to_lba if args.to_lba is not None else size // 2048) // 16)
        picks = list(range(lo, hi, max(1, args.step)))
    result = {"iso": os.path.abspath(args.iso), "drive": args.drive, "blocks_on_disc": n_blocks, "blocks_read": 0,
              "identical": 0, "different": 0, "read_errors": 0, "error_codes": {}, "full": bool(args.full),
              "first_problems": []}
    t0 = time.time()
    last = t0
    if not picks:
        print("ISO contains no complete ECC blocks")
        return finish(args, result, t0)
    try:
        disc = open_drive(args.drive)
    except OSError as e:
        result["open_error"] = str(e)
        print("cannot open the drive:", e)
        return finish(args, result, t0)
    with disc, open(args.iso, "rb") as iso:
        for n, b in enumerate(picks):
            iso.seek(b * BLOCK)
            want = iso.read(BLOCK)
            try:
                disc.seek(b * BLOCK)
                got = disc.read(BLOCK)
            except OSError as e:
                # Python reports several device errors as "Permission denied"; the Windows code tells them apart
                # (21 = drive not ready / disc removed, 23 = CRC error, 27 = sector not found, 1117 = I/O device error)
                code = getattr(e, "winerror", None)
                result["read_errors"] += 1
                result["error_codes"][str(code)] = result["error_codes"].get(str(code), 0) + 1
                result["first_error_lba"] = min(result.get("first_error_lba", b * 16), b * 16)
                if len(result["first_problems"]) < 10:
                    result["first_problems"].append({"lba": b * 16, "winerror": code, "error": str(e)})
                continue
            result["blocks_read"] += 1
            result["last_good_lba"] = max(result.get("last_good_lba", -1), b * 16)
            if got == want:
                result["identical"] += 1
            else:
                result["different"] += 1
                if len(result["first_problems"]) < 10:
                    diff = sum(x != y for x, y in zip(got, want)) + abs(len(got) - len(want))
                    result["first_problems"].append({"lba": b * 16, "bytes_different": diff, "bytes_returned": len(got)})
            if time.time() - last > 20:
                last = time.time()
                print(f"  {n + 1}/{len(picks)} blocks, {result['identical']} identical, {result['different']} different, "
                      f"{result['read_errors']} read errors", flush=True)
    return finish(args, result, t0)


def finish(args, result, t0):
    result["seconds"] = time.time() - t0
    result["time"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, args.name), "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in result.items() if k != "first_problems"}, ensure_ascii=False))
    for p in result["first_problems"]:
        print("  problem:", p)
    ok = result["blocks_read"] > 0 and result["different"] == 0 and result["read_errors"] == 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
