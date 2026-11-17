# PS2 notes

The tooling was first tested on a Japanese DVD RPG (boot, routes, states, cheats, RAM, disassembly). One translation has since gone through every phase: SNEX (Summon Night EX-These: Yoake no Tsubasa, SLPS-25528), an action RPG with ~16.5k unique script lines in a bytecode VM, ~1.8k ELF strings, ~330 texture-text targets and 16 movies with burned-in text. Values marked (SNEX) are that game's, given as examples; check each in recon. Tools are in `$SKILL/scripts/`.

**Where the time goes** (SNEX): recon to marker build ~5 days; translating 16.5k lines with parallel agents ~1 day; graphics, help pages and movies ~8 days, by far the largest share; QA coverage ~3 days. Plan the graphics survey and the movie list early and size the project by them, not by the script.

## Disc and archives

- **Image:** most games are DVDs: a 2048-byte-sector `.iso` (ISO9660; the UDF bridge beside it is ignored by the console and PCSX2). Some early games are CD-ROMs, dumped by Redump as `.bin/.cue` (raw 2352-byte Mode 2 sectors). `iso9660.py list|x` read both (`open_image()` serves 2048-byte sectors from a raw `.bin` or a `.cue`); `iso9660.patch` and `put` need a 2048-byte `.iso`.
  - `SYSTEM.CNF` names the boot ELF: `BOOT2 = cdrom0:\SLPS_123.45;1` (a PS1 disc says `BOOT`). That is how `emu.py` tells a PS2 image from a PS1 one. `ps2.boot_elf(iso)` returns it, `ps2.elf_crc()` gives the CRC that PCSX2 logs and names patches by.
  - Identity test: `iso9660.patch` with the unmodified bytes, then `cmp` against the original.
- **Find out how files are opened before planning growth; it settles the space question for the whole project.** `iso9660.patch` moves a file that grew to the end of the image and repoints only its directory record.
  - **By LBA:** many games seek to sector numbers stored in the ELF or in a table file on the disc, and would read the old sectors. Take each big archive's start LBA (`iso9660.py list`) and search the ELF and the small data files for it as a 32-bit word. If it's there, keep every edited file within its old sector count or update that table too.
  - **By name:** SNEX opened every archive by name (`00.DAT;1` strings in the ELF, no start LBA anywhere as a word), so moving grown files works.
  - **Prove it in phase 3:** append one archive one sector larger, zero its old sectors, cold-boot and warp into a chapter. If it plays, files may grow.
- **Containers:** expect game-specific ones (offset/size tables, `AFS\0` from Sega and others, CRI `.cpk` on later games: `cpk.py`). Same rules as PSP: identify by header, reimplement, roundtrip-test every file, keep unedited entries byte-identical.
  - **Unit shifts:** SNEX's archive was `u16 count (incl. an end sentinel), u16 1, u32 shift`, then `count × {u32 start, u32 length}` in units of `1 << shift` (11 = sectors at top level, 4 = 16 bytes nested), plus a second small form (`u32 count, u32 shift`; `u16 start, u16 length`). Nested containers were stored padded to the parent's unit, so a rebuild is a prefix of the stored bytes.
  - **Identity-test every container at every nesting level**, not only the top-level files. Then give the build a per-leaf write log that fails on a changed leaf with no writer or with two writers, so leaves nobody edited keep the identity guarantee.
- **Compression:** an LZSS variant or zlib is common, but don't assume it: SNEX had none (script text, textures and font all raw).
- Voice banks (SNEX `SVnn.DAT`: the same container with raw PS-ADPCM leaves): list them in recon and skip them.

## Executable, free space, new code

