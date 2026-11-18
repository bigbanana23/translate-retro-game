"""Flight-Plan .DAT containers (PS2: Summon Night EX-These, Black/Matrix II; try it on any Flight-Plan disc first).

    python -X utf8 dat.py list FILE.DAT [--deep]          entries (--deep: the whole tree, nested containers too)
    python -X utf8 dat.py x FILE.DAT OUTDIR [--deep]      extract (--deep: leaves as OUTDIR/7/3/1.bin)
    python -X utf8 dat.py check FILE.DAT..                identity test: rebuild every container at every level
    python -X utf8 dat.py --selftest

Form A (both games): u16 count, u16 1, u32 unit shift, then `count` pairs {u32 start, u32 length} in units of
1 << shift (11 = 2048-byte sectors at top level, 4 = 16-byte units nested). The first entry starts at the table
rounded up to the unit; entries follow in order, each zero-padded to the unit; an empty entry has length 0 (SNEX
ends the table with one, an end sentinel). Nests 1-3 levels deep.
Form S (SNEX, nested only): u32 count, u32 shift (4), then {u16 start, u16 length} pairs.
A nested container is stored padded to its parent's unit, so its rebuild equals the stored bytes up to that
trailing padding: `check` compares exactly that, at every level. Do it in phase 3 for every .DAT on the disc.

Library: unpack(bytes) -> Node tree (leaves stay bytes); node.get("7/3/1"), node.set("7/3/1", data, by="writer")
(when node.log is a list, each set() appends (path, by) there, so the build can check that every changed leaf has
exactly one writer); node.pack() -> bytes. leaves(node) yields (path, bytes).
"""
import argparse
import os
import struct
import sys


def parse(data):
    """Form A -> (version, shift, [(offset, length)] in bytes)."""
    count, ver, shift = struct.unpack_from("<HHI", data, 0)
    unit = 1 << shift
    return ver, shift, [tuple(x * unit for x in struct.unpack_from("<II", data, 8 + 8 * i)) for i in range(count)]


def parse_small(data):
    """Form S -> [(offset, length)] in bytes."""
    count, shift = struct.unpack_from("<II", data, 0)
    unit = 1 << shift
    return [tuple(x * unit for x in struct.unpack_from("<HH", data, 8 + 4 * i)) for i in range(count)]


def is_container(b):
    if len(b) < 16:
        return False
    count, ver, shift = struct.unpack_from("<HHI", b, 0)
    if ver != 1 or shift not in (4, 11) or count == 0 or 8 + 8 * count > len(b):
        return False
    _, _, ents = parse(b)
    return all(o + n <= len(b) for o, n in ents) and ents[0][0] >= 8 * count and any(n for _, n in ents)


def is_small(b):
    if len(b) < 16:
        return False
    count, shift = struct.unpack_from("<II", b, 0)
    if shift != 4 or not 0 < count < 0x1000 or 8 + 4 * count > len(b):
        return False
    full = [(o, n) for o, n in parse_small(b) if n]
    return bool(full) and all(o >= 8 + 4 * count and o + n <= len(b) for o, n in full) and \
        all(a[0] + a[1] <= c[0] for a, c in zip(full, full[1:]))


