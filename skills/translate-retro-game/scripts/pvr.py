"""Dreamcast PVR textures (GBIX/PVRT files and headerless VRAM data): decode, view, re-encode in place.

    python pvr.py info  FILE..
    python pvr.py png   FILE OUT.png                 RGBA
    python pvr.py put   FILE EDITED.png OUT.pvr      same size, format and layout; same byte count
    python pvr.py sheet OUT.png FILE.. [--cell 256] [--cols 6]        labelled contact sheet
    python pvr.py raw   FILE OUT.png --at OFFSET --size WxH --fmt 1555|565|4444 [--linear]   headerless texture
    python pvr.py --selftest

Decodes twiddled, VQ and small VQ (with or without mipmaps) and linear rectangles in ARGB1555 / RGB565 / ARGB4444.
`put` writes twiddled, twiddled-rectangle and linear textures exactly (to the format's colour depth). For VQ it keeps the
codebook and picks the nearest of its 2x2 blocks for every changed block, and prints the worst error: 0 means lossless
(a font whose codebook holds every 2x2 combination of its alpha levels), a large one means the art needs a new codebook.
Mipmapped textures are not written. Needs Pillow + numpy. Library: decode(bytes) -> RGBA image; replace(bytes, image)."""
import argparse, struct, sys
import numpy as np
from PIL import Image, ImageDraw

FMT = {0: '1555', 1: '565', 2: '4444'}
LAY = {1: 'twiddled', 2: 'twiddled+mip', 3: 'vq', 4: 'vq+mip', 9: 'linear', 0xD: 'twiddled-rect', 0x10: 'smallvq',
       0x11: 'smallvq+mip'}


def header(b):
    """(data offset, chunk size, pixel format, layout, w, h)"""
    o = b.find(b'PVRT')
    if o < 0:
        raise ValueError('no PVRT header')
    size, pf, lay, w, h = struct.unpack_from('<IBBxxHH', b, o + 4)
    return o + 16, size, pf, lay, w, h


