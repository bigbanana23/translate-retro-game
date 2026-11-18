"""ARM/Thumb (GBA, NDS) and MIPS (PS1, PS2) disassembly and cross-references, via capstone (pip install capstone).

    python -X utf8 disasm.py dis  FILE ADDR|FUNC [COUNT] [--arch thumb|arm|mips|r5900] [--base HEX]
    python -X utf8 disasm.py xref FILE TARGET|FUNC     [--arch ...] [--base HEX]
    python -X utf8 disasm.py at   ELF ADDR..                       which function holds each address
    python -X utf8 disasm.py hookcheck ELF WRITES [--writer REGEX]
    python -X utf8 disasm.py --selftest

ELFs with a .symtab (elfsym.py; CodeWarrior builds keep it): ADDR/TARGET may be a function name, `dis FUNC` with no
COUNT shows the whole function, function starts print as labels and every xref hit is tagged `func+off`.
hookcheck: WRITES is the build's romdiff write log for this ELF (file offsets, romdiff.py --writes). It fails (exit 1)
when an original branch or jump target, or a function symbol, lands strictly inside a span a write of more than 4
bytes overwrites: the game would still jump into the middle of the hook. --writer limits it to writers whose name
matches (e.g. the .asm file's name).

FILE is a code image: a .gba ROM (base 08000000, Thumb by default), a PS-X EXE (base and MIPS from its header),
a MIPS ELF (PS2 SLPS_123.45 / SLUS_..., IRX: loaded at its segments' addresses, r5900 by default), or a raw binary
with --base = the address of file offset 0 (NDS arm9.bin: 02000000; PS1 overlay: its RAM address).
r5900 is capstone's MIPS64 plus the PS2-only words it can't decode: lq/sq (128-bit) and MMI (opcode 0x1C) ops.
ADDR/TARGET are hex addresses; a value below --base and below the file size is taken as a file offset, so an
overlay (base 021F0760) can still xref calls into arm9 (0204C718).
dis annotates ARM/Thumb literal-pool loads with the loaded word.
xref finds what points at TARGET. ARM/Thumb: literal-pool words (TARGET or TARGET|1) and BL/BLX calls.
MIPS: pointer words, jal, and lui + addiu/ori/load/store pairs that build TARGET (within 16 instructions). A string
you move may have several such references: fix every one.
Named disasm.py, not dis.py: a dis.py next to your scripts shadows the standard library module.
"""
import argparse
import bisect
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import elfsym  # noqa: E402

try:
    import capstone
except ImportError:
    sys.exit("disasm.py needs capstone: pip install capstone")

MODES = {"arm": (capstone.CS_ARCH_ARM, capstone.CS_MODE_ARM),
         "thumb": (capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB),
         "mips": (capstone.CS_ARCH_MIPS, capstone.CS_MODE_MIPS32 + capstone.CS_MODE_LITTLE_ENDIAN),
         "r5900": (capstone.CS_ARCH_MIPS, capstone.CS_MODE_MIPS64 + capstone.CS_MODE_LITTLE_ENDIAN)}
REGS = ("zero at v0 v1 a0 a1 a2 a3 t0 t1 t2 t3 t4 t5 t6 t7 s0 s1 s2 s3 s4 s5 s6 s7 t8 t9 k0 k1 gp sp fp ra").split()


def elf_image(data):
    """Lay a MIPS ELF's PT_LOAD segments out at their addresses: (flat image, address of its first byte).
    Bytes between segments and .bss stay zero, so file offsets in the output are offsets into this image."""
    phoff, = struct.unpack_from("<I", data, 0x1C)
    phentsize, phnum = struct.unpack_from("<HH", data, 0x2A)
    segs = []
    for i in range(phnum):
        ptype, off, vaddr, _, filesz, memsz = struct.unpack_from("<6I", data, phoff + i * phentsize)
        if ptype == 1 and memsz:
            segs.append((vaddr, data[off:off + filesz], memsz))
    lo = min(v for v, _, _ in segs)
    img = bytearray(max(v + m for v, _, m in segs) - lo)
    for v, b, _ in segs:
        img[v - lo:v - lo + len(b)] = b
    return bytes(img), lo


def r5900_word(w):
    """Text for the R5900 words capstone's MIPS64 misreads (lq, sq as MSA) or skips (MMI), else None."""
    op, rs, rt = w >> 26, w >> 21 & 31, w >> 16 & 31
    if op in (0x1E, 0x1F):
        imm = w & 0xFFFF
        return ("lq" if op == 0x1E else "sq"), "$%s, %s($%s)" % (REGS[rt], hex(imm - (imm & 0x8000) * 2), REGS[rs])
    if op == 0x1C:
        return "mmi", "0x%02x/0x%02x $%s, $%s, $%s" % (w & 63, w >> 6 & 31, REGS[w >> 11 & 31], REGS[rs], REGS[rt])
    return None


