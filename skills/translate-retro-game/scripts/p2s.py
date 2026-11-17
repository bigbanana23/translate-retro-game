"""PCSX2 savestates (.p2s): pull memory out, and find EE RAM that is zero in every state (free for new code/data).

    python -X utf8 p2s.py free STATE.p2s|DIR.. [--min 0x400] [--lo 0x100000] [--hi 0x2000000]
    python -X utf8 p2s.py dump STATE.p2s OUT.bin [--member eeMemory.bin]       (32 MB EE RAM, for ramsearch.py --base 0)
    python -X utf8 p2s.py list STATE.p2s

A .p2s is a zip: eeMemory.bin (32 MB EE RAM), iopMemory.bin, Scratchpad.bin, vu*Memory.bin, GS.bin, Screenshot.png...
compressed with zstd (zip method 93). Python 3.14's zipfile reads that directly; older Pythons need
`pip install zstandard`.

`free` keeps ranges that are zero in **all** given states. Feed it every state the debug tool regenerates (one per
scene: title, fields, battles, menus, movies), not one: RAM that is zero on one screen is often a heap or a buffer
on another. Then still fill the range with a trap value and tour before trusting it (`references/cases.md`)."""
import os
import sys
import zipfile


def read_member(path, member='eeMemory.bin'):
    with zipfile.ZipFile(path) as z:
        info = z.getinfo(member)
        try:
            return z.read(info)
        except NotImplementedError:
            import zstandard                                     # Python < 3.14: decompress the raw member
            with open(path, 'rb') as f:
                f.seek(info.header_offset + 26)
                n, m = int.from_bytes(f.read(2), 'little'), int.from_bytes(f.read(2), 'little')
                f.seek(info.header_offset + 30 + n + m)
                raw = f.read(info.compress_size)
            return zstandard.ZstdDecompressor().decompress(raw, max_output_size=info.file_size)


def states(paths):
    out = []
    for p in paths:
        if os.path.isdir(p):
            out += sorted(os.path.join(r, n) for r, _, ns in os.walk(p) for n in ns if n.lower().endswith('.p2s'))
        else:
            out.append(p)
    return out


def free_ranges(paths, lo=0x100000, hi=0x2000000, min_len=0x400):
    import numpy as np
    used = None
    for p in paths:
        ram = np.frombuffer(read_member(p), np.uint8)[lo:hi]
        nz = ram != 0
        used = nz if used is None else used | nz
    if used is None:
        return []
    edges = np.flatnonzero(np.diff(np.concatenate(([1], used.astype(np.int8), [1]))))
    out = []
    for a, b in zip(edges[0::2], edges[1::2]):                   # runs of zero (used == 0)
        a, b = int(a), int(b)
        a = (a + 15) & ~15                                       # 16-byte aligned starts
        if b - a >= min_len:
            out.append((lo + a, lo + b))
    return out


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', choices=['free', 'dump', 'list'])
    ap.add_argument('args', nargs='+')
    num = lambda s: int(s, 0)  # noqa: E731
    ap.add_argument('--min', type=num, default=0x400)
    ap.add_argument('--lo', type=num, default=0x100000, help='free: start of the scan (default: above the kernel)')
    ap.add_argument('--hi', type=num, default=0x2000000)
    ap.add_argument('--member', default='eeMemory.bin')
    a = ap.parse_args(argv)
    if a.cmd == 'list':
        with zipfile.ZipFile(a.args[0]) as z:
            for i in z.infolist():
                print(f'{i.file_size:>10}  {i.filename}')
        return 0
    if a.cmd == 'dump':
        src, dest = a.args
        data = read_member(src, a.member)
        open(dest, 'wb').write(data)
        print(f'wrote {dest} ({len(data)} bytes)')
        return 0
    paths = states(a.args)
    rs = free_ranges(paths, a.lo, a.hi, a.min)
    for s, e in sorted(rs, key=lambda r: r[0] - r[1]):
        print(f'{s:#010x}-{e:#010x}  {e - s:#x} bytes')
    print(f'{len(rs)} ranges >= {a.min:#x} zero in all {len(paths)} states', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
