"""PS2 PSS movies (MPEG-2 program stream: video 0xE0, audio in private stream 1): replace the pictures, keep
everything else byte for byte. Tested on a PS2 RPG's 16 movies, re-encoded with burned-in English and played on the
console's own player (PCSX2).

    python -X utf8 pss.py info MOVIE.PSS                     video header, picture types, GOPs, SShd audio format
    python -X utf8 pss.py frames MOVIE.PSS DIR [--every N]   decoded pictures as DIR/f00000.png ...
    python -X utf8 pss.py build MOVIE.PSS DIR OUT.PSS        encode DIR/f*.png (one per picture, same size) and remux
    python -X utf8 pss.py reencode MOVIE.PSS OUT.PSS         the same pictures through the encoder: a pipeline test

Library: decode(path) -> frames (n, h, w, 3); video_es(data); encode(frames, old_es) -> (es, note); remux(data, es).

How it stays playable:
  - `encode` codes like the original: 8-bit DC, intra VLC 1, non-linear q-scale, closed GOPs, the old GOP length and
    B-frame run, and the old sequence header's aspect / frame rate / bit rate / VBV fields;
  - it picks a quantiser **per GOP** from LADDER (the frames are encoded once per level needed; the finest level that
    keeps each GOP on time wins). One quantiser for a whole movie went coarse everywhere because of one busy stretch;
  - `_align` pads each GOP with zero bytes (legal before a start code) up to where the old stream's picture of the same
    number started, so no picture arrives later in the file than the player expects;
  - `remux` pours the new stream into the old video packets: pack headers, audio packets and padding stay where they
    were and the file size is unchanged; packet timestamps are re-stamped for the picture that now starts in each.
Audio: `info` prints the SShd header (format 1 = 16-bit PCM was seen; 0 is PS-ADPCM). Audio is never touched.
Needs PyAV (`pip install av`), numpy and Pillow. Movies are memory-heavy: one movie per process."""
import os
import struct
import sys
from fractions import Fraction

PIC = b'\x00\x00\x01\x00'
SEQ = b'\x00\x00\x01\xb3'
GOP = b'\x00\x00\x01\xb8'
SEQ_END = b'\x00\x00\x01\xb7'
RATES = {1: Fraction(24000, 1001), 2: Fraction(24), 3: Fraction(25), 4: Fraction(30000, 1001), 5: Fraction(30),
         6: Fraction(50), 7: Fraction(60000, 1001), 8: Fraction(60)}
LADDER = (2, 3, 4, 5, 6, 8, 10, 12, 15, 19, 24)     # quantisers tried, finest first (31 does not open with the
#                                                     non-linear scale in FFmpeg)


def packets(d):
    """yield (offset, stream id, PES length) for each PES packet; pack headers and end codes are skipped"""
    p, n = 0, len(d)
    while p + 4 <= n:
        if d[p:p + 3] != b'\x00\x00\x01':
            p += 1
            continue
        sid = d[p + 3]
        if sid == 0xBA:
            p += 14 + (d[p + 13] & 7)
        elif sid == 0xB9:
            p += 4
        else:
            ln, = struct.unpack_from('>H', d, p + 4)
            yield p, sid, ln
            p += 6 + ln


def video_slots(d):
    """[(pes offset, payload offset, payload length)] of the video packets, in file order"""
    return [(p, p + 9 + d[p + 8], ln - 3 - d[p + 8]) for p, sid, ln in packets(d) if sid == 0xE0]


def video_es(d):
    return b''.join(d[o:o + n] for _, o, n in video_slots(d))


def audio_header(d):
    """the SShd fields of private stream 1, or None"""
    i = d.find(b'SShd')
    if i < 0:
        return None
    size, fmt, rate, ch, il = struct.unpack_from('<5I', d, i + 4)
    return {'format': fmt, 'kind': {0: 'PS-ADPCM', 1: '16-bit PCM'}.get(fmt, '?'), 'rate': rate, 'channels': ch,
            'interleave': il}


def pictures(es):
    """[(offset of the picture start code, 'I'|'P'|'B', temporal reference)] in coded order"""
    out, q = [], es.find(PIC)
    while q >= 0:
        out.append((q, '?IPB????'[(es[q + 5] >> 3) & 7], es[q + 4] << 2 | es[q + 5] >> 6))
        q = es.find(PIC, q + 4)
    return out


def gop_starts(es):
    """offsets where a GOP's data starts (its sequence header when one comes right before the GOP header)"""
    out, q = [], es.find(GOP)
    while q >= 0:
        s = es.rfind(SEQ, max(0, q - 200), q)
        out.append(s if s >= 0 else q)
        q = es.find(GOP, q + 4)
    return out


