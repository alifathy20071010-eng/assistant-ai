import time
# Mouse / keyboard / power driver for remote control.
# Windows: ctypes + user32 (SendInput, SetCursorPos). No extra packages, no subprocess.
# Linux: xdotool (used for testing under Xvfb). Fake: records calls (ASSISTANT_AI_INPUT=fake, used by tests that must not touch anything).
import os, sys, re, time, shutil, subprocess, threading

IS_WIN = os.name == "nt"

KEYNAMES = {
    "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape", "tab": "Tab", "backspace": "BackSpace", "delete": "Delete", "del": "Delete",
    "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next", "up": "Up", "down": "Down", "left": "Left", "right": "Right", "space": "space",
    "insert": "Insert", "ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift", "win": "super", "super": "super", "capslock": "Caps_Lock",
    "printscreen": "Print", "menu": "Menu",
}
for _i in range(1, 13):
    KEYNAMES["f%d" % _i] = "F%d" % _i
MAX_COMBO = 5


def parse_combo(s: str):
    """'ctrl+shift+esc' -> ['ctrl','shift','Escape'] (xdotool names). Raises ValueError."""
    parts = [p.strip().lower() for p in str(s).replace(" ", "").split("+") if p.strip()]
    if not parts or len(parts) > MAX_COMBO:
        raise ValueError("Bad key combo.")
    out = []
    for p in parts:
        if p in KEYNAMES: out.append(KEYNAMES[p])
        elif re.fullmatch(r"[a-z0-9]", p): out.append(p)
        else: raise ValueError(f"Unknown key '{p[:12]}'.")
    return out


if IS_WIN:
    import ctypes
    from ctypes import wintypes
    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    VK = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "super": 0x5B, "Return": 0x0D, "Escape": 0x1B, "Tab": 0x09, "BackSpace": 0x08, "Delete": 0x2E,
          "Home": 0x24, "End": 0x23, "Prior": 0x21, "Next": 0x22, "Up": 0x26, "Down": 0x28, "Left": 0x25, "Right": 0x27, "space": 0x20,
          "Insert": 0x2D, "Caps_Lock": 0x14, "Print": 0x2C, "Menu": 0x5D}
    for _i in range(1, 13): VK["F%d" % _i] = 0x6F + _i
    EXT = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D, 0x2C}


class Win:
    name = "windows"
    BTN = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}

    def __init__(self):
        if os.environ.get("ASSISTANT_AI_NO_DPI") != "1":
            try: ctypes.windll.user32.SetProcessDPIAware()      # real pixels, same space as the screen grab
            except Exception: pass
        self.u = ctypes.windll.user32

    def screen_size(self):
        return int(self.u.GetSystemMetrics(0)), int(self.u.GetSystemMetrics(1))

    def rect(self):
        """Virtual desktop (all monitors): x0, y0, w, h. Same area ImageGrab.grab(all_screens=True) returns."""
        g = self.u.GetSystemMetrics
        w, h = int(g(78)), int(g(79))
        return (int(g(76)), int(g(77)), w, h) if w and h else (0, 0) + self.screen_size()

    def _send(self, *inputs):
        arr = (INPUT * len(inputs))(*inputs)
        if self.u.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) != len(inputs):
            raise OSError("SendInput was blocked (the target window may run as administrator, or the PC is on the lock screen).")

    def _mouse(self, flags, data=0):
        i = INPUT(); i.type = 0; i.mi = MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0); return i

    def move(self, x, y): self.u.SetCursorPos(int(x), int(y))
    def down(self, b="left"): self._send(self._mouse(self.BTN[b][0]))
    def up(self, b="left"): self._send(self._mouse(self.BTN[b][1]))

    def click(self, b="left", n=1):
        for _ in range(n):
            self._send(self._mouse(self.BTN[b][0]), self._mouse(self.BTN[b][1])); time.sleep(0.04)

    def scroll(self, dy=0, dx=0):
        if dy: self._send(self._mouse(0x800, int(-dy)))        # dy > 0 = scroll DOWN (wheel delta is negative toward the user)
        if dx: self._send(self._mouse(0x1000, int(dx)))

    def _key(self, vk, up=False):
        i = INPUT(); i.type = 1
        i.ki = KEYBDINPUT(vk, 0, (0x2 if up else 0) | (0x1 if vk in EXT else 0), 0, 0); return i

    @staticmethod
    def _units(ch):
        b = ch.encode("utf-16-le"); return [b[i] | (b[i + 1] << 8) for i in range(0, len(b), 2)]

    def text(self, s):
        for ch in s:
            for unit in self._units(ch):
                a = INPUT(); a.type = 1; a.ki = KEYBDINPUT(0, unit, 0x4, 0, 0)
                b = INPUT(); b.type = 1; b.ki = KEYBDINPUT(0, unit, 0x4 | 0x2, 0, 0)
                self._send(a, b)
            time.sleep(0.003)

    def key(self, combo):
        vks = []
        for n in parse_combo(combo):
            if n in VK: vks.append(VK[n])
            else: vks.append(self.u.VkKeyScanW(ord(n)) & 0xFF)
        self._send(*[self._key(v) for v in vks], *[self._key(v, True) for v in reversed(vks)])

    # power: ctypes only, no subprocess (spawning is blocked on some PCs)
    def power(self, op):
        if op == "lock":
            if not self.u.LockWorkStation(): raise OSError("LockWorkStation failed")
        elif op == "sleep":
            if not ctypes.windll.powrprof.SetSuspendState(False, True, False): raise OSError("Sleep failed (is sleep enabled on this PC?)")
        elif op in ("restart", "shutdown"):
            self._shutdown_priv()
            ok = ctypes.windll.advapi32.InitiateSystemShutdownExW(None, "Assistant.AI remote request. Press STOP in the app or send cancel to abort.", 30, False, op == "restart", 0x80000000 | 0x00040000)
            if not ok: raise OSError("Shutdown request failed")
        elif op == "cancel":
            self._shutdown_priv()
            if not ctypes.windll.advapi32.AbortSystemShutdownW(None): raise OSError("Nothing to cancel")
        else:
            raise ValueError("Unknown power action.")

    def _shutdown_priv(self):
        class LUID(ctypes.Structure): _fields_ = [("Low", wintypes.DWORD), ("High", wintypes.LONG)]
        class LA(ctypes.Structure): _fields_ = [("Luid", LUID), ("Attr", wintypes.DWORD)]
        class TP(ctypes.Structure): _fields_ = [("Count", wintypes.DWORD), ("Priv", LA * 1)]
        tok = wintypes.HANDLE()
        k, a = ctypes.windll.kernel32, ctypes.windll.advapi32
        k.GetCurrentProcess.restype = wintypes.HANDLE
        if not a.OpenProcessToken(k.GetCurrentProcess(), 0x20 | 0x8, ctypes.byref(tok)): return
        luid = LUID()
        a.LookupPrivilegeValueW(None, "SeShutdownPrivilege", ctypes.byref(luid))
        tp = TP(1, (LA * 1)(LA(luid, 2)))
        a.AdjustTokenPrivileges(tok, False, ctypes.byref(tp), 0, None, None)
        k.CloseHandle(tok)


