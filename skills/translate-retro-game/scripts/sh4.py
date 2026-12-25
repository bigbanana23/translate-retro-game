"""SH-4 (Dreamcast) disassembly and xrefs for a raw 1ST_READ.BIN or a Windows CE PE (.EXE/.DLL). Needs capstone 5+.

    python -X utf8 sh4.py info  FILE                sections, imports (PE)
    python -X utf8 sh4.py dis   FILE ADDR [N]       N instructions; pool constants, strings and imports named
    python -X utf8 sh4.py func  FILE ADDR           the function holding ADDR (PE: from .pdata; raw: up to rts, a guess)
    python -X utf8 sh4.py refs  FILE VALUE [VALUE..]  literal words equal to VALUE and the instructions that load them
    python -X utf8 sh4.py imp   FILE NAME|ORDINAL   import slot and the functions that use it (PE)
    python sh4.py --selftest
    --base 0x8C010000   load address of a raw binary (default; a PE brings its own)

Addresses are hex. For a raw binary refs also tries the other RAM mirrors (0x0C.., 0x8C.., 0xAC..): games mix them, and a
search for one form alone misses pointers. The disassembler prints pool words as data only when an instruction above them
in the same listing loads them; start at a function start to avoid reading a pool as code."""
import argparse, bisect, os, struct, sys, tempfile

# COREDLL exports by ordinal, for CE imports without names (public export list; confirm each by how it is called)
COREDLL = {168: 'CreateFileW', 170: 'ReadFile', 171: 'WriteFile', 173: 'SetFilePointer', 196: 'MultiByteToWideChar',
           197: 'WideCharToMultiByte', 496: 'Sleep', 516: 'GetLastError', 541: 'OutputDebugStringW', 553: 'CloseHandle',
           895: 'CreateFontIndirectW', 896: 'ExtTextOutW', 897: 'GetTextExtentExPointW', 921: 'SelectObject',
           1063: 'strcat', 1066: 'strcpy', 1068: 'strlen'}
MIRRORS = (0x0C000000, 0x8C000000, 0xAC000000)


def _u32(d, o):
    return struct.unpack_from('<I', d, o)[0]


class Exe:
    """A mapped image: .img (bytes from .base), .imp {slot VA: 'DLL!name'}, .funcs [(start, end)], .sections"""

    def __init__(self, path, base=0x8C010000):
        import capstone
        d = open(path, 'rb').read()
        self.base, self.img, self.imp, self.funcs, self.sections = base, d, {}, [], []
        self.pe = d[:2] == b'MZ'
        if self.pe:
            self._load_pe(d)
        self.md = capstone.Cs(capstone.CS_ARCH_SH, capstone.CS_MODE_SH4 | capstone.CS_MODE_SHFPU)

    def _load_pe(self, d):
        pe = _u32(d, 0x3C)
        machine, nsec = struct.unpack_from('<HH', d, pe + 4)
        if machine not in (0x1A2, 0x1A6):
            sys.exit('PE machine %#x is not SH-3/SH-4' % machine)
        opt = pe + 24
        self.base = _u32(d, opt + 28)
        sec = opt + struct.unpack_from('<H', d, pe + 20)[0]
        img = bytearray(_u32(d, opt + 56))
        for i in range(nsec):
            o = sec + 40 * i
            name = d[o:o + 8].rstrip(b'\0').decode('latin-1')
            vs, va, rs, raw = struct.unpack_from('<4I', d, o + 8)
            img[va:va + min(vs or rs, rs)] = d[raw:raw + min(vs or rs, rs)]
            self.sections.append((name, self.base + va, vs, raw, rs, _u32(d, o + 36)))
        self.img = bytes(img)
        dirs = [struct.unpack_from('<II', d, opt + 96 + 8 * i) for i in range(16)]
        o = dirs[1][0]
        while o and _u32(img, o + 12):
            dll = self._cstr(_u32(img, o + 12)).split('.')[0]
            names, slots = _u32(img, o) or _u32(img, o + 16), _u32(img, o + 16)
            k = 0
            while _u32(img, names + 4 * k):
                v = _u32(img, names + 4 * k)
                if v >> 31:
                    n = '#%d' % (v & 0xFFFF)
                    if dll.upper() == 'COREDLL':
                        n = COREDLL.get(v & 0xFFFF, '') + n
                else:
                    n = self._cstr(v + 2)
                self.imp[self.base + slots + 4 * k] = dll + '!' + n
                k += 1
            o += 20
        for o in range(dirs[3][0], dirs[3][0] + dirs[3][1] - 7, 8):     # CE .pdata: start, prolog:8 length:22 flags:2
            a, w = struct.unpack_from('<II', img, o)
            if a:
                self.funcs.append((a, a + (w >> 8 & 0x3FFFFF) * 2))
        self.funcs.sort()

    def _cstr(self, o):
        return self.img[o:self.img.index(b'\0', o)].decode('latin-1')

    def u16(self, va):
        o = va - self.base
        return struct.unpack_from('<H', self.img, o)[0] if 0 <= o <= len(self.img) - 2 else None

    def u32(self, va):
        o = va - self.base
        return _u32(self.img, o) if 0 <= o <= len(self.img) - 4 else None

    def func(self, va):
        """(start, end) of the function holding va"""
        if self.funcs:
            i = bisect.bisect_right(self.funcs, (va, 1 << 40)) - 1
            if i >= 0 and self.funcs[i][0] <= va < self.funcs[i][1]:
                return self.funcs[i]
            return (0, 0)
        a = va
        while a > self.base and self.u16(a - 4) != 0x000B:      # after the previous rts + delay slot
            a -= 2
        e = va
        while e < self.base + len(self.img) - 4 and self.u16(e) != 0x000B:
            e += 2
        return a, e + 4

    def name(self, v):
        if v is None:
            return ''
        if v in self.imp:
            return self.imp[v]
        o = v - self.base
        if not self.pe and v >> 24 in (0x0C, 0xAC):
            o = (v & 0xFFFFFF | 0x8C000000) - self.base
        if 0 < o < len(self.img):
            s = self.img[o:o + 60].split(b'\0')[0]
            if len(s) > 3:
                try:
                    t = s.decode('cp932')
                    return repr(t) if t.isprintable() else ''
                except UnicodeDecodeError:
                    pass
        return ''

    def ins(self, va):
        """text of one instruction, with literals and branch targets resolved"""
        w = self.u16(va)
        i = next(self.md.disasm(struct.pack('<H', w), va), None)
        t = '%s %s' % (i.mnemonic, i.op_str) if i else '.word %04x' % w
        if w >> 12 == 0xD:
            a = (va & ~3) + 4 + (w & 255) * 4
            v = self.u32(a)
            t = 'mov.l @(%x),r%d   ; =%s %s' % (a, w >> 8 & 15, '?' if v is None else '%08x' % v, self.name(v))
        elif w >> 12 == 9:
            a = va + 4 + (w & 255) * 2
            v = self.u16(a)
            t = 'mov.w @(%x),r%d   ; =%s' % (a, w >> 8 & 15, '?' if v is None else '%04x' % v)
        return w, t

    def dis(self, va, end):
        out, pool = [], set()
        while va < end and self.u16(va) is not None:
            if va in pool:
                v = self.u32(va)
                out.append('%08x        .long %08x %s' % (va, v, self.name(v)))
                va += 4
                continue
            w, t = self.ins(va)
            if w >> 12 == 0xD:
                pool.add((va & ~3) + 4 + (w & 255) * 4)
            out.append('%08x  %04x  %s' % (va, w, t))
            va += 2
        return out

    def refs(self, value):
        """[(literal address, [addresses of the mov.l that load it])]"""
        values = {value}
        if not self.pe and value >> 24 in (0x0C, 0x8C, 0xAC):
            values = {m | value & 0xFFFFFF for m in MIRRORS}
        out = []
        for v in sorted(values):
            pat, o = struct.pack('<I', v), -1
            while (o := self.img.find(pat, o + 1)) >= 0:
                lit = self.base + o
                if lit % 4 == 0:
                    ld = [a for a in range(max(self.base, lit - 1024), lit, 2)
                          if self.u16(a) >> 12 == 0xD and (a & ~3) + 4 + (self.u16(a) & 255) * 4 == lit]
                    out.append((lit, ld))
        return out


