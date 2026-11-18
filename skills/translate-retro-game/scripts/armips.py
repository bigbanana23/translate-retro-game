"""armips helpers: a romdiff write log from an armips listing, and a range check of every literal immediate.

    python -X utf8 armips.py log LISTING ORIG NEW [--open N] [--min-gap 0] > writes.txt
    python -X utf8 armips.py lint ASM.. [--quiet]
    python -X utf8 armips.py --selftest

log: run armips with `-temp LISTING` (the listing it writes beside the output). Each `.org`/`.orga` block inside an
`.open "in","out",BASE` becomes one write `OFFSET ORIG_HEX NEW_HEX file.asm line N` (file offset = address - BASE),
the format romdiff.py --writes checks: every byte the asm changed is accounted for, and a hook assembled against
the wrong revision fails on its original bytes. A block ends where the next `.org`/`.close` starts. --open N picks
the Nth `.open` in the listing (default: every one; give ORIG/NEW for that file). `.create` blocks (new files, such
as a code segment you append yourself) are skipped: log those in the build that places them.

lint: armips (v0.11) assembles an out-of-range immediate without a word. `addiu t0, v1, -0x8740` came out as
+0x78C0 and `sltiu t0, v0, 0x8145` was sign-extended (Black/Matrix II: hero names drew half a heart, Japanese
spacing broke). This fails (exit 1) on any literal that doesn't fit: signed 16-bit for addiu/addi/daddiu/slti/sltiu
and load/store offsets, unsigned 16-bit for andi/ori/xori/lui. Use the original code's two-instruction forms
(lui + ori, or a compare against a register) for larger values. Symbolic operands (equ names) are not checked:
prefer literals or check the equ values by hand. Run it as a test of the repo.
"""
import argparse
import os
import re
import sys

SIGNED = {"addiu", "addi", "daddiu", "daddi", "slti", "sltiu", "tgei", "tlti", "teqi", "tnei"}
UNSIGNED = {"andi", "ori", "xori", "lui"}
MEM = {"lb", "lbu", "lh", "lhu", "lw", "lwu", "ld", "lq", "sb", "sh", "sw", "sd", "sq", "lwc1", "swc1", "ldl", "ldr",
       "lwl", "lwr", "sdl", "sdr", "swl", "swr", "cache", "pref"}
NUM = r"-?(?:0x[0-9a-fA-F]+|\d+)"
IMM = re.compile(rf"^\s*(?:[\w@.]+:\s*)?(\w+)\s+[^;]*,\s*({NUM})\s*(?:;.*)?$")
OFS = re.compile(rf"^\s*(?:[\w@.]+:\s*)?(\w+)\s+[^;]*,\s*({NUM})\s*\(\s*\w+\s*\)\s*(?:;.*)?$")
DIRECTIVE = re.compile(r"^([0-9A-F]{8}) \.(open|org|orga|close|create)\b\s*(.*?)\s*;\s*(.*) line (\d+)\s*$")


def lint_line(line):
    """'' if fine, else why the line's literal immediate doesn't fit."""
    line = line.split(";")[0].split("//")[0]
    for pat, sets in ((OFS, None), (IMM, None)):
        m = pat.match(line)
        if not m:
            continue
        op, v = m[1].lower(), int(m[2], 0)
        if pat is OFS and op in MEM or pat is IMM and op in SIGNED:
            return "" if -0x8000 <= v <= 0x7FFF else f"{op} immediate {m[2]} is outside -0x8000..0x7FFF"
        if pat is IMM and op in UNSIGNED:
            return "" if 0 <= v <= 0xFFFF else f"{op} immediate {m[2]} is outside 0..0xFFFF"
    return ""


def lint(paths):
    bad = []
    for p in paths:
        for n, line in enumerate(open(p, encoding="utf-8-sig"), 1):
            why = lint_line(line)
            if why:
                bad.append(f"{p}:{n}: {line.strip()}  <- {why}")
    return bad


