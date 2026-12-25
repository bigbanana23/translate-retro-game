"""Dreamcast GD-ROM images (.gdi): list and extract the ISO9660 data track, swap or add files, rebuild with EDC/ECC.

    python gdrom.py info    DISC.gdi              tracks and the IP.BIN fields (boot file, product, Windows CE flag)
    python gdrom.py list    DISC.gdi              LBA, size, name of every file
    python gdrom.py x       DISC.gdi OUTDIR [NAME..]
    python gdrom.py ip      DISC.gdi OUT.BIN      the 16 boot sectors
    python gdrom.py verify  DISC.gdi [--n 300]    identity: regenerates N sectors' EDC/ECC and compares with the dump
    python gdrom.py build   DISC.gdi OUTDIR --put NAME=FILE.. [--gap] [--name out.gdi]
    python gdrom.py --selftest

DISC may also be the raw data track itself (track03.bin). Only raw 2352-byte Mode 1 tracks starting at LBA 45000, with
every file inside that one track (discs with CD audio split the data over track03 and the last track: not supported).
A file that still fits its sectors is rewritten in place; a bigger or new one goes after the last sector, or with --gap
into the zeroed sectors between the directories and the first file, so the track keeps its length. New names need an
existing directory with room in its sectors. Only touched sectors are regenerated. The input is never written.

Library: GDTrack(path) -> .files {name: (lba, size)}, .read(name), .read_sectors(lba, n);
build_track(orig, out, {name: bytes}, gap=False)."""
import argparse, os, shlex, shutil, struct, sys, tempfile

TRACK_LBA = 45000
RAW = 2352
MAX_LBA = 549150            # end of a GD-ROM's high-density area


def tracks(gdi):
    """[(number, lba, type, sector size, path)] from a .gdi"""
    out = []
    for line in open(gdi, encoding='utf-8', errors='replace').read().splitlines()[1:]:
        f = shlex.split(line)
        if len(f) >= 5:
            out.append((int(f[0]), int(f[1]), int(f[2]), int(f[3]), os.path.join(os.path.dirname(gdi), f[4])))
    return out


def data_track(path):
    """the track03 file of a .gdi (or the path itself when it is a track)"""
    if not path.lower().endswith('.gdi'):
        return path
    hits = [t for t in tracks(path) if t[1] == TRACK_LBA]
    if not hits or hits[0][3] != RAW:
        sys.exit('%s: no raw 2352-byte track at LBA %d' % (path, TRACK_LBA))
    return hits[0][4]


