"""ELF symbols, relocations and the strings they reach (PS2 boot ELFs, IRX, any 32-bit little-endian MIPS ELF).

    python -X utf8 elfsym.py syms ELF [--grep REGEX] [--funcs]   .symtab as `addr size type name`
    python -X utf8 elfsym.py sections ELF                        section headers
    python -X utf8 elfsym.py at ELF ADDR..                       which function holds each address (hex)
    python -X utf8 elfsym.py strings ELF [--refs] [--ascii] [--halfwidth]   strings that a relocation points at
    python -X utf8 elfsym.py --selftest

Check for `.symtab` before any reverse engineering. CodeWarrior and some GCC builds keep the full symbol table and
the REL sections (`.relmain`, `.rel.text`...) that list every absolute address the linker wrote. With both:
  - functions are named (disasm.py tags every address with `func+off` and takes a function name for ADDR);
  - string literals are OBJECT symbols (`@123` on CodeWarrior) and each pointer to them is a relocation:
    R_MIPS_32 data words, and R_MIPS_HI16/LO16 pairs in code (a LO16 closes every HI16 since the previous LO16).
    `strings` lists each such target whose bytes decode as Shift-JIS text, with its room (bytes to the next non-zero
    byte, the NUL included: what an in-place replacement may use) and every reference site. List, don't guess.
    A table of fixed-width rows reached through one base pointer (name-entry grids) lists only its first row.
Without relocations, fall back to jp_left.py --sjis and disasm.py xref.
"""
import argparse
import bisect
import re
import struct
import sys
from collections import defaultdict

SHT_SYMTAB, SHT_REL = 2, 9
R_MIPS_32, R_MIPS_HI16, R_MIPS_LO16 = 2, 5, 6
KINDS = {0: "NOTYPE", 1: "OBJECT", 2: "FUNC", 3: "SECTION", 4: "FILE"}


def sections(d):
    """[{name, type, addr, off, size, link, info, entsize}] (empty when the ELF has no section headers)."""
    shoff, = struct.unpack_from("<I", d, 0x20)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", d, 0x2E)
    if not shoff or not shnum or shoff + shnum * shentsize > len(d):
        return []
    raw = [struct.unpack_from("<10I", d, shoff + i * shentsize) for i in range(shnum)]
    names = raw[shstrndx][4] if shstrndx < shnum else None

    def nm(o):
        return d[names + o:d.index(b"\0", names + o)].decode("latin-1") if names is not None else ""
    return [dict(name=nm(s[0]), type=s[1], flags=s[2], addr=s[3], off=s[4], size=s[5], link=s[6], info=s[7],
                 entsize=s[9]) for s in raw]


def segments(d):
    """[(vaddr, file offset, filesz, memsz, flags)] of the PT_LOAD segments."""
    phoff, = struct.unpack_from("<I", d, 0x1C)
    phentsize, phnum = struct.unpack_from("<HH", d, 0x2A)
    out = []
    for i in range(phnum):
        ptype, off, vaddr, _, filesz, memsz, flags = struct.unpack_from("<7I", d, phoff + i * phentsize)
        if ptype == 1:
            out.append((vaddr, off, filesz, memsz, flags))
    return out


def va2off(d, va, segs=None):
    """File offset of virtual address VA, or None when no segment holds it in the file."""
    for v, off, filesz, _, _ in segs or segments(d):
        if v <= va < v + filesz:
            return va - v + off
    return None


def off2va(d, off, segs=None):
    for v, o, filesz, _, _ in segs or segments(d):
        if o <= off < o + filesz:
            return off - o + v
    return None


def symbols(d):
    """(value, size, kind, name) of every named .symtab entry; kind 1 OBJECT, 2 FUNC."""
    secs = sections(d)
    for s in secs:
        if s["type"] != SHT_SYMTAB:
            continue
        strtab = secs[s["link"]]["off"]
        for o in range(s["off"], s["off"] + s["size"], 16):
            name, value, size, info, _, _ = struct.unpack_from("<IIIBBH", d, o)
            n = d[strtab + name:d.index(b"\0", strtab + name)].decode("latin-1")
            if n:
                yield value, size, info & 0xF, n


class Funcs:
    """The FUNC symbols, for naming addresses: name(addr) -> "Func+0x1c"."""
    def __init__(self, d):
        fs = sorted({(v, sz, n) for v, sz, t, n in symbols(d) if t == 2 and v})
        self.starts, self.fs = [f[0] for f in fs], fs
        self.by_name = {n: (v, sz) for v, sz, n in fs}
        self.at = {v: n for v, _, n in fs}

    def __bool__(self):
        return bool(self.fs)

    def name(self, addr):
        i = bisect.bisect_right(self.starts, addr) - 1
        if i < 0:
            return "?"
        v, sz, n = self.fs[i]
        return f"{n}+{addr - v:#x}" if addr < v + max(sz, 4) else f"? (after {n})"


