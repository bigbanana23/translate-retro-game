"""Find PS2 textures stored as GS upload packets (games with no TIM2), and decode raw GS pixel blocks to PNG.

    python -X utf8 gsscan.py scan FILE|DIR.. [--min 8]      list every upload found (offset, PSM, size, data, TEX0)
    python -X utf8 gsscan.py raw FILE OFF W H PSM OUT.png [--clut OFF] [--clut-psm 0] [--no-csm1] [--alpha-x2]

A texture upload is a GIF tag in A+D mode followed by 64-bit register writes, each a 16-byte qword
`u64 value, u8 register, 7 zero bytes`: BITBLTBUF (0x50: DBP, DBW, DPSM in byte 7 bits 0-5), TRXPOS (0x51),
TRXREG (0x52: width, height), TRXDIR (0x53: 0 = host to local), then an IMAGE-mode GIF tag and the pixels. `scan`
reports each BITBLTBUF with the TRXREG and TEX0 (0x06: TBW, PSM, TW, TH, CBP, CPSM) near it, and the IMAGE data
that follows when it does. Some games keep the register list in a descriptor and the pixels elsewhere (one PS2 RPG:
offset and size in qwords sat beside the packet); then `data` is empty and the offset comes from the file's own
header: confirm with `raw`.
PSM: 0x00 PSMCT32, 0x01 PSMCT24, 0x02 PSMCT16, 0x13 PSMT8, 0x14 PSMT4. Pixels are taken as linear (a host-to-local
transfer); a swizzled block decodes as noise and needs a per-game unswizzle. PSMT4 is low nibble first. 8-bit CLUTs
in CSM1 order (entries 8-15 and 16-23 swapped in every 32) are unswizzled unless --no-csm1. GS alpha runs 0-0x80;
--alpha-x2 maps 0x80 to 255 for viewing."""
import os
import struct
import sys

REG = {0x50: 'BITBLTBUF', 0x51: 'TRXPOS', 0x52: 'TRXREG', 0x53: 'TRXDIR', 0x06: 'TEX0_1', 0x07: 'TEX0_2'}
PSM = {0x00: ('CT32', 32), 0x01: ('CT24', 24), 0x02: ('CT16', 16), 0x0A: ('CT16S', 16), 0x13: ('T8', 8),
       0x14: ('T4', 4), 0x1B: ('T8H', 8), 0x24: ('T4HL', 4), 0x2C: ('T4HH', 4)}


def regs_at(b, q):
    """(register, value) if the qword at q is an A+D register write, else None"""
    if q + 16 > len(b) or b[q + 9:q + 16] != b'\0' * 7 or b[q + 8] not in REG:
        return None
    return b[q + 8], struct.unpack_from('<Q', b, q)[0]


def image_after(b, q, limit=6):
    """(data offset, bytes) of an IMAGE-mode GIF tag within `limit` qwords after q, else None"""
    for k in range(limit):
        t = q + 16 * k
        if t + 16 > len(b):
            break
        lo, = struct.unpack_from('<Q', b, t)
        nloop, flg = lo & 0x7FFF, (lo >> 58) & 3
        if flg == 2 and nloop and t + 16 + nloop * 16 <= len(b):
            return t + 16, nloop * 16
    return None


def scan(b, align=16):
    out = []
    for q in range(0, len(b) - 15, align):
        r = regs_at(b, q)
        if not r or r[0] != 0x50:
            continue
        v = r[1]
        e = {'off': q, 'dbp': (v >> 32) & 0x3FFF, 'dbw': (v >> 48) & 0x3F, 'psm': (v >> 56) & 0x3F}
        k, last = q + 16, q
        while k < q + 16 * 10:
            rr = regs_at(b, k)
            if rr:
                last = k
                reg, val = rr
                if reg == 0x52:
                    e['w'], e['h'] = val & 0xFFF, (val >> 32) & 0xFFF
                elif reg == 0x53:
                    e['dir'] = val & 3
                elif reg in (0x06, 0x07):
                    e['tex0'] = {'tbp': val & 0x3FFF, 'tbw': (val >> 14) & 0x3F, 'psm': (val >> 20) & 0x3F,
                                 'tw': 1 << ((val >> 26) & 0xF), 'th': 1 << ((val >> 30) & 0xF),
                                 'cbp': (val >> 37) & 0x3FFF, 'cpsm': (val >> 51) & 0xF}
            k += 16
        img = image_after(b, last + 16)
        if img:
            e['data'], e['size'] = img
        out.append(e)
    return out