def seq_info(es):
    i = es.find(SEQ)
    h = es[i + 4:i + 12]
    info = {'width': h[0] << 4 | h[1] >> 4, 'height': (h[1] & 15) << 8 | h[2], 'aspect': h[3] >> 4, 'rate': h[3] & 15,
            'bitrate': (h[4] << 10 | h[5] << 2 | h[6] >> 6) * 400, 'vbv': (h[6] & 0x1F) << 5 | h[7] >> 3}
    pics, starts = pictures(es), gop_starts(es)
    info['fps'] = RATES.get(info['rate'], Fraction(30))
    counts = [sum(1 for p in pics if a <= p[0] < b) for a, b in zip(starts, starts[1:] + [len(es)])]
    info['gop'] = max(set(counts), key=counts.count) if counts else 15     # the most common GOP length
    runs, run = [], 0
    for _, t, _ in pics:
        run = run + 1 if t == 'B' else (runs.append(run) or 0)
    info['bframes'] = max(runs + [run]) if pics else 2
    return info


def _ts(prefix, v):
    return bytes([prefix << 4 | ((v >> 30) & 7) << 1 | 1, (v >> 22) & 0xFF, ((v >> 15) & 0x7F) << 1 | 1,
                  (v >> 7) & 0xFF, (v & 0x7F) << 1 | 1])


def _get_ts(b):
    return ((b[0] >> 1) & 7) << 30 | b[1] << 22 | (b[2] >> 1) << 15 | b[3] << 7 | b[4] >> 1


def first_dts(d):
    for p, _, _ in video_slots(d):
        fl = d[p + 7]
        if fl & 0xC0 == 0xC0:
            return _get_ts(d[p + 14:p + 19])
        if fl & 0x80:
            return _get_ts(d[p + 9:p + 14])
    raise ValueError('no video timestamp')


def remux(d, es):
    """the movie with its video packets refilled from es (zero-padded at the end); timestamps follow the pictures"""
    slots = video_slots(d)
    cap = sum(n for _, _, n in slots)
    if len(es) > cap:
        raise ValueError(f"video stream {len(es)} bytes is over the movie's {cap}")
    tick = Fraction(90000) / seq_info(video_es(d))['fps']
    pics = pictures(es)
    dts0 = first_dts(d)
    stamps = {}                                 # picture offset -> (pts, dts or None)
    for i, (off, typ, _) in enumerate(pics):
        dts = dts0 + round(tick * i)
        if typ == 'B':
            stamps[off] = (dts, None)
        else:
            nb = 0
            while i + 1 + nb < len(pics) and pics[i + 1 + nb][1] == 'B':
                nb += 1
            stamps[off] = (dts0 + round(tick * (i + nb + 1)), dts)
    offs = [p[0] for p in pics]
    out = bytearray(d)
    es = es + bytes(cap - len(es))
    pos = k = 0
    for p, o, n in slots:
        out[o:o + n] = es[pos:pos + n]
        while k < len(offs) and offs[k] < pos:
            k += 1
        hl = d[p + 8]
        ext = d[p + 7] & 1                      # PES extension (P-STD buffer) follows the timestamps: keep it
        room = hl - (3 if ext else 0)
        body, flags = b'', 0
        if k < len(offs) and offs[k] < pos + n:
            pts, dts = stamps[offs[k]]
            if dts is not None and room >= 10:
                body, flags = _ts(3, pts) + _ts(1, dts), 0xC0
            elif room >= 5:
                body, flags = _ts(2, pts), 0x80
        if ext:
            old = 10 if d[p + 7] & 0xC0 == 0xC0 else 5 if d[p + 7] & 0x80 else 0
            body += d[p + 9 + old:p + 9 + old + 3]
        out[p + 7] = flags | ext
        out[p + 9:p + 9 + hl] = body + b'\xff' * (hl - len(body))
        pos += n
    return bytes(out)


def decode(path):
    """every picture of the movie as an RGB numpy array (frames, height, width, 3)"""
    import av
    import numpy as np
    with av.open(path) as c:
        return np.stack([f.to_ndarray(format='rgb24') for f in c.decode(c.streams.video[0])])


