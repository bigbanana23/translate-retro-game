# Graphics text reference

Title logos, menu labels, battle banners, name plates and signs are often tiles, not strings. They are **in scope by default**: users asked for them in most past projects, and each one took 1–3.5 h when it was discovered late. Survey them in recon so the cost is known up front.

## Survey (recon, phase 1)

Tour the game with `emu.py` and list every screen whose Japanese did not change in the marker build. For each: screen name, savestate, BG layer or sprite, and a first guess at the source (raw tiles, compressed block, font-drawn into VRAM at runtime). Record the list in `docs/re/graphics.md`.

Screens that only show mid-game are the ones that get missed: chapter and title cards, area-name banners, "To be continued", game over, ending and credits. Warp to each one with the debug tool (one entry per chapter, not only chapter 1) and add it to the list, even if it looks like plain text. `jp_left.py` can't see tiles, so a clean report doesn't cover these.

A tour only sees what it visits. Also do a **static sweep**: render every raw and decompressed graphics region of the ROM (or every image file of a filesystem game) into numbered sheets with an offset index (`tiles.py render`), and give the sheets in chunks to read-only reviewer subagents that list every Japanese cell. Have the sweep script print every region it skipped and why, never drop one silently (a palette that came after its bank hid 193 banks in one survey). Tour-only surveys missed sprite tags (修行中, `Ⓑ➔もどる`), result labels and name-entry keyboards, which shipped Japanese.

**Survey the game's own English lettering too:** the case and typeface of every existing English label (HUD, menus, banners), recorded as the convention in the style samples. On Black/Matrix II the user's playtest found new labels in proper case beside the game's capitals (EXP, BLOOD, MONEY), and three rulings followed (proper case, all caps, menu entries back to proper case).

**Done when** every Japanese-on-screen element from the marker tour and the static sweep is either a known string or a row in that list.

## Find the source

1. **Dump the video state** on the screen: `emu.py ... --script $SKILL/scripts/lua/probes/ppudump.lua --var DUMP_AT=<frame>`, or `L.dump_ppu("title")` from your own hook, writes `title.vram.bin`, `.pal.bin` and `.oam.bin` into `--out` (file layouts: `emulator-qa.md` §Hooks). `snes_dmalog.lua` shows which ROM or WRAM source fed the tiles.
2. **Render it:** `tiles.py render` turns the VRAM dump into a tile sheet (pick the format the layer uses; SNES BG modes give the bpp), and `tiles.py map` draws a BG layer from its tilemap as the screen shows it. Sprites: read tile numbers from the OAM dump and render those tiles. NDS sprite and BG files come in groups (RGCN tiles, RLCN palette, RCSN screen, RECN cells); the palette may be shared or come after the tiles. An RGCN with the linear flag (0x101) stores pixels row-major, not in 8×8 tiles, and sprite sheets often ship as a tiled and a linear twin: edit both. Look at the render, not the emulator shot, to see which tiles carry the text.
3. **Match it to the ROM:** `vramfind.py` searches the ROM, and directories of decompressed blocks, for the dumped tiles (it matches unflipped tiles only). No raw match means compressed graphics: decompress every block you can find (`docs/re/` compression notes) and search again. Still nothing means the game draws it at runtime from the font, which is text work, not graphics.
4. **Confirm before editing:** corrupt the matched bytes (fill with 0xFF), boot, and shoot the screen. The text breaks ⇒ that is the source. Several matches ⇒ corrupt one at a time.

## Edit and re-import

