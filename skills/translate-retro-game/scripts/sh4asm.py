"""Two-pass SH-4 assembler for hand-written Dreamcast patch code (the instructions patches need, no more).

    python sh4asm.py SRC.s ORG(hex) [--out F]      prints labels; writes the bytes to F, else prints them as hex
    python sh4asm.py --selftest                    checks the encodings against capstone
    from sh4asm import asm; code, labels = asm(src, org)

One instruction per line, ';' comments, 'label:', '.align 4', '.long X', '.word X' (X = number or label). PC-relative
loads: 'mov.l @label,rN' / 'mov.w @label,rN' / 'mova @label,r0'; the label must be a .long / .word after the code.
Branches take labels or absolute addresses. Delay slots are written out: the line after bra/bsr/jmp/jsr/rts/bt/s/bf/s runs
before the jump, and a branch, a PC-relative load or data there is refused (illegal slot on the console).
Out-of-range immediates, displacements and branches raise; mov.w and 8-bit immediates sign-extend, as on the CPU.
FPU lines assume single precision (FPSCR.PR = 0, SZ = 0): check the mode the surrounding code runs in."""
import argparse, re, struct, sys

R = {('r%d' % i): i for i in range(16)}


def _num(s, labels):
    s = s.strip()
    if s in labels:
        return labels[s]
    return int(s, 0)


def _reg(s):
    s = s.strip().lower()
    if s not in R:
        raise ValueError('bad register %r' % s)
    return R[s]


def _imm8(v):
    if not -128 <= v <= 255:
        raise ValueError('imm8 out of range: %d' % v)
    return v & 0xFF


# simple two-register forms: mnemonic -> (base, swap) where encoding = base | n<<8 | m<<4
TWO = {
    'mov': 0x6003, 'add': 0x300C, 'sub': 0x3008, 'and': 0x2009, 'or': 0x200B, 'xor': 0x200A,
    'tst': 0x2008, 'cmp/eq': 0x3000, 'cmp/hs': 0x3002, 'cmp/ge': 0x3003, 'cmp/hi': 0x3006,
    'cmp/gt': 0x3007, 'extu.b': 0x600C, 'extu.w': 0x600D, 'exts.b': 0x600E, 'shld': 0x400D,
    'shad': 0x400C, 'neg': 0x600B, 'not': 0x6007, 'swap.b': 0x6008, 'swap.w': 0x6009, 'mul.l': 0x0007,
    'exts.w': 0x600F,
}
ONE = {  # mnemonic Rn -> base | n<<8
    'shll': 0x4000, 'shlr': 0x4001, 'shll2': 0x4008, 'shlr2': 0x4009, 'shll8': 0x4018, 'shlr8': 0x4019,
    'shar': 0x4021, 'cmp/pl': 0x4015, 'cmp/pz': 0x4011, 'dt': 0x4010, 'jsr': 0x400B, 'jmp': 0x402B,
}
FPU2 = {'fadd': 0xF000, 'fsub': 0xF001, 'fmul': 0xF002, 'fdiv': 0xF003, 'fcmp/eq': 0xF004, 'fcmp/gt': 0xF005}
DELAYED = {'bra', 'bsr', 'jmp', 'jsr', 'rts', 'bt/s', 'bf/s'}
BR8 = {'bt': 0x8900, 'bf': 0x8B00, 'bt/s': 0x8D00, 'bf/s': 0x8F00}
BR12 = {'bra': 0xA000, 'bsr': 0xB000}


def _parse(src):
    lines = []
    for raw in src.splitlines():
        line = raw.split(';', 1)[0].strip()
        if not line:
            continue
        while ':' in line.split()[0] and not line.startswith('.'):
            lab, line = line.split(':', 1)
            lines.append(('label', lab.strip()))
            line = line.strip()
            if not line:
                break
        if line:
            lines.append(('ins', line))
    return lines


def _size(line, pc):
    if line.startswith('.align'):
        n = int(line.split()[1])
        return (-pc) % n
    if line.startswith('.long'):
        return 4
    return 2


