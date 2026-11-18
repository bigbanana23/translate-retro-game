"""Log what a function is called with, from a PCSX2 cheat: an asm hook as pnach lines, and its RAM log read back
out of a savestate. One run answers "who calls this, with what" for every caller on a screen (Black/Matrix II:
where each sprite's cut rect came from, a table after the texture pixels, found in one run).

    python -X utf8 pnachlog.py pnach HOOK.asm|HOOK.bin --cave ADDR --hook ADDR [--armips EXE] > log.pnach
    python -X utf8 pnachlog.py read STATE.p2s --log ADDR --fmt "<I4hI" [--names ra,x,y,w,h,group] [--elf ELF]
    python -X utf8 pnachlog.py --selftest

pnach: assembles HOOK.asm with armips (`-strequ OUT <file>`: the asm does `.ps2` / `.create OUT, CAVE` and holds
only the cave code), or takes raw HOOK.bin, and prints `patch=1,EE,...,word,...` lines: the cave's words, plus
`j CAVE; nop` over the first two instructions at HOOK. The cave must end by running those two replaced instructions
and jumping back to HOOK+8 (watch for a branch among them: re-target it, as in the template). Pass the file to a run
with `ps2.py --pnach` (or the debug tool's warp), let the screen play, save a state.
  CAVE: code nothing calls on the screens you log (a debug-only function: a .symtab name like Dbg* helps), or a
        range p2s.py free reports. LOG: RAM that is zero in every state (p2s.py free). Debug builds only.
  The asm uses only $t registers (caller-saved) and appends each distinct entry once:
        u32 count, then entries of the size --fmt gives (template: assets/pnachlog-template.asm).
read: prints the log's entries from the state's EE RAM; with --elf, a field named ra is tagged with the function
that made the call (ra - 8, the jal).
"""
import argparse
import os
import shutil
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import p2s  # noqa: E402


def find_armips(arg=None):
    for c in [arg, os.environ.get("ARMIPS"), os.path.join("tools", "armips", "armips.exe"),
              os.path.join("tools", "armips", "armips"), shutil.which("armips")]:
        if c and os.path.exists(c):
            return c
    sys.exit("armips not found: put it in tools/armips/ (github.com/Kingcom/armips), set ARMIPS, or pass --armips")


def assemble(path, armips=None):
    if path.lower().endswith(".bin"):
        return open(path, "rb").read()
    with tempfile.TemporaryDirectory() as t:
        out = os.path.join(t, "cave.bin")
        r = subprocess.run([find_armips(armips), "-strequ", "OUT", out, os.path.abspath(path)], capture_output=True,
                           text=True, cwd=os.path.dirname(os.path.abspath(path)))
        if r.returncode or not os.path.exists(out):
            sys.exit(f"armips failed:\n{r.stdout}{r.stderr}")
        return open(out, "rb").read()


def pnach_lines(code, cave, hook):
    if cave & 3 or hook & 3 or len(code) % 4:
        raise ValueError("CAVE, HOOK and the code size must be multiples of 4")
    if (cave ^ hook) & 0xF0000000:
        raise ValueError("j can't reach CAVE from HOOK (different 256 MB region)")
    words = [(cave + i, struct.unpack_from("<I", code, i)[0]) for i in range(0, len(code), 4)]
    words += [(hook, 0x08000000 | (cave >> 2 & 0x3FFFFFF)), (hook + 4, 0)]  # j cave; nop
    return [f"patch=1,EE,{a:08X},word,{v:08X}" for a, v in words]


def read_log(ram, log, fmt):
    n, = struct.unpack_from("<I", ram, log)
    size = struct.calcsize(fmt)
    if 4 + n * size > len(ram) - log:
        raise ValueError(f"count {n} at {log:#x} runs past RAM: wrong --log or --fmt?")
    return [struct.unpack_from(fmt, ram, log + 4 + size * i) for i in range(n)]


def selftest():
    lines = pnach_lines(bytes.fromhex("0800e003" "00000000"), 0x1C9CE0, 0x1A5EC0)
    assert lines == ["patch=1,EE,001C9CE0,word,03E00008", "patch=1,EE,001C9CE4,word,00000000",
                     "patch=1,EE,001A5EC0,word,08072738", "patch=1,EE,001A5EC4,word,00000000"], lines
    ram = bytearray(0x100)
    struct.pack_into("<I4hI", ram, 0x44, 0x1A0010, 160, 0, 32, 16, 3)
    struct.pack_into("<I", ram, 0x40, 1)
    assert read_log(bytes(ram), 0x40, "<I4hI") == [(0x1A0010, 160, 0, 32, 16, 3)]
    print("selftest ok")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["pnach", "read"])
    ap.add_argument("path", help="pnach: HOOK.asm or HOOK.bin; read: STATE.p2s")
    num = lambda s: int(s, 0)  # noqa: E731
    ap.add_argument("--cave", type=num)
    ap.add_argument("--hook", type=num)
    ap.add_argument("--armips")
    ap.add_argument("--log", type=num, help="read: address of the u32 count")
    ap.add_argument("--fmt", default="<I4hI", help="read: struct format of one entry (default <I4hI)")
    ap.add_argument("--names", default="", help="read: comma-separated field names; 'ra' is tagged with --elf")
    ap.add_argument("--elf", help="read: ELF with a .symtab, to name callers")
    a = ap.parse_args()
    if a.cmd == "pnach":
        if a.cave is None or a.hook is None:
            sys.exit("pnach needs --cave and --hook")
        print("\n".join(pnach_lines(assemble(a.path, a.armips), a.cave, a.hook)))
        return
    if a.log is None:
        sys.exit("read needs --log")
    rows = read_log(p2s.read_member(a.path), a.log, a.fmt)
    names = a.names.split(",") if a.names else [f"f{i}" for i in range(len(rows[0]) if rows else 0)]
    funcs = None
    if a.elf:
        import elfsym
        funcs = elfsym.Funcs(open(a.elf, "rb").read())
    print(f"{len(rows)} entries")
    for r in rows:
        cells = []
        for k, v in zip(names, r):
            cells.append(f"{k}={v:08X}" if k == "ra" else f"{k}={v}")
            if k == "ra" and funcs:
                cells.append(f"({funcs.name(v - 8)})")
        print("  ".join(cells))


if __name__ == "__main__":
    main()
