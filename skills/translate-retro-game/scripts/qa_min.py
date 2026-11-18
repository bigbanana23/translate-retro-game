"""Reduced visual-QA sheets: from each tour scene's frames keep only the ones worth reading, then pack them into
contact sheets for qa_gate.py. Run it before dispatching visual QA on a big tour.

    python -X utf8 qa_min.py --tour work/qa/tour --out work/qa/tour_min [SCENE..] [--common 5] [--black 12] [--dry]
    python -X utf8 qa_gate.py init work/qa/manifest.tsv work/qa/tour_min          then todo / check as usual
    python -X utf8 qa_min.py --selftest

TOUR holds one directory per scene with its frames (fNNNNNN.png, as emu.py --shot-every writes). Dropped:
  - near-black frames (mean grey below --black);
  - a frame that looks like one already kept in the same scene (under 0.3% of pixels changed by more than 40
    levels, against the last 40 kept: static screens, a menu loop a mash got stuck in);
  - a frame whose look recurs in --common or more scenes (boot logos, title, difficulty, name entry), except in the
    first scene that shows it, so it is still read once.
A new line of dialogue over the same background survives (at the 160x120 thumbnail a glyph is ~15 of the 19,200
pixels compared, so a few characters reach the 0.3%; a change of one or two characters may not: a typewriter's
last letters can be dropped, never the line).
Black/Matrix II: 4,566 full sheets became 1,028 for the same scenes (35 reviewer chunks instead of 153); a sample of
64 dropped frames held no dialogue. Spot-check a sample of dropped frames on a new game the same way (--dry prints
the counts; compare a scene's sheet.py sheet with its reduced sheets).
OUT/<scene>/sheet.png, sheet_2.png... (16 tiles each) with sheet*.txt listing the frame names of each tile, so a
reviewer's note can be traced to a frame. Each scene's grey thumbnails are cached in OUT/.cache (decoding a tour's
~90k frames takes over 10 minutes); a scene re-shot since is re-read. Needs numpy and Pillow.
"""
import argparse
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image

LOOK = (160, 120)


def look(path):
    return np.asarray(Image.open(path).convert("L").resize(LOOK, Image.BILINEAR), dtype=np.uint8)


def key_of(a):
    """4x4-pixel block means of the 160x120 look, in steps of 16: fine enough that two lines of dialogue over the
    same background differ (a 12x16 key in steps of 48 matched them and dropped real text)."""
    return (a.reshape(30, 4, 40, 4).mean(axis=(1, 3)) // 16).astype(np.uint8).tobytes()


def same(a, b):
    """Near-identical: under 0.3% of pixels changed by more than 40 levels (a mean difference hid a new line)."""
    return (np.abs(a.astype(np.int16) - b) > 40).mean() < 0.003


def keep(arrays, black=12):
    """Indices of the frames that survive the per-scene drops."""
    kept, recent = [], []
    for i, a in enumerate(arrays):
        if a.mean() < black or any(same(a, b) for b in recent):
            continue
        kept.append(i)
        recent = (recent + [a])[-40:]
    return kept


def scene_frames(d, cache, black=12):
    """[(path, key)] of a scene's frames after the per-scene drops; one scene's arrays in memory at a time."""
    ps = sorted(d.glob("f[0-9]*.png"))
    if not ps:
        return []
    c = cache / f"{d.name}.npz"
    z = np.load(c) if c.exists() and c.stat().st_mtime > max(p.stat().st_mtime for p in ps) else None
    if z is not None and z["a"].shape == (len(ps), LOOK[1], LOOK[0]):
        arrays = z["a"]
    else:
        arrays = np.array([look(p) for p in ps])
        cache.mkdir(parents=True, exist_ok=True)
        np.savez(c, a=arrays)
    return [(ps[i], key_of(arrays[i])) for i in keep(arrays, black)]


def write_sheets(paths, out, per=16, cols=4, tile_w=298):
    for old in out.glob("sheet*.*"):
        old.unlink()
    out.mkdir(parents=True, exist_ok=True)
    for i in range(0, len(paths), per):
        ims = [Image.open(p).convert("RGB") for p in paths[i:i + per]]
        th = round(tile_w * ims[0].height / ims[0].width)
        tiles = [im.resize((tile_w, th), Image.BILINEAR) for im in ims]
        sheet = Image.new("RGB", (cols * (tile_w + 2), -(-len(tiles) // cols) * (th + 2)), (64, 0, 64))
        for k, t in enumerate(tiles):
            sheet.paste(t, ((k % cols) * (tile_w + 2), (k // cols) * (th + 2)))
        name = "sheet" if i == 0 else f"sheet_{i // per + 1}"
        sheet.save(out / f"{name}.png")
        (out / f"{name}.txt").write_text(" ".join(p.stem for p in paths[i:i + per]) + "\n")


def selftest():
    rng = np.random.default_rng(0)
    bg = rng.integers(40, 200, (LOOK[1], LOOK[0])).astype(np.uint8)
    line = bg.copy()
    line[60:64, 20:100] = 255  # a short line of text at thumbnail scale
    dark = np.zeros_like(bg)
    assert keep([dark, bg, bg.copy(), line, bg]) == [1, 3]
    assert key_of(bg) != key_of(line)
    print("selftest ok")


def main():
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scene", nargs="*", help="only write these scenes (shared screens still count the whole tour)")
    ap.add_argument("--tour", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--common", type=int, default=5, help="a look in this many scenes is kept in the first only")
    ap.add_argument("--black", type=float, default=12, help="drop frames darker than this mean grey (0-255)")
    ap.add_argument("--dry", action="store_true", help="counts only, write nothing")
    a = ap.parse_args()
    every = sorted(d for d in a.tour.iterdir() if d.is_dir())
    dirs = [d for d in every if not a.scene or d.name in a.scene]
    frames = {d.name: scene_frames(d, a.out / ".cache", a.black) for d in every}
    seen = defaultdict(set)
    for n, fs in frames.items():
        for _, key in fs:
            seen[key].add(n)
    total = kept = sheets = 0
    for d in dirs:
        fs = [p for p, key in frames[d.name] if len(seen[key]) < a.common or min(seen[key]) == d.name]
        total += len(list(d.glob("f[0-9]*.png")))
        kept += len(fs)
        sheets += -(-len(fs) // 16)
        if not a.dry and fs:
            write_sheets(fs, a.out / d.name)
    print(f"{len(dirs)} scenes: {kept} of {total} frames kept, {sheets} sheets"
          + ("" if a.dry else f" in {a.out}"))


if __name__ == "__main__":
    main()