def asm(src, org):
    items = _parse(src)
    labels = {}
    pc = org
    for kind, x in items:
        if kind == 'label':
            labels[x] = pc
        else:
            pc += _size(x, pc)
    out = bytearray()
    pc = org
    slot = False
    for kind, x in items:
        if kind == 'label':
            continue
        mn = x.split()[0].lower()
        if slot and (mn in DELAYED or mn in BR8 or mn[0] == '.' and mn != '.word' or mn == 'mova'
                     or mn in ('mov.l', 'mov.w') and re.match(r'@(?!r\d+\b|-|\()', x.split(None, 1)[1])):
            raise ValueError('%08X: %s: not allowed in a delay slot' % (pc, x))
        slot = mn in DELAYED
        try:
            b = _enc(x, pc, labels)
        except Exception as e:
            raise ValueError('%08X: %s: %s' % (pc, x, e))
        out += b
        pc += len(b)
    return bytes(out), labels


def _fr(s):
    m = re.match(r'fr(1[0-5]|[0-9])$', s.strip().lower())
    if not m:
        raise ValueError('bad FPU register %r' % s)
    return int(m.group(1))


def _fpu(mn, ops):
    a, b = [o.lower().replace(' ', '') for o in ops] if len(ops) == 2 else (ops[0], '')
    if mn in FPU2:
        return FPU2[mn] | _fr(b) << 8 | _fr(a) << 4
    if mn == 'float' and a == 'fpul':
        return 0xF02D | _fr(b) << 8
    if mn == 'ftrc' and b == 'fpul':
        return 0xF03D | _fr(a) << 8
    if mn in ('fmov', 'fmov.s'):
        if a.startswith('@(r0,'):
            return 0xF006 | _fr(b) << 8 | _reg(a[5:-1]) << 4
        if b.startswith('@(r0,'):
            return 0xF007 | _reg(b[5:-1]) << 8 | _fr(a) << 4
        if a.startswith('@') and a.endswith('+'):
            return 0xF009 | _fr(b) << 8 | _reg(a[1:-1]) << 4
        if a.startswith('@'):
            return 0xF008 | _fr(b) << 8 | _reg(a[1:]) << 4
        if b.startswith('@-'):
            return 0xF00B | _reg(b[2:]) << 8 | _fr(a) << 4
        if b.startswith('@'):
            return 0xF00A | _reg(b[1:]) << 8 | _fr(a) << 4
        return 0xF00C | _fr(b) << 8 | _fr(a) << 4
    raise ValueError('unsupported FPU instruction')