- **Fixed palette indices.** `tiles.py render` with the palette dump, draw in those colours only, and re-import with the `tiles.py import` command it prints. The importer refuses colours outside the palette; save as RGB/RGBA PNG (it refuses indexed PNGs), and keep the editor from dithering or smoothing.
- **Pixel font, drawn or traced per glyph.** A downscaled TrueType font turns to mush at 8 px. Zoom in (`sheet.py --zoom 4`) on the in-game shot and check every letter before handover.
- **Shared tiles:** a tile used by another screen (`vramfind.py --others other.vram.bin` marks it `shared`, `dup:N` means several ROM copies) must not be edited in place. Allocate new tiles and point this screen's tilemap at them.
- **Tilemaps can be record streams** (run-length, per-row headers), not flat arrays. Decode the format before moving tiles, and roundtrip-test it like text.
- **More tiles than the original:** free VRAM slots exist only if no other scene loads there. Check with dumps from neighbouring screens before claiming a slot.
- Recompress and write through the same block writer as text, so `romdiff.py` ranges and free-space checks cover graphics too.
- **Every copy:** after a redraw, search every ROM region and unpacked file for the original pixel bytes. The same image has shipped two or three times (a texture also embedded in a scene file, identical files under two names, three copies of one kanji cell), and only one got the English.
- **Change only what you meant to:** diff each new image against the original and fail on any changed pixel outside the rects you declared. Three rounds of user reports on one logo were pixels lost outside the text (letters of the logo art, the ring around it).
- **Preview under every palette** that uses the image: a selected/highlighted menu state uses another palette, and a stroke invisible in the normal one showed as a strike through "Continue" when selected.
- **Glyphs use the font's colour indices:** new text tiles take the ink and shadow indices of the ROM font they sit beside (one condensed font drawn with index 5 instead of 15 came out purple).

## Lettering (redrawn labels, logos, banners)

- **Open-licence fonts, committed in the repo:** the patch ships the pixels, so draw only with OFL (or similarly free) fonts kept under `fonts/` with their licence files and listed in `docs/fonts.md`, never `C:/Windows/Fonts` (users asked twice to switch, and every redraw was redone). `typeset.py` reads `fonts/`. Free stand-ins: Liberation Sans/Serif/Mono for Arial/Times/Courier, Liberation Sans Narrow (1.07.x; 2.x dropped it, take the release on github.com/liberationfonts) for Arial Narrow, Anton for Impact, TeX Gyre Pagella for Palatino.
- **Pick one font and size per label class** (menu tab, banner, button) before drawing, and one fill index per label; mixing four fonts at sizes 8-30 and per-row fills copied from the Japanese read as "terrible" to the user.
- At 11 px and below, render without antialiasing (or trace per glyph): smoothed small text turns to mush in 4- and 16-colour palettes.

**Done when** each row in `docs/re/graphics.md` is English in a cold-boot shot you have looked at zoomed in, or is marked "kept Japanese" with the user's agreement.

## When the text is a texture (PSP, PS2, 3D-era consoles)

