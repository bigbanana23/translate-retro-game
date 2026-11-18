"""PS2 QA driver for emu.py: boots a PS2 disc image in stock PCSX2 (Qt, Windows), plays a scripted route, takes
screenshots and exits with a real code. PCSX2 has no Lua and no headless mode; this drives it from outside:

  - a fresh data folder per run (OUT/pcsx2: PCSX2 -datapath) with its own PCSX2.ini: no setup wizard, sound off, OSD
    off, PINE on a free port, the pad and the screenshot hotkey bound to keys. Nothing is shared with the user's PCSX2
    or with other runs, so parallel runs work;
  - pad input and screenshots as key messages posted to the game window (PostMessage: no focus needed, nothing typed
    into other windows). The window is moved off-screen unless --show; it never takes focus;
  - PINE (TCP 127.0.0.1:port) for the run state, RAM reads/writes and savestates (Pine class; tools/debug scripts
    import it to poke RAM).

    python ps2.py GAME.iso --out DIR [--route FILE | --route-str "600 -;6 circle;120 -"] [--frames N] [--shots 300,900]
                  [--shot-every N] [--smoke] [--state F] [--save-state F] [--sav CARD.ps2] [--pnach F]..
                  [--mash N --mash-key circle] [--bios FILE] [--emu pcsx2-qt.exe] [--show] [--timeout SEC]
                  [--speed N --clock ADDR | --slow F] [--step-from F] [--upscale N] [--ini "Section:Key=Value"]..
(emu.py calls this for PS2 images and maps --state-in/--state-out to --state/--save-state.)

Route: "FRAMES KEYS" steps separated by ';' or newlines, "#" comments; KEYS is '-' or buttons joined with '+':
cross circle square triangle start select up down left right l1 r1 l2 r2 l3 r3, and the left stick lup ldown lleft
lright. FRAMES count at 60 per second of WALL-CLOCK time from the moment the VM runs (PCSX2 at its normal speed):
timing is not frame-exact and varies by a few frames between runs, so hold presses 6+ frames and wait on screens, not
on exact frame counts. Shots are PCSX2's own screenshot (the GS output at internal resolution, no OSD).
--speed N runs PCSX2 at N x its normal speed (ini [Framerate] NominalScalar; the host caps it: ~3x on a field
scene with a mid-range CPU, and the rate varies by scene). It needs --clock ADDR, a u32 in EE RAM the game adds 1 to
every frame (find one with two RAM reads a second apart at normal speed, words up by ~60; check it on the title, a
field and a cutscene): FRAMES then count the game's frames. While the counter stalls for half a second, jumps or goes
back (boot, a reload), frames count by the wall clock at 60 per second again.
--step-from F plays the route in real time up to frame F, then pauses PCSX2 and advances one frame at a time
(FrameAdvance hotkey), shooting every frame (fNNNNNN.png = the picture after frame NNNNNN-1's input) and pressing
the route's keys on exact frames, ~20 frames a second. For glitches a person sees while text types (shake, one-frame
flicker, letters shifting): at full speed each shot spans several frames and late key releases turn taps into holds,
so they never show. Start F just before the text; check the frames with framejit.py. --ram-at frames after F are
read while paused (no tearing).
--slow F runs PCSX2 at F (< 1) of its normal speed with the route clock scaled to match (no RAM counter needed):
taps stay taps and --shot-every 2 keeps up with the game (each shot waits for the next presented frame, so
--shot-every 1 falls one frame behind per shot; use --step-from for every frame). The default --timeout scales.
--upscale N renders at N x the native resolution (PCSX2.ini [EmuCore/GS] upscale_multiplier); shots come out at
that size. Most players run PCSX2 upscaled, and some bugs exist only there (a typewriter reveal by a widening quad
shifted letters by subpixels at 3x and not at 1x): ask the user which setting they play at and QA text there too.
--ini "Section:Key=Value" (repeatable) sets any other PCSX2.ini key for this run.
--state boots straight into a PCSX2 .p2s state (-statefile); --save-state saves one at the end of the route (PINE).
--sav CARD.ps2 copies a memory card image into slot 1 (each run otherwise gets a new, unformatted card in each slot);
--sav none leaves both slots empty (no card inserted: the game's memory-card warnings). --sav A,B sets slot 1 and
slot 2 apiece: a .ps2 image, "none" (empty slot) or "new" (a new unformatted card).
--pnach F (repeatable) installs a cheat file for this run (EnableCheats on): unlabelled lines (no [group] header)
apply every frame, the way warps and god mode want. The file is named <ELF CRC>.pnach from the disc's boot ELF.
BIOS: --bios FILE, else env PS2_BIOS, else tools/bios/ps2/*.bin (fetch_emu.py ps2-bios). PCSX2 can't boot without one.
Exit: 0 ok, 2 driver/emulator error, 3 smoke failed (flat final frame), 124 timeout."""
import argparse, glob, os, re, shutil, socket, struct, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import iso9660  # noqa: E402
import sheet as sheetmod  # noqa: E402