class GDTrack:
    def __init__(self, path, base_lba=TRACK_LBA):
        self.path = path
        self.base = base_lba
        self.f = open(path, 'rb')
        self.nsect = os.path.getsize(path) // RAW
        pvd = self.read_sectors(base_lba + 16, 1)
        if pvd[1:6] != b'CD001':
            raise ValueError('%s: no ISO9660 volume at sector 16 (not a raw Mode 1 data track?)' % path)
        self.pvd = pvd
        root = pvd[156:156 + 34]
        self.files = {}
        self.dirs = {}
        self._walk(struct.unpack_from('<I', root, 2)[0], struct.unpack_from('<I', root, 10)[0], '')

    def read_sectors(self, lba, n):
        out = bytearray()
        for i in range(n):
            self.f.seek((lba - self.base + i) * RAW + 16)
            out += self.f.read(2048)
        return bytes(out)

    def _walk(self, lba, size, prefix):
        self.dirs[prefix or '/'] = (lba, size)
        data = self.read_sectors(lba, (size + 2047) // 2048)
        pos = 0
        while pos < len(data):
            ln = data[pos]
            if ln == 0:
                pos = (pos // 2048 + 1) * 2048
                continue
            rec = data[pos:pos + ln]
            elba = struct.unpack_from('<I', rec, 2)[0]
            esize = struct.unpack_from('<I', rec, 10)[0]
            flags = rec[25]
            nl = rec[32]
            name = rec[33:33 + nl]
            if name not in (b'\x00', b'\x01'):
                n = name.decode('ascii').split(';')[0]
                full = prefix + '/' + n if prefix else n
                if flags & 2:
                    self._walk(elba, esize, full)
                else:
                    self.files[full] = (elba, esize)
            pos += ln

    def read(self, name):
        lba, size = self.files[name]
        return self.read_sectors(lba, (size + 2047) // 2048)[:size]


# ---------------- EDC / ECC (Mode 1) ----------------
_edc = []
for i in range(256):
    e = i
    for _ in range(8):
        e = (e >> 1) ^ (0xD8018001 if e & 1 else 0)
    _edc.append(e)
_ecc_f = [0] * 256
_ecc_b = [0] * 256
for i in range(256):
    j = (i << 1) ^ (0x11D if i & 0x80 else 0)
    _ecc_f[i] = j
    _ecc_b[i ^ j] = i


def _edc_calc(data):
    e = 0
    for b in data:
        e = (e >> 8) ^ _edc[(e ^ b) & 0xFF]
    return e


def _ecc_pq(sec, major_count, minor_count, major_mult, minor_inc, dest):
    size = major_count * minor_count
    for major in range(major_count):
        index = (major >> 1) * major_mult + (major & 1)
        a = b = 0
        for minor in range(minor_count):
            t = sec[0xC + index]
            index += minor_inc
            if index >= size:
                index -= size
            a ^= t
            b ^= t
            a = _ecc_f[a]
        a = _ecc_b[_ecc_f[a] ^ b]
        sec[dest + major] = a
        sec[dest + major + major_count] = a ^ b


def lba_to_msf(lba):
    lba += 150
    m, r = divmod(lba, 75 * 60)
    s, f = divmod(r, 75)
    bcd = lambda v: ((v // 10) << 4) | (v % 10)
    return bytes([bcd(m), bcd(s), bcd(f)])


def make_sector(lba, data2048):
    sec = bytearray(RAW)
    sec[0:12] = b'\x00' + b'\xff' * 10 + b'\x00'
    sec[12:15] = lba_to_msf(lba)
    sec[15] = 1
    sec[16:16 + 2048] = data2048
    struct.pack_into('<I', sec, 0x810, _edc_calc(sec[0:0x810]))
    _ecc_pq(sec, 86, 24, 2, 86, 0x81C)
    _ecc_pq(sec, 52, 43, 86, 88, 0x8C8)
    return bytes(sec)


def _dir_records(data):
    """Split a directory extent into its records (bytes), in disc order."""
    recs, pos = [], 0
    while pos < len(data):
        ln = data[pos]
        if ln == 0:
            pos = (pos // 2048 + 1) * 2048
            continue
        recs.append(bytes(data[pos:pos + ln]))
        pos += ln
    return recs


def _file_record(template, name, lba, size):
    """A file record shaped like `template` (same date / volume fields) for NAME;1."""
    nm = name.encode('ascii') + b';1'
    ln = 33 + len(nm) + (1 - len(nm) % 2)
    r = bytearray(ln)
    r[0] = ln
    struct.pack_into('<I', r, 2, lba)
    struct.pack_into('>I', r, 6, lba)
    struct.pack_into('<I', r, 10, size)
    struct.pack_into('>I', r, 14, size)
    r[18:25] = template[18:25]          # recording date
    r[25] = 0                           # flags: plain file
    r[28:32] = template[28:32]          # volume sequence number
    r[32] = len(nm)
    r[33:33 + len(nm)] = nm
    return bytes(r)


def _layout_dir(recs, nsec, dname):
    """Lay records into nsec sectors (none may straddle a sector boundary)."""
    out = bytearray(nsec * 2048)
    pos = 0
    for r in recs:
        if pos % 2048 + len(r) > 2048:
            pos = (pos // 2048 + 1) * 2048
        if pos + len(r) > len(out):
            raise ValueError('directory %s is full: new files need it to grow (not supported)' % dname)
        out[pos:pos + len(r)] = r
        pos += len(r)
    return out


def build_track(orig_path, out_path, replacements, base_lba=TRACK_LBA, verbose=True, gap=False):
    """Write a new track03 with files replaced. A file that fits its old sector run is
    rewritten in place; a bigger one is appended after the last sector and its directory
    record (and PVD volume size) updated. A name not on the disc is a new file: appended,
    and a record inserted (sorted) into its existing parent directory, which must have room.
    gap=True puts bigger and new files in the zeroed sectors before the first file instead.
    Only touched sectors are regenerated."""
    t = GDTrack(orig_path, base_lba)
    if max(l + (s + 2047) // 2048 for l, s in t.files.values()) > base_lba + t.nsect:
        raise ValueError('files lie outside this track (multi-track data): not supported')
    if os.path.abspath(orig_path) == os.path.abspath(out_path):
        raise ValueError('output path is the input track')
    if os.path.exists(out_path):
        os.remove(out_path)             # never write through a hard link to the original
    shutil.copyfile(orig_path, out_path)
    end_lba = base_lba + t.nsect
    gap_lba = max(l + (s + 2047) // 2048 for l, s in t.dirs.values())
    gap_end = min([l for l, s in t.files.values() if s and l >= gap_lba] or [gap_lba])

    def place(n):
        nonlocal end_lba, gap_lba
        if gap:
            if gap_lba + n > gap_end or any(t.read_sectors(gap_lba, n)):
                raise ValueError('no zeroed gap of %d sectors at LBA %d (first file: %d)' % (n, gap_lba, gap_end))
            gap_lba += n
            return gap_lba - n
        end_lba += n
        return end_lba - n
    dir_patches = {}  # name -> (newlba, newsize)
    new_files = {}    # parent dir ('/' or 'DPETC') -> [(name, lba, size)]
    sector_writes = {}
    used = sorted((l, l + (s + 2047) // 2048) for l, s in t.files.values())
    # match names case-insensitively (the disc is upper case)
    upper = {k.upper(): k for k in t.files}
    for name, data in replacements.items():
        name = upper.get(name.upper(), name)
        if name not in t.files:
            parent, _, base = name.upper().rpartition('/')
            parent = parent or '/'
            if parent not in t.dirs:
                raise ValueError('new file %s: no directory %s on the disc' % (name, parent))
            new_n = (len(data) + 2047) // 2048
            nl = place(new_n)
            pad = data + b'\x00' * (new_n * 2048 - len(data))
            for i in range(new_n):
                sector_writes[nl + i] = pad[i * 2048:(i + 1) * 2048]
            new_files.setdefault(parent, []).append((base, nl, len(data)))
            if verbose:
                print(f'  {name}: new file at {nl} ({len(data)})')
            continue
        lba, size = t.files[name]
        old_n = (size + 2047) // 2048
        new_n = (len(data) + 2047) // 2048
        # sectors free after this file (up to the next file or the track end)
        nxt = min([a for a, b in used if a >= lba + old_n] + [base_lba + t.nsect])
        if new_n <= old_n or lba + new_n <= nxt:
            nl = lba
        else:
            nl = place(new_n)
            if verbose:
                print(f'  {name}: relocated {lba}->{nl} ({size}->{len(data)})')
        pad = data + b'\x00' * (new_n * 2048 - len(data))
        for i in range(new_n):
            sector_writes[nl + i] = pad[i * 2048:(i + 1) * 2048]
        if nl != lba or len(data) != size:
            dir_patches[name] = (nl, len(data))
    # patch directory records
    for dname, (dlba, dsize) in t.dirs.items():
        nsec = (dsize + 2047) // 2048
        data = bytearray(t.read_sectors(dlba, nsec))
        changed = False
        pos = 0
        prefix = '' if dname == '/' else dname
        while pos < len(data):
            ln = data[pos]
            if ln == 0:
                pos = (pos // 2048 + 1) * 2048
                continue
            nl_ = data[pos + 32]
            nm = data[pos + 33:pos + 33 + nl_]
            if nm not in (b'\x00', b'\x01') and not data[pos + 25] & 2:
                n = nm.decode('ascii').split(';')[0]
                full = prefix + '/' + n if prefix else n
                if full in dir_patches:
                    a, s = dir_patches[full]
                    struct.pack_into('<I', data, pos + 2, a)
                    struct.pack_into('>I', data, pos + 6, a)
                    struct.pack_into('<I', data, pos + 10, s)
                    struct.pack_into('>I', data, pos + 14, s)
                    changed = True
            pos += ln
        if dname in new_files:
            recs = _dir_records(data)
            have = {r[33:33 + r[32]].split(b';')[0].upper() for r in recs[2:]}
            tmpl = next((r for r in recs[2:] if not r[25] & 2), recs[0])
            for base, a, s in new_files[dname]:
                if base.encode('ascii') in have:
                    raise ValueError('new file %s/%s already exists' % (dname, base))
                recs.append(_file_record(tmpl, base, a, s))
            # '.' and '..' stay first; the rest sorted by name (ISO 9660 order)
            recs = recs[:2] + sorted(recs[2:], key=lambda r: r[33:33 + r[32]].split(b';')[0])
            data = _layout_dir(recs, nsec, dname)
            changed = True
        if changed:
            for i in range(nsec):
                sector_writes[dlba + i] = bytes(data[i * 2048:(i + 1) * 2048])
    total = end_lba - base_lba
    if total > t.nsect:
        pvd = bytearray(t.pvd)
        struct.pack_into('<I', pvd, 80, end_lba)
        struct.pack_into('>I', pvd, 84, end_lba)
        sector_writes[base_lba + 16] = bytes(pvd)
        if end_lba > MAX_LBA and verbose:
            print("  warning: track ends at LBA %d, past a GD-ROM's last sector (%d); --gap avoids it" % (end_lba, MAX_LBA))
    t.f.close()
    with open(out_path, 'r+b') as f:
        for lba in sorted(sector_writes):
            f.seek((lba - base_lba) * RAW)
            f.write(make_sector(lba, sector_writes[lba]))
    return dir_patches


def verify(path, n):
    """regenerate n sectors (spread evenly) from their 2048 data bytes; -> list of LBAs that differ"""
    t = GDTrack(path)
    n = min(n, t.nsect)
    bad = []
    for k in range(n):
        i = k * t.nsect // n
        t.f.seek(i * RAW)
        raw = t.f.read(RAW)
        if make_sector(t.base + i, raw[16:16 + 2048]) != raw:
            bad.append(t.base + i)
    return bad


def _rec(name, lba, size, flags):
    r = bytearray(33 + len(name) + (1 - len(name) % 2))
    r[0], r[25], r[32] = len(r), flags, len(name)
    for o, v in ((2, lba), (10, size)):
        struct.pack_into('<I', r, o, v)
        struct.pack_into('>I', r, o + 4, v)
    r[33:33 + len(name)] = name
    return bytes(r)


def selftest():
    B, n = TRACK_LBA, 40
    sec = [bytes(2048)] * n
    root = _rec(b'\0', B + 18, 2048, 2)
    pvd = bytearray(2048)
    pvd[0:6] = b'\x01CD001'
    pvd[156:156 + 34] = root
    a, b = b'A' * 3000, b'B' * 100
    sec[16] = bytes(pvd)
    sec[18] = (root + _rec(b'\1', B + 18, 2048, 2) + _rec(b'A.BIN;1', B + 30, len(a), 0) +
               _rec(b'B.BIN;1', B + 32, len(b), 0)).ljust(2048, b'\0')
    sec[30], sec[31], sec[32] = a[:2048], a[2048:].ljust(2048, b'\0'), b.ljust(2048, b'\0')
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, 't.bin'), os.path.join(d, 'o.bin')
        with open(src, 'wb') as f:
            f.write(b''.join(make_sector(B + i, s) for i, s in enumerate(sec)))
        t = GDTrack(src)
        assert t.read('A.BIN') == a and t.read('B.BIN') == b
        t.f.close()
        build_track(src, out, {'A.BIN': a}, verbose=False)
        with open(src, 'rb') as f, open(out, 'rb') as g:
            assert f.read() == g.read(), 'identity'
        big, new = b'C' * 9000, b'new'
        for gap in (False, True):
            build_track(src, out, {'a.bin': big, 'AA.TXT': new}, verbose=False, gap=gap)
            t = GDTrack(out)
            assert (t.read('A.BIN'), t.read('B.BIN'), t.read('AA.TXT')) == (big, b, new)
            assert (t.nsect == n) == gap and list(t.files) == ['A.BIN', 'AA.TXT', 'B.BIN']
            t.f.close()
            assert not verify(out, 99)
    print('gdrom selftest ok')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', nargs='?', choices=['info', 'list', 'x', 'ip', 'verify', 'build'])
    ap.add_argument('disc', nargs='?')
    ap.add_argument('args', nargs='*')
    ap.add_argument('--put', action='append', default=[], metavar='NAME=FILE')
    ap.add_argument('--gap', action='store_true')
    ap.add_argument('--name', default='disc.gdi')
    ap.add_argument('--n', type=int, default=300)
    ap.add_argument('--selftest', action='store_true')
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if not a.cmd or not a.disc:
        ap.error('give a command and a disc')
    if a.cmd in ('x', 'ip', 'build') and not a.args:
        ap.error('%s needs an output path' % a.cmd)
    path = data_track(a.disc)
    t = GDTrack(path)
    if a.cmd == 'info':
        for tr in tracks(a.disc) if a.disc.lower().endswith('.gdi') else []:
            print('track %02d  LBA %6d  %s  %d  %s' % (tr[0], tr[1], 'data' if tr[2] == 4 else 'audio', tr[3], tr[4]))
        ip = t.read_sectors(TRACK_LBA, 1)
        f = lambda o, n: ip[o:o + n].decode('ascii', 'replace').strip()
        print('boot file ', f(0x60, 16))
        print('product   ', f(0x40, 10), f(0x4A, 6), f(0x50, 16))
        print('name      ', f(0x80, 128))
        print('areas     ', f(0x30, 8))
        per = f(0x38, 8)
        print('Windows CE', 'yes' if per and int(per, 16) & 1 else 'no', '(peripherals %s, bit 0)' % per)
        first = min(l for l, s in t.files.values() if s)
        print('%d files, %d sectors, first file at LBA %d' % (len(t.files), t.nsect, first))
    elif a.cmd == 'list':
        for n, (lba, size) in sorted(t.files.items(), key=lambda x: x[1][0]):
            print('%7d %10d  %s' % (lba, size, n))
    elif a.cmd == 'x':
        for n in a.args[1:] or t.files:
            p = os.path.join(a.args[0], n)
            os.makedirs(os.path.dirname(p) or '.', exist_ok=True)
            with open(p, 'wb') as f:
                f.write(t.read(n))
    elif a.cmd == 'ip':
        with open(a.args[0], 'wb') as f:
            f.write(t.read_sectors(TRACK_LBA, 16))
    elif a.cmd == 'verify':
        bad = verify(path, a.n)
        print('EDC/ECC: %d of %d sampled sectors differ %s' % (len(bad), min(a.n, t.nsect), bad[:8] or ''))
        sys.exit(1 if bad else 0)
    elif a.cmd == 'build':
        if not a.disc.lower().endswith('.gdi'):
            ap.error('build needs the .gdi')
        out = a.args[0]
        os.makedirs(out, exist_ok=True)
        put = {}
        for p in a.put:
            name, _, f = p.partition('=')
            with open(f, 'rb') as fh:
                put[name] = fh.read()
        trs, lines = tracks(a.disc), []
        for no, lba, typ, sz, p in trs:
            base = os.path.basename(p)
            dst = os.path.join(out, base)
            if p == path:
                build_track(p, dst, put, gap=a.gap)
            elif not os.path.exists(dst):
                shutil.copyfile(p, dst)
            lines.append('%d %d %d %d %s 0' % (no, lba, typ, sz, '"%s"' % base if ' ' in base else base))
        with open(os.path.join(out, a.name), 'w', newline='\n') as f:
            f.write('%d\n%s\n' % (len(trs), '\n'.join(lines)))
        print('wrote', os.path.join(out, a.name))


if __name__ == '__main__':
    main()