There are no tiles or VRAM dumps to chase: images are stored whole (PSP: GIM; PS2: TIM2) inside archives. Find them by unpacking the game, not by tracing the screen. Contact-sheet every unique image, redraw the Japanese ones at the same pixel size, and let the build write them back byte-for-byte compatible (`platform-psp.md`, `platform-ps2.md`; `typeset.py`, `gim.py`, `tim2.py`, `showgim.py`). Rules that held:
- Match the original's look: copy its colour (`typeset.dominant`), its width (condensed fonts + `xscale` for tall narrow lettering), its glow or outline (§Redraw standards). Read the layout file for the sprite's real size and anchor so text sits where the sprite is drawn.
- Remove old text over artwork from the original ground first (§Redraw standards); `typeset.inpaint` only when no clean ground exists. A flat clear leaves a hole.
- Keep each redraw script in the repo (`tools/gen_gfx.py`-style, one section per screen, a dictionary of translations): rerunning it regenerates every PNG, so a wording change costs one command.
- Check every replacement next to the original, then once in the emulator; row-wise bands (`bands()`/`segments()` helpers in the generator) find the original text rows to redraw at the same places.
- Translations of text pictures are listed with the same glossary as any text; put per-line strings in a tsv beside the generator (`notes/subs.tsv`-style).
- Insert into **every copy** of a texture (the same pixel block in several files, palette variants too) and keep each file's palette: unchanged pixels keep their index.
- Texture games need a coverage list for phase 8: `emulator-qa.md` §Visual QA, Graphics coverage tracker.
- **Sprites cut from a texture by rects** (one label per rect; PS2 RenderWare: `platform-ps2.md` §RenderWare): the rects usually live in data, so a label can widen with no code change. A **probe build** that fills every empty texture pixel with a checkerboard shows on screen which rects reach past their label (blocks appear) and which are tight. Per-label rects need ink boundaries: segment the ink along each texture band to find each label's box. Keep 2 px of clear pixels around any rect a sprite samples (bilinear filtering reads a texel past the rect), and test that no pixel changed outside the declared boxes.
- **Every copy of a label:** a selected, glow or jittered variant (2-4 per label on Black/Matrix II) needs the same lettering at the same centre.
- **Centre on the plaque, not the Japanese ink.** Words centred on the kanji's ink or the cell pitch sat up to 10 px off; centring on the plaque's opaque box, by cap-to-baseline height, fixed all six menus.
- **Icons are art too:** don't copy icons from other games (a user asked for status-ailment icons from another title; they are not ours to use). Offer openly licensed sets (game-icons.net, CC BY 3.0, credited) or hand-pixelled pictograms.

## Redraw standards (what the user accepted on a texture-heavy game)

From SNEX (PS2, ~330 texture targets), where "as original as possible" (font style, fill, outline colour and width, shadow) was the user's bar.

- **Original ground first** (a user ruling that held all project): before generating or blending any background behind redrawn text, search every decoded texture for the clean ground (a sibling screen, the same backdrop without headers, a twin card). Only if none exists, rebuild from the same texture's own clean pixels. Synthesized plates (row ramps, diffusion fills) over textured art read as blur and were rejected.
- **Measure the original lettering layer by layer** before drawing: walk in from the clear pixels (transparent sprites) or out from the fill (opaque art), one colour per step; extra width at the bottom/right is the drop shadow. Then draw at 4× with exact outline rings from a distance transform. Measured values fixed inverted options rows, missing outlines and wrong fills that eyeballing had missed.
- **The game's own Latin** (HUD "Lv./HP", banners) is the best font reference. Matches that worked (all OFL): a VAG-Rounded-like heavy rounded sans → Nunito Black; bold serif cards → Liberation Serif Bold; squarish credits → Oxanium.
- **Shadows:** one drop shadow per component, cast outside its whole footprint, never onto its own colours.
- **Pages that exist at two sizes** (640 and 512 wide): draw at the larger size and BOX-downsample. LANCZOS left halos.
- **Help and tutorial pages with screenshots inside** were the hardest graphics on the project (three rounds):
  - rejected: erasing Japanese inside the embedded screenshots (smearing), pasting art from old pages (solid bubbles, cut corners, ghosting), redrawing the developers' highlight frames round wider English tabs (reverted);
  - accepted: rebuild the empty page (background from the game's real assets; the frame and text box as a consensus over all pages), paste real English screenshots taken in game inside a drawn border, and draw callouts, bubbles, arrows and lettering fresh, sized for the English. Zooms are cut from your own screenshots, icons from game textures. Gameplay frames the debug tool can't produce may be cut from the Japanese page (user ruling).
- **Names spelled one kana per slot** (a "true name" collected one fragment per kana): English letters don't split per kana. Split each English name into one piece per kana (≤ 3 letters; get the list approved by the user) and hook the screens to centre or squeeze one piece per slot.
- **Title logos:** measure each layer (outline, inner line, gradient, rim/glow alpha by distance) and rebuild the derived textures (silhouette, glow) from the new logo with the measured rule. The logo also appears inside movies, where only the pixels the English changes should be replaced.
- **Ask before redrawing beyond what was asked.** A well-meant improvement (bulges added to a frame) was reverted.
