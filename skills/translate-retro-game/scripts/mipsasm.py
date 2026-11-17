"""Small two-pass MIPS assembler (R5900/R3000-safe subset) for engine patches: deterministic, no pseudo-op expansion
beyond one-word forms, delay slots exactly as written. Written for a PS2 project after keystone's output changed
between calls in one process (`jal` came out as `lw $t9,($gp); jalr $t9`).

Library:  assemble(src, base) -> bytes        symbols(src, base) -> {label: address}
CLI:      mipsasm.py SRC.s --base 0x5C0000 [--out F.bin]    prints address, word and line; --out writes the bytes
          mipsasm.py --selftest                             fixed encodings + a capstone round trip (when installed)

Syntax: labels `name:`, comments `#`, one instruction per line or `;`-separated. Registers $name or $n ($f0.. for
floats); immediates decimal or hex, may be negative; branch/jump targets a label or an absolute address.
Supported: lw sw lh lhu lb lbu sb sh lwc1 swc1 addiu addu subu and or xor nor slt sltu sll srl sra sllv srlv slti
sltiu andi ori xori lui mult multu div divu mflo mfhi beq bne beqz bnez blez bgtz bltz bgez b j jal jr jalr move nop
mtc1 mfc1 cvt.s.w add.s sub.s mul.s div.s .word
Traps it refuses rather than guesses: addiu/slti/sltiu immediates outside -0x8000..0x7FFF (they sign-extend; use lui +
ori for a full constant), andi/ori/xori/lui outside 0..0xFFFF, out-of-range branches, j/jal across a 256 MB region."""
import re
import struct
import sys

REGS = {n: i for i, n in enumerate(
    'zero at v0 v1 a0 a1 a2 a3 t0 t1 t2 t3 t4 t5 t6 t7 s0 s1 s2 s3 s4 s5 s6 s7 t8 t9 k0 k1 gp sp fp ra'.split())}
REGS['s8'] = 30

I_OPS = {'addiu': 9, 'slti': 10, 'sltiu': 11, 'andi': 12, 'ori': 13, 'xori': 14}
MEM_OPS = {'lb': 0x20, 'lh': 0x21, 'lw': 0x23, 'lbu': 0x24, 'lhu': 0x25, 'sb': 0x28, 'sh': 0x29, 'sw': 0x2B,
           'lwc1': 0x31, 'swc1': 0x39}
R3_OPS = {'addu': 0x21, 'subu': 0x23, 'and': 0x24, 'or': 0x25, 'xor': 0x26, 'nor': 0x27, 'slt': 0x2A, 'sltu': 0x2B}
SHIFT_OPS = {'sll': 0, 'srl': 2, 'sra': 3}
SHIFTV_OPS = {'sllv': 4, 'srlv': 6}
MD_OPS = {'mult': 0x18, 'multu': 0x19, 'div': 0x1A, 'divu': 0x1B}
REGIMM = {'bltz': 0, 'bgez': 1}
FOPS = {'add.s': 0, 'sub.s': 1, 'mul.s': 2, 'div.s': 3}


def reg(s):
    s = s.strip().lstrip('$')
    return int(s) if s.isdigit() else REGS[s]


def freg(s):
    s = s.strip().lstrip('$')
    assert s.startswith('f'), s
    return int(s[1:])


def num(s):
    return int(s.strip(), 0)


def lines(src):
    for raw in src.split('\n'):
        raw = raw.split('#')[0]
        for part in raw.split(';'):
            part = part.strip()
            while part and re.match(r'^[A-Za-z_.]\w*:', part):
                lab, part = part.split(':', 1)
                yield ('label', lab.strip())
                part = part.strip()
            if part:
                yield ('ins', part)


def symbols(src, base):
    """{label: address} of src assembled at base."""
    labels, pc = {}, base
    for kind, v in lines(src):
        if kind == 'label':
            if v in labels:
                raise ValueError(f'duplicate label {v}')
            labels[v] = pc
        else:
            pc += 4
    return labels


def assemble(src, base):
    labels = symbols(src, base)
    out, pc = bytearray(), base
    for kind, v in lines(src):
        if kind != 'ins':
            continue
        try:
            out += struct.pack('<I', encode(v, pc, labels))
        except Exception as e:
            raise ValueError(f'{pc:#x}: {v}: {e}') from None
        pc += 4
    return bytes(out)


def target(s, labels):
    s = s.strip()
    return labels[s] if s in labels else num(s)


def branch_off(t, pc):
    off = (t - pc - 4) >> 2
    if not -0x8000 <= off < 0x8000 or (t - pc - 4) & 3:
        raise ValueError(f'branch target {t:#x} out of range')
    return off & 0xFFFF