def selftest():
    code = bytes.fromhex('224f01d00b400900' '264f0b0009000900')      # sts.l; mov.l @(8),r0; jsr; nop / lds.l; rts; nop
    lit = struct.pack('<II', 0x0C010018, 0) + b'HELLO\0\0\0'
    code = code[:2] + struct.pack('<H', 0xD003) + code[4:] + lit
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, 't.bin')
        with open(p, 'wb') as f:
            f.write(code)
        x = Exe(p)
        assert x.func(0x8C010004) == (0x8C010000, 0x8C01000E), x.func(0x8C010004)
        assert x.refs(0x8C010018) == [(0x8C010010, [0x8C010002])], x.refs(0x8C010018)
        assert "'HELLO'" in x.ins(0x8C010002)[1] and 'jsr' in x.ins(0x8C010004)[1]
    print('sh4 selftest ok')


def main():
    if sys.argv[1:] == ['--selftest']:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', choices=['info', 'dis', 'func', 'refs', 'imp'])
    ap.add_argument('file')
    ap.add_argument('args', nargs='*')
    ap.add_argument('--base', type=lambda v: int(v, 16), default=0x8C010000)
    a = ap.parse_args()
    x = Exe(a.file, a.base)
    if a.cmd != 'info' and not a.args:
        ap.error('%s needs an argument' % a.cmd)
    if a.cmd == 'info':
        print('%s, base %08x, %d bytes mapped, %d functions in .pdata' % ('PE' if x.pe else 'raw', x.base, len(x.img), len(x.funcs)))
        for n, va, vs, raw, rs, fl in x.sections:
            print('%-8s VA %08x size %6x  file %6x size %6x  flags %08x' % (n, va, vs, raw, rs, fl))
        dlls = {}
        for n in x.imp.values():
            dlls.setdefault(n.split('!')[0], []).append(n)
        for n, l in dlls.items():
            print('%-16s %d imports' % (n, len(l)))
    elif a.cmd == 'dis':
        s = int(a.args[0], 16)
        print('\n'.join(x.dis(s, s + 2 * int(a.args[1] if len(a.args) > 1 else 60))))
    elif a.cmd == 'func':
        for v in a.args:
            s, e = x.func(int(v, 16))
            print('--- func %x..%x' % (s, e))
            print('\n'.join(x.dis(s, e)))
    elif a.cmd == 'refs':
        for v in a.args:
            v = int(v, 16)
            print('%x %s' % (v, x.name(v)))
            for lit, ld in x.refs(v):
                print('  %08x ' % lit + (' '.join('loaded at %x (func %x)' % (i, x.func(i)[0]) for i in ld) or 'data (no load found)'))
    elif a.cmd == 'imp':
        for v in a.args:
            for slot, n in x.imp.items():
                short = n.split('!')[1].lower()
                if v.lower() in (short, *short.split('#')):
                    print('%x %s' % (slot, n), ' '.join('%x(func %x)' % (i, x.func(i)[0]) for _, ld in x.refs(slot) for i in ld))


if __name__ == '__main__':
    main()
