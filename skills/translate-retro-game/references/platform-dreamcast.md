# Dreamcast notes

From two games. Facts tagged with a game are that game's; check them in recon.
- **NDT** (Net de Tennis, Capcom 2000): a native SH-4 title, taken through every phase: ~830 executable strings, graphics text, network play revived on a home-made server, released as an xdelta3 patch of track03.
- **RJ** (Rune Jade, Hudson 2000): a Windows CE title, script and code in one PE. Full translation with variable-width font, English keyboard and a player-chosen server address, all seen running in Flycast.

Neither has been tested on a real console or an optical drive emulator. **(unverified)** marks what was read or inferred but not run.

Tools, all in `$SKILL/scripts/`: `gdrom.py`, `sh4.py`, `sh4asm.py`, `pvr.py`, `flycast.py`. The first four have `--selftest`; `flycast.py --selftest` covers only its route parser.

## Disc

- **A dump is a `.gdi`** plus one file per track. Line 1 is the track count, then `number LBA type sectorsize file offset` (type 4 = data, 0 = audio). Both games:

  | Track | LBA | What it is |
  |---|---|---|
  | 1 | 0 | low-density data track for PCs; leave it alone |
  | 2 | 450 (NDT), 600 (RJ) | warning audio; leave it alone |
  | 3 | 45000 | the game: raw 2352-byte Mode 1 sectors, ISO9660 volume at sector 16, **extents are absolute LBAs** (subtract 45000) |

- `gdrom.py info|list|x DISC.gdi` first. Compare a fan-patched disc with the original file by file before believing what it is said to contain: RJ's 2021 English disc was thought to carry netplay changes, and the comparison (9 of 3,428 files) showed text and textures only.
- **IP.BIN** is the first 16 sectors of track 3 (`gdrom.py ip`): product number, version, region, and the boot file name at +0x60. `gdrom.py info` prints them. Bit 0 of the peripherals field (+0x38, hex text) says Windows CE: set on RJ, clear on NDT.
- **Rebuild:** `gdrom.py build DISC.gdi OUT --put PATH=FILE ..`, or `gdrom.build_track(orig, out, {path: bytes})` from the build script. It rewrites a file in place when it fits, relocates it otherwise, fixes the directory record (both endians) and regenerates EDC/ECC for touched sectors only. New files can go into an existing directory.
  - **Identity:** `gdrom.py verify` recomputes sampled sectors' EDC/ECC and compares with the dump (300 of 300 on both games).
  - **Both tracks were already full** (504,150 sectors, up to the last LBA of the high-density area, 549,149). Appending a grown file makes a track no GD-ROM could hold. Flycast runs it, and NDT shipped that way. `--gap` instead uses the zeroed sectors between the directories and the first file (RJ ~270,000 sectors, NDT ~470,000), so the track keeps its length. RJ boots and plays from a `--gap` build whose main program was relocated there.
  - **Growth needs name-based file access.** NDT ran with many relocated files, but it also had its own file table in the executable with each file's rounded size and first 32-bit word, and refused a file whose first word differed. If a replaced file is rejected or loads garbage, search the executable for its name and its old size.
  - Discs with CD audio spread the data over track 3 and the last track; `gdrom.py` refuses them. None was available to test.
- **Never write through a hard link:** test folders that link the original tracks to save 1.2 GB share their bytes. `gdrom.py` deletes the output file before writing; do the same in your own tools.
- **Release:** xdelta3 of track03 only; tracks 1 and 2 stay the player's own. List SHA-1s for all three, and for the patched track.
- The **web browser** on network discs (Dream Passport: `*_DP.BIN`, `DPETC`, `DPFONT`, `DPTEX`) is a separate Sega program with its own text and textures. Decide early whether it is in scope. NDT swapped in the English version from another game's disc; those files are Sega's, so keep them out of git.

## Native titles (1ST_READ.BIN)