def imm16(v, signed=True):
    if signed and not -0x8000 <= v < 0x8000 or not signed and not 0 <= v < 0x10000:
        raise ValueError(f'immediate {v} out of range')
    return v & 0xFFFF


def encode(ins, pc, labels):
    m = ins.split(None, 1)
    op, args = m[0], [a.strip() for a in m[1].split(',')] if len(m) > 1 else []
    if op == 'nop':
        return 0
    if op == '.word':
        return num(args[0]) & 0xFFFFFFFF
    if op == 'move':
        return (reg(args[1]) << 21) | (reg(args[0]) << 11) | 0x21          # addu rd, rs, zero
    if op in I_OPS:
        return (I_OPS[op] << 26) | (reg(args[1]) << 21) | (reg(args[0]) << 16) | imm16(
            num(args[2]), op in ('addiu', 'slti', 'sltiu'))
    if op == 'lui':
        return (0x0F << 26) | (reg(args[0]) << 16) | imm16(num(args[1]), False)
    if op in MEM_OPS:
        mm = re.match(r'^(.*)\((.*)\)$', args[1])
        off = num(mm.group(1)) if mm.group(1).strip() else 0
        rt = freg(args[0]) if op in ('lwc1', 'swc1') else reg(args[0])
        return (MEM_OPS[op] << 26) | (reg(mm.group(2)) << 21) | (rt << 16) | imm16(off)
    if op in R3_OPS:
        return (reg(args[1]) << 21) | (reg(args[2]) << 16) | (reg(args[0]) << 11) | R3_OPS[op]
    if op in SHIFT_OPS:
        sa = num(args[2])
        if not 0 <= sa < 32:
            raise ValueError(f'shift {sa} out of range')
        return (reg(args[1]) << 16) | (reg(args[0]) << 11) | (sa << 6) | SHIFT_OPS[op]
    if op in SHIFTV_OPS:
        return (reg(args[2]) << 21) | (reg(args[1]) << 16) | (reg(args[0]) << 11) | SHIFTV_OPS[op]
    if op in MD_OPS:
        if len(args) == 3 and reg(args[0]) == 0:                         # capstone's "div $zero, $a0, $a1"
            args = args[1:]
        return (reg(args[0]) << 21) | (reg(args[1]) << 16) | MD_OPS[op]
    if op == 'mflo':
        return (reg(args[0]) << 11) | 0x12
    if op == 'mfhi':
        return (reg(args[0]) << 11) | 0x10
    if op in ('beq', 'bne'):
        return ({'beq': 4, 'bne': 5}[op] << 26) | (reg(args[0]) << 21) | (reg(args[1]) << 16) | branch_off(
            target(args[2], labels), pc)
    if op in ('beqz', 'bnez'):
        return ({'beqz': 4, 'bnez': 5}[op] << 26) | (reg(args[0]) << 21) | branch_off(target(args[1], labels), pc)
    if op in ('blez', 'bgtz'):
        return ({'blez': 6, 'bgtz': 7}[op] << 26) | (reg(args[0]) << 21) | branch_off(target(args[1], labels), pc)
    if op in REGIMM:
        return (1 << 26) | (reg(args[0]) << 21) | (REGIMM[op] << 16) | branch_off(target(args[1], labels), pc)
    if op == 'b':
        return (4 << 26) | branch_off(target(args[0], labels), pc)
    if op in ('j', 'jal'):
        t = target(args[0], labels)
        if (t & 0xF0000000) != ((pc + 4) & 0xF0000000) or t & 3:
            raise ValueError(f'jump target {t:#x} unreachable')
        return ({'j': 2, 'jal': 3}[op] << 26) | ((t >> 2) & 0x3FFFFFF)
    if op == 'jr':
        return (reg(args[0]) << 21) | 0x08
    if op == 'jalr':
        return (reg(args[0]) << 21) | (31 << 11) | 0x09
    if op == 'mtc1':
        return (0x11 << 26) | (4 << 21) | (reg(args[0]) << 16) | (freg(args[1]) << 11)
    if op == 'mfc1':
        return (0x11 << 26) | (reg(args[0]) << 16) | (freg(args[1]) << 11)
    if op in FOPS:
        return (0x11 << 26) | (0x10 << 21) | (freg(args[2]) << 16) | (freg(args[1]) << 11) | (freg(args[0]) << 6) \
            | FOPS[op]
    if op == 'cvt.s.w':
        return (0x11 << 26) | (0x14 << 21) | (freg(args[1]) << 11) | (freg(args[0]) << 6) | 0x20
    raise ValueError(f'unsupported op {op}')