def relocations(d):
    """(site vaddr, type) of every SHT_REL entry, section by section in file order."""
    for s in sections(d):
        if s["type"] == SHT_REL:
            for i in range(s["size"] // 8):
                site, info = struct.unpack_from("<II", d, s["off"] + 8 * i)
                yield site, info & 0xFF


def pointers(d):
    """{target vaddr: [(kind, site vaddr)]} from the relocations: kind "w" (a 32-bit data word) or "hl" (the lui of
    a lui + addiu/load pair). The build must update every site when it moves a string."""
    segs = segments(d)
    out, his = defaultdict(list), []
    for site, t in relocations(d):
        o = va2off(d, site, segs)
        if o is None:
            continue
        w, = struct.unpack_from("<I", d, o)
        if t == R_MIPS_32:
            out[w].append(("w", site))
        elif t == R_MIPS_HI16:
            his.append((site, w))
        elif t == R_MIPS_LO16:
            lo = (w & 0xFFFF) - ((w & 0x8000) << 1)
            for hsite, hw in his:
                out[((hw & 0xFFFF) << 16) + lo & 0xFFFFFFFF].append(("hl", hsite))
            his = []
    return out


def text_at(d, o, ascii_ok=False, halfwidth=False, segs=None):
    """The string at file offset O as text when its bytes up to NUL are printable Shift-JIS (at least one 2-byte
    character unless ascii_ok), else None. Half-width kana (single bytes A1-DF) count only with halfwidth: pointer
    and float words decode as them."""
    end = d.find(b"\0", o)
    b = d[o:end if end >= 0 else len(d)]
    if not b:
        return None
    try:
        s = b.decode("cp932")
    except UnicodeDecodeError:
        return None
    if any(ord(c) < 0x20 and c not in "\n\t" or 0x7F <= ord(c) <= 0x9F or 0xE000 <= ord(c) <= 0xF8FF for c in s) \
            or not (ascii_ok or any(ord(c) > 0x7F for c in s)):  # private use: 0xF040+ (user area), FF FF data
        return None
    if not halfwidth and any(0xFF61 <= ord(c) <= 0xFF9F for c in s):
        return None
    if len(b) == 3 and o + 4 <= len(d):  # a little-endian pointer: 3 bytes then its zero top byte
        w, = struct.unpack_from("<I", d, o)
        if any(v <= w < v + m for v, _, _, m, _ in segs or segments(d)):
            return None
    return s


def strings(d, ascii_ok=False, ptrs=None, halfwidth=False):
    """[(vaddr, text, room, symbol name or "", [(kind, site)])] for every relocation target holding text."""
    ptrs = pointers(d) if ptrs is None else ptrs
    segs = segments(d)
    names = {v: n for v, _, t, n in symbols(d) if t in (0, 1)}
    # Code addresses whose bytes happen to decode: inside a FUNC symbol, or (no symbols) an executable section.
    # CodeWarrior links code and data into one executable section ("main"), so the functions decide when named.
    code = [(v, v + sz) for v, sz, t, _ in symbols(d) if t == 2 and sz] or \
        [(s["addr"], s["addr"] + s["size"]) for s in sections(d) if s["flags"] & 4 and s["addr"]]  # SHF_EXECINSTR
    starts, code = [a for a, _ in sorted(code)], sorted(code)
    out = []
    for va in sorted(ptrs):
        i = bisect.bisect_right(starts, va) - 1
        if i >= 0 and va < code[i][1]:
            continue
        o = va2off(d, va, segs)
        s = None if o is None else text_at(d, o, ascii_ok, halfwidth, segs)
        if s is None:
            continue
        seg_end = next(off + filesz for v, off, filesz, _, _ in segs if off <= o < off + filesz)
        end = d.index(b"\0", o)
        while end < seg_end and d[end] == 0:
            end += 1
        out.append((va, s, end - o, names.get(va, ""), ptrs[va]))
    return out


def selftest():
    # A one-segment ELF at 0x100000 (file 0x80): code lui/addiu -> "テスト", a data word -> it, .symtab names it @1,
    # .rel has HI16, LO16 and 32 entries for those sites.
    base, s_va = 0x100000, 0x100010
    code = struct.pack("<4I", 0x3C040010, 0x24840010, s_va, 0) + "テスト".encode("cp932") + bytes(10)
    strtab, shstr = b"\0@1\0Main\0", b"\0.text\0.symtab\0.strtab\0.rel\0.shstrtab\0"
    sym = bytes(16) + struct.pack("<IIIBBH", 1, s_va, 7, 1, 0, 1) + struct.pack("<IIIBBH", 4, base, 16, 2, 0, 1)
    rel = struct.pack("<6I", base, R_MIPS_HI16, base + 4, R_MIPS_LO16, base + 8, R_MIPS_32)
    body = bytearray(0x80) + code
    offs = {}
    for k, blob in (("sym", sym), ("str", strtab), ("rel", rel), ("shs", shstr)):
        offs[k] = len(body)
        body += blob
    shoff = len(body)
    sh = [bytes(40),
          struct.pack("<10I", 1, 1, 6, base, 0x80, 16, 0, 0, 4, 0),  # .text: the four words only
          struct.pack("<10I", 7, SHT_SYMTAB, 0, 0, offs["sym"], len(sym), 3, 1, 4, 16),
          struct.pack("<10I", 15, 3, 0, 0, offs["str"], len(strtab), 0, 0, 1, 0),
          struct.pack("<10I", 23, SHT_REL, 0, 0, offs["rel"], len(rel), 2, 1, 4, 8),
          struct.pack("<10I", 28, 3, 0, 0, offs["shs"], len(shstr), 0, 0, 1, 0)]
    body += b"".join(sh)
    hdr = b"\x7fELF\x01\x01\x01" + bytes(9) + struct.pack("<HHIIIIIHHHHHH", 2, 8, 1, base, 0x34, shoff, 0, 0x34, 0x20,
                                                          1, 40, len(sh), 5)
    ph = struct.pack("<8I", 1, 0x80, base, base, len(code), len(code), 7, 0x10)
    body[:len(hdr) + len(ph)] = hdr + ph
    d = bytes(body)
    assert [s["name"] for s in sections(d)][1:] == [".text", ".symtab", ".strtab", ".rel", ".shstrtab"]
    f = Funcs(d)
    assert f.name(0x100008) == "Main+0x8" and f.name(0x100014) == "? (after Main)", f.name(0x100014)
    p = pointers(d)
    assert sorted(p[s_va]) == [("hl", base), ("w", base + 8)], p
    (va, s, room, name, refs), = strings(d)
    assert (va, s, room, name, len(refs)) == (s_va, "テスト", 16, "@1", 2), (va, s, room, name)
    assert va2off(d, s_va) == 0x90 and off2va(d, 0x90) == s_va
    print("selftest ok")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["syms", "sections", "at", "strings"])
    ap.add_argument("elf")
    ap.add_argument("addr", nargs="*", type=lambda s: int(s, 16))
    ap.add_argument("--grep", help="syms: names matching this regex")
    ap.add_argument("--funcs", action="store_true", help="syms: functions only")
    ap.add_argument("--refs", action="store_true", help="strings: print every reference site")
    ap.add_argument("--ascii", action="store_true", help="strings: include pure-ASCII strings")
    ap.add_argument("--halfwidth", action="store_true", help="strings: accept half-width kana")
    a = ap.parse_args()
    d = open(a.elf, "rb").read()
    if a.cmd == "sections":
        for s in sections(d):
            print(f"{s['name']:20s} type {s['type']:2d} addr {s['addr']:#010x} off {s['off']:#08x} size {s['size']:#x}")
    elif a.cmd == "syms":
        pat = re.compile(a.grep, re.I) if a.grep else None
        rows = sorted(symbols(d))
        if not rows:
            sys.exit("no .symtab (stripped ELF): name functions from their callers instead")
        for v, sz, t, n in rows:
            if (not a.funcs or t == 2) and (not pat or pat.search(n)):
                print(f"{v:#010x} {sz:#7x} {KINDS.get(t, t):6s} {n}")
    elif a.cmd == "at":
        f = Funcs(d)
        for x in a.addr:
            print(f"{x:#010x} {f.name(x)}")
    else:
        rows = strings(d, a.ascii, halfwidth=a.halfwidth)
        if not any(True for _ in relocations(d)):
            sys.exit("no REL sections: use jp_left.py --sjis and disasm.py xref instead")
        for va, s, room, name, refs in rows:
            sites = " ".join(f"{k}:{x:#x}" for k, x in refs) if a.refs else f"{len(refs)} refs"
            print(f"{va:#010x} {name:12s} room {room:4d} {sites:10s} {s!r}"[:400])
        print(f"{len(rows)} strings")


if __name__ == "__main__":
    main()
