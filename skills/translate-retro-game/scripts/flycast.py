"""Dreamcast QA driver: boots a .gdi in stock Flycast (Windows), plays a scripted route through Flycast's own Lua
callbacks, takes screenshots and exits with a real code.

    python flycast.py GAME.gdi --out DIR [--route FILE | --route-str "600 -;5 start;120 -"] [--frames N] [--shot-every N]
                      [--sheet] [--smoke] [--fast] [--lua EXTRA.lua] [--dns IP] [--cfg section:key=value].. [--timeout SEC]
                      [--emu FOLDER]
    python flycast.py --selftest

Flycast folder: --emu, else env FLYCAST_DIR, else tools/flycast (fetch_emu.py flycast). The driver writes flycast.lua
there, so each run at the same time needs its own copy of the folder (flycast.exe, emu.cfg, data/). Saves, flash memory
and states live in its data/ folder and carry over from run to run: copy a clean folder for a fresh console.

Route, one step per line or separated by ';', '#' comments. Frames are the game's vblanks, so a route lands on the same
frames every run:
    120 -            wait 120 frames (also: wait 120)
    5 a+up           hold for 5 frames (also: a+up 5); keys a b x y start up down left right l r; "a" alone = 4 on, 8 off
    shot [name]      screenshot now             dump ADDR LEN name    RAM to OUT/_sync/name.bin
    save N / load N  Flycast state slot (same build, same folder)     poke ADDR VALUE [8|16|32]
    exit
The window opens on the desktop but needs no focus and may be covered; a sleeping display gives black shots. End routes
with "30 -" and "exit": an exit request straight after a shot can get lost, and the run then idles until --timeout.
--fast presses Space (Flycast's fast-forward toggle) once the window is up. --dns defaults to 127.0.0.1, so a game with
an online mode never reaches a third-party revival server from a test (Flycast's own default DNS can send it there).
Exit: 0 ok, 2 set-up error, 3 smoke failed (fewer than two lit shots), 124 timeout."""
import argparse, ctypes, ctypes.wintypes as wt, os, re, shutil, subprocess, sys, time

FLY = os.path.abspath(os.environ.get('FLYCAST_DIR') or os.path.join('tools', 'flycast'))

BTN = {'c': 0x1, 'b': 0x2, 'a': 0x4, 'start': 0x8, 'up': 0x10, 'down': 0x20, 'left': 0x40,
       'right': 0x80, 'z': 0x100, 'y': 0x200, 'x': 0x400, 'd': 0x800,
       'l': 0x10000, 'r': 0x20000}