- Loaded raw at `0x8C010000`, no header, no relocations, no symbols. On NDT's GD-ROM it is stored plain (the scrambling that homebrew guides describe is for CD-R boots **(unverified)**).
- **Pointers come in RAM mirrors:** `0x0C......` and `0x8C......` are the same memory (`0xAC......` uncached). NDT ran at 0x8C and stored 0x0C pointers in its literal pools, so a search for one form finds nothing. `sh4.py refs` tries all three; keep the original's form when you rewrite a pointer.
- **Text** sat in the executable as NUL-terminated Shift-JIS, reached by 32-bit pointers in tables and literal pools. Relocating a string means rewriting every word that points to it. Watch for pointers into the middle of a string before reusing its space.
- **Free space NDT used:** tails of shortened strings, padding between the image end and the start of BSS, and **code made dead by other patches** (962 bytes of modem driver held all the network shims). Check that nothing still refers to a pool word inside the "dead" range.

## Windows CE titles (0WINCEOS.BIN)

- The boot file is the CE kernel; the game is an ordinary **SH-4 PE** (RJ: `WINCE/RUNE.EXE`, image base `0x10000`, relocations stripped, all addresses absolute) with DLLs beside it. `sh4.py info` prints sections and imports.
- **`.pdata` lists every function** (8 bytes: start address, then prolog length:8, function length:22, flags:2), so function bounds are known without symbols. `sh4.py func` uses it. Import thunks aren't in it: look up `imp NAME`, then `refs` the thunk's address to get the callers.
- COREDLL is imported **by ordinal** (RJ: 1063 strcat, 1066 strcpy, 1068 strlen; float and integer helpers at 2000+ are the compiler's runtime). `sh4.py` names a few; confirm the rest by how they are called.
- **Script and text may be PE resources** (RJ: `MYRES/MAIN_ADO`, 350 KB of bytecode, plus its label table). A same-named file on the disc was an older build. Compare the two before choosing one, and prove which is read by changing it.
- **Room for code and text:** the header had space for one more section entry (table ends 0x330, headers 0x400) and `.rsrc` was the last section. A new RWX section far above `.rsrc` (RJ: `.patch` at RVA 0x300000) is accepted by the CE loader, and `.rsrc` can be rebuilt bigger below it. Virtual address = image base + RVA, file offset = RVA − section RVA + raw pointer; mixing them up is the usual slip.
- The PE header's checksum was 0, so nothing to fix there.
- **Bytecode that moves: hunt for absolute positions before anything else.** RJ's script refers to labels by number, except its two "on variable goto/call" opcodes, which hold the page and offset of the code behind their table (9 in 350 KB). Missing them gave symptoms far from the cause: dead menus, lost backgrounds, a hang while loading. Tests that found it, in order: junk appended at the end (fine), one no-op word inserted early (fine!), a whole 8 KB page inserted (broken). Always test a big shift, a small one can hide in padding.
- **Extractor blind spot:** newline is the word `000A`, so "no zero byte inside a string" dropped every string with an inner line break. Afterwards scan the parts the parser calls *code* for kana.
- Windows CE discs can ship `.MAP` files that name every function of the DLLs.

## SH-4 code

- **Disassemble with `sh4.py`** (capstone): `dis`, `func`, `refs VALUE` (literal words and the `mov.l` that loads them), `imp`. Constants live in **literal pools between functions**, loaded by `mov.l @(disp,pc)`. A constant search therefore finds the pool word first and the code second; `mov.w` pools hold 16-bit values, **sign-extended**, that a 32-bit search never finds (RJ's port number 9500, most struct offsets).
- **The best patch is often one pool word:** repoint the literal that a `jsr @rN` loads, and the call goes to your shim with no instruction moved. A word can serve several loads: list its loaders (`refs`) before changing it.
- **Assemble shims with `sh4asm.py`**, not by hand. Its subset covers what both projects needed; add opcodes there, with a `--selftest` line. Rules it enforces or that bite anyway:
  - the instruction after `bra bsr jmp jsr rts bt/s bf/s` runs **before** the jump; no branch or PC-relative load may sit there;
  - `mov.l` literals must be 4-aligned and within 1020 bytes ahead, `mov.w` within 510, `bt/bf` ±256 bytes, `bra/bsr` ±4 KB. Reach further with `mov.l @lit,rN; jsr @rN`;
  - 8-bit immediates sign-extend (`mov #200,r1` is −56); `cmp/eq #imm` and `tst/and/or #imm` work on r0 only; so do the byte and word `@(disp,rN)` forms;
  - **Windows CE and other Microsoft-compiled code: leave 16 bytes on the stack around every call from a shim** (`add #-16,r15` .. `add #16,r15`). The callee stores r4-r7 there; without the room it overwrites your saved `pr` and registers. RJ crashed only when a menu line wrapped, so no smoke test saw it;
  - registers r0-r7 are free in a called function, r8-r15 must be kept, arguments are r4-r7 then the stack, floats fr4-fr11, result r0/fr0. Save `pr` before any nested call;
  - FPU opcodes change meaning with FPSCR.SZ/PR.
- **Patch list with the original bytes:** each patch is (address, expected bytes, new bytes, note), and the build stops when the expected bytes aren't there. It caught wrong bases and double patching.
- **Decompile everything once** with Ghidra (language `SuperH4:LE:32:default`) and search the text: on RJ (4,750 functions, 10 failed) it was much quicker than reading listings. A PE imports and analyses by itself; for a raw binary set the base to 0x8C010000 **(raw import not tried)**.
  - **JDK 25 breaks Ghidra 11.4 headless scripts:** the import works, then every Java script fails on an OSGi `osgi.ee` "UNKNOWN" error; `-Djava.specification.version=21` doesn't help. Either use JDK 21, or skip the script system: `$SKILL/assets/ghidra/DecompAll.java` is a plain class on Ghidra's API that creates a function for each `.pdata` entry and writes all decompiled C to one file. Import with `AnalyzeHeadless`, join the jars of `Ghidra/Framework/*/lib`, `Features/Base/lib` and `Features/Decompiler/lib` into a classpath, `javac` it, then `java -Xmx1500M --add-opens java.base/java.lang=ALL-UNNAMED -cp "<jars>;<classes>" DecompAll PROJDIR PROJECT PROGRAM out.c 2`. Two threads and 1.5 GB were enough.
  - The decompiler prints pool loads as `DAT_xxxx` and splits float pairs into `CONCAT44`; ignore the FPSCR branches. A small script that replaces each `DAT_` with its value or string makes the output searchable.
  - A killed run leaves `PROJECT.lock` files; remove them only when no Java process has the project open.

## Emulator and QA (Flycast)

`flycast.py GAME.gdi --out DIR --route F --sheet` (Windows; `fetch_emu.py flycast` gets v2.5, the version used so far). It isn't behind `emu.py`, and `play.py` doesn't know it. No BIOS file was needed.
The script in this skill is both projects' driver with a new command line and route parser. The capture, sync and Lua code are unchanged, but the skill copy itself hasn't been run against the emulator yet: do the `--smoke` check first.

- Flycast loads `flycast.lua` from its folder. The script counts `vblank` callbacks, presses buttons and asks the driver for shots, so **routes are frame-exact**. Steps accept `120 -` / `5 start` like the other drivers; see `--help`.
- **One folder per simultaneous run** (`flycast.exe`, `emu.cfg`, `data/`), chosen by `--emu` or `FLYCAST_DIR`. The Lua file, VMUs, flash memory and states all live there, so state carries over between runs: keep a clean copy for "new console" tests. Seven ran side by side.
- **Speed:** `--fast` presses Space, the fast-forward toggle, after the window opens (RJ boot route 32 s against 54 s). Turning off vsync or the audio limiter in the ini did nothing.
- **States:** `save N` / `load N` route steps. They must run in Lua's `overlay` callback: called from `vblank` they deadlock. A state holds the old executable; cold-boot after every code, font or graphics change.
- **Close it cleanly.** The driver sends WM_CLOSE. A kill loses buffered VMU writes (a save without its FAT entry reads as corrupt) and the flash file, which gives the console a new ID on every boot (NDT: "This is not the console you registered with").
- **Pitfalls:**
  - end routes with `30 -` then `exit`; an exit right after a shot got lost and the run idled to its timeout;
  - a stuck Flycast (one thread, can't be killed) blocks later runs in the same folder and keeps its UDP ports. Copy the folder and go on; no reboot needed;
  - when the display sleeps, shots are black and runs desync;
  - killing the driver (`timeout`, Ctrl-C) leaves its Flycast running: look for it by PID afterwards;
  - after `load`, wait about 400 frames before the next input;
  - menus drop short presses on network screens: leave 60-90 frames between them.
- **VMU:** card images are `data/vmu_save_A1.bin` (128 KB, 256 blocks of 512). Block 255 is the root: FAT location and size, then directory location and size, as 16-bit words from +0x46; directory entries are 32 bytes and the directory runs downwards. A save's header starts with a 16-byte description and a 32-byte title, both Shift-JIS: translate them, padded with spaces to their full length.
- **RAM:** `dump` and `poke` route steps use the 0x8C addresses. Main RAM is 16 MB.
- **Texture dumps:** `--cfg config:rend.DumpTextures=yes` writes each texture drawn, which tells you size and format for headerless data.
- **What draws this label?** Route the sprite function's pool words to a logging shim that appends texture, position, UVs and the caller (`pr`) to unused RAM, then `dump` it. On NDT this gave every label's rectangle without reading the menu code.

## Graphics

- **PVR files** (`GBIX` + `PVRT`): `pvr.py info|png|sheet`. Pixels are ARGB1555, RGB565 or ARGB4444, in one of these layouts:
  - **twiddled** (Morton order, x in the odd bits; a rectangle is a run of squares);
  - **VQ**: a 2 KB codebook of 256 2×2 blocks, then one index byte per block, twiddled (RJ: 558 of 577 textures);
  - linear rectangles; mipmaps come before the main image.
- **Write back with `pvr.py put`:** same size and byte count, untouched pixels keep their bytes (identity checked on 146 RJ textures, all twiddled or VQ; twiddled rectangles, linear, small VQ and mipmaps were only tested on synthetic data or not at all). For VQ it reuses the existing codebook and prints the worst error. If that is large, write a new codebook or store the texture as plain twiddled, if the game takes its layout from the header **(unverified)**.
- **Headerless textures** inside archives (NDT: Capcom `.SLW`, an LZ of 16-bit words holding raw VRAM images): `pvr.py raw --at --size --fmt`. A twiddled 2N×2N texture is byte-identical to its four N×N quarters in a row, so size can't be read from the bytes: match against Flycast's texture dumps.
- **1-bit alpha (1555)** ruins smoothed small text. Draw hinted 1-bit glyphs with a 1-px drop shadow; outlines at 10-11 px fuse the letters.
- Textures may be stored upside down; compare with a dump before drawing.
- Menu labels are cut by UV rectangles held in the executable, so a longer English label can be widened or moved to free texture space (`graphics.md`). NDT's user preferred that to squeezed letters: one font and size per screen.

## Fonts and VWF

- Expect Shift-JIS turned into a glyph index in **JIS row order**, full-width cells, and often an ASCII → full-width conversion before drawing.
  - NDT: `S24RM04.FON`, 160-byte records (JIS column and row, header, 24×24 at 2 bpp). Row 0x29 already held half-width ASCII at half advance, so its fix was to turn two conversion routines into plain string copies.
  - RJ: one 1024×1024 VQ texture, 16×16 cells, 64 a row, 3,573 cells used and 523 free; a 16-bit table maps code to cell.
- **VQ font atlas:** RJ's codebook contains all 256 combinations of its four alpha levels, so new glyphs go into free cells without loss. Check yours: 2×2 pixels × 4 levels fits exactly 256 entries.
- **Look for more than one text path.** RJ has a typewriter for script windows and a separate string printer for menus, each with its own advance and wrap. Give both the same width table. Then check what else assumes 2-byte characters: keyword highlighting stepped 2 bytes at a time, number padding used spaces as wide as digits, and centring multiplied the string length by a fixed cell.
- RJ's solution: send ASCII through an unused Shift-JIS row (0x85) whose table entries point at the new cells, so the lookup code stays as it is; replace only the advance, and wrap at words at run time by measuring the next word. Then translators need no line breaks. Keep the game's extra letter spacing for 2-byte characters only.
- **Every length count is a layout bug in waiting.** RJ's script sizes, centres and places the Yes/No frame of message boxes from "characters in this string" (bytes / 2). One replaced call that returns pixels divided by the cell pitch fixed all boxes, and leaves 2-byte text as it was. The pitch includes the letter spacing (19 px, not 16). The message log had its own 17-character cutter. Also fix number variables that are converted to full-width digits.
- **Look for a letter limit per text object** before translating: English needs about twice as many letters as Japanese. RJ's vertex buffers were sized in its constructor (a drop shadow counts double) and the draw routine dropped the rest without a trace, including the Yes/No row. One patched constructor doubled them all. The symptom is text cut at the same count (160, 320, 30) in unrelated windows.
- **Spaces use up letters too.** Indents made of narrow spaces (5 per Japanese column) cut RJ's staff roll at 320; pad with 2-byte spaces and let the text check count letters including spaces.
- **Swapping in the English Dream Passport 2 (Sonic Adventure 2)** works when the Japanese disc also has `2_DP.BIN` (version 2): replace 2_DP.BIN, DPETC, DPFONT, DPTEX and adapt DP2.INI. It lacks the Bookmark, Jump and Add bookmark items of the Japanese one.
- **Boxes with literal sizes in the script:** let the build compute columns, rows and missing newlines from the English (Japanese pieces that fill a row carry no newline, so English ones get glued together).
- A debug gallery draws every text in one window size: before calling text too tall, compare its rows with the Japanese rows.
- Check choice windows by tool: rows after wrapping, and the position of blank lines, must equal the Japanese (the cursor's rows are constants).
- Text positions are often per-line x values centred by hand for Japanese; recompute them from English widths in the build (NDT: 99 dialog lines).

- **Text gallery:** let a debug build replace the script behind an always reachable button (RJ: Start in town) with a player for chosen texts or labels. It showed any line of the game in its real window within a minute of booting.

## Network play

Most online Dreamcast games lost their servers, so expect the user to ask.

- **Map it first:** host name or IP string, port (often a `mov.w` literal), who calls `gethostbyname`/`connect`, and whether matches are peer-to-peer. NDT: one TCP lobby link over PPP, then a **direct modem call** between consoles. RJ: the IWANGO lobby DLLs, with IP and port copied into a struct by one function.
- **Test against your own server only.** Flycast's built-in DNS pointed NDT's host at a public revival server, and one test run registered junk players there. `flycast.py` sets the DNS to 127.0.0.1 unless you pass `--dns` (127.0.0.1 is new; both projects' runs used the PC's own adapter address with a small DNS server on it).
- **Player-chosen server:** reuse a text field the game already saves instead of building a screen. NDT parses `host[:port]` from the registration form's phone field, in a shim that replaces the `gethostbyname` pool word: a dotted IP returns a fake `hostent` with no DNS query, a name goes to the real call, anything without a dot keeps the original host. Check the form's own validation (NDT's e-mail field refused entries without `@`) and field length.
- **Modem-to-modem links can't work in Flycast** (its modem is a PPP gateway only). NDT kept PPP and the lobby socket up, pointed the modem driver's read/write/status/count calls at socket shims, and had the server relay the bytes. Then the game's teardown had to run after the match, or the redial hung forever.
- **Two consoles on one PC:** identical routes use the same UDP source port and the second one's DNS fails; start one route ~100 frames later. Give each its own Flycast folder with its own flash (console ID).
- **RJ:** a menu item "Server address" opens the game's own on-screen keyboard; `address[:port]` is checked, kept in unused bytes of the system save, and an empty entry restores the original. The lobby library skips Sega's dead login when the service type is empty. Flycast's default flash already holds a usable provider entry, and its modem reaches local addresses. A library event can arrive at more than one stage: the first hook acted too early.
- Write the protocol down with a confidence mark per line, taken from the client's parsers. Log both directions on the server, and answer *every* request: an unanswered one shows up as an endless "please wait".

## Dead ends

- Looking for netplay code in a patched disc without comparing its files (RJ).
- Ghidra scripts on JDK 25 (above); Flycast ini settings for speed (above).
- Putting the address in an e-mail or name field that the game validates.
- Killing Flycast to end a run.
