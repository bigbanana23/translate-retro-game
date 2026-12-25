# PS2 lessons for translate-retro-game (from the first full PS2 project)

Source project: Summon Night EX-These: Yoake no Tsubasa (PS2 DVD, SLPS-25528; Flight-Plan / Banpresto 2005), Japanese
to English, phases 0-8 done between 2026-11-02 and 2026-11-17 (release not yet made). Action RPG: ~16.5k unique
script lines in a bytecode VM, ~1.8k ELF strings, ~330 texture-text targets, 16 movies with burned-in text.

`platform-ps2.md` was written before any PS2 project ran end to end. Everything below was learned on this one. Each
section names the skill file it belongs in; facts are general unless marked "(SNEX)", which means a value from this
game given as an example. The SNEX repo holds the tools named here (`tools/*.py`) if code is wanted.

---

## platform-ps2.md

### Disc and archives
- **Check how files are opened before planning growth.** SNEX opens every archive by name (`00.DAT;1` strings in the
  ELF, no start LBA as a 32-bit word anywhere), so `iso9660.patch` moving a grown file to the end of the image works:
  proven by appending 00.DAT one sector larger, zeroing its old sectors, cold-booting and warping into a chapter.
  Do this test in phase 3; it settles the space question for the whole project.
- **Containers with a unit shift.** The game's archive: `u16 count (incl. an end sentinel), u16 1, u32 shift`, then
  `count x {u32 start, u32 length}` in units of `1 << shift` (11 = sectors at top level, 4 = 16 bytes nested), plus a
  second "small" form (`u32 count, u32 shift; u16 start, u16 length`). Nested containers are stored padded to the
  parent's unit, so a rebuild is a prefix of the stored bytes. Identity-test **every container at every nesting
  level**, not only the top-level files; then a per-leaf write log (below) keeps the identity guarantee for leaves
  nobody edited.
- No compression anywhere in this game (script text, textures, font all raw). Don't assume LZSS on PS2.
- Voice banks (`SVnn.DAT`) were the same container with raw PS-ADPCM leaves: list them in recon and skip them.

### Executable, free space, new code
- **The ELF may have an empty second PT_LOAD.** SNEX's did: new code and relocated strings went into it, appended at
  the end of the file (vaddr 0x5C0000, above bss end 0x5BE980). Check `readelf -l` for a zero-size PT_LOAD before
  hunting caves; adding one is also possible.
- **Prove RAM is free by scanning every savestate**: read `eeMemory.bin` of all regen states (80 on SNEX) and keep
  ranges that are zero in all of them. Python 3.14's `zipfile` reads the zstd-compressed `.p2s` members directly.
- **`$gp`-relative globals are everywhere** in SDK-built games: most engine structures were found as
  `*(gp - 0x7xxx)`. Take `$gp` from `.reginfo` or crt0 and annotate the disassembly with it.
- **Write your own small MIPS assembler for patches.** keystone's output changed between calls in one process
  (`jal` came out as `lw $t9,($gp); jalr $t9`). A ~300-line two-pass assembler for the needed subset (no pseudo-op
  expansion, delay slots as written) is deterministic and testable.
- **Log every ELF write and run romdiff against the clean ELF in the build**: ~100k changed bytes over 4,159 writes,
  all logged; only the appended segment is a free range. The same for archives: a per-leaf writer log that fails the
  build on a changed leaf with no writer or two writers.

### Script engines (bytecode VMs with inline text)
- **Generate the operand spec from the interpreter, not from the data.** Every handler in the opcode tables only
  called two operand readers (expression, string), so recording which reader each of 410 handlers calls, in order,
  gave the full instruction format. Result: all 328 script files decode with every non-zero byte inside an
  instruction and re-encode byte-identically.
- **Find out whether scripts may move.** Inline text means growing a string shifts code, which is only safe if
  nothing outside the file holds an offset into it. Evidence that settled it on SNEX: (1) disassembly showed only
  jump / jump-if / call / return / thread-start write a pc, all from in-file operands; (2) no offset table in any
  leaf or the ELF; (3) every script shifted by 0x40 bytes with targets remapped booted and played. With that,
  insertion = relayout each file with English inline and remap every target. Far simpler than slot/pointer schemes.