LUA = r'''
local route = dofile("%(route_lua)s")
local syncdir = "%(sync)s"
local frame = 0
local step = 1
local left = 0
local cur = 0
local shotn = 0
local total = %(frames)d
local every = %(every)d
local exited = false
local pending = nil

local function exists(p) local f=io.open(p,"r") if f then f:close() return true end return false end
local function request(kind, name)
  local req = syncdir .. "/req.txt"
  local ack = syncdir .. "/ack.txt"
  local t0 = os.clock()
  -- os.remove fails while Python still has the file open; a leftover ack would make later shots late
  while exists(ack) do
    os.remove(ack)
    if os.clock() - t0 > 30 then break end
  end
  local f = io.open(req .. ".tmp","w"); f:write(kind .. " " .. name .. " " .. frame); f:close()
  os.rename(req .. ".tmp", req)
  while not exists(ack) do
    if os.clock() - t0 > 30 then break end
  end
end
local function setbtn(mask)
  flycast.input.releaseButtons(1, 0xFFFFFFFF ~ mask)
  if mask ~= 0 then flycast.input.pressButtons(1, mask) end
  local l = 0; local r = 0
  if mask & 0x10000 ~= 0 then l = 65535 end   -- 16-bit trigger range
  if mask & 0x20000 ~= 0 then r = 65535 end
  pcall(flycast.input.setAxis, 1, 5, l)   -- analog triggers: axis 5 = L, 6 = R
  pcall(flycast.input.setAxis, 1, 6, r)
end
local function dump(addr, len, name)
  local f = io.open(syncdir .. "/" .. name .. ".bin", "wb")
  for i = 0, len // 4 - 1 do
    local v = flycast.memory.read32(addr + i * 4)
    f:write(string.char(v & 255, (v >> 8) & 255, (v >> 16) & 255, (v >> 24) & 255))
  end
  f:close()
end

flycast_callbacks = {
  -- save states must run on the UI thread: from vblank (the emulation thread) they deadlock
  overlay = function()
    if pending then
      local s = pending
      pending = nil
      if s[1] == "save" then flycast.emulator.saveState(s[2]) else flycast.emulator.loadState(s[2]) end
    end
  end,
  vblank = function()
    frame = frame + 1
    if exited then   -- stay idle, so Flycast can handle WM_CLOSE; repeat the request in case it got lost
      if frame %% 60 == 0 then
        local f = io.open(syncdir .. "/req.txt", "w")
        if f then f:write("exit end " .. frame); f:close() end
      end
      return
    end
    if every > 0 and frame %% every == 0 then
      shotn = shotn + 1
      request("shot", string.format("f%%06d", frame))
    end
    while left <= 0 do
      local s = route[step]
      if s == nil then
        if frame >= total then request("exit", "end"); exited = true end
        setbtn(0)
        return
      end
      step = step + 1
      if s[1] == "btn" then cur = s[2]; left = s[3]; setbtn(cur)
      elseif s[1] == "shot" then request("shot", s[2] or string.format("f%%06d", frame))
      elseif s[1] == "dump" then dump(s[2], s[3], s[4])
      elseif s[1] == "poke" then
        if s[4] == 8 then flycast.memory.write8(s[2], s[3])
        elseif s[4] == 16 then flycast.memory.write16(s[2], s[3])
        else flycast.memory.write32(s[2], s[3]) end
      elseif s[1] == "save" or s[1] == "load" then   -- done by overlay(); idle meanwhile
        pending = s; cur = 0; left = 60; setbtn(0)
      elseif s[1] == "exit" then request("exit", "end"); exited = true; return
      end
    end
    left = left - 1
    if left == 0 then setbtn(0) end
  end,
}
'''


def parse_route(text):
    out = []
    for raw in re.sub(r'#.*', '', text).replace(';', '\n').split('\n'):
        p = raw.split()
        if not p:
            continue
        if p[0].isdigit() and len(p) == 2:            # "FRAMES KEYS", the other drivers' order
            p = ['wait' if p[1] == '-' else p[1], p[0]]
        k = p[0].lower()
        if k == 'wait':
            out.append(('btn', 0, int(p[1])))
        elif k == 'shot':
            out.append(('shot', p[1] if len(p) > 1 else None))
        elif k == 'dump':
            out.append(('dump', int(p[1], 0), int(p[2], 0), p[3]))
        elif k == 'poke':
            out.append(('poke', int(p[1], 0), int(p[2], 0), int(p[3]) if len(p) > 3 else 32))
        elif k in ('save', 'load'):
            out.append((k, int(p[1])))
        elif k == 'exit':
            out.append(('exit',))
        else:
            mask = 0
            for b in k.split('+'):
                if b not in BTN:
                    sys.exit('route: unknown step %r' % raw.strip())
                mask |= BTN[b]
            out += [('btn', mask, int(p[1]))] if len(p) > 1 else [('btn', mask, 4), ('btn', 0, 8)]
    return out


def to_lua(steps):
    parts = []
    for s in steps:
        if s[0] == 'btn':
            parts.append('{"btn",%d,%d}' % (s[1], s[2]))
        elif s[0] == 'shot':
            parts.append('{"shot",%s}' % ('"%s"' % s[1] if s[1] else 'nil'))
        elif s[0] == 'dump':
            parts.append('{"dump",%d,%d,"%s"}' % s[1:])
        elif s[0] == 'poke':
            parts.append('{"poke",%d,%d,%d}' % s[1:])
        elif s[0] in ('save', 'load'):
            parts.append('{"%s",%d}' % s)
        elif s[0] == 'exit':
            parts.append('{"exit"}')
    return 'return {\n' + ',\n'.join(parts) + '\n}\n'


# ---------------- window capture ----------------
if os.name == 'nt':
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def find_window(pid):
    res = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, lp):
        p = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(hwnd):
            res.append(hwnd)
        return True
    user32.EnumWindows(cb, 0)
    return res[0] if res else None


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', wt.DWORD), ('biWidth', wt.LONG), ('biHeight', wt.LONG), ('biPlanes', wt.WORD),
                ('biBitCount', wt.WORD), ('biCompression', wt.DWORD), ('biSizeImage', wt.DWORD),
                ('biXPelsPerMeter', wt.LONG), ('biYPelsPerMeter', wt.LONG), ('biClrUsed', wt.DWORD),
                ('biClrImportant', wt.DWORD)]


