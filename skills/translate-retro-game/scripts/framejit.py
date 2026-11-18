"""Per-frame glitch report over an every-frame capture (ps2.py --step-from, or any emu.py run with --shot-every 1).

    python -X utf8 framejit.py DIR [--box x,y,w,h] [--from N --to M] [--flicker 20] [--quiet]
    python -X utf8 framejit.py --selftest

For each frame (fNNNNNN.png in name order) it reports, only where something happens:
  repeat   the frame equals the one before (a dropped frame while text types: the game stalled, e.g. waiting on
           the GS, which per-frame raster locks caused on Black/Matrix II);
  shift    the vertical offset (-2..+2 px) that best matches it to the last frame, when that beats no shift by 30%:
           the whole picture (or --box) jumped, "text shakes";
  flicker  pixels that differ from both neighbours while those two agree: a one-frame flash.
--box limits the checks to the text box (x,y,w,h in shot pixels), so moving backgrounds don't drown them.
Then look at the frames it names: sheet.py DIR --from N --to M --crop ... --zoom 2. Compare against the original
game's run of the same scene before calling it a bug (Black/Matrix II's one-frame specks on opening a list were the
original's too). Needs numpy and Pillow.
"""
import argparse
import glob
import os
import re
import sys

import numpy as np
from PIL import Image


def load(path, box=None):
    im = np.asarray(Image.open(path).convert("L"), np.int16)
    if box:
        x, y, w, h = box
        im = im[y:y + h, x:x + w]
    return im


def report(frames, flicker_px=20):
    """[(index, [notes])] for frames 1..n-1 of a list of 2-D int16 arrays."""
    out = []
    for k in range(1, len(frames)):
        p, c = frames[k - 1], frames[k]
        notes = []
        if p.shape != c.shape:
            out.append((k, ["size changed"]))
            continue
        if not (p != c).any():
            notes.append("repeat")
        else:
            core = slice(4, -4)
            err = {d: np.abs(np.roll(c, d, 0)[core] - p[core]).mean() for d in (-2, -1, 0, 1, 2)}
            best = min(err, key=err.get)
            if best != 0 and err[best] < 0.7 * err[0]:
                notes.append(f"shift {'down' if best < 0 else 'up'} {abs(best)} px (err {err[best]:.2f} vs {err[0]:.2f})")
        if k + 1 < len(frames) and frames[k + 1].shape == c.shape:
            n = frames[k + 1]
            flick = int(((np.abs(c - p) > 40) & (np.abs(c - n) > 40) & (np.abs(p - n) < 8)).sum())
            if flick > flicker_px:
                notes.append(f"flicker {flick} px")
        if notes:
            out.append((k, notes))
    return out


def selftest():
    rng = np.random.default_rng(1)
    base = rng.integers(0, 255, (40, 60)).astype(np.int16)
    flash = base.copy()
    flash[10:20, 10:20] = 255 - flash[10:20, 10:20]
    frames = [base, base.copy(), np.roll(base, 1, 0), np.roll(base, 1, 0), flash := np.roll(flash, 1, 0),
              np.roll(base, 1, 0)]
    got = dict(report(frames))
    assert got[1] == ["repeat"] and got[2][0].startswith("shift down 1 px") and got[3] == ["repeat"], got
    assert any(n.startswith("flicker") for n in got[4]), got
    print("selftest ok")


def main():
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir")
    ap.add_argument("--box", type=lambda s: [int(v) for v in s.split(",")], help="x,y,w,h")
    ap.add_argument("--from", dest="lo", type=int)
    ap.add_argument("--to", dest="hi", type=int)
    ap.add_argument("--flicker", type=int, default=20, help="pixels a one-frame flash needs (default 20)")
    ap.add_argument("--quiet", action="store_true", help="counts only")
    a = ap.parse_args()
    files = []
    for f in sorted(glob.glob(os.path.join(glob.escape(a.dir), "f[0-9]*.png"))):
        n = int(re.search(r"f(\d+)", os.path.basename(f))[1])
        if (a.lo is None or n >= a.lo) and (a.hi is None or n <= a.hi):
            files.append(f)
    if len(files) < 2:
        sys.exit(f"need 2+ fNNNNNN.png frames in {a.dir}")
    frames = [load(f, a.box) for f in files]
    rows = report(frames, a.flicker)
    print(f"{len(frames)} frames, {frames[0].shape[1]}x{frames[0].shape[0]}{' (box)' if a.box else ''}")
    counts = {}
    for k, notes in rows:
        for n in notes:
            counts[n.split()[0]] = counts.get(n.split()[0], 0) + 1
        if not a.quiet:
            print(os.path.basename(files[k]), *notes)
    print("  ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "nothing: no repeats, shifts or flicker")


if __name__ == "__main__":
    main()