- **"Unreferenced subroutines" may be a shared library compiled at the same offsets in every file**, called from
  other files. Count reachability across files before calling code dead.
- **Scripts load into fixed RAM windows.** A grown file must stay under the next window (SNEX: field script <
  0x36000 bytes). Over-long files move their longest strings to an overflow table in free RAM, reached by a tagged
  operand that a patched string reader follows.
- **More lines than the Japanese**: when a message is a self-contained run (open, lines, wait-for-button with no jump
  landing inside), extra English lines go into continuation boxes by repeating the game's own "wait, same speaker"
  instruction. 82% of SNEX runs qualified.

### Text rendering: fixed 24 px cells, u16 units
- **Shift-JIS-only engines walk text two bytes at a time everywhere.** A VWF that encodes **two ASCII letters per
  2-byte unit** leaves every strlen, copy and layout loop working unchanged. Rule: a unit's two letters must fit the
  old cell (24 px) because one-unit objects are cell-sized; insert a zero-width PAD byte (0x7F) before a letter that
  would overflow its pair. Keep `printf` conversions (`%s`) whole on an even offset, or sprintf prints "Obtained s!".
- **Glyphs for English can go into unused font cells** (SNEX: Greek and Cyrillic, 94 cells) at the font's cell size;
  the renderer hook draws ASCII pairs at their own widths into the same atlas slot.
- **Find per-character layouts by their step constant**: `lui rX, 0x41C0; mtc1` is 24.0 (also 28.0 = 0x41E0 for
  enlarged narration). Each site is an x advance to hook with a width lookup; other hits are y line feeds or grids.
- **Text-object slot pools**: the font has a fixed pool of atlas slots by capacity (SNEX: 120 x 1 cell, 20 x 8,
  10 x 14). An object takes the first free slot big enough; text longer than the largest slot **draws nothing**
  rather than clipping, and screens that keep objects alive (a title help line under its submenus) starve later
  ones (gallery comments drew empty). Count used slots per screen from a RAM dump before choosing object sizes.
- **Fixed object arrays overflow silently**: help boxes made one object per character into arrays of 36; object 37
  overwrote the next structure (crash in an unrelated 3D routine, or a hang). Even with a VWF, budget such boxes in
  units, not pixels.
- **Code that sizes or centres by `strlen * 24`** (windows, centred narration, two-column menus split by unit count)
  needs its own hook to use pixel width; each showed up as off-centre or clipped English in the marker tour.
- Full-width markup characters can be live control codes (［ ］ switched the typewriter to 1.28x size; ＠ marked
  choice lines in system dialogs). Keep them as Shift-JIS units in English.

### Memory card browser title (icon.sys)
- Confirmed and sharpened: in the BIOS 1.70 J browser **a title containing any ASCII byte shows nothing at all**, and
  **only 16 characters a line are drawn**. Templates in the ELF must be full-width Shift-JIS; code that strcats a
  place name into the title needs a hook that converts ASCII to full-width and cuts at a word. Boot the BIOS with no
  disc and a card to see it (SNEX `tools/debug/browser.py`).

### Graphics (not TIM2)
- **SNEX has no TIM2 at all.** Textures were the game's own file holding **GS upload packets**: per image a GIF tag
  (A+D) with BITBLTBUF (PSM in byte 7), TRXPOS, TRXREG, TRXDIR, and TEX0. Recipe for an unknown format: search leaves
  for the GS register ids (0x50 BITBLTBUF, 0x51 TRXPOS, 0x52 TRXREG, 0x53 TRXDIR, 0x06 TEX0) as 64-bit A+D pairs;
  the data offset/size sit beside them. Pixels were linear (host-to-local), CSM1 palettes, alpha 0x80 opaque.
- **Separate layout files (no pixels) hold every sprite's position.** Labels are drawn from their top-left at the
  layout's x, y; anchoring differs by screen. Patch positions in the layout data (build-time table) instead of code.
  Wrong early notes ("centred on an anchor", "no offsets") came from a misparse: parse the layout fully first.