def _encode_q(frames, q, info):
    import av
    cc = av.CodecContext.create('mpeg2video', 'w')
    cc.width, cc.height = info['width'], info['height']
    cc.pix_fmt = 'yuv420p'
    cc.framerate = info['fps']
    cc.time_base = 1 / info['fps']
    cc.gop_size = info['gop']
    cc.max_b_frames = info['bframes']
    cc.sample_aspect_ratio = Fraction(1, 1)
    cc.bit_rate = 15000000                      # never the limit: qmin = qmax fixes the quantiser
    cc.options = {'bf': str(info['bframes']), 'b_strategy': '0', 'sc_threshold': '1000000000', 'dc': '8',
                  'mbd': 'rd', 'trellis': '1', 'cmp': '2', 'subcmp': '2', 'qmin': str(q), 'qmax': str(q),
                  'intra_vlc': '1', 'non_linear_quant': '1',
                  'flags': '+cgop'}             # closed GOPs: a GOP of one quantiser can follow one of another
    out = []
    for i, f in enumerate(frames):
        vf = av.VideoFrame.from_ndarray(f, format='rgb24').reformat(format='yuv420p')
        vf.pts = i
        vf.pict_type = 0
        out += [bytes(p) for p in cc.encode(vf)]
    out += [bytes(p) for p in cc.encode(None)]
    return _seq_fields(b''.join(out), info)


def _seq_fields(es, info):
    """every sequence header gets the old stream's aspect, frame rate, bit rate and VBV size fields"""
    es = bytearray(es)
    br = info['bitrate'] // 400
    q = es.find(SEQ)
    while q >= 0:
        es[q + 7] = info['aspect'] << 4 | info['rate']
        es[q + 8] = br >> 10
        es[q + 9] = (br >> 2) & 0xFF
        es[q + 10] = (br & 3) << 6 | 0x20 | info['vbv'] >> 5
        es[q + 11] = (info['vbv'] & 0x1F) << 3 | es[q + 11] & 7
        q = es.find(SEQ, q + 12)
    return bytes(es)


def _wants(es, old_es):
    """[(new GOP start, old offset of the picture that GOP starts with)]: where the old stream had reached"""
    old = [p[0] for p in pictures(old_es)]
    new = [p[0] for p in pictures(es)]
    out = []
    for g in gop_starts(es):
        n = sum(1 for o in new if o < g)        # coded pictures before this GOP
        out.append((g, 0 if n == 0 else old[n] if n < len(old) else None))
    return out


def _align(es, old_es):
    """(padded stream, worst lead): zero bytes before each GOP so it starts no earlier than the old stream's picture
    of the same number did; lead = how far a GOP starts past that point"""
    out, prev, worst = bytearray(), 0, 0
    cap = len(old_es) - 4                       # room for the sequence end code
    for g, want in _wants(es, old_es):
        out += es[prev:g]
        if want is not None:
            want = min(want, cap - (len(es) - g))   # the rest must still fit: start earlier than the old one if need be
            worst = max(worst, len(out) - want)
            if len(out) < want:
                out += bytes(want - len(out))
        prev = g
    out += es[prev:]
    if SEQ_END not in out[-8:]:
        out += SEQ_END
    return bytes(out), worst


def _chunks(es):
    """[(offset, size)] of the GOPs of a stream (the sequence end code left off the last)"""
    starts = gop_starts(es)
    end = len(es) - 4 if es.endswith(SEQ_END) else len(es)
    return [(a, b - a) for a, b in zip(starts, starts[1:] + [end])]


def choose(sizes, wants, cap, lead):
    """per GOP, an index into its sizes (finest first) so that no GOP starts more than `lead` bytes after the old
    stream's picture of the same number (wants) and all ends by `cap`; None when a GOP needs a level not in `sizes`.
    A GOP that starts before its want is padded up to it, so a busy stretch only costs the GOPs that feed it:
    the finest GOP of the stretch before the first late one goes down a level, until nothing is late."""
    n = len(wants)
    lv = [0] * n
    while True:
        rest = [0] * (n + 1)                        # bytes from GOP k to the end at the current levels
        for k in range(n - 1, -1, -1):
            rest[k] = rest[k + 1] + sizes[k][lv[k]]
        pos, on_time, padded, bad = 0, 0, 0, None
        for k in range(n):
            pad = min(wants[k], cap - rest[k])      # as _align: start before the old picture if the rest needs it
            if pos <= wants[k]:
                on_time = k                         # not late here: nothing before k feeds a later lateness
            if pos <= pad:
                pos, padded = pad, k
            elif pos - wants[k] > lead:
                bad = k
                break
            pos += sizes[k][lv[k]]
        if bad is None and pos <= cap:
            return lv
        stretch = range(max(padded, on_time), n) if bad is None else range(on_time, bad)
        k = min(stretch, key=lambda j: (lv[j], -sizes[j][lv[j]]))
        lv[k] += 1
        if lv[k] >= len(sizes[k]):
            return None