SAMPLE = """
start:  addiu $sp, $sp, -16
        sw $ra, 12($sp)
        lui $a0, 0x41C0          # 24.0f
        mtc1 $a0, $f0
        lw $v0, 4($a0); lbu $t0, 0($v0); lhu $t1, -2($v0); sb $t0, 1($v1); sh $t1, 2($v1)
        lwc1 $f2, 8($a0); swc1 $f2, 12($a0); mfc1 $t2, $f2
        cvt.s.w $f4, $f2; add.s $f0, $f0, $f4; sub.s $f0, $f0, $f4; mul.s $f6, $f0, $f2; div.s $f6, $f6, $f2
        addu $t0, $t1, $t2; subu $t0, $t1, $t2; and $t0, $t1, $t2; or $t0, $t1, $t2; xor $t0, $t1, $t2
        nor $t0, $t1, $t2; slt $t0, $t1, $t2; sltu $t0, $t1, $t2
        sll $t0, $t1, 3; srl $t0, $t1, 31; sra $t0, $t1, 1; sllv $t0, $t1, $t2; srlv $t0, $t1, $t2
        slti $t0, $t1, -5; sltiu $t0, $t1, 100; andi $t0, $t1, 0xFF; ori $t0, $t1, 0x8000; xori $t0, $t1, 1
        mult $a0, $a1; multu $a0, $a1; div $a0, $a1; divu $a0, $a1; mflo $v0; mfhi $v1
loop:   beq $a0, $a1, loop
        nop
        bne $a0, $zero, done
        move $v0, $a0
        beqz $a0, loop; bnez $a1, done; blez $a2, loop; bgtz $a3, done; bltz $t0, loop; bgez $t1, done
        b loop
        jal 0x100000
        jalr $t9
done:   lw $ra, 12($sp)
        jr $ra
        addiu $sp, $sp, 16
        .word 0xDEADBEEF
"""

FIXED = {  # instruction at 0x100000 -> word (from the MIPS manual)
    'addiu $sp, $sp, -16': 0x27BDFFF0, 'jr $ra': 0x03E00008, 'lui $a0, 0x41C0': 0x3C0441C0,
    'mtc1 $a0, $f0': 0x44840000, 'jal 0x100000': 0x0C040000, 'lw $v0, 4($a0)': 0x8C820004,
    'sw $ra, 12($sp)': 0xAFBF000C, 'nop': 0, 'move $v0, $a0': 0x00801021, 'sll $t0, $t1, 3': 0x000940C0,
}


def selftest():
    for src, word in FIXED.items():
        got, = struct.unpack('<I', assemble(src, 0x100000))
        assert got == word, f'{src}: {got:08X} != {word:08X}'
    base = 0x5C0000
    code = assemble(SAMPLE, base)
    for bad in ('addiu $a0, $a0, 0x8000', 'ori $a0, $a0, -1', 'j 0x10000000', 'sll $a0, $a0, 32', 'frob $a0'):
        try:
            assemble(bad, base)
        except ValueError:
            continue
        raise AssertionError(f'accepted {bad}')
    try:
        import capstone
    except ImportError:
        print('selftest ok (fixed encodings; capstone not installed, round trip skipped)')
        return
    md = capstone.Cs(capstone.CS_ARCH_MIPS, capstone.CS_MODE_MIPS32 + capstone.CS_MODE_LITTLE_ENDIAN)
    n = 0
    for ins in md.disasm(code[:-4], base):                      # the .word is data, not an instruction
        text = f'{ins.mnemonic} {ins.op_str}'.strip()
        again = assemble(text, ins.address)
        assert again == bytes(ins.bytes), f'{ins.address:#x} {text}: {again.hex()} != {bytes(ins.bytes).hex()}'
        n += 1
    assert n == len(code) // 4 - 1, f'capstone decoded {n} of {len(code) // 4 - 1} words'
    print(f'selftest ok ({len(FIXED)} fixed encodings, {n} words round-tripped through capstone)')


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src', nargs='?')
    ap.add_argument('--base', type=lambda s: int(s, 0), default=0)
    ap.add_argument('--out')
    ap.add_argument('--selftest', action='store_true')
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if not a.src:
        ap.error('SRC or --selftest')
    src = open(a.src, encoding='utf-8').read()
    code = assemble(src, a.base)
    if a.out:
        open(a.out, 'wb').write(code)
    insns = [v for k, v in lines(src) if k == 'ins']
    for i, text in enumerate(insns):
        print(f'{a.base + 4 * i:08X}  {struct.unpack_from("<I", code, 4 * i)[0]:08X}  {text}')


if __name__ == '__main__':
    sys.exit(main())