FPS = 60
RAM_SIZE = 32 << 20  # EE main RAM
# button -> (PCSX2 pad binding name, key name in PCSX2.ini, Windows virtual-key code). Letters only for the d-pad: an
# arrow key posted without the extended-key flag reaches Qt as a keypad key and doesn't match Keyboard/Up.
BUTTONS = {"up": ("Up", "T", 0x54), "down": ("Down", "G", 0x47), "left": ("Left", "F", 0x46), "right": ("Right", "H", 0x48),
           "cross": ("Cross", "X", 0x58), "circle": ("Circle", "C", 0x43), "square": ("Square", "Z", 0x5A),
           "triangle": ("Triangle", "V", 0x56), "start": ("Start", "Return", 0x0D), "select": ("Select", "Backspace", 0x08),
           "l1": ("L1", "Q", 0x51), "r1": ("R1", "E", 0x45), "l2": ("L2", "1", 0x31), "r2": ("R2", "3", 0x33),
           "l3": ("L3", "4", 0x34), "r3": ("R3", "5", 0x35),
           "lup": ("LUp", "I", 0x49), "ldown": ("LDown", "K", 0x4B), "lleft": ("LLeft", "J", 0x4A), "lright": ("LRight", "L", 0x4C)}
SHOT_KEY = ("F8", 0x77)
ADVANCE_KEY, PAUSE_KEY = ("F9", 0x78), ("F10", 0x79)  # PCSX2 hotkeys FrameAdvance, TogglePause


def find_emu(arg):
    for c in [arg, *sorted(glob.glob(os.path.join("tools", "**", "pcsx2-qt.exe"), recursive=True)), os.environ.get("PCSX2")]:
        if c and os.path.exists(c):
            return os.path.abspath(c)
    sys.exit("pcsx2-qt.exe not found under tools/: run scripts/fetch_emu.py pcsx2, or pass --emu")


def find_bios(arg):
    for c in [arg, os.environ.get("PS2_BIOS"), *sorted(glob.glob(os.path.join("tools", "bios", "ps2", "*.bin")))]:
        if c and os.path.exists(c):
            return os.path.abspath(c)
    sys.exit("no PS2 BIOS: run scripts/fetch_emu.py ps2-bios (saves tools/bios/ps2/), or pass --bios / set PS2_BIOS")


def boot_elf(iso):
    """(path in the image, bytes) of the ELF that SYSTEM.CNF's BOOT2 line names."""
    with iso9660.open_image(iso) as f:
        files = {p.upper(): (p, lba, ln) for p, lba, ln, _ in iso9660.listing(f)}
        def read(p):
            _, lba, ln = files[p.upper()]
            f.seek(lba * 2048)
            return f.read(ln)
        m = re.search(rb"BOOT2\s*=\s*cdrom0:\\?([^;\r\n]+)", read("/SYSTEM.CNF"))
        if not m:
            raise RuntimeError("SYSTEM.CNF has no BOOT2 line: not a PS2 disc")
        path = "/" + m[1].decode("latin1").replace("\\", "/").lstrip("/")
        return files[path.upper()][0], read(path)


