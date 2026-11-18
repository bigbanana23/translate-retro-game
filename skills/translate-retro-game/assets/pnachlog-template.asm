; pnachlog-template.asm: log each distinct call of one function to RAM, for scripts/pnachlog.py (debug builds only).
; From Black/Matrix II, where it logged SprRegisterUnitDirect(group a0, rect* a1) to find where each sprite's cut
; rect came from. Change the four equ values, the key/entry fields and the two replaced instructions.
;
;   python -X utf8 $SKILL/scripts/pnachlog.py pnach this.asm --cave 0x1C9CE0 --hook 0x1A5EC0 > work/log.pnach
;   python -X utf8 $SKILL/scripts/ps2.py build/game.iso --out work/qa/log --pnach work/log.pnach --state S.p2s ...
;       --save-state work/log.p2s
;   python -X utf8 $SKILL/scripts/pnachlog.py read work/log.p2s --log 0x1F00000 --fmt "<I4hI" \
;       --names ra,x,y,w,h,group --elf work/disc/SLPS_201.87
;
; Entry: {u32 ra, u16 x, u16 y, u16 w, u16 h, u32 group} = 16 bytes; one per distinct (ra, x/y). Only $t registers.

.ps2
.create OUT, 0x1C9CE0           ; CAVE (OUT comes from pnachlog.py's -strequ): a debug-only function's body

LOG  equ 0x01F00000             ; zero in every savestate (p2s.py free)
N    equ 2048                   ; entries at most
BACK equ 0x1A5EC8               ; HOOK + 8: where the function continues

cave:
    lhu     t0, 0(a1)           ; key: rect x | y << 16
    lhu     t1, 2(a1)
    sll     t1, t1, 16
    or      t0, t0, t1
    lui     t2, LOG >> 16
    lw      t3, 0(t2)           ; t3 = count
    addiu   t2, t2, 4           ; t2 = first entry
@@scan:                         ; already logged from this caller with this key?
    beqz    t3, @@add
    nop
    lw      t4, 0(t2)
    bne     t4, ra, @@next
    nop
    lw      t4, 4(t2)
    beq     t4, t0, @@done
    nop
@@next:
    addiu   t2, t2, 16
    b       @@scan
    addiu   t3, t3, -1
@@add:
    lui     t3, LOG >> 16
    lw      t4, 0(t3)
    sltiu   t5, t4, N
    beqz    t5, @@done          ; full
    addiu   t4, t4, 1
    sw      t4, 0(t3)
    sw      ra, 0(t2)
    sw      t0, 4(t2)
    lhu     t0, 4(a1)           ; w | h << 16
    lhu     t1, 6(a1)
    sll     t1, t1, 16
    or      t0, t0, t1
    sw      t0, 8(t2)
    sw      a0, 12(t2)
@@done:                         ; the two instructions the hook replaced: bltz a0, +0x18 / addiu v0, zero, -1
    bltz    a0, @@neg           ; a replaced branch is re-targeted to a jump back to its old target
    addiu   v0, zero, -1
    j       BACK
    nop
@@neg:
    j       0x1A5ED8            ; the replaced bltz's target
    nop

.close