- **Growing a texture file can break other graphics.** Files load back to back into a RAM heap and VRAM is allocated
  at run time; +46 KB on one texture file made every number on a menu draw as blocks after visiting another screen
  (+19 KB was fine). Pack resized pixels into the freed blocks of the old images first; append only the rest.
- **Per-glyph tile textures** (area titles drawn one 48 px tile per kana): ink in a gap between tiles is never
  drawn, and lettering crossing a tile edge shows a 1 px seam (the GS filters edge texels against transparency).
  Re-space tiles in the layout to overlap 2 px and draw the lettering across them. Keep a 1 px clear margin on
  every sprite texture.
- **Hide layers by zeroing scale in the RAM copy of a layout** after a screen is up: isolates what is a layout sprite
  versus code-drawn (text, digits, HUD), and exposes the real background assets (SNEX's menu brick wall turned out
  to be ten puzzle-piece textures composed by a layout).

### Video (PSS)
- `platform-ps2.md` says PSS audio is ADPCM: on SNEX it was **16-bit PCM** in private stream 1 (`SShd` header,
  format 1, 48 kHz, 2 channels, interleave 0x200; `SSbd` + samples). Check the `SShd` format word.
- **Re-encode recipe that played on the console player** (SNEX `tools/pss.py`): libavcodec MPEG-2 through PyAV, coded
  like the original (8-bit DC, intra VLC 1, non-linear q-scale, the original sequence header's aspect / rate / VBV
  fields), closed GOPs, same GOP structure; then **remux into the old video packets** so file size, pack headers
  and every audio byte stay where they were, with timestamps re-stamped. Pad each GOP with zeros up to where the old
  stream's picture of the same number started, so no picture arrives later than the player expects. Choose the
  quantiser **per GOP** from a ladder (encode once per level, take the finest that fits each GOP): one quantiser for
  a whole movie went coarse everywhere because of one busy stretch.