def load(path, base=None, arch=None):
    data = open(path, "rb").read()
    if data[:8] == b"PS-X EXE":
        return data, base if base is not None else struct.unpack_from("<I", data, 0x18)[0] - 0x800, arch or "mips"
    if data[:4] == b"\x7fELF" and struct.unpack_from("<H", data, 0x12)[0] == 8:  # EM_MIPS
        img, lo = elf_image(data)
        return img, lo if base is None else base, arch or "r5900"
    if path.lower().endswith(".gba"):
        return data, 0x08000000 if base is None else base, arch or "thumb"
    return data, base or 0, arch or "arm"


def as_addr(value, base, data):
    return value + base if value < base and value < len(data) else value


def dis(data, base, arch, addr, count):
    md = capstone.Cs(*MODES[arch])
    md.skipdata = True  # keep going through data words
    off = as_addr(addr, base, data) - base
    width = 2 if arch == "thumb" else 4
    out = []
    if arch == "r5900":  # word by word: capstone stops or misreads at lq/sq/MMI
        for o in range(off, min(off + count * 4, len(data) - 3), 4):
            w = struct.unpack_from("<I", data, o)[0]
            ins = r5900_word(w) or next(((i.mnemonic, i.op_str) for i in md.disasm(data[o:o + 4], base + o)),
                                        (".word", "0x%08x" % w))
            out.append("%08X %06X  %-8s %s" % (base + o, o, *ins))
        return out
    for ins in md.disasm(data[off:off + count * width * 2], base + off):
        note = ""
        m = re.search(r"\[pc(?:, #(-?0x[0-9a-f]+|-?\d+))?\]", ins.op_str)
        if arch != "mips" and ins.mnemonic.startswith("ldr") and m:
            pc = (ins.address + 4) & ~3 if arch == "thumb" else ins.address + 8
            lit = pc + int(m[1] or "0", 0) - base
            if 0 <= lit <= len(data) - 4:
                note = "  ; =%08X" % struct.unpack_from("<I", data, lit)[0]
        out.append("%08X %06X  %-8s %-30s%s" % (ins.address, ins.address - base, ins.mnemonic, ins.op_str, note))
        if len(out) >= count:
            break
    return out


def xref_arm(data, base, target):
    hits = []
    for i in range(0, len(data) - 3, 2):
        w = struct.unpack_from("<I", data, i)[0]
        pc = base + i
        if i % 4 == 0:
            if w in (target, target | 1):
                hits.append(("ptr", i))
            if (w >> 25 & 7) == 5 and (w >> 28 == 0xF or w & 0x01000000):  # BL (any condition) / BLX imm
                off = (w & 0xFFFFFF) - ((w & 0x800000) << 1)
                dest = pc + 8 + off * 4 + ((w >> 23 & 2) if w >> 28 == 0xF else 0)
                if dest == target:
                    hits.append(("bl", i))
        hi, lo = w & 0xFFFF, w >> 16
        if hi >> 11 == 0x1E and lo >> 11 in (0x1F, 0x1D):  # Thumb BL / BLX pair
            off = (hi & 0x7FF) << 12 | (lo & 0x7FF) << 1
            off -= (off & 0x400000) << 1
            dest = pc + 4 + off
            if lo >> 11 == 0x1D:
                dest &= ~3
            if dest == target & ~1:
                hits.append(("thumb bl", i))
    return hits


# addiu, lb lh lw lbu lhu, sb sh sw; R5900 (none exist on PS1): daddiu, lq sq, lwu, ld sd, lwc1 swc1
LOADSTORE = (0x09, 0x20, 0x21, 0x23, 0x24, 0x25, 0x28, 0x29, 0x2B, 0x19, 0x1E, 0x1F, 0x27, 0x37, 0x3F, 0x31, 0x39)


def xref_mips(data, base, target):
    hits = []
    hi_add, hi_or, lo = (target + 0x8000) >> 16 & 0xFFFF, target >> 16, target & 0xFFFF
    jal = 0x0C000000 | (target >> 2 & 0x3FFFFFF)
    for o in range(0, len(data) - 3, 4):
        w = struct.unpack_from("<I", data, o)[0]
        if w == target:
            hits.append(("ptr", o))
        elif w == jal:
            hits.append(("jal", o))
        elif w >> 26 == 0x0F and w & 0xFFFF in (hi_add, hi_or):  # lui rt, hi
            rt = w >> 16 & 31
            for k in range(1, 17):
                if o + 4 * k + 4 > len(data):
                    break
                w2 = struct.unpack_from("<I", data, o + 4 * k)[0]
                op = w2 >> 26
                want = hi_or if op == 0x0D else hi_add  # ori does not sign-extend
                if w2 >> 21 & 31 == rt and w2 & 0xFFFF == lo and w & 0xFFFF == want and (op in LOADSTORE or op == 0x0D):
                    hits.append(("lui pair (lo at %06X)" % (o + 4 * k), o))
                    break
    return hits