def unswizzle_csm1(pal):
    return [pal[(i & ~0x18) | ((i & 8) << 1) | ((i & 16) >> 1)] for i in range(len(pal))] if len(pal) == 256 else pal


def read_colors(b, off, n, psm):
    if psm in (0x00, 0x01):
        step = 4 if psm == 0 else 3
        return [tuple(b[off + i * step:off + i * step + 3]) + ((b[off + i * step + 3],) if psm == 0 else (0x80,))
                for i in range(n)]
    out = []
    for i in range(n):                                  # CT16: 5-5-5-1
        v, = struct.unpack_from('<H', b, off + 2 * i)
        out.append(((v & 31) << 3, ((v >> 5) & 31) << 3, ((v >> 10) & 31) << 3, 0x80 if v >> 15 else 0))
    return out


def decode(b, off, w, h, psm, clut=None, clut_psm=0, csm1=True, alpha_x2=False):
    from PIL import Image
    bpp = PSM[psm][1]
    if bpp >= 16:
        px = read_colors(b, off, w * h, psm)
    else:
        n = w * h
        raw = b[off:off + (n * bpp + 7) // 8]
        idx = raw if bpp == 8 else bytes(v for x in raw for v in (x & 15, x >> 4))
        pal = read_colors(b, clut, 1 << bpp, clut_psm) if clut is not None else [(i, i, i, 0x80) for i in
                                                                                    range(0, 256, 256 >> bpp)]
        if csm1:
            pal = unswizzle_csm1(pal)
        px = [pal[i] for i in idx[:n]]
    if alpha_x2:
        px = [(r, g, bb, min(255, a * 2)) for r, g, bb, a in px]
    return Image.frombytes('RGBA', (w, h), b''.join(bytes(p) for p in px))


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', choices=['scan', 'raw'])
    ap.add_argument('args', nargs='+')
    ap.add_argument('--min', type=int, default=8, help='scan: skip uploads smaller than this in width or height')
    ap.add_argument('--clut', type=lambda s: int(s, 0))
    ap.add_argument('--clut-psm', type=lambda s: int(s, 0), default=0)
    ap.add_argument('--no-csm1', action='store_true')
    ap.add_argument('--alpha-x2', action='store_true')
    a = ap.parse_args(argv)
    if a.cmd == 'raw':
        f, off, w, h, psm, out = a.args
        b = open(f, 'rb').read()
        decode(b, int(off, 0), int(w), int(h), int(psm, 0), a.clut, a.clut_psm, not a.no_csm1, a.alpha_x2).save(out)
        print('wrote', out)
        return 0
    files = []
    for p in a.args:
        files += [os.path.join(r, n) for r, _, ns in os.walk(p) for n in sorted(ns)] if os.path.isdir(p) else [p]
    total = 0
    for f in files:
        b = open(f, 'rb').read()
        hits = [e for e in scan(b) if min(e.get('w', 0), e.get('h', 0)) >= a.min]
        for e in hits:
            name = PSM.get(e['psm'], ('?%02X' % e['psm'],))[0]
            t = e.get('tex0')
            tex = f" TEX0 {PSM.get(t['psm'], ('?',))[0]} {t['tw']}x{t['th']} tbw {t['tbw']} cbp {t['cbp']:#x}" if t else ''
            data = f" data {e['data']:#x}+{e['size']:#x}" if 'data' in e else ' data -'
            print(f"{f}\t{e['off']:#08x}\t{name}\t{e.get('w', '?')}x{e.get('h', '?')}\tdbp {e['dbp']:#x} dbw "
                  f"{e['dbw']}{data}{tex}")
        total += len(hits)
    print(f'{total} uploads in {len(files)} files', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