class Xdo:
    name = "xdotool"
    BN = {"left": "1", "middle": "2", "right": "3"}

    def __init__(self):
        if not shutil.which("xdotool"): raise OSError("xdotool not installed")

    def _x(self, *a):
        r = subprocess.run(["xdotool", *a], capture_output=True, text=True, timeout=10)
        if r.returncode: raise OSError("xdotool: " + (r.stderr or "failed")[:100])
        return r.stdout

    def screen_size(self):
        w, h = self._x("getdisplaygeometry").split(); return int(w), int(h)

    def rect(self): return (0, 0) + self.screen_size()
    def move(self, x, y): self._x("mousemove", str(int(x)), str(int(y)))
    def down(self, b="left"): self._x("mousedown", self.BN[b])
    def up(self, b="left"): self._x("mouseup", self.BN[b])
    def click(self, b="left", n=1): self._x("click", "--repeat", str(n), "--delay", "60", self.BN[b])

    def scroll(self, dy=0, dx=0):
        if dy: self._x("click", "--repeat", str(max(1, round(abs(dy) / 120))), "5" if dy > 0 else "4")   # dy > 0 = scroll DOWN (button 5)
        if dx: self._x("click", "--repeat", str(max(1, round(abs(dx) / 120))), "7" if dx > 0 else "6")

    def text(self, s):
        for ch in s:
            self._x("type", "--delay", "12", "--", ch)
            if ord(ch) > 127: time.sleep(0.04)
    def key(self, combo): self._x("key", "+".join(parse_combo(combo)))
    def power(self, op): raise OSError("Power actions are only implemented for Windows.")


class Fake:
    """Records calls; never touches the machine. Tests only."""
    name = "fake"

    def __init__(self):
        self.calls = []; self.size = tuple(int(v) for v in os.environ.get("ASSISTANT_AI_FAKE_SCREEN", "1920x1080").split("x"))

    def screen_size(self): return self.size
    def rect(self): return (0, 0) + self.size
    def move(self, x, y): self.calls.append(("move", int(x), int(y)))
    def down(self, b="left"): self.calls.append(("down", b))
    def up(self, b="left"): self.calls.append(("up", b))
    def click(self, b="left", n=1): self.calls.append(("click", b, n))
    def scroll(self, dy=0, dx=0): self.calls.append(("scroll", dy, dx))
    def text(self, s): self.calls.append(("text", s))
    def key(self, combo): parse_combo(combo); self.calls.append(("key", combo))

    def power(self, op):
        if op not in ("lock", "sleep", "restart", "shutdown", "cancel"): raise ValueError("Unknown power action.")
        self.calls.append(("power", op))


_drv = None
_lock = threading.Lock()


def driver():
    global _drv
    with _lock:
        if _drv is None:
            if os.environ.get("ASSISTANT_AI_INPUT") == "fake": _drv = Fake()
            elif IS_WIN: _drv = Win()
            else: _drv = Xdo()
        return _drv


def reset():
    global _drv
    _drv = None
