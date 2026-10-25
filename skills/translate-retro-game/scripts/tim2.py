"""PS2 TIM2 ('TIM2') reader/writer for 4/8-bit indexed and 16/24/32-bit images (first mip level of each picture).
Library: parse(bytes, base=0) -> [Pic(w,h,type,clut_type,colors,img,clut)] ; to_rgba(d, pic) ; encode(d, pic, rows) ;
         scan(blob) -> offsets of embedded TIM2 files (archives keep them at arbitrary offsets)
usage: tim2.py FILE [OUTDIR]     prints each picture; writes OUTDIR/<file>_<n>.png (Pillow)
       tim2.py scan FILE         lists embedded TIM2 offsets and sizes
       tim2.py --selftest
Colours: PS2 alpha runs 0-0x80 (0x80 = opaque); decoded as 0-255 and written back halved, so a roundtrip is exact.
8-bit images with a CSM1 CLUT (ClutType bit 7 clear) store their palette in the GS order: within every 32 entries,
8-15 and 16-23 are swapped. parse() undoes that; encode() redoes it. Same palette rules as gim.encode: an indexed
image keeps its CLUT when the new colours fit it, else a median-cut CLUT of the same size is written (repalette)."""
import os, struct, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gim import _nearest, quantize  # noqa: E402  (shared palette matching)

TYPES = {1: "rgba16", 2: "rgb24", 3: "rgba32", 4: "idx4", 5: "idx8"}
BPP = {1: 16, 2: 24, 3: 32, 4: 4, 5: 8}


class Pic:
    pass


def parse(d, base=0):
    assert d[base:base + 4] == b"TIM2", "not a TIM2 file"
    count, = struct.unpack_from("<H", d, base + 6)
    p = base + (0x80 if d[base + 5] == 1 else 0x10)  # format id 1: 128-byte aligned pictures
    out = []
    for _ in range(count):
        total, clut_size, img_size, hdr, colors, _, mips, clut_type, typ, w, h = struct.unpack_from("<IIIHHBBBBHH", d, p)
        i = Pic()
        i.w, i.h, i.type, i.clut_type, i.colors, i.mips = w, h, typ, clut_type, colors, mips
        i.img = p + hdr
        i.clut = p + hdr + img_size if clut_size else None
        i.clut_size = clut_size
        out.append(i)
        p += total
    return out


def scan(blob):
    """[(offset, size)] of every parseable TIM2 inside blob."""
    hits, i = [], blob.find(b"TIM2")
    while i >= 0:
        try:
            ok = blob[i + 4] in (3, 4) and blob[i + 5] in (0, 1) and 0 < struct.unpack_from("<H", blob, i + 6)[0] < 4096
            size = 0x80 if blob[i + 5] == 1 else 0x10
            for pic in parse(blob, i) if ok else ():
                total, clut, img, hdr = struct.unpack_from("<IIIH", blob, i + size)
                ok &= pic.type in TYPES and hdr >= 48 and total >= hdr + img + clut and pic.w * pic.h > 0
                size += total
            if ok and size <= len(blob) - i:
                hits.append((i, size))
        except (AssertionError, struct.error):
            pass
        i = blob.find(b"TIM2", i + 4)
    return hits


def csm1(i):
    """CLUT index <-> stored position for CSM1 8-bit palettes (the mapping is its own inverse)."""
    return i ^ 0x18 if 8 <= i & 0x1F < 24 else i


def _swapped(pic):
    return pic.type == 5 and not pic.clut_type & 0x80