- **Removing burned-in text without inpainting**, in order of preference:
  1. a textless version of the same movie (SNEX's opening existed twice, with and without credits: frame-aligned);
  2. sibling movies with the same art (11 chapter cards: clean plate = weighted mean of the 11 un-composited movies);
  3. a background that moves predictably (a panning painting: build a panorama per painting; a vertical scroll at a
     constant speed: the pixels under the text were in view k frames earlier);
  4. un-compositing: fit the text layer's opacity / blur / slide per frame and subtract it.
  Measure the original's text animation (fade frames, zoom 1.09 -> 1.00 over 28 frames, slide curves) and give the
  English the same; reviewers spotted ghosts in the first frames when the zoom was missed.
- **Lettering left in place leaks into reconstructions**: unlisted text on one card (English small print) went into
  the panorama and smeared onto another card of the same painting. Mask all lettering, replace only listed lines.
- **Run speech recognition on every movie's audio** (faster-whisper large-v3 in a throwaway venv; feed it samples).
  SNEX's hero-intro movies held a 9-line narration that is in no script file; it became hard subtitles. Whisper
  starts lines up to 0.4 s early (once 1.4 s): check times against the 300-3400 Hz envelope.
- Long movie work is memory-heavy: one movie per process, cache intermediate pieces with a stamp of the inputs, and
  check for a still-running job before starting another (two loops collided on one cache file).

---

## emulator-qa.md (PCSX2)

- **Warp to a chapter** by patching the immediate that New Game passes as the first event id, then starting New
  Game from the title: the game plays the chapter's own cards and intros. **Warp to a map** by writing a few
  script-VM instructions (cleanup ops, change-map, end) into free RAM and pointing the running field-script slot's pc
  at them. Poke the slot, not the context it is copied into each frame.
- **Events skipped by a warp leave story variables unset**; on SNEX the chapter variable picks each field's scenes,
  so warped fields sat idle on a black or white screen until the warp set it. When a warp lands on a flat screen,
  look for the variable the skipped event would have set before adding fade-in workarounds.
- **A show-on-demand tool** (SNEX `tools/gate.py --show KIND`) runs one text op (signpost, popup, choice, speaker
  name, save prompt, narration band...) with ruler text in an idle field via the same snippet mechanism. It measured
  every box's width in a minute each and later reproduced every reported layout bug. Build it with the warp tool.
- **Late pokes and pnach for unreachable graphics**: a warp scene key that writes RAM after the screen is ready
  showed cut content (an unused shop tab, a tag no monster uses) for coverage; pnach lines that turn a load into a
  constant forced boot-time screens (memory card full). A QA-only image variant played an animation no code path
  calls. Mark these as "shown by poke" in the coverage list.
- **Savestates hold the ELF and the disc's cached file offsets.** After any rebuild, a state from the old build
  crashed on the next map change ("Jump to unaligned address"). Regenerate states for every build before
  map-changing warps; text in the ELF (menus, names) only changes after a regen too.
- **The game reads the memory card once at boot and keeps what it found**: a state made with one card reports a
  different card as unformatted. Card scenes cold-boot with their card fixture.
- **Title attract modes show screens nothing else shows** (SNEX's health notice appears after 18 s idle on the title
  menu). Idle the title before calling a texture unreachable.
- Fast-forward details on top of the existing notes: the game's frame counter stops during movies, so movie shots
  fall back to wall-clock; a movie started from a field snippet made PCSX2 exit afterwards (frames kept); a warp's
  "is the screen black?" fallback must be off for movie scenes (it took the movie's black frames for a dark field).
- **Mash timing at speed**: a 6-frame hold polled in real time at speed 8 often misses; and with `--every` at or
  below `--mash`, circle never fires. Use explicit key routes for paging through multi-page screens.
- A graphics coverage tracker worked well for the phase 8 exit check: a TSV of (target, build, shot, note) with later
  rows overriding, a script listing targets not yet seen on the current build, and a named-shot tool (scene + keys +
  RAM pokes). 330 targets were closed in ~6 sessions this way.
- Claude Code stops long background jobs on low host memory: break regen tours and encodes into resumable pieces.
- `warp.py --out` is the scene folder itself; clear old frames before a run or sheets mix two runs.

---

## graphics.md

- **Original ground first (user ruling, held all project):** before generating or blending any background behind
  redrawn text, search every decoded texture for the clean ground (a sibling screen, the same backdrop without
  headers, a twin card). Only if none exists, rebuild from the same texture's own clean pixels. Synthesized plates
  (row ramps, diffusion fills) over textured art read as blur and were rejected.
- **Measure the original lettering layer by layer** before drawing: walk in from the clear pixels (transparent
  sprites) or out from the fill (opaque art), one colour per step; the extra width bottom/right is the drop shadow.
  Then draw at 4x with exact outline rings from a distance transform. "As original as possible" (font style, fill,
  outline colour / width, shadow) was the user's bar, and measured values fixed inverted options rows, missing
  outlines and wrong fills that eyeballing had missed.
- The game's own Latin (HUD "Lv./HP", banners) is the best font reference. A VAG-Rounded-like heavy rounded sans
  matched Nunito Black (OFL); bold serif cards matched Liberation Serif Bold; squarish credits matched Oxanium.
- **Help / tutorial pages with screenshots inside** (the hardest graphics on the project, three rounds):
  - Rejected: erasing Japanese inside the embedded screenshots (smearing), pasting art from old pages (solid
    bubbles, cut corners, ghosting), redrawing the developers' highlight frames round wider English tabs (reverted).
  - Accepted: rebuild the empty page (background from the game's real assets; consensus over all pages for the
    frame and text box), paste real English screenshots taken in game in a drawn border, draw callouts, bubbles,
    arrows and lettering fresh, sized for the English; zooms cut from our own screenshots; icons from game textures.
    Gameplay frames the debug tool can't produce may be cut from the Japanese page (user ruling).
  - Shadows: one drop shadow per component, cast outside its whole footprint, never onto its own colours.
- **Pages that exist at two sizes** (640 and 512 wide): draw at the larger size and BOX-downsample. LANCZOS left halos.
- Insert into **every copy** of a texture (same pixel block in several files, palette variants too) and keep the
  file's palette; unchanged pixels keep their index.
- Name spelled one kana per slot (a summon's "true name" collected one fragment per kana): English letters don't
  split per kana. Split each English name into one piece per kana (≤ 3 letters, approved by the user as a list) and
  hook the screens to centre/squeeze a piece per slot.
- Title logos: measure each layer (outline, inner line, gradient, rim/glow alpha by distance) and rebuild the
  derived textures (silhouette, glow) from the new logo with the measured rule; the logo also appears inside movies,
  where only the pixels the English changes should be replaced.

---

## pipeline.md / translation.md

- **Budgets per form, measured in pixels in game**, then a wrapper that word-wraps unbroken English per row. Two
  rules found by the tours: the page-advance icon sits at the end of the last line, so every 3rd dialogue line is
  shorter (300 vs 336 px); and a 4-line row splits into a continuation box mid-sentence, so lint "line 3 of a box
  ends a sentence" (131 rows rewritten). A balanced wrap (narrowest cap keeping the line count) removes one-word
  last lines.
- **Marker filler must obey each row's budget**, or the marker tour reports overflows that are only filler.
- Lines unreachable by a strict walk were real story lines in samples: translate everything.
- **A whole-script story pass after translation** (the script laid out once per row in game order, one reviewer per
  chapter) caught what batch review can't: wrong pronouns for characters revealed later, sarcasm for an apology,
  broken gag pairs, register drift. 110 rows fixed.
- Games where the player picks one of two leads: almost every event exists twice with lines mirrored. Translate
  pairs together (same facts, each voice). Rows shared by different speakers need speaker-neutral English.
- The Edit tool strips trailing whitespace: rows whose English must be `' '` or whose Japanese ends in full-width
  spaces need a scripted write from the Japanese.
- Map-screen and save-list fields with a fixed width took short forms only by user ruling, listed as glossary
  exceptions the lint accepts; engine work (squeezing a name by x scale) came first.

---

## SKILL.md / process

- Phase cost on a large PS2 RPG: recon to marker build ~5 days; translation of 16.5k lines with parallel agents ~1
  day; graphics, help pages and movies ~8 days, by far the largest share; QA coverage ~3 days.
- The user gives feedback as numbered N-point lists after looking at shots. Answer point by point with an in-game
  shot per point; most rounds were 4-11 points.
- Ask before redrawing beyond what was asked: a well-meant improvement (frame bulges) was reverted.
- Playtester subagents can't write report files (writes refused): have them report in their reply.
- A usage limit stopped running agents once; `SendMessage` resumed them with no lost work.

---

## cases.md (by symptom)

| Symptom | Cause | Fix |
|---|---|---|
| English text object shows nothing at all | longer than the largest text slot / object capacity | pixel-measured cells, cap at the largest slot (clip instead of vanish) |
| Some list entries empty only after another screen was opened | that screen kept its text objects and took the big slots | smaller objects for the long-lived text |
| Crash or hang opening a page with long help text | per-character object array (36) overflowed into the next structure | budget in units; hook layout by width |
| "Obtained s!" | VWF pair PAD split `%s` | keep conversions whole on an even offset |
| Menu digits turn to blocks after visiting another screen | a texture file grew; later files and VRAM shifted | pack resized pixels into old blocks; keep growth small |
| Faint vertical lines through redrawn tiled lettering | GS filters tile edge texels against transparency | overlap tiles 2 px, draw across them |
| Letters missing from a tiled title | ink in gaps between tiles never draws | re-space tiles in the layout |
| Crash on map change in a state that worked yesterday | savestate from an older build (ELF + cached file offsets) | regen states per build |
| Memory card browser shows a blank title | ASCII in icon.sys title | full-width conversion hook |
| Warped field black or white forever | warp skipped the event that sets the chapter variable | set it in the warp |
| Choice hand cursor covers the first letter | cursor placed at the line's x with no offset; Japanese glyphs had 4 px inner margin | move cursor x left |
| Narration block sits high / band too tall | line count taken from padded empty lines | count lines to the last non-empty one |