def encode(frames, old_es, lead=48 * 1024, log=None):
    """frames -> (MPEG-2 video that fits the old stream, quantisers used as text). Each GOP takes the finest
    quantiser of LADDER with which no GOP runs more than `lead` bytes ahead of the old stream's pictures."""
    import tempfile
    info = seq_info(old_es)
    if frames.shape[1:3] != (info['height'], info['width']):
        raise ValueError(f"frames are {frames.shape[2]}x{frames.shape[1]}, the movie {info['width']}x{info['height']}")
    cap = len(old_es) - 4
    old = [p[0] for p in pictures(old_es)]
    with tempfile.TemporaryDirectory() as tmp:
        table, wants = [], None                     # per level: [(offset, size)] of its GOPs in tmp/<level>.es
        for i, q in enumerate(LADDER):
            es = _encode_q(frames, q, info)
            with open(os.path.join(tmp, f'{i}.es'), 'wb') as f:
                f.write(es)
            ch = _chunks(es)
            if wants is None:
                new = [p[0] for p in pictures(es)]
                counts = [sum(1 for o in new if o < a) for a, _ in ch]
                wants = [0 if c == 0 else old[c] if c < len(old) else cap for c in counts]
            elif len(ch) != len(table[0]):
                raise ValueError('the encoder changed its GOP layout between quantisers')
            table.append(ch)
            del es
            lv = choose([[t[k][1] for t in table] for k in range(len(wants))], wants, cap, lead)
            if log:
                log(f'  q {q}: {sum(s for _, s in ch)} bytes; ' + ('fits' if lv else 'some GOPs need coarser'))
            if lv:
                break
        else:
            raise ValueError('no quantiser fits the old video stream')
        out = bytearray()
        files = [open(os.path.join(tmp, f'{i}.es'), 'rb') for i in range(len(table))]
        try:
            for k, l in enumerate(lv):
                off, size = table[l][k]
                files[l].seek(off)
                out += files[l].read(size)
        finally:
            for f in files:
                f.close()
    out, worst = _align(bytes(out) + SEQ_END, old_es)
    if len(out) > len(old_es) or worst > lead:
        raise ValueError(f'the chosen GOPs do not fit ({len(out)} of {len(old_es)} bytes, lead {worst})')
    used = sorted(set(lv))
    share = ', '.join(f'q{LADDER[l]} x{lv.count(l)}' for l in used)
    return out, f'{LADDER[used[0]]}-{LADDER[used[-1]]} by GOP ({share})'


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', choices=['info', 'frames', 'build', 'reencode'])
    ap.add_argument('movie')
    ap.add_argument('args', nargs='*')
    ap.add_argument('--every', type=int, default=1, help='frames: write every Nth picture')
    a = ap.parse_args(argv)
    d = open(a.movie, 'rb').read()
    es = video_es(d)
    if a.cmd == 'info':
        pics = pictures(es)
        info = seq_info(es)
        print({k: (str(v) if isinstance(v, Fraction) else v) for k, v in info.items()})
        print('video bytes', len(es), 'pictures', len(pics), ''.join(p[1] for p in pics[:48]))
        print('GOPs', len(gop_starts(es)), 'first DTS', first_dts(d), 'ends with seq_end:', SEQ_END in es[-64:],
              'tail zeros', len(es) - len(es.rstrip(b'\x00')))
        print('audio', audio_header(d))
        return 0
    if a.cmd == 'frames':
        from PIL import Image
        os.makedirs(a.args[0], exist_ok=True)
        frames = decode(a.movie)
        for i in range(0, len(frames), a.every):
            Image.fromarray(frames[i]).save(os.path.join(a.args[0], f'f{i:05d}.png'))
        print(f'{len(frames)} pictures, wrote every {a.every} to {a.args[0]}')
        return 0
    if a.cmd == 'build':
        import numpy as np
        from PIL import Image
        src, dest = a.args
        names = sorted(n for n in os.listdir(src) if n.startswith('f') and n.endswith('.png'))
        n = len(pictures(es))
        if len(names) != n:
            raise SystemExit(f'{src} has {len(names)} f*.png, the movie {n} pictures')
        frames = np.stack([np.asarray(Image.open(os.path.join(src, x)).convert('RGB')) for x in names])
    else:
        dest, = a.args
        frames = decode(a.movie)
    new, q = encode(frames, es, log=print)
    out = remux(d, new)
    open(dest, 'wb').write(out)
    print('quantiser', q, 'pictures', len(pictures(new)), 'written', dest, len(out), 'bytes (same size:',
          len(out) == len(d), ')')
    return 0


if __name__ == '__main__':
    sys.exit(main())
