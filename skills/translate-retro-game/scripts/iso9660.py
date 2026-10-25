"""ISO9660 (PSP UMD, PS2 DVD) list / extract / replace files in place.
usage: iso9660.py list ISO | iso9660.py x ISO OUTDIR | iso9660.py put ISO OUT /PSP_GAME/USRDIR/x.cpk=localfile [...]
Library: listing(f) -> [(path, lba, size, rec_pos)];  patch(iso_in, iso_out, {path: bytes})
         open_image(path): a read-only file object with 2048-byte sectors for an .iso, a raw 2352-byte .bin (PS1/PS2 CD)
         or a .cue (its first FILE), for listing() and reads; list and x take those too. put needs a 2048-byte .iso.
A replacement that fits the old sector count stays in place; a larger one is appended at the end of the image."""
import io, re, struct, sys, os, shutil

SYNC = b'\x00' + b'\xff' * 10 + b'\x00'

class RawImage(io.RawIOBase):
    """2048-byte user data of a raw 2352-byte image: Mode 1 data at +16, Mode 2 Form 1 at +24 (byte 15 says which)."""
    def __init__(self, path):
        self.f = open(path, 'rb'); self.pos = 0
        self.f.seek(16 * 2352); s = self.f.read(16)
        self.skip = 24 if s[15] == 2 else 16
    def readable(self): return True
    def seekable(self): return True
    def seek(self, pos, whence=0):
        self.pos = pos if whence == 0 else self.pos + pos; return self.pos
    def tell(self): return self.pos
    def read(self, n=-1):
        out = bytearray()
        while n:
            sec, off = divmod(self.pos, 2048)
            self.f.seek(sec * 2352 + self.skip + off); b = self.f.read(min(2048 - off, n) if n > 0 else 2048 - off)
            if not b: break
            out += b; self.pos += len(b); n -= len(b) if n > 0 else 0
        return bytes(out)
    def close(self): self.f.close(); super().close()

def cue_bin(path):
    """The image a .cue's first FILE line names (any other path is returned as is)."""
    if not path.lower().endswith('.cue'): return path
    m = re.search(r'FILE\s+"([^"]+)"', open(path, encoding='latin1').read())
    return os.path.join(os.path.dirname(path), m[1])

def open_image(path):
    path = cue_bin(path)
    with open(path, 'rb') as f:
        f.seek(16 * 2352); raw = os.path.getsize(path) % 2352 == 0 and f.read(12) == SYNC
    return RawImage(path) if raw else open(path, 'rb')

def read_dir(f, lba, size, path, out):
    f.seek(lba * 2048); data = f.read(size); i = 0
    while i < size:
        n = data[i]
        if n == 0: i = (i // 2048 + 1) * 2048; continue
        rec = data[i:i + n]; pos = lba * 2048 + i; i += n
        loc, ln = struct.unpack_from('<I', rec, 2)[0], struct.unpack_from('<I', rec, 10)[0]
        name = rec[33:33 + rec[32]]
        if name in (b'\x00', b'\x01'): continue
        p = path + '/' + name.decode('latin1').split(';')[0]
        if rec[25] & 2: read_dir(f, loc, ln, p, out)
        else: out.append((p, loc, ln, pos))

def listing(f):
    f.seek(16 * 2048); pvd = f.read(2048); root = pvd[156:190]
    out = []; read_dir(f, struct.unpack_from('<I', root, 2)[0], struct.unpack_from('<I', root, 10)[0], '', out); return out

def both(v): return struct.pack('<I', v) + struct.pack('>I', v)

def patch(iso_in, iso_out, repl):
    if os.path.abspath(iso_in) != os.path.abspath(iso_out): shutil.copyfile(iso_in, iso_out)
    with open(iso_out, 'r+b') as f:
        files = {p: (lba, ln, pos) for p, lba, ln, pos in listing(f)}
        f.seek(0, 2); end = f.tell(); assert end % 2048 == 0
        for p, data in repl.items():
            lba, ln, pos = files[p]
            if -(-len(data) // 2048) <= -(-ln // 2048): new_lba = lba
            else:
                new_lba = end // 2048; f.seek(end); f.write(b'\0' * (-(-len(data) // 2048) * 2048)); end += -(-len(data) // 2048) * 2048
            f.seek(new_lba * 2048); f.write(data)
            old_pad = -(-ln // 2048) * 2048
            if new_lba == lba and len(data) < old_pad:   # clear the tail so stale bytes do not linger
                f.write(b'\0' * (old_pad - len(data)))
            f.seek(pos + 2); f.write(both(new_lba)); f.seek(pos + 10); f.write(both(len(data)))
        f.seek(16 * 2048 + 80); f.write(both(end // 2048))     # volume space size

if __name__ == '__main__':
    cmd, iso = sys.argv[1], sys.argv[2]
    if cmd == 'list':
        with open_image(iso) as f:
            for p, lba, ln, _ in listing(f): print(f'{lba:8d} {ln:11d} {p}')
    elif cmd == 'x':
        with open_image(iso) as f:
            for p, lba, ln, _ in listing(f):
                d = sys.argv[3] + p; os.makedirs(os.path.dirname(d), exist_ok=True); f.seek(lba * 2048); open(d, 'wb').write(f.read(ln))
    elif cmd == 'put':
        patch(iso, sys.argv[3], {a.split('=')[0]: open(a.split('=', 1)[1], 'rb').read() for a in sys.argv[4:]})