def color(fmt, d, o):
    """Decode one colour (fmt: 1 16-bit, 2 24-bit, 3 32-bit) at d[o] to RGBA 0-255."""
    if fmt == 1:
        v, = struct.unpack_from("<H", d, o)
        return ((v & 31) * 255 // 31, (v >> 5 & 31) * 255 // 31, (v >> 10 & 31) * 255 // 31, 255 if v >> 15 else 0)
    if fmt == 2:
        return (d[o], d[o + 1], d[o + 2], 255)
    return (d[o], d[o + 1], d[o + 2], min(255, d[o + 3] * 2))


def pack(fmt, c):
    r, g, b, a = c
    if fmt == 1:
        return struct.pack("<H", (r * 31 + 127) // 255 | (g * 31 + 127) // 255 << 5 | (b * 31 + 127) // 255 << 10
                           | (a >= 128) << 15)
    if fmt == 2:
        return bytes((r, g, b))
    return bytes((r, g, b, (a + 1) // 2))


def palette(d, pic):
    fmt = pic.clut_type & 7
    size = {1: 2, 2: 3, 3: 4}[fmt]
    raw = [color(fmt, d, pic.clut + size * k) for k in range(pic.colors)]
    return [raw[csm1(k)] for k in range(pic.colors)] if _swapped(pic) else raw


def to_rgba(d, pic):
    """-> (w, h, [bytes RGBA row, ...]) of the first mip level."""
    rowb = (pic.w * BPP[pic.type] + 7) // 8
    pal = palette(d, pic) if pic.type in (4, 5) else None
    rows = []
    for y in range(pic.h):
        r = d[pic.img + y * rowb:pic.img + (y + 1) * rowb]
        if pic.type == 4:
            line = b"".join(bytes(pal[r[x >> 1] >> 4 * (x & 1) & 15]) for x in range(pic.w))
        elif pic.type == 5:
            line = b"".join(bytes(pal[v]) for v in r)
        else:
            size = BPP[pic.type] // 8
            line = b"".join(bytes(color(pic.type, r, x * size)) for x in range(pic.w))
        rows.append(line)
    return pic.w, pic.h, rows


def encode(d, pic, rows, repalette=None):
    """TIM2 bytes (same length as d) with the first mip level replaced by rows (RGBA, same w/h). Indexed pictures keep
    their CLUT unless repalette is True (None: only when the new colours fit it badly)."""
    out = bytearray(d)
    w, h = pic.w, pic.h
    rowb = (w * BPP[pic.type] + 7) // 8
    lin = bytearray(rowb * h)
    if pic.type in (4, 5):
        pal, cache = palette(d, pic), {}
        if repalette is None:
            err = 0
            for q in {bytes(r[4 * x:4 * x + 4]) for r in rows for x in range(w)}:
                q = tuple(q)
                c = pal[_nearest(pal, q, cache)]
                err = max(err, abs(q[3] - c[3]) + (sum(abs(a - b) for a, b in zip(q[:3], c[:3])) if q[3] > 16 else 0))
            repalette = err > 48
        if repalette:
            pal, cache = quantize(rows, pic.colors), {}
            fmt = pic.clut_type & 7
            size = {1: 2, 2: 3, 3: 4}[fmt]
            for k in range(pic.colors):
                c = pal[csm1(k)] if _swapped(pic) else pal[k]
                out[pic.clut + size * k:pic.clut + size * (k + 1)] = pack(fmt, c)
        for y in range(h):
            r = rows[y]
            for x in range(w):
                i = _nearest(pal, tuple(r[4 * x:4 * x + 4]), cache)
                if pic.type == 5:
                    lin[y * rowb + x] = i
                else:
                    lin[y * rowb + (x >> 1)] |= i << 4 * (x & 1)
    else:
        for y in range(h):
            lin[y * rowb:(y + 1) * rowb] = b"".join(pack(pic.type, tuple(rows[y][4 * x:4 * x + 4])) for x in range(w))
    out[pic.img:pic.img + len(lin)] = lin
    return bytes(out)


def save_png(path, w, h, rows):
    from PIL import Image
    Image.frombytes("RGBA", (w, h), b"".join(rows)).save(path)


def _build(typ, w, h, img, clut=b"", colors=0, clut_type=0):
    """A one-picture TIM2 (for the selftest)."""
    hdr = struct.pack("<IIIHHBBBBHH", 48 + len(img) + len(clut), len(clut), len(img), 48, colors, 0, 1, clut_type, typ,
                      w, h) + bytes(24)
    return b"TIM2\x04\x00\x01\x00" + bytes(8) + hdr + img + clut


def _selftest():
    import random
    rnd = random.Random(1)
    clut = b"".join(bytes((k, 255 - k, k // 2, 0x80)) for k in range(256))  # stored order, CSM1 (type 3 = 32-bit)
    img8 = bytes(rnd.randrange(256) for _ in range(16 * 4))
    t8 = _build(5, 16, 4, img8, clut, 256, 3)
    p = parse(t8)[0]
    w, h, rows = to_rgba(t8, p)
    assert rows[0][:4] == bytes(palette(t8, p)[img8[0]])
    assert palette(t8, p)[8] == (16, 239, 8, 255) and palette(t8, p)[16] == (8, 247, 4, 255)  # 8-15 <-> 16-23
    assert encode(t8, p, rows) == t8  # unchanged pixels: identical bytes
    clut4 = b"".join(struct.pack("<H", k * 2 | k << 6 | 0x8000) for k in range(16))  # 16-bit CLUT, no CSM1 swap
    img4 = bytes(rnd.randrange(256) for _ in range(8 * 2))
    t4 = _build(4, 16, 2, img4, clut4, 16, 1)
    p4 = parse(t4)[0]
    assert encode(t4, p4, to_rgba(t4, p4)[2]) == t4
    px = b"".join(bytes((x * 9, y * 40, 7, 0x80 if x % 3 else 0x20)) for y in range(3) for x in range(5))
    t32 = _build(3, 5, 3, px)
    p32 = parse(t32)[0]
    rows = to_rgba(t32, p32)[2]
    assert rows[0][3] == 64 and rows[0][7] == 255 and encode(t32, p32, rows) == t32
    rows[1] = bytes(4) + rows[1][4:]  # an edit lands in the right place
    assert encode(t32, p32, rows)[p32.img + 20:p32.img + 24] == bytes(4)
    assert scan(b"junk" + t8 + b"TIM2xx" + t4) == [(4, len(t8)), (4 + len(t8) + 6, len(t4))]
    print("selftest ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        _selftest()
    elif sys.argv[1] == "scan":
        data = open(sys.argv[2], "rb").read()
        for off, size in scan(data):
            print(f"{off:08X} {size:8d} " + " ".join(f"{q.w}x{q.h} {TYPES.get(q.type, q.type)}" for q in parse(data, off)))
    else:
        data = open(sys.argv[1], "rb").read()
        for n, q in enumerate(parse(data)):
            print(n, q.w, q.h, TYPES.get(q.type, q.type), f"clut {q.colors} {'CSM1' if _swapped(q) else 'linear'}"
                  if q.clut else "", f"mips {q.mips}" if q.mips > 1 else "")
            if len(sys.argv) > 2:
                os.makedirs(sys.argv[2], exist_ok=True)
                save_png(os.path.join(sys.argv[2], f"{os.path.basename(sys.argv[1])}_{n}.png"), *to_rgba(data, q))