- An unencrypted MIPS ELF (`SLPS_`, `SLPM_`, `SCPS_`, `SLUS_`...), loaded at `0x00100000` in most games. `disasm.py dis|xref` loads it at its segment addresses (`--arch r5900` by default for ELFs): capstone's MIPS64 plus the PS2-only `lq`/`sq` and MMI words.
- String pointers are 32-bit absolute addresses in data, or `lui`+`addiu`/`ori`/load pairs in code (`xref` finds both).
- **`$gp`-relative globals are everywhere** in SDK-built (GCC) games: most of SNEX's engine structures were `*(gp - 0x7xxx)`, and no `lui` scan finds them. Take `$gp` from `.reginfo` or the startup code (`lui gp`/`addiu gp` near the entry point), search for the offset, and annotate the disassembly with it.
- Overlays (`.bin`/`.elf` loaded later into a fixed RAM area) and IOP modules (`.IRX`, sound/CD drivers) also exist. Text is almost never in an IRX.
- **Free space:** run `readelf -l` first. SNEX's ELF had an empty second `PT_LOAD`; new code and relocated strings went into it, appended at the end of the file (vaddr 0x5C0000, above bss end 0x5BE980). Adding a segment is also possible. Before calling any RAM free, **scan every savestate**: `p2s.py free work/states/` keeps only ranges that are zero in the `eeMemory.bin` of every state (80 on SNEX; `p2s.py dump` extracts one for `ramsearch.py`).
- **Assemble patches with `mipsasm.py`**, not keystone: keystone's output changed between calls in one process (`jal` came out as `lw $t9,($gp); jalr $t9`). `mipsasm.assemble(src, base)` is a two-pass assembler for the subset patches need (no pseudo-op expansion, delay slots as written), deterministic and checked against capstone (`--selftest`); it refuses out-of-range immediates instead of sign-extending them. Add opcodes there as you need them. armips also assembles R5900 code (`.ps2`). The MIPS immediate traps from `platform-ps1.md` apply (sign-extended `addiu`/`sltiu`, armips `equ` without parentheses).
- **Log every ELF write and run `romdiff.py` against the clean ELF** in the build (SNEX: ~100k changed bytes over 4,159 writes, all logged; only the appended segment was a free range).

## Script engines (bytecode VMs with inline text)

- **Generate the operand spec from the interpreter, not from the data.** Every handler in SNEX's opcode tables read its operands through one of two readers (expression, string), so recording which reader each of the 410 handlers calls, in order, gave the full instruction format. All 328 script files then decoded with every non-zero byte inside an instruction and re-encoded byte-identically.
- **Find out whether scripts may move.** With inline text, growing a string shifts code, which is safe only if nothing outside the file holds an offset into it. Evidence that settled it on SNEX: (1) only jump / jump-if / call / return / thread-start wrote the VM pc, all from in-file operands; (2) no offset table in any leaf or the ELF; (3) every script shifted by 0x40 bytes, with targets remapped, booted and played. Insertion then = relayout each file with the English inline and remap every target, far simpler than slot or pointer schemes.
- **"Unreferenced" subroutines may be a shared library** compiled at the same offsets in every file and called from other files. Count reachability across files before calling code dead.
- **Scripts load into fixed RAM windows.** A grown file must stay under the next window (SNEX field scripts: < 0x36000 bytes). Over-long files move their longest strings to an overflow table in free RAM, reached by a tagged operand that a patched string reader follows.
- **More lines than the Japanese:** when a message is a self-contained run (open, lines, wait-for-button, with no jump landing inside), extra English lines go into continuation boxes by repeating the game's own "wait, same speaker" instruction. 82% of SNEX runs qualified.
- Full-width markup characters can be live control codes (SNEX: ［ ］ switched the typewriter to 1.28× size; ＠ marked choice lines in system dialogs). Keep them as Shift-JIS units in the English.

## Text and rendering

- **Encoding:** usually Shift-JIS (`jp_left.py --sjis`), sometimes a custom table or UTF-16 (`jpscan.py`). Fonts are the game's own (the PS2 has no system font for games): a TIM2, raw 4-bit sheet or GS-packet texture plus, often, a width table. Many PS2 games already draw proportional text, so check for a width table before planning a VWF.
- **Shift-JIS-only engines walk text two bytes at a time everywhere** (strlen, copy, layout). A VWF that encodes **two ASCII letters per 2-byte unit** leaves every one of those loops working unchanged (SNEX).
  - A unit's two letters must fit the old cell (24 px on SNEX), because one-unit objects are cell-sized: insert a zero-width PAD byte (0x7F on SNEX) before a letter that would overflow its pair.
  - Keep `printf` conversions (`%s`, `%d`) whole and on an even offset, or a PAD splits them and sprintf prints "Obtained s!".
  - Glyphs for English can go into unused font cells (SNEX: the Greek and Cyrillic rows, 94 cells) at the font's cell size; the renderer hook draws ASCII pairs at their own widths into the same atlas slot.