def capture(hwnd, path):
    from PIL import Image
    rc = wt.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rc))
    w, h = rc.right, rc.bottom
    hdc = user32.GetDC(hwnd)
    mdc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mdc, bmp)
    ok = user32.PrintWindow(hwnd, mdc, 3)  # PW_CLIENTONLY | PW_RENDERFULLCONTENT
    bi = BITMAPINFOHEADER()
    bi.biSize = ctypes.sizeof(bi); bi.biWidth = w; bi.biHeight = -h; bi.biPlanes = 1; bi.biBitCount = 32
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
    gdi32.DeleteObject(bmp); gdi32.DeleteDC(mdc); user32.ReleaseDC(hwnd, hdc)
    img = Image.frombuffer('RGBA', (w, h), buf.raw, 'raw', 'BGRA', 0, 1).convert('RGB')
    # crop to 4:3 game area centered
    gw = min(w, h * 4 // 3)
    x0 = (w - gw) // 2
    img = img.crop((x0, 0, x0 + gw, h)).resize((640, 480))
    img.save(path)
    return img


def run(gdi, out, steps, frames, every, extra_cfg=(), timeout=600, lua_extra='', fast=False, dns='127.0.0.1'):
    out = os.path.abspath(out)
    os.makedirs(out, exist_ok=True)
    sync = os.path.join(out, '_sync')
    shutil.rmtree(sync, ignore_errors=True)
    os.makedirs(sync)
    route_lua = os.path.join(sync, 'route.lua')
    with open(route_lua, 'w') as f:
        f.write(to_lua(steps))
    lua = LUA % {'route_lua': route_lua.replace('\\', '/'), 'sync': sync.replace('\\', '/'),
                 'frames': frames, 'every': every} + lua_extra
    with open(os.path.join(FLY, 'flycast.lua'), 'w') as f:
        f.write(lua)
    cfg = ['config:rend.Resolution=480', 'window:width=640', 'window:height=480',
           'config:Dreamcast.AutoLoadState=no', 'config:Dreamcast.AutoSaveState=no',
           'window:fullscreen=no', 'window:maximized=no', 'config:aica.Volume=0'] + list(extra_cfg)
    if not any(c.startswith('network:DNS=') for c in extra_cfg):
        cfg.append('network:DNS=' + dns)
    args = [os.path.join(FLY, 'flycast.exe'), '-config', ','.join(cfg), os.path.abspath(gdi)]
    p = subprocess.Popen(args, cwd=FLY)
    print('flycast pid', p.pid, flush=True)
    shots = []
    t0 = time.time()
    hwnd = None
    code = 0
    try:
        while True:
            if p.poll() is not None:
                break
            if time.time() - t0 > timeout:
                code = 124
                break
            if fast and time.time() - t0 > 2.5:        # Space = Flycast's fast-forward toggle
                hwnd = hwnd or find_window(p.pid)
                if hwnd:
                    user32.PostMessageW(hwnd, 0x0100, 0x20, 0x00390001)
                    time.sleep(0.05)
                    user32.PostMessageW(hwnd, 0x0101, 0x20, 0xC0390001)
                    fast = False
            req = os.path.join(sync, 'req.txt')
            if os.path.exists(req):
                try:
                    with open(req) as fh:
                        kind, name, fr = fh.read().split()
                    os.remove(req)
                except (ValueError, OSError):   # Lua still writing / holding the file
                    time.sleep(0.01); continue
                if kind == 'shot':
                    if hwnd is None:
                        hwnd = find_window(p.pid)
                    time.sleep(0.05)
                    path = os.path.join(out, name + '.png')
                    capture(hwnd, path)
                    shots.append(path)
                open(os.path.join(sync, 'ack.txt'), 'w').close()
                if kind == 'exit':
                    time.sleep(0.2)
                    break
            time.sleep(0.005)
    finally:
        close(p)
    return code, shots


def close(p, wait=10):
    """Ask Flycast to quit (WM_CLOSE) so it flushes the VMU files; kill only if it hangs.
    A plain kill loses buffered VMU writes and leaves saves with a broken FAT."""
    if p.poll() is not None:
        return
    hwnd = find_window(p.pid)
    if hwnd:
        user32.PostMessageW(hwnd, 0x0010, 0, 0)        # WM_CLOSE
        try:
            p.wait(wait)
            return
        except subprocess.TimeoutExpired:
            print('flycast did not close, killing (VMU writes may be lost)', flush=True)
    p.kill()


def sheet(shots, out, cols=4, scale=0.5):
    from PIL import Image, ImageDraw
    if not shots:
        return None
    ims = [Image.open(s) for s in shots]
    w, h = int(640 * scale), int(480 * scale)
    rows = (len(ims) + cols - 1) // cols
    S = Image.new('RGB', (cols * w, rows * (h + 14)), (40, 40, 40))
    d = ImageDraw.Draw(S)
    for i, (im, s) in enumerate(zip(ims, shots)):
        x, y = (i % cols) * w, (i // cols) * (h + 14)
        S.paste(im.resize((w, h)), (x, y + 14))
        d.text((x + 2, y), os.path.basename(s), fill=(255, 255, 0))
    S.save(out)
    return out


def selftest():
    a = parse_route("120 -; 5 a+up\nwait 60 # c; d\nstart 3; a; shot x; save 1; poke 0x8C010000 1 8")
    assert a == [('btn', 0, 120), ('btn', 0x14, 5), ('btn', 0, 60), ('btn', 8, 3), ('btn', 4, 4), ('btn', 0, 8),
                 ('shot', 'x'), ('save', 1), ('poke', 0x8C010000, 1, 8)], a
    assert to_lua(a[:1]) == 'return {\n{"btn",0,120}\n}\n'
    LUA % {'route_lua': 'r', 'sync': 's', 'frames': 1, 'every': 1}
    print('flycast selftest ok')


def main():
    global FLY
    if sys.argv[1:] == ['--selftest']:
        return selftest()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('gdi')
    ap.add_argument('--out', required=True)
    ap.add_argument('--route')
    ap.add_argument('--route-str')
    ap.add_argument('--frames', type=int, default=0, help='run at least this many frames')
    ap.add_argument('--shot-every', type=int, default=0)
    ap.add_argument('--sheet', action='store_true')
    ap.add_argument('--smoke', action='store_true', help='1800 frames, a shot every 300, fail when the screen stays dark')
    ap.add_argument('--cfg', action='append', default=[], help='any emu.cfg key, e.g. config:rend.DumpTextures=yes')
    ap.add_argument('--dns', default='127.0.0.1')
    ap.add_argument('--timeout', type=int, default=600)
    ap.add_argument('--fast', action='store_true')
    ap.add_argument('--lua', help='extra Lua appended to the script')
    ap.add_argument('--emu', help='Flycast folder')
    a = ap.parse_args()
    if os.name != 'nt':
        sys.exit('flycast.py drives the Windows build only (window capture and key messages)')
    if a.emu:
        FLY = os.path.abspath(a.emu)
    if not os.path.exists(os.path.join(FLY, 'flycast.exe')):
        print('no flycast.exe in %s: run fetch_emu.py flycast, or set --emu / FLYCAST_DIR' % FLY)
        sys.exit(2)
    text = open(a.route, encoding='utf-8').read() if a.route else a.route_str or ''
    steps = parse_route(text)
    if a.smoke:
        a.frames, a.shot_every = a.frames or 1800, a.shot_every or 300
    if not steps and not a.frames:
        ap.error('give --route, --route-str, --frames or --smoke')
    extra = open(a.lua, encoding='utf-8').read() if a.lua else ''
    code, shots = run(a.gdi, a.out, steps, a.frames, a.shot_every, a.cfg, a.timeout, extra, a.fast, a.dns)
    print('%d shots in %s' % (len(shots), a.out))
    if a.sheet and shots:
        print('sheet', sheet(shots, os.path.join(a.out, 'sheet.png')))
    if a.smoke and not code:
        from PIL import Image, ImageStat
        lit = [x for x in shots if max(ImageStat.Stat(Image.open(x)).extrema[c][1] for c in range(3)) > 40]
        code = 0 if len(lit) > 1 else 3
        print('smoke ok' if not code else 'SMOKE FAIL: %d lit shots of %d' % (len(lit), len(shots)))
    sys.exit(code)


if __name__ == '__main__':
    main()