def _enc(line, pc, L):
    if line.startswith('.align'):
        n = int(line.split()[1])
        return b'\x09\x00' * (((-pc) % n) // 2)
    if line.startswith('.long'):
        return struct.pack('<I', _num(line.split(None, 1)[1], L) & 0xFFFFFFFF)
    if line.startswith('.word'):
        return struct.pack('<H', _num(line.split(None, 1)[1], L) & 0xFFFF)
    p = line.split(None, 1)
    mn = p[0].lower()
    ops = [o.strip() for o in re.split(r',(?![^(]*\))', p[1])] if len(p) > 1 else []
    w = None
    if mn == 'nop':
        w = 0x0009
    elif mn == 'rts':
        w = 0x000B
    elif mn == 'sts.l' and ops[0].lower() == 'pr':
        w = 0x4022 | _reg(ops[1][2:]) << 8          # sts.l pr,@-rN
    elif mn == 'lds.l' and ops[1].lower() == 'pr':
        w = 0x4026 | _reg(ops[0][1:-1]) << 8        # lds.l @rN+,pr
    elif mn == 'sts' and ops[0].lower() in ('macl', 'fpul', 'pr'):
        w = {'macl': 0x001A, 'fpul': 0x005A, 'pr': 0x002A}[ops[0].lower()] | _reg(ops[1]) << 8
    elif mn == 'lds' and ops[1].lower() in ('fpul', 'pr'):
        w = {'fpul': 0x405A, 'pr': 0x402A}[ops[1].lower()] | _reg(ops[0]) << 8
    elif mn == 'mova':
        t = _num(ops[0][1:], L)
        d = t - ((pc & ~3) + 4)
        if t & 3 or not 0 <= d <= 1020 or _reg(ops[1]) != 0:
            raise ValueError('mova: target unaligned / out of range, or not r0')
        w = 0xC700 | d // 4
    elif mn in FPU2 or mn in ('fmov', 'fmov.s', 'float', 'ftrc'):
        w = _fpu(mn, ops)
    elif mn in BR8:
        t = _num(ops[0], L)
        d = (t - (pc + 4)) // 2
        if t & 1 or not -128 <= d <= 127:
            raise ValueError('branch out of range')
        w = BR8[mn] | (d & 0xFF)
    elif mn in BR12:
        t = _num(ops[0], L)
        d = (t - (pc + 4)) // 2
        if t & 1 or not -2048 <= d <= 2047:
            raise ValueError('branch out of range')
        w = BR12[mn] | (d & 0xFFF)
    elif mn in ONE:
        o = ops[0]
        w = ONE[mn] | _reg(o.lstrip('@')) << 8
    elif mn == 'cmp/eq' and ops[0].startswith('#'):
        if _reg(ops[1]) != 0:
            raise ValueError('cmp/eq #imm needs r0')
        w = 0x8800 | _imm8(_num(ops[0][1:], L))
    elif mn in ('mov', 'add') and ops[0].startswith('#'):
        w = (0xE000 if mn == 'mov' else 0x7000) | _reg(ops[1]) << 8 | _imm8(_num(ops[0][1:], L))
    elif mn in ('and', 'or', 'tst') and ops[0].startswith('#'):
        if _reg(ops[1]) != 0:
            raise ValueError('needs r0')
        w = {'and': 0xC900, 'or': 0xCB00, 'tst': 0xC800}[mn] | _imm8(_num(ops[0][1:], L))
    elif mn in ('mov.l', 'mov.w', 'mov.b'):
        sz = mn[-1]
        szc = {'b': 0, 'w': 1, 'l': 2}[sz]
        a, b = ops
        m_pc = re.match(r'@(\w+)$', a)
        if m_pc and a[1:].lower() not in R:
            # pc-relative load
            t = _num(m_pc.group(1), L)
            n = _reg(b)
            if sz == 'l':
                d = (t - ((pc & ~3) + 4))
                if t & 3 or d < 0 or d > 1020:
                    raise ValueError('mov.l literal out of range/unaligned')
                w = 0xD000 | n << 8 | d // 4
            elif sz == 'w':
                d = t - (pc + 4)
                if t & 1 or d < 0 or d > 510:
                    raise ValueError('mov.w literal out of range')
                w = 0x9000 | n << 8 | d // 2
            else:
                raise ValueError('no mov.b @pc')
        elif re.match(r'@\(r0,\s*r\d+\)$', a.lower()):          # mov.x @(r0,Rm),Rn
            m = _reg(re.findall(r'r\d+', a.lower())[1])
            w = 0x000C | szc | _reg(b) << 8 | m << 4
        elif re.match(r'@\(r0,\s*r\d+\)$', b.lower()):          # mov.x Rm,@(r0,Rn)
            n = _reg(re.findall(r'r\d+', b.lower())[1])
            w = 0x0004 | szc | n << 8 | _reg(a) << 4
        elif re.match(r'@\(\s*[-\w]+\s*,\s*r\d+\)$', a.lower()):   # mov.x @(disp,Rm),Rn
            disp, m = re.match(r'@\(\s*([-\w]+)\s*,\s*(r\d+)\)', a.lower()).groups()
            disp = _num(disp, L)
            m = _reg(m)
            n = _reg(b)
            if sz == 'l':
                if disp % 4 or not 0 <= disp <= 60:
                    raise ValueError('disp')
                w = 0x5000 | n << 8 | m << 4 | disp // 4
            else:
                if n != 0:
                    raise ValueError('mov.b/w @(disp,Rm) needs r0 dest')
                sc = 1 if sz == 'b' else 2
                if disp % sc or not 0 <= disp // sc <= 15:
                    raise ValueError('disp')
                w = (0x8400 if sz == 'b' else 0x8500) | m << 4 | disp // sc
        elif re.match(r'@\(\s*[-\w]+\s*,\s*r\d+\)$', b.lower()):   # mov.x Rm,@(disp,Rn)
            disp, n = re.match(r'@\(\s*([-\w]+)\s*,\s*(r\d+)\)', b.lower()).groups()
            disp = _num(disp, L)
            n = _reg(n)
            m = _reg(a)
            if sz == 'l':
                if disp % 4 or not 0 <= disp <= 60:
                    raise ValueError('disp')
                w = 0x1000 | n << 8 | m << 4 | disp // 4
            else:
                if m != 0:
                    raise ValueError('mov.b/w Rm,@(disp,Rn) needs r0 source')
                sc = 1 if sz == 'b' else 2
                if disp % sc or not 0 <= disp // sc <= 15:
                    raise ValueError('disp')
                w = (0x8000 if sz == 'b' else 0x8100) | n << 4 | disp // sc
        elif a.startswith('@') and a.endswith('+'):             # mov.x @Rm+,Rn
            w = 0x6004 | szc | _reg(b) << 8 | _reg(a[1:-1]) << 4
        elif b.startswith('@-'):                                # mov.x Rm,@-Rn
            w = 0x2004 | szc | _reg(b[2:]) << 8 | _reg(a) << 4
        elif a.startswith('@'):                                 # mov.x @Rm,Rn
            w = 0x6000 | szc | _reg(b) << 8 | _reg(a[1:]) << 4
        elif b.startswith('@'):                                 # mov.x Rm,@Rn
            w = 0x2000 | szc | _reg(b[1:]) << 8 | _reg(a) << 4
        else:
            raise ValueError('bad mov form')
    elif mn in TWO:
        w = TWO[mn] | _reg(ops[1]) << 8 | _reg(ops[0]) << 4
    if w is None:
        raise ValueError('unsupported instruction')
    return struct.pack('<H', w)


def selftest():
    import capstone
    md = capstone.Cs(capstone.CS_ARCH_SH, capstone.CS_MODE_SH4 | capstone.CS_MODE_SHFPU)
    lines = """mov r1,r2|add r3,r4|sub r5,r6|mul.l r1,r10|sts macl,r2|exts.w r2,r3|extu.b r9,r1|neg r1,r2|mov #-2,r3|add #16,r15
        tst #1,r0|cmp/eq #10,r0|mov.l @r1,r2|mov.w @r1+,r2|mov.b r0,@r4|mov.l r8,@-r15|mov.l @(48,r14),r1|mov.l r3,@(8,r14)
        mov.w @(6,r10),r0|mov.b r0,@(2,r14)|mov.w @(r0,r1),r2|mov.l r2,@(r0,r1)|sts.l pr,@-r15|lds.l @r15+,pr|shll2 r1|shlr r2
        shar r3|shad r1,r2|cmp/ge r1,r2|cmp/hs r1,r2|cmp/pl r3|dt r4|sts pr,r1|lds r5,fpul|sts fpul,r6|nop
        fmov fr1,fr2|fadd fr1,fr2|fmul fr3,fr4|fdiv fr1,fr2|fcmp/gt fr2,fr3|float fpul,fr1|ftrc fr2,fpul
        fmov.s @r1,fr2|fmov.s @r1+,fr2|fmov.s fr2,@-r15|fmov.s @(r0,r4),fr3|fmov.s fr2,@(r0,r4)|fmov.s fr2,@r4"""
    norm = lambda t: re.sub(r'\s+', '', t.lower()).replace('fmov.s', 'fmov')
    for l in re.split(r'[|\n]', lines):
        l = l.strip()
        i = next(md.disasm(asm(l, 0x8C010000)[0], 0x8C010000), None)
        assert i and norm(i.mnemonic + i.op_str) == norm(l), (l, i and (i.mnemonic, i.op_str))
    code, lab = asm('a: mov.l @k,r1\n jsr @r1\n nop\n bt a\n rts\n mov #0,r0\n .align 4\nk: .long a', 0x8C010000)
    assert code.hex() == '02d10b410900fb890b0000e0' + '0000018c' and lab['k'] == 0x8C01000C, code.hex()
    for bad in ('mov #300,r1', 'rts\n bra 0x8C010000', 'bra k\n mov.l @k,r1\n k: .long 0', 'mov.l @(2,r1),r2',
                'nop\n mov.l @k,r1\n nop\n k: .long 0'):
        try:
            asm(bad, 0x8C010000)
        except ValueError:
            continue
        raise AssertionError('accepted: %r' % bad)
    print('sh4asm selftest ok')


def main():
    if sys.argv[1:] == ['--selftest']:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src')
    ap.add_argument('org', type=lambda v: int(v, 16))
    ap.add_argument('--out')
    a = ap.parse_args()
    code, labels = asm(open(a.src, encoding='utf-8').read(), a.org)
    if a.out:
        with open(a.out, 'wb') as f:
            f.write(code)
    else:
        print(code.hex())
    for k, v in sorted(labels.items(), key=lambda kv: kv[1]):
        print('%08X %s' % (v, k))
    print('%d bytes' % len(code))


if __name__ == '__main__':
    main()