def branch_targets(d):
    """(pc, target) of every branch and jump (j, jal, b*, bc0/1/2*) in a MIPS ELF's code: inside its FUNC symbols when
    it has them (CodeWarrior puts data in the same executable segment, and data words decode as branches), else its
    executable segments."""
    segs = elfsym.segments(d)
    ranges = [(v, v + sz) for v, sz, k, _ in elfsym.symbols(d) if k == 2 and sz] or \
        [(v, v + filesz) for v, _, filesz, _, flags in segs if flags & 1]  # PF_X
    out = []
    for lo, hi in sorted(set(ranges)):
        for pc in range(lo & ~3, hi - 3, 4):
            o = elfsym.va2off(d, pc, segs)
            if o is None:
                break
            w, = struct.unpack_from("<I", d, o)
            op, rs, rt = w >> 26, w >> 21 & 31, w >> 16 & 31
            if op in (2, 3):
                out.append((pc, (pc + 4) & 0xF0000000 | (w & 0x3FFFFFF) << 2))
            elif op in (4, 5, 6, 7, 20, 21, 22, 23) or op == 1 and rt in (0, 1, 2, 3, 16, 17, 18, 19) \
                    or op in (16, 17, 18) and rs == 8:
                out.append((pc, pc + 4 + (((w & 0xFFFF) ^ 0x8000) - 0x8000) * 4))
    return out


def hookcheck(d, writes, writer=None):
    """[(what, target, span writer)] of original branch targets and function symbols strictly inside a write."""
    segs = elfsym.segments(d)
    spans = []
    for o, old, _, by in writes:
        va = elfsym.off2va(d, o, segs)
        if va is not None and len(old) > 4 and (not writer or re.search(writer, by)):
            spans.append((va, va + len(old), by))
    spans.sort()
    starts = [a for a, _, _ in spans]

    def inside(t):
        i = bisect.bisect_right(starts, t) - 1
        return spans[i] if i >= 0 and spans[i][0] < t < spans[i][1] else None
    hits = [(f"branch at {pc:08X}", t, s[2]) for pc, t in branch_targets(d) for s in [inside(t)] if s]
    hits += [(f"function {n}", v, s[2]) for v, _, k, n in elfsym.symbols(d) if k == 2 for s in [inside(v)] if s]
    return hits, len(spans)


def resolve(arg, base, data, funcs):
    """ADDR as hex, or a function name -> (address, function size or None)."""
    if funcs and arg in funcs.by_name:
        return funcs.by_name[arg]
    try:
        return as_addr(int(arg, 16), base, data), None
    except ValueError:
        sys.exit(f"{arg}: not a hex address" + ("" if funcs else " (and the file has no .symtab for names)"))