- **Find per-character layout by its step constant:** `lui rX, 0x41C0; mtc1` loads 24.0 (0x41E0 = 28.0 was enlarged narration). Each such site that is an x advance gets a width-lookup hook; other hits are y line feeds or grids.
- **Code that sizes or centres by `strlen × cell`** (window widths, centred narration, two-column menus split by unit count) needs its own hook to use pixel widths. On SNEX each showed up as off-centre or clipped English in the marker tour.
- **Text-object slot pools:** the font kept a fixed pool of atlas slots by capacity (SNEX: 120 × 1 cell, 20 × 8, 10 × 14). An object takes the first free slot big enough. Text longer than the largest slot **draws nothing** rather than clipping, and screens that keep their objects alive (a title help line under its submenus) starve later ones (gallery comments drew empty). Count used slots per screen from a RAM dump before choosing object sizes; cap long text at the largest slot so it clips instead of vanishing.
- **Fixed object arrays overflow silently:** SNEX's help boxes made one object per character into arrays of 36; object 37 overwrote the next structure (a crash in an unrelated 3D routine, or a hang). Even with a VWF, budget such boxes in units, not pixels.

## Graphics

- **TIM2 (`TIM2`)** in many games: `tim2.py` decodes and re-encodes 4/8-bit indexed and 16/24/32-bit pictures in place (same length), and `tim2.py scan` finds TIM2 files embedded at any offset in an archive. 8-bit palettes are stored in the GS's CSM1 order (entries 8-15 and 16-23 swapped in every 32); `tim2.py` handles that. Alpha 0x80 is opaque. Run the roundtrip check over every TIM2 in the game before editing.
- **No TIM2 at all is common too.** SNEX's textures were the game's own files holding **GS upload packets**: per image a GIF tag (A+D) with BITBLTBUF (PSM in byte 7), TRXPOS, TRXREG, TRXDIR and TEX0. To decode an unknown format, search the leaves for the GS register ids as 64-bit A+D pairs (0x50 BITBLTBUF, 0x51 TRXPOS, 0x52 TRXREG, 0x53 TRXDIR, 0x06 TEX0): `gsscan.py scan DIR` lists every upload with its PSM, size and TEX0, and the IMAGE data when it follows the packet. On SNEX the data offset and size sat beside the packet in a descriptor instead; confirm an offset with `gsscan.py raw FILE OFF W H PSM out.png --clut OFF`, then write the per-game reader/writer (keep unchanged pixels' indices when re-encoding). SNEX's pixels were linear (host-to-local), palettes CSM1, alpha 0x80 opaque. Other games pre-swizzle for the GS; those need a per-game decoder.
- **Layout files** (no pixels) hold every sprite's position. SNEX drew labels from their top-left at the layout's x, y; anchoring differs by screen. Move sprites by patching the layout data (a build-time table), not code. Parse the layout fully first: early notes ("centred on an anchor", "no offsets") came from a misparse.
- **Hide layers by zeroing scale in the RAM copy of a layout** once a screen is up. It shows what is a layout sprite versus code-drawn (text, digits, HUD), and exposes the real background assets (SNEX's menu brick wall was ten puzzle-piece textures composed by a layout).
- **Growing a texture file can break other graphics.** Files load back to back into a RAM heap and VRAM is allocated at run time: +46 KB on one SNEX texture file made every number on a menu draw as blocks after visiting another screen (+19 KB was fine). Pack resized pixels into the freed blocks of the old images first, and append only the rest.
- **Per-glyph tile textures** (SNEX area titles: one 48 px tile per kana): ink in a gap between tiles is never drawn, and lettering that crosses a tile edge shows a 1 px seam (the GS filters edge texels against transparency). Re-space the tiles in the layout to overlap 2 px and draw the lettering across them. Keep a 1 px clear margin on every sprite texture.
- The redraw workflow is the PSP one (`platform-psp.md`) plus `graphics.md` §Redraw standards: sheet every unique image, classify, redraw, compare side by side, rebuild, look in game.

## Video (PSS)

- `.PSS` is MPEG-2 video plus audio in private stream 1. The audio may be ADPCM or **16-bit PCM**: SNEX's was PCM (`SShd` header, format 1, 48 kHz, 2 channels, interleave 0x200; then `SSbd` + samples). `pss.py info` prints the `SShd` fields, picture types and GOPs.
- **`pss.py`** does the video swap: `frames MOVIE DIR` dumps every picture as PNG, `build MOVIE DIR OUT` encodes edited PNGs and remuxes them into the old file (same size, audio untouched), `reencode` is the pipeline test. As a library, `decode` / `encode` / `remux` take numpy frames, for scripts that composite subtitles or clean plates.
- List every movie with burned-in text in the graphics survey and ask the user, as for PSP `.pmf`.
- **Run speech recognition on every movie's audio** (faster-whisper large-v3 in a throwaway venv, fed the extracted samples). SNEX's hero-intro movies held a 9-line narration that was in no script file; it became hard subtitles. Whisper starts lines up to 0.4 s early (once 1.4 s): check the times against the 300-3400 Hz envelope.
- **Re-encode recipe that played on the console's player** (SNEX; what `pss.py` implements):
  - libavcodec MPEG-2 through PyAV, coded like the original: 8-bit DC, intra VLC 1, non-linear q-scale, the original sequence header's aspect / rate / VBV fields, closed GOPs, the same GOP structure;
  - **remux into the old video packets**, so file size, pack headers and every audio byte stay where they were, with timestamps re-stamped;
  - pad each GOP with zeros up to where the old stream's picture of the same number started, so no picture arrives later than the player expects;
  - choose the quantiser **per GOP** from a ladder (encode once per level, take the finest that fits each GOP). One quantiser for a whole movie went coarse everywhere because of one busy stretch.
- **Removing burned-in text without inpainting**, in order of preference:
  1. a textless version of the same movie (SNEX's opening existed twice, with and without credits, frame-aligned);
  2. sibling movies with the same art (11 chapter cards: clean plate = weighted mean of the 11 un-composited movies);
  3. a background that moves predictably (a panning painting: build a panorama per painting; a vertical scroll at constant speed: the pixels under the text were in view k frames earlier);
  4. un-compositing: fit the text layer's opacity / blur / slide per frame and subtract it.
- **Give the English the original's animation.** Measure the fade frames, zoom (SNEX: 1.09 → 1.00 over 28 frames) and slide curves; reviewers spotted ghosts in the first frames when the zoom was missed.
- **Mask all lettering, replace only the listed lines.** Unlisted text left in place (English small print on one card) went into the panorama and smeared onto another card of the same painting.
- Movie work is memory-heavy: one movie per process, cache intermediate pieces with a stamp of their inputs, and check for a still-running job before starting another (two loops once collided on one cache file).

## Save data and memory card title

- Memory cards are 8 MB `.ps2` files (PCSX2). The title in the memory-card browser comes from the save's `icon.sys`, which the game builds from Shift-JIS in its ELF or data.
- In the BIOS 1.70 J browser **a title containing any ASCII byte shows nothing at all**, and **only 16 characters per line are drawn**. Templates in the ELF must be full-width Shift-JIS Latin; code that strcats a place name into the title needs a hook that converts ASCII to full-width and cuts at a word. Check it by booting the BIOS with no disc and the card inserted.

## Emulator, QA and release

- **Emulator:** stock PCSX2 through `emu.py game.iso` (`emulator-qa.md` §PCSX2). It needs a real BIOS (`fetch_emu.py ps2-bios`), has no Lua, and its frame timing is wall-clock unless `--speed/--clock` is used, so routes wait on screens. Use `--pnach` cheat files and `ps2.Pine` RAM pokes for warps (`emulator-qa.md` §Debug tool has the PS2 warp patterns). Japanese games confirm with **circle**: `--mash-key` already defaults to circle for PS2. Many games read the left stick for walking (`lup ldown lleft lright` in routes); the d-pad may only work in menus.
- **Release:** xdelta3 against the original `.iso` (a DVD is up to 4.7 GB; edits that stay inside their files keep the patch small). README lists the base image's Redump hash and says the patch needs an unmodified dump. Players use PCSX2, or real hardware through OPL, which loads the same `.iso`. Ask the user before promising that hardware works.