def elf_crc(elf):
    """PCSX2's game CRC: the XOR of every little-endian 32-bit word of the boot ELF (names patches and cheats)."""
    crc = 0
    for (w,) in struct.iter_unpack("<I", elf[:len(elf) // 4 * 4]):
        crc ^= w
    return crc


def ini_set(ini, extra):
    """Merge {section: {key: value}} into ini text: an existing key in that section is replaced, a new one goes at the
    top of its section, a new section at the end."""
    lines = ini.splitlines()
    for sec, kv in (extra or {}).items():
        for k, v in kv.items():
            try:
                at = lines.index(f"[{sec}]")
            except ValueError:
                lines += [f"[{sec}]"]
                at = len(lines) - 1
            end = next((i for i in range(at + 1, len(lines)) if lines[i].startswith("[")), len(lines))
            hit = next((i for i in range(at + 1, end) if lines[i].split("=")[0].strip() == k), None)
            if hit is None:
                lines.insert(at + 1, f"{k} = {v}")
            else:
                lines[hit] = f"{k} = {v}"
    return "\n".join(lines) + "\n"


def ini_args(items, base=None):
    """["Section:Key=Value", ...] on top of BASE ({section: {key: value}}) -> {section: {key: value}}."""
    out = {s: dict(kv) for s, kv in (base or {}).items()}
    for it in items:
        sec, kv = it.split(":", 1)
        k, v = kv.split("=", 1)
        out.setdefault(sec.strip(), {})[k.strip()] = v.strip()
    return out


def write_ini(root, port, bios, no_card=(), speed=1.0, extra=None):
    pad = "".join(f"{name} = Keyboard/{key}\n" for name, key, _ in BUTTONS.values())
    ini = f"""[UI]
SettingsVersion = 1
SetupWizardIncomplete = false
ConfirmShutdown = false
StartFullscreen = false
PauseOnFocusLoss = false
HideMouseCursor = false
[Folders]
Bios = {os.path.dirname(bios)}
[Filenames]
BIOS = {os.path.basename(bios)}
[EmuCore]
EnablePINE = true
PINESlot = {port}
EnableFastBoot = true
EnableCheats = true
EnableDiscordPresence = false
[EmuCore/GS]
OsdShowMessages = false
OsdMessagesPos = 0
OsdPerformancePos = 0
ScreenshotSize = {os.environ.get('PS2_SHOT_SIZE', '1')}
ScreenshotFormat = 0
ScreenshotQuality = 10
[SPU2/Output]
OutputModule = nullout
[AutoUpdater]
CheckAtStartup = false
[InputSources]
SDL = false
XInput = false
DInput = false
[Pad1]
Type = DualShock2
{pad}[Pad2]
Type = None
[Hotkeys]
Screenshot = Keyboard/{SHOT_KEY[0]}
FrameAdvance = Keyboard/{ADVANCE_KEY[0]}
TogglePause = Keyboard/{PAUSE_KEY[0]}
"""
    if no_card:  # slot numbers left empty
        ini += "[MemoryCards]\n" + "".join(f"Slot{n}_Enable = false\n" for n in no_card)
    if speed != 1:
        ini += f"[Framerate]\nNominalScalar = {float(speed)}\n"
    ini = ini_set(ini, extra)
    os.makedirs(os.path.join(root, "inis"), exist_ok=True)
    with open(os.path.join(root, "inis", "PCSX2.ini"), "w", encoding="utf-8") as f:
        f.write(ini)


class Pine:
    """PCSX2's PINE IPC (enable with [EmuCore] EnablePINE; Windows: TCP on 127.0.0.1:PINESlot). Addresses are EE
    virtual addresses (main RAM 0x00000000-0x01FFFFFF, also at 0x20000000 uncached; scratchpad 0x70000000)."""
    READ, WRITE = {1: 0, 2: 1, 4: 2, 8: 3}, {1: 4, 2: 5, 4: 6, 8: 7}

    def __init__(self, port, timeout=10):
        self.s = socket.create_connection(("127.0.0.1", port), timeout)

    def _call(self, body):
        self.s.sendall(struct.pack("<I", len(body) + 4) + body)
        n = struct.unpack("<I", self._recv(4))[0]
        r = self._recv(n - 4)
        if r[0] != 0:
            raise RuntimeError("PINE call failed (no game running?)")
        return r[1:]

    def _recv(self, n):
        b = b""
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise EOFError("PINE connection closed")
            b += c
        return b

    def status(self):
        """'running', 'paused' or 'shutdown'."""
        return ("running", "paused", "shutdown")[struct.unpack("<I", self._call(b"\x0f"))[0]]

    def string(self, op):
        r = self._call(bytes([op]))
        return r[4:4 + struct.unpack("<I", r[:4])[0] - 1].decode("utf-8", "replace")

    def title(self): return self.string(0x0B)
    def serial(self): return self.string(0x0C)

    def read(self, addr, size):
        """SIZE bytes from ADDR, in batched 64-bit reads (one round trip per ~56,000 words)."""
        out = bytearray()
        a, end = addr & ~7, addr + size
        while a < end:
            n = min((end - a + 7) // 8, 50000)
            out += self._call(b"".join(struct.pack("<BI", 3, a + 8 * i) for i in range(n)))
            a += 8 * n
        lead = addr & 7
        return bytes(out[lead:lead + size])

    def write(self, addr, data):
        """Write bytes one at a time (PINE has no block write)."""
        for i in range(0, len(data), 20000):
            self._call(b"".join(struct.pack("<BIB", 4, addr + i + j, b) for j, b in enumerate(data[i:i + 20000])))

    def u32(self, addr): return struct.unpack("<I", self._call(struct.pack("<BI", 2, addr)))[0]
    def set_u32(self, addr, v): self._call(struct.pack("<BII", 6, addr, v))
    def save_slot(self, slot): self._call(struct.pack("<BB", 9, slot))
    def load_slot(self, slot): self._call(struct.pack("<BB", 0x0A, slot))


# ---- the game window: find it, keep it off-screen, post keys to it (Windows) ----
if os.name == "nt":
    import ctypes
    import ctypes.wintypes as wt
    user32 = ctypes.windll.user32
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def windows(pid):
    """[(hwnd, title)] of the visible top-level windows of process PID."""
    out = []
    def cb(h, _):
        p = wt.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(h):
            t = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(h, t, 256)
            out.append((h, t.value))
        return True
    user32.EnumWindows(ENUM(cb), 0)
    return out


def post_key(h, vk, down):
    sc = user32.MapVirtualKeyW(vk, 0)
    lp = 1 | sc << 16 | (0 if down else 0xC0000000)  # key-up: previous state down + transition bits
    user32.PostMessageW(h, 0x100 if down else 0x101, vk, lp)


def plan(steps, frames, shots):
    """[(frame, shoot?, keys held from there)] for every frame where the keys change or a shot is due, up to `frames`."""
    edges, acc = [], 0
    for n, k in steps:
        edges.append((acc, k))
        acc += n
    stops = sorted({lo for lo, _ in edges} | shots | {acc, frames})
    return [(f, f in shots, next((k for lo, k in reversed(edges) if lo <= f), set()) if f < acc else set())
            for f in stops if f <= frames]


def keys_at(steps, f):
    """The keys the route holds during frame F (none once it has ended)."""
    acc = 0
    for n, k in steps:
        if f < acc + n:
            return k
        acc += n
    return set()


def parse_route(text):
    steps = []
    text = "\n".join(line.split("#")[0] for line in text.split("\n"))
    for line in re.split(r"[;\n]", text):
        line = line.strip()
        if not line:
            continue
        n, _, k = line.partition(" ")
        k = k.strip() or "-"
        keys = set() if k == "-" else {x.lower() for x in k.split("+")}
        if keys - set(BUTTONS):
            sys.exit(f"unknown button(s) {keys - set(BUTTONS)}; PS2 buttons: {' '.join(BUTTONS)}")
        steps.append((int(n), keys))
    return steps


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Run:
    """One PCSX2 process on its own data folder; frame 0 is the moment PINE first reports the VM running."""
    def __init__(self, emu, iso, out, bios, state=None, card=None, pnach=(), show=False, timeout=120,
                 speed=1.0, clock=None, ini=None, slow=None):
        """ini: {section: {key: value}} merged into this run's PCSX2.ini. slow: run at that fraction of normal speed,
        frames counted by the wall clock at 60 x slow per second."""
        if speed != 1 and clock is None:
            raise ValueError("speed != 1 needs clock (a RAM frame counter): frames would count by the wall clock")
        if slow is not None and not (0 < slow < 1 and speed == 1):
            raise ValueError("slow must be in (0, 1) and can't be combined with speed")
        self.out = os.path.abspath(out)
        self.speed, self.clock = speed, clock
        self.fps = FPS * (slow or 1)  # game frames per wall-clock second at the nominal speed
        if slow:
            speed = slow
        self.root = os.path.join(self.out, "pcsx2", "PCSX2")  # -datapath D puts everything in D/PCSX2
        shutil.rmtree(os.path.join(self.out, "pcsx2"), ignore_errors=True)
        self.port = free_port()
        cards = ["none", "none"] if card == "none" else (card.split(",") + ["new"])[:2] if card else ["new", "new"]
        write_ini(self.root, self.port, bios, no_card=[n for n, c in enumerate(cards, 1) if c == "none"], speed=speed,
                  extra=ini)
        self.snaps = os.path.join(self.root, "snaps")
        os.makedirs(self.snaps, exist_ok=True)
        for n, c in enumerate(cards, 1):
            if c not in ("none", "new"):
                os.makedirs(os.path.join(self.root, "memcards"), exist_ok=True)
                shutil.copy(c, os.path.join(self.root, "memcards", f"Mcd00{n}.ps2"))
        if pnach:
            _, elf = boot_elf(iso)
            os.makedirs(os.path.join(self.root, "cheats"), exist_ok=True)
            with open(os.path.join(self.root, "cheats", f"{elf_crc(elf):08X}.pnach"), "w", encoding="utf-8") as f:
                f.write("\n".join(open(p, encoding="utf-8").read() for p in pnach))
        cmd = [emu, "-nogui", "-batch", "-datapath", os.path.join(self.out, "pcsx2"), "-fastboot"]
        if state:
            cmd += ["-statefile", os.path.abspath(state)]
        self.log = open(os.path.join(self.out, "pcsx2.log"), "w")
        self.emulog = os.path.join(self.out, "pcsx2_emu.log")
        if os.path.exists(self.emulog):  # an earlier run's lines would read as this run's errors and shots
            os.remove(self.emulog)
        # PCSX2 (2.8) can't open a .cue ("Unable to identify the ISO image type") but reads the raw .bin it names
        self.p = subprocess.Popen(cmd + ["-logfile", self.emulog, "--", os.path.abspath(iso9660.cue_bin(iso))],
                                  stdout=self.log, stderr=self.log)
        self.show, self.hwnd, self.pine, self.keys = show, None, None, set()
        self.logpos, self.pending, self.saved = 0, [], set()
        try:
            self.boot(timeout)
        except BaseException:  # main() never gets this Run to close: don't leave PCSX2 (or its dialog) behind
            self.close()
            raise
        self.t0 = time.perf_counter()
        if clock is not None:  # game-frame clock: frames so far, last counter value and when it was read
            self.c_f, self.c_v, self.c_t = 0.0, self.pine.u32(clock), self.t0

    def boot(self, timeout):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.p.poll() is not None:
                raise RuntimeError(f"PCSX2 exited with {self.p.returncode} during boot (see {self.log.name})")
            # a startup error opens a dialog and PCSX2 waits on it: fail now instead of at the timeout
            err = [s for s in self.log_lines() if "ReportErrorAsync" in s]
            if err:
                raise RuntimeError(err[0].split("ReportErrorAsync:", 1)[1].strip())
            try:
                self.pine = self.pine or Pine(self.port)
                if self.pine.status() == "running" and self.window():
                    break
            except (OSError, RuntimeError):
                self.pine = None
            time.sleep(0.05)
        else:
            raise RuntimeError(f"PCSX2 never started the game (see {self.emulog}; a dialog may be open: run with --show)")

    def window(self):
        """The game's display window (the only visible one of the process in -nogui mode), moved off-screen."""
        if self.hwnd and user32.IsWindow(self.hwnd):
            return self.hwnd
        ws = windows(self.p.pid)
        if len(ws) != 1:  # none yet, or a dialog beside the game window: never type into a dialog
            return None
        self.hwnd = ws[0][0]
        if not self.show:  # off-screen, not minimized: a minimized window stops presenting frames
            user32.SetWindowPos(self.hwnd, None, -32000, -32000, 0, 0, 0x0001 | 0x0004 | 0x0010)  # NOSIZE|NOZORDER|NOACTIVATE
        return self.hwnd

    def frame(self):
        if self.clock is None:
            return int((time.perf_counter() - self.t0) * self.fps)
        now, v = time.perf_counter(), self.pine.u32(self.clock)
        d, w = (v - self.c_v) & 0xFFFFFFFF, (now - self.c_t) * self.fps
        if 0 < d <= 16 * w + 8:  # the counter ran (up to 16x the wall clock)
            self.c_f += d
        elif d == 0 and w < 30:  # no new frame yet
            return int(self.c_f)
        else:  # stalled half a second, jumped or went back (boot, a reload): the wall clock covers this stretch
            self.c_f += w
        self.c_v, self.c_t = v, now
        return int(self.c_f)

    def run_to(self, f):
        while True:
            left = (f - self.frame()) / (self.fps * max(self.speed, 1))
            if left <= 0:
                return
            time.sleep(min(max(left * 0.8, 0.002), 0.25))
            if self.p.poll() is not None:
                raise RuntimeError(f"PCSX2 exited with {self.p.returncode} at frame {self.frame()}")

    def press(self, keys):
        for k in sorted(self.keys - keys):
            post_key(self.hwnd, BUTTONS[k][2], False)
        for k in sorted(keys - self.keys):
            post_key(self.hwnd, BUTTONS[k][2], True)
        self.keys = set(keys)

    def log_lines(self):
        """Complete lines PCSX2 added to its log since the last call."""
        if not os.path.exists(self.emulog):
            return []
        with open(self.emulog, "rb") as f:
            f.seek(self.logpos)
            data = f.read()
        data = data[:data.rfind(b"\n") + 1]
        self.logpos += len(data)
        lines = data.decode("utf-8", "replace").splitlines()
        self.saved |= {m[1] for m in (re.search(r"Saved screenshot to '([^']+)'", s) for s in lines) if m}
        return lines

    def shot(self, name, wait=10):
        """Ask PCSX2 for a screenshot (hotkey) and return once it has grabbed the frame; the PNG is compressed in the
        background and moved to OUT/NAME by collect(). While the display is off (boot, some transitions) PCSX2 has
        no frame and logs a failure: store one black pixel then, so --smoke reads it as blank."""
        dest = os.path.join(self.out, name)
        post_key(self.hwnd, SHOT_KEY[1], True)
        post_key(self.hwnd, SHOT_KEY[1], False)  # the hotkey fires on release
        t = time.time()
        while time.time() - t < wait:  # PCSX2 drops a request while one is queued: wait for this one to be taken
            for line in self.log_lines():
                m = re.search(r"Saving screenshot to '([^']+)'", line)
                if m:
                    self.pending.append((m[1], dest))
                    self.collect()
                    return dest
                if "Failed to render/download screenshot" in line:
                    sheetmod.write_png(dest, 1, 1, [b"\0\0\0"])
                    return dest
            time.sleep(0.005)
        raise RuntimeError(f"no screenshot within {wait}s (is the game window gone?)")

    def tap(self, vk):
        post_key(self.hwnd, vk, True)
        post_key(self.hwnd, vk, False)  # hotkeys fire on release

    def pause(self, want=True, wait=10):
        """Pause (or resume) the VM and wait until PINE reports it."""
        if (self.pine.status() == "paused") != want:
            self.tap(PAUSE_KEY[1])
        t = time.time()
        while (self.pine.status() == "paused") != want:
            if time.time() - t > wait:
                raise RuntimeError("PCSX2 did not " + ("pause" if want else "resume"))
            time.sleep(0.005)

    def step_shot(self, name, wait=10):
        """While paused: queue a screenshot, advance one frame, and return once that frame was grabbed. A queued
        screenshot is taken at the next present, which a paused VM never makes, so the order matters."""
        self.tap(SHOT_KEY[1])
        time.sleep(0.02)
        self.tap(ADVANCE_KEY[1])
        t = time.time()
        while time.time() - t < wait:
            for line in self.log_lines():
                m = re.search(r"Saving screenshot to '([^']+)'", line)
                if m:
                    self.pending.append((m[1], os.path.join(self.out, name)))
                    self.collect()
                    return
                if "Failed to render/download screenshot" in line:
                    sheetmod.write_png(os.path.join(self.out, name), 1, 1, [b"\0\0\0"])
                    return
            time.sleep(0.003)
        raise RuntimeError(f"frame advance gave no screenshot within {wait}s")

    def collect(self, wait=0):
        """Move the screenshots PCSX2 has finished writing to their names; with WAIT, until all are done."""
        t = time.time()
        while True:
            self.log_lines()
            for item in [p for p in self.pending if p[0] in self.saved]:
                src = glob.glob(os.path.join(glob.escape(self.snaps), "**", glob.escape(item[0])), recursive=True)
                if src:
                    os.replace(src[0], item[1])
                    self.pending.remove(item)
            if not self.pending or time.time() - t >= wait:
                return not self.pending
            time.sleep(0.05)

    def save_state(self, dest, slot=10, wait=30):
        sdir = os.path.join(self.root, "sstates")
        before = {p: os.path.getmtime(p) for p in glob.glob(os.path.join(sdir, "*.p2s"))}
        self.pine.save_slot(slot)
        t = time.time()
        while time.time() - t < wait:
            for p in glob.glob(os.path.join(sdir, "*.p2s")):
                if before.get(p) != os.path.getmtime(p):
                    size = -1
                    while size != os.path.getsize(p):  # written in the background: wait until the size settles
                        size = os.path.getsize(p)
                        time.sleep(0.3)
                    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
                    shutil.copy(p, dest)
                    return dest
            time.sleep(0.1)
        raise RuntimeError("savestate was not written")

    def close(self):
        if self.p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.p.pid)], capture_output=True)
            self.p.wait()
        self.log.close()
        card = os.path.join(self.root, "memcards", "Mcd001.ps2")
        if os.path.exists(card):  # what the game saved: reuse with --sav
            shutil.copy(card, os.path.join(self.out, "memcard1.ps2"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("iso")
    ap.add_argument("--out", required=True)
    ap.add_argument("--route")
    ap.add_argument("--route-str")
    ap.add_argument("--frames", type=int)
    ap.add_argument("--shots", default="")
    ap.add_argument("--shot-every", type=int, default=0)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--sav", help="memory card image (.ps2, 8 MB) copied into slot 1; 'none': both slots empty; "
                                     "'A,B': slot 1 and slot 2, each a .ps2, 'none' or 'new'")
    ap.add_argument("--state", help="boot into this PCSX2 .p2s state")
    ap.add_argument("--save-state", help="write a .p2s state here at the end of the route")
    ap.add_argument("--pnach", action="append", default=[], help="cheat file for this run (repeatable)")
    ap.add_argument("--ram-at", default="", help="frames to write OUT/ram_<frame>.bin (32 MB EE RAM) at, for ramsearch.py")
    ap.add_argument("--mash", type=int, default=0, help="after the route, press --mash-key for 6 frames every N frames")
    ap.add_argument("--mash-key", default="circle")
    ap.add_argument("--bios")
    ap.add_argument("--emu")
    ap.add_argument("--show", action="store_true", help="leave the game window on screen")
    ap.add_argument("--timeout", type=int, help="seconds (default 600, divided by --slow)")
    ap.add_argument("--speed", type=float, default=1.0, help="PCSX2 speed multiplier (needs --clock)")
    ap.add_argument("--slow", type=float, help="run at this fraction (< 1) of normal speed")
    ap.add_argument("--step-from", type=int, help="from this frame on, advance one frame at a time with a shot of each")
    ap.add_argument("--upscale", type=int, help="internal resolution multiplier (PCSX2 upscale_multiplier)")
    ap.add_argument("--ini", action="append", default=[], help='"Section:Key=Value" for PCSX2.ini (repeatable)')
    ap.add_argument("--clock", type=lambda s: int(s, 0), help="EE RAM address of a u32 game frame counter: FRAMES "
                                                                 "count game frames instead of wall-clock time")
    a = ap.parse_args(argv)
    if os.name != "nt":
        sys.exit("ps2.py posts window messages: Windows only")
    if a.speed != 1 and a.clock is None:
        sys.exit("--speed needs --clock (a RAM frame counter)")
    if a.slow is not None and not (0 < a.slow < 1 and a.speed == 1):
        sys.exit("--slow takes a fraction below 1 and can't be combined with --speed")
    if a.timeout is None:
        a.timeout = int(600 / (a.slow or 1))
    if a.upscale:
        a.ini = [f"EmuCore/GS:upscale_multiplier={a.upscale}"] + a.ini
    steps = parse_route(open(a.route).read() if a.route else a.route_str or "")
    if a.mash:
        if not a.frames:
            sys.exit("--mash needs --frames")
        at = sum(n for n, _ in steps)
        while at + a.mash <= a.frames:
            steps += [(a.mash - 6, set()), (6, {a.mash_key})]
            at += a.mash
    frames = a.frames or sum(n for n, _ in steps) or 600
    shots = {int(x) for x in a.shots.split(",") if x}
    if a.shot_every:
        shots |= set(range(a.shot_every, frames + 1, a.shot_every))
    dumps = {int(x) for x in a.ram_at.split(",") if x}
    os.makedirs(a.out, exist_ok=True)
    for old in glob.glob(os.path.join(a.out, "f[0-9]*.png")) + [os.path.join(a.out, "final.png")]:
        if os.path.exists(old):
            os.remove(old)
    run, code, t_start, late = None, 0, time.time(), 0
    try:
        run = Run(find_emu(a.emu), a.iso, a.out, find_bios(a.bios), a.state, a.sav, a.pnach, a.show,
                  speed=a.speed, clock=a.clock, ini=ini_args(a.ini), slow=a.slow)
        print(f"emulator pid {run.p.pid}  {run.pine.serial()}  boot {time.time() - t_start:.1f}s", flush=True)
        live = frames if a.step_from is None else min(a.step_from, frames)
        for f, stop, keys in plan(steps, live, {s for s in shots | dumps if s <= live}):
            run.run_to(f)
            late = max(late, run.frame() - f)
            run.press(keys)
            if f in shots:
                run.shot(f"f{f:06d}.png")
            if f in dumps:  # the game keeps running while it reads: values that change every frame can tear
                with open(os.path.join(a.out, f"ram_{f:06d}.bin"), "wb") as fh:
                    fh.write(run.pine.read(0, RAM_SIZE))
            if time.time() - t_start > a.timeout:
                code = 124
                break
        if code == 0 and live < frames:  # frame by frame from here: exact keys, a shot of every frame
            run.pause()
            for f in range(live, frames):
                if f in dumps:  # paused: no tearing
                    with open(os.path.join(a.out, f"ram_{f:06d}.bin"), "wb") as fh:
                        fh.write(run.pine.read(0, RAM_SIZE))
                run.press(keys_at(steps, f))
                run.step_shot(f"f{f + 1:06d}.png")
                if time.time() - t_start > a.timeout:
                    code = 124
                    break
            run.pause(False)
        if code == 0:
            fin = run.shot("final.png")
            if a.save_state:
                run.save_state(a.save_state)
            if not run.collect(wait=30):
                raise RuntimeError(f"screenshots never written: {[d for _, d in run.pending]}")
            if a.smoke and sheetmod.is_blank(sheetmod.read_png(fin)):
                code = 3
        print(f"exit {code}  shots {len([s for s in shots if s <= live]) + frames - live}  final {'yes' if code != 124 else 'no'}  "
              f"{time.time() - t_start:.1f}s for {frames} frames (presses up to {late} frames late)  dir {a.out}")
    except Exception as e:
        print("driver error:", e)
        code = 2
    finally:
        if run:
            run.collect(wait=10)
            run.close()
    sys.exit(code)


def _selftest():
    p = plan(parse_route("10 -;6 circle+lup;20 -"), 36, {12, 30})
    assert p == [(0, False, set()), (10, False, {"circle", "lup"}), (12, True, {"circle", "lup"}), (16, False, set()),
                 (30, True, set()), (36, False, set())], p
    words = struct.pack("<3I", 0x464C457F, 0x12345678, 0x0000FFFF)
    assert elf_crc(words + b"\x01") == 0x464C457F ^ 0x12345678 ^ 0x0000FFFF  # a trailing partial word is ignored
    assert len({k for _, k, _ in BUTTONS.values()}) == len(BUTTONS)  # one key per button
    assert not {k for _, _, k in BUTTONS.values()} & {SHOT_KEY[1], ADVANCE_KEY[1], PAUSE_KEY[1]}
    st = parse_route("10 -;6 circle;20 -")
    assert [keys_at(st, f) for f in (0, 9, 10, 15, 16, 40)] == [set(), set(), {"circle"}, {"circle"}, set(), set()]
    print("selftest ok")


if __name__ == "__main__":
    _selftest() if sys.argv[1:] == ["--selftest"] else main()