def _lay(blobs, unit, head_len):
    pos = -(-head_len // unit) * unit
    out, table = bytearray(pos), []
    for b in blobs:
        n = -(-len(b) // unit)
        table.append((pos // unit, n))
        out += b + bytes(n * unit - len(b))
        pos += n * unit
    return out, table


def build(blobs, shift, ver=1):
    out, table = _lay(blobs, 1 << shift, 8 + 8 * len(blobs))
    out[:8 + 8 * len(blobs)] = struct.pack("<HHI", len(blobs), ver, shift) + b"".join(struct.pack("<II", *t) for t in table)
    return bytes(out)


def build_small(blobs, shift=4):
    out, table = _lay(blobs, 1 << shift, 8 + 4 * len(blobs))
    if any(s > 0xFFFF or n > 0xFFFF for s, n in table):
        raise ValueError("form S container overflow: an entry starts or ends past 1 MB")
    out[:8 + 4 * len(blobs)] = struct.pack("<II", len(blobs), shift) + b"".join(struct.pack("<HH", *t) for t in table)
    return bytes(out)


class Node:
    """An unpacked container: kind "A" or "S"; children are Node or bytes (b"" for an empty entry)."""

    def __init__(self, kind, shift, ver, children):
        self.kind, self.shift, self.ver, self.children, self.log = kind, shift, ver, children, None

    def pack(self):
        blobs = [c.pack() if isinstance(c, Node) else c for c in self.children]
        return build(blobs, self.shift, self.ver) if self.kind == "A" else build_small(blobs, self.shift)

    def get(self, path):
        n = self
        for i in _path(path):
            n = n.children[i]
        return n

    def set(self, path, data, by="?"):
        p = _path(path)
        parent = self.get(p[:-1])
        if not isinstance(parent, Node):
            raise ValueError(f"{path}: the parent entry is not a container")
        parent.children[p[-1]] = data
        if self.log is not None:
            self.log.append(("/".join(map(str, p)), by))


def _path(path):
    return [int(x) for x in path.split("/")] if isinstance(path, str) else list(path)


def unpack(b, depth=None):
    """Container bytes -> Node tree; depth=1 unpacks one level only. Non-containers come back as bytes."""
    if depth == 0:
        return b
    d = None if depth is None else depth - 1
    if is_container(b):
        ver, shift, ents = parse(b)
        return Node("A", shift, ver, [unpack(b[o:o + n], d) if n else b"" for o, n in ents])
    if is_small(b):
        return Node("S", 4, 0, [unpack(b[o:o + n], d) if n else b"" for o, n in parse_small(b)])
    return b


def leaves(node, path=""):
    """(path, bytes) of every non-empty leaf, depth first."""
    for i, c in enumerate(node.children):
        p = f"{path}/{i}" if path else str(i)
        if isinstance(c, Node):
            yield from leaves(c, p)
        elif c:
            yield p, c


def identity(b, path="", errs=None):
    """Rebuild every container in B at every level; [paths that don't rebuild to their stored bytes]."""
    errs = [] if errs is None else errs
    node = unpack(b, depth=1)
    if not isinstance(node, Node):
        return errs
    packed = node.pack()
    if packed != b[:len(packed)] or any(b[len(packed):]):
        errs.append(path or "(top)")
    ents = parse(b)[2] if node.kind == "A" else parse_small(b)
    for i, (o, n) in enumerate(ents):
        if n:
            identity(b[o:o + n], f"{path}/{i}" if path else str(i), errs)
    return errs


def _tree(node, indent=0, path=""):
    for i, c in enumerate(node.children):
        p = f"{path}/{i}" if path else str(i)
        if isinstance(c, Node):
            print(f"{'  ' * indent}{p:12s} [{c.kind} shift {c.shift}, {len(c.children)} entries]")
            _tree(c, indent + 1, p)
        elif c:
            print(f"{'  ' * indent}{p:12s} {len(c):#9x}  {c[:16].hex(' ')}")


def selftest():
    leaf_a, leaf_b, leaf_c = b"\x11" * 40, b"\x22" * 5, b"\x33" * 20
    inner = build_small([leaf_b, leaf_c])
    mid = build([leaf_a, inner, b""], 4)
    top = build([mid, leaf_c, b""], 11)
    assert len(top) % 2048 == 0
    t = unpack(top)
    assert [p for p, _ in leaves(t)] == ["0/0", "0/1/0", "0/1/1", "1"], list(leaves(t))
    assert t.get("0/1/0")[:5] == leaf_b and t.pack() == top
    assert identity(top) == []
    t.log = []
    t.set("0/1/0", b"\x44" * 300, by="test")
    new = t.pack()
    assert unpack(new).get("0/1/0")[:300] == b"\x44" * 300 and unpack(new).get("1")[:20] == leaf_c
    assert t.log == [("0/1/0", "test")]
    bad = bytearray(top + bytes(2048))  # entry 1 one sector late, leaving a gap the rebuild closes
    struct.pack_into("<I", bad, 8 + 8 * 1, struct.unpack_from("<I", bad, 8 + 8)[0] + 1)
    bad[-2048:] = bad[-4096:-2048]
    assert identity(bytes(bad)) == ["(top)"]
    print("selftest ok")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["list", "x", "check"])
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--deep", action="store_true")
    a = ap.parse_args()
    if a.cmd == "check":
        bad = 0
        for p in a.paths:
            errs = identity(open(p, "rb").read())
            print(f"{p}: " + ("identical at every level" if not errs else f"{len(errs)} containers differ: {errs[:10]}"))
            bad += bool(errs)
        sys.exit(1 if bad else 0)
    data = open(a.paths[0], "rb").read()
    node = unpack(data, None if a.deep else 1)
    if not isinstance(node, Node):
        sys.exit(f"{a.paths[0]}: not a Flight-Plan container")
    if a.cmd == "list":
        print(f"{a.paths[0]}: {node.kind} shift {node.shift}, {len(node.children)} entries, file {len(data):#x}")
        _tree(node)
        return
    out = a.paths[1]
    for p, b in leaves(node):
        f = os.path.join(out, *p.split("/")) + ".bin"
        os.makedirs(os.path.dirname(f), exist_ok=True)
        open(f, "wb").write(b)
    print(f"{sum(1 for _ in leaves(node))} entries -> {out}")


if __name__ == "__main__":
    main()