def blocks(listing_text):
    """[(open index, base, start address, end address, "file.asm line N")] of every .org/.orga block inside an .open.
    Directive lines start with the address before them, so a block ends where the next directive starts."""
    out, cur, base, nopen = [], None, None, -1
    for line in listing_text.splitlines():
        m = DIRECTIVE.match(line.strip("\ufeff"))
        if not m:
            continue
        here, what, arg, src, n = int(m[1], 16), m[2], m[3], m[4], m[5]
        if cur is not None:
            out.append((*cur[:3], here, cur[3]))
            cur = None
        if what == "open":
            nopen += 1
            base = int(arg.rsplit(",", 1)[1], 0)
        elif what in ("close", "create"):
            base = None
        elif base is not None:
            v = int(arg.split(",")[0], 0)
            cur = (nopen, base, v + base if what == "orga" else v, f"{os.path.basename(src.strip())} line {n}")
    return [(i, b, a, z, by) for i, b, a, z, by in out if z > a]


def write_log(listing_text, orig, new, which=None):
    """romdiff write lines for the blocks of .open number WHICH (None: all)."""
    lines = []
    for i, base, a, z, by in blocks(listing_text):
        if which is None or i == which:
            o, e = a - base, z - base
            if e > len(new):
                sys.exit(f"{by}: block {a:#x}-{z:#x} lies past the end of NEW: wrong --open or BASE?")
            old = orig[o:e] + b"\xff" * max(0, e - max(o, len(orig)))  # romdiff: bytes past ORIG count as 0xFF
            lines.append(f"{o:X} {old.hex()} {new[o:e].hex()} {by}")
    return lines


def selftest():
    listing = "\n".join([
        "FFFFFFFF .ps2                    ; C:\\x\\vwf.asm line 1",
        "FFFFFFFF .create \"seg.bin\",0x00300000; C:\\x\\vwf.asm line 2",
        "00300000    nop                  ; C:\\x\\vwf.asm line 3",
        "00300004 .close                  ; C:\\x\\vwf.asm line 4",
        "FFFFFFFF .open \"in.elf\",\"out.elf\",0x000FFF80; C:\\x\\vwf.asm line 5",
        "000FFF80 .org 0x00100080         ; C:\\x\\vwf.asm line 6",
        "00100080    lui     a0,0x3A      ; C:\\x\\vwf.asm line 7",
        "00100084 .org 0x00100090         ; C:\\x\\vwf.asm line 8",
        "00100090    nop                  ; C:\\x\\vwf.asm line 9",
        "00100094    nop                  ; C:\\x\\vwf.asm line 10",
        "00100098 .close                  ; C:\\x\\vwf.asm line 11"])
    b = blocks(listing)
    assert [(a, z, by) for _, _, a, z, by in b] == [(0x100080, 0x100084, "vwf.asm line 6"),
                                                    (0x100090, 0x100098, "vwf.asm line 8")], b
    orig = bytes(0x200)
    new = bytearray(orig)
    new[0x100:0x104] = b"\x3a\x00\x04\x3c"
    assert write_log(listing, orig, bytes(new)) == ["100 00000000 3a00043c vwf.asm line 6",
                                                    "110 0000000000000000 0000000000000000 vwf.asm line 8"]
    assert lint_line("    addiu   t0, v1, -0x8740         ; slot?")
    assert lint_line("    sltiu   t0, v0, 0x8145")
    assert lint_line("    ori     t0, t0, -1")
    assert lint_line("    lw      t0, 0x9000(a0)")
    assert lint_line("lbl: lui a0, 0x10000")
    assert not lint_line("    addiu   t0, v1, -0x8000")
    assert not lint_line("    ori     t0, t0, 0xFFFF")
    assert not lint_line("    lw      t0, -0x10(sp)")
    assert not lint_line("    sltiu   t0, v0, 0x80   ; 0x8145 in a comment")
    assert not lint_line("    addiu   t0, v1, LOW_PART")
    print("selftest ok")


def main():
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["log", "lint"])
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--open", type=int, help="log: only the Nth .open (0-based)")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    if a.cmd == "lint":
        bad = lint(a.paths)
        print("\n".join(bad) if bad else "" if a.quiet else f"immediates ok in {len(a.paths)} file(s)")
        sys.exit(1 if bad else 0)
    if len(a.paths) != 3:
        sys.exit("log LISTING ORIG NEW")
    listing, orig, new = (open(p, "rb").read() for p in a.paths)
    print("\n".join(write_log(listing.decode("utf-8-sig"), orig, new, a.open)))


if __name__ == "__main__":
    main()