def selftest():
    base = 0x80010000
    code = struct.pack("<IIII", 0x3C048002, 0x24848000 | 0, 0x0C000000 | (0x80020000 >> 2 & 0x3FFFFFF), 0x80018000)
    # lui a0,0x8002 ; addiu a0,a0,-0x8000 -> 0x80018000
    hits = xref_mips(code, base, 0x80018000)
    assert ("lui pair (lo at 000004)", 0) in hits and ("ptr", 12) in hits, hits
    assert xref_mips(code, base, 0x80020000) == [("jal", 8)]
    thumb = bytes.fromhex("0148 7047 0000 0000 4523 0108")  # ldr r0,[pc,#4] ; bx lr ; pad ; .word 0x08012345
    lines = dis(thumb, 0x08000000, "thumb", 0x08000000, 2)
    assert lines[0].endswith("; =08012345"), lines
    assert ("ptr", 8) in xref_arm(thumb, 0x08000000, 0x08012344)  # Thumb pointer = target | 1
    bl = bytes.fromhex("00F0 02F8")  # bl +4 -> 0x08000008
    assert xref_arm(bl + bytes(8), 0x08000000, 0x08000008) == [("thumb bl", 0)]
    ov, arm9_fn = 0x021F0760, 0x0204C718  # NDS overlay calling down into arm9: target below base, not an offset
    blw = struct.pack("<I", 0xEB000000 | ((arm9_fn - ov - 8) >> 2 & 0xFFFFFF)) + bytes(8)
    assert xref_arm(blw, ov, as_addr(arm9_fn, ov, blw)) == [("bl", 0)]
    assert as_addr(0x4, ov, blw) == ov + 0x4
    # PS2 ELF, one PT_LOAD at 0x00100000: lui a0,0x10 ; ld v0,0x40(a0) ; lq t0,-0x10(sp) ; paddw (MMI) ; jr ra
    code = struct.pack("<5I", 0x3C040010, 0xDC820040, 0x7BA8FFF0, 0x7085100C | 0 << 6, 0x03E00008)
    ph = struct.pack("<8I", 1, 0x80, 0x00100000, 0x00100000, len(code), len(code) + 0x40, 5, 0x10)
    elf = (b"\x7fELF\x01\x01\x01" + bytes(9) + struct.pack("<HHIIIIIHHHHHH", 2, 8, 1, 0x00100000, 0x34, 0, 0, 0x34, 0x20, 1,
                                                          0, 0, 0) + ph).ljust(0x80, b"\0") + code
    import os, tempfile
    with tempfile.TemporaryDirectory() as t:
        open(os.path.join(t, "SLPS_000.00"), "wb").write(elf)
        img, b, arch = load(os.path.join(t, "SLPS_000.00"))
    assert (b, arch, len(img)) == (0x00100000, "r5900", len(code) + 0x40), (hex(b), arch, len(img))
    lines = dis(img, b, arch, b, 5)
    assert "ld" in lines[1] and "0x40($a0)" in lines[1] and "lq" in lines[2] and "-0x10($sp)" in lines[2], lines
    assert "mmi" in lines[3] and "jr" in lines[4], lines
    assert ("lui pair (lo at 000004)", 0) in xref_mips(img, b, 0x00100040)  # ld through a lui pair
    # hookcheck: a beq at 0x100000 -> 0x100008; a 12-byte write over 0x100004..0x100010 contains it, a 4-byte one
    # at 0x100008 doesn't count, a write starting at the target is fine
    code = struct.pack("<4I", 0x10000001, 0, 0, 0x03E00008)
    ph = struct.pack("<8I", 1, 0x80, 0x00100000, 0x00100000, len(code), len(code), 5, 0x10)
    elf = (elf[:0x34] + ph).ljust(0x80, b"\0") + code
    assert branch_targets(elf) == [(0x100000, 0x100008)], branch_targets(elf)
    assert [h[1] for h in hookcheck(elf, [(0x84, bytes(12), bytes(12), "vwf.asm")])[0]] == [0x100008]
    assert hookcheck(elf, [(0x88, bytes(4), bytes(4), "w")])[0] == []
    assert hookcheck(elf, [(0x88, bytes(8), bytes(8), "w")])[0] == []
    assert hookcheck(elf, [(0x84, bytes(12), bytes(12), "vwf.asm")], writer="other")[0] == []
    print("selftest ok")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["dis", "xref", "at", "hookcheck"])
    ap.add_argument("file")
    ap.add_argument("args", nargs="+", help="dis: ADDR|FUNC [COUNT]; xref: TARGET|FUNC; at: ADDR..; hookcheck: WRITES")
    ap.add_argument("--arch", choices=MODES)
    ap.add_argument("--base", type=lambda s: int(s, 16))
    ap.add_argument("--writer", help="hookcheck: only writes whose writer name matches this regex")
    a = ap.parse_args()
    raw = open(a.file, "rb").read()
    funcs = elfsym.Funcs(raw) if raw[:4] == b"\x7fELF" and elfsym.sections(raw) else None
    if a.cmd == "hookcheck":
        import romdiff
        hits, n = hookcheck(raw, romdiff.load_writes(a.args[0]), a.writer)
        for what, t, by in hits[:50]:
            print(f"{what} -> {t:08X} {funcs.name(t) if funcs else ''} inside {by}")
        print(f"{len(hits)} targets inside {n} hook spans")
        sys.exit(1 if hits else 0)
    data, base, arch = load(a.file, a.base, a.arch)
    tag = (lambda addr: "  " + funcs.name(addr)) if funcs else (lambda addr: "")
    if a.cmd == "at":
        for x in a.args:
            addr = as_addr(int(x, 16), base, data)
            print(f"{addr:08X}{tag(addr) or '  (no .symtab)'}")
        return
    addr, size = resolve(a.args[0], base, data, funcs)
    if a.cmd == "dis":
        count = int(a.args[1]) if len(a.args) > 1 else size // 4 if size else 40
        for line in dis(data, base, arch, addr, count):
            here = int(line[:8], 16)
            if funcs and here in funcs.at:
                print(f"{funcs.at[here]}:")
            print(line)
        return
    hits = xref_mips(data, base, addr) if arch in ("mips", "r5900") else xref_arm(data, base, addr)
    for kind, off in hits:
        print("%-28s file %06X  addr %08X%s" % (kind, off, base + off, tag(base + off)))
    print(f"{len(hits)} references to {addr:08X}{tag(addr)}")


if __name__ == "__main__":
    main()