def rgba(px, pf):
    px = px.astype(np.uint32)
    if pf == 0:
        a, r, g, b = (px >> 15) * 255, *[(px >> s & 31) * 255 // 31 for s in (10, 5, 0)]
    elif pf == 1:
        a, r, g, b = np.full_like(px, 255), (px >> 11) * 255 // 31, (px >> 5 & 63) * 255 // 63, (px & 31) * 255 // 31
    elif pf == 2:
        a, r, g, b = [(px >> s & 15) * 17 for s in (12, 8, 4, 0)]
    else:
        raise ValueError('pixel format %d (YUV, bump or paletted) is not supported' % pf)
    return np.stack([r, g, b, a], -1).astype(np.uint8)


def pack(c, pf):
    """RGBA uint8 array -> 16-bit pixels, rounded"""
    r, g, b, a = [c[..., i].astype(np.uint32) for i in range(4)]
    q = lambda v, m: (v * m * 2 + 255) // 510
    if pf == 0:
        return ((a >= 128) << 15 | q(r, 31) << 10 | q(g, 31) << 5 | q(b, 31)).astype(np.uint16)
    if pf == 1:
        return (q(r, 31) << 11 | q(g, 63) << 5 | q(b, 31)).astype(np.uint16)
    if pf == 2:
        return (q(a, 15) << 12 | q(r, 15) << 8 | q(g, 15) << 4 | q(b, 15)).astype(np.uint16)
    raise ValueError('pixel format %d is not supported' % pf)


def twiddle(w, h):
    """index[y, x] into the twiddled stream: x takes the odd bits, y the even ones; a rectangle is a row of squares."""
    m = min(w, h)
    x, y = np.arange(w), np.arange(h)

    def spread(v):
        r = np.zeros_like(v)
        for i in range(12):
            r |= (v >> i & 1) << (2 * i)
        return r
    sq = (spread(x % m)[None, :] << 1) | spread(y % m)[:, None]
    return sq + ((x // m)[None, :] + (y // m)[:, None]) * m * m


def _vq(b):
    """(codebook offset, entries, index offset)"""
    o, _, _, lay, w, h = header(b)
    n = 256 if lay in (3, 4) else 16 if w <= 16 else 32 if w == 32 else 128
    i = o + n * 8
    if lay in (4, 0x11):
        i += sum(max(1, (s // 2) ** 2) for s in (2 ** k for k in range(w.bit_length() - 1)))
    return o, n, i


def decode(b):
    o, _, pf, lay, w, h = header(b)
    if lay not in LAY:
        raise ValueError('layout %#x is not supported' % lay)
    if lay in (3, 4, 0x10, 0x11):
        o, n, i = _vq(b)
        book = rgba(np.frombuffer(b, '<u2', n * 4, o), pf).reshape(n, 4, 4)
        q = book[np.frombuffer(b, np.uint8, w * h // 4, i)[twiddle(w // 2, h // 2)]]
        out = np.zeros((h, w, 4), np.uint8)
        out[0::2, 0::2], out[1::2, 0::2], out[0::2, 1::2], out[1::2, 1::2] = [q[:, :, k] for k in range(4)]
        return Image.fromarray(out)
    if lay == 2:
        o += 2 * (sum(4 ** k for k in range(w.bit_length() - 1)) + 1)
    px = np.frombuffer(b, '<u2', w * h, o)
    return Image.fromarray(rgba(px.reshape(h, w) if lay == 9 else px[twiddle(w, h)], pf))


def replace(b, im):
    """-> (new file bytes, worst channel error); pixels the edit left alone keep their original bytes"""
    o, _, pf, lay, w, h = header(b)
    if im.size != (w, h):
        raise ValueError('image is %dx%d, texture %dx%d' % (*im.size, w, h))
    if lay in (2, 4, 0x11) or lay not in LAY:
        raise ValueError('layout %s is not written' % LAY.get(lay, hex(lay)))
    new, old = np.asarray(im.convert('RGBA')), np.asarray(decode(b))
    diff = (new != old).any(-1)
    out = bytearray(b)
    if lay in (3, 0x10):
        o, n, i = _vq(b)
        book = rgba(np.frombuffer(b, '<u2', n * 4, o), pf).reshape(n, 16).astype(np.int32)
        idx = twiddle(w // 2, h // 2)
        quad = np.stack([new[0::2, 0::2], new[1::2, 0::2], new[0::2, 1::2], new[1::2, 1::2]], 2).reshape(h // 2, w // 2, 16)
        ys, xs = np.nonzero(diff.reshape(h // 2, 2, w // 2, 2).any((1, 3)))
        worst, seen = 0, {}
        for y, x in zip(ys, xs):
            k = quad[y, x].tobytes()
            if k not in seen:
                d = np.abs(book - quad[y, x].astype(np.int32))
                e = int((d * d).sum(1).argmin())
                seen[k] = e, int(d[e].max())
            out[i + idx[y, x]] = seen[k][0]
            worst = max(worst, seen[k][1])
        return bytes(out), worst
    px = np.frombuffer(b, '<u2', w * h, o).copy()
    at = np.arange(w * h).reshape(h, w) if lay == 9 else twiddle(w, h)
    px[at[diff]] = pack(new[diff], pf)
    out[o:o + w * h * 2] = px.astype('<u2').tobytes()
    err = np.abs(rgba(px[at], pf).astype(int) - new)[diff]
    return bytes(out), int(err.max()) if len(err) else 0


def flat(im, bg=(96, 0, 96)):
    r = Image.new('RGBA', im.size, bg + (255,))
    r.alpha_composite(im)
    return r.convert('RGB')


def sheet(out, files, c, n):
    s = Image.new('RGB', (n * c, (len(files) + n - 1) // n * (c + 12)))
    d = ImageDraw.Draw(s)
    for k, f in enumerate(files):
        x, y = k % n * c, k // n * (c + 12)
        try:
            im = flat(decode(open(f, 'rb').read()))
            im.thumbnail((c, c))
            s.paste(im, (x, y + 12))
        except ValueError as e:
            d.text((x + 2, y + 20), str(e)[:40], fill='red')
        d.text((x + 2, y), '/'.join(f.replace('\\', '/').split('/')[-2:]), fill='yellow')
    s.save(out)


def selftest():
    rng = np.random.default_rng(1)
    for pf in FMT:
        for lay, w, h in ((1, 32, 32), (9, 24, 8), (0xD, 64, 16), (0xD, 16, 64), (3, 32, 32)):
            n = w * h // 4 if lay == 3 else w * h * 2
            data = rng.integers(0, 256, n, np.uint8).tobytes()
            book = rng.integers(0, 256, 2048, np.uint8).tobytes() if lay == 3 else b''
            b = b'PVRT' + struct.pack('<IBBxxHH', len(book + data) + 8, pf, lay, w, h) + book + data
            im = decode(b)
            assert replace(b, im) == (b, 0)                              # untouched image: identical file
            if lay != 3:
                ed = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                nb, err = replace(b, ed)
                assert err == 0 and decode(nb).tobytes() == ed.tobytes()
            else:                                                        # swap two whole 2x2 blocks: still in the book
                a = np.asarray(im).copy()
                a[0:2, 0:2], a[4:6, 8:10] = np.asarray(im)[4:6, 8:10], np.asarray(im)[0:2, 0:2]
                nb, err = replace(b, Image.fromarray(a))
                assert err == 0 and np.array_equal(np.asarray(decode(nb)), a)
    assert twiddle(4, 4).tolist() == [[0, 2, 8, 10], [1, 3, 9, 11], [4, 6, 12, 14], [5, 7, 13, 15]]
    print('pvr selftest ok')


def main():
    if sys.argv[1:] == ['--selftest']:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', choices=['info', 'png', 'put', 'sheet', 'raw'])
    ap.add_argument('files', nargs='+')
    ap.add_argument('--cell', type=int, default=256)
    ap.add_argument('--cols', type=int, default=6)
    ap.add_argument('--at', type=lambda v: int(v, 0), default=0)
    ap.add_argument('--size', default='256x256')
    ap.add_argument('--fmt', choices=FMT.values(), default='4444')
    ap.add_argument('--linear', action='store_true')
    a = ap.parse_args()
    rd = lambda p: open(p, 'rb').read()
    if len(a.files) < {'info': 1, 'put': 3}.get(a.cmd, 2):
        ap.error('missing file arguments')
    if a.cmd == 'info':
        for f in a.files:
            _, s, pf, lay, w, h = header(rd(f))
            print('%-44s %4dx%-4d %s %s' % (f, w, h, FMT.get(pf, pf), LAY.get(lay, lay)))
    elif a.cmd == 'png':
        decode(rd(a.files[0])).save(a.files[1])
    elif a.cmd == 'put':
        out, err = replace(rd(a.files[0]), Image.open(a.files[1]))
        with open(a.files[2], 'wb') as f:
            f.write(out)
        print('wrote %s, worst channel error %d' % (a.files[2], err))
    elif a.cmd == 'sheet':
        sheet(a.files[0], a.files[1:], a.cell, a.cols)
    elif a.cmd == 'raw':
        w, h = [int(v) for v in a.size.split('x')]
        px = np.frombuffer(rd(a.files[0]), '<u2', w * h, a.at)
        pf = {v: k for k, v in FMT.items()}[a.fmt]
        Image.fromarray(rgba(px.reshape(h, w) if a.linear else px[twiddle(w, h)], pf)).save(a.files[1])


if __name__ == '__main__':
    main()
