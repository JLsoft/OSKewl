#!/usr/bin/env python3
"""
OSKewl -=- Joystick Lunatic Software (JLsoft) - 2026

On-screen keyboard for Linux (Bazzite), laid out like the Windows OSK.
Clicking a key types it system-wide through a virtual /dev/uinput keyboard,
the same as pressing the real key.

Needs:
  Python 3 + PyGObject + GTK 3   (already on a stock Bazzite)
  Write access to /dev/uinput    (input group or a udev rule; if it is missing
                                  or not writable, OSKewl shows the commands
                                  that fix it)
  Nothing to pip install. uinput is driven with fcntl/struct, and sound goes
  through whichever of pw-play / paplay / aplay (or canberra-gtk-play / sox /
  ffplay) is installed. Sound is optional.
  Background and keycap images also need pycairo + PyGObject's cairo support
  (Debian / Ubuntu: python3-gi-cairo). Without it those two features switch
  themselves off and everything else works.

Command line:
  --x11      run through X11 / XWayland even on a Wayland session
  --wayland  stay a native Wayland client
  On a Wayland session OSKewl uses XWayland by default when it is there,
  because a native Wayland window can't stay on top, refuse focus or be moved.
  If there is no X server it quietly falls back to native Wayland.

Windows: needs Python with PyGObject + GTK 3 (easiest: MSYS2, see the message
OSKewl prints if they are missing). Keys are sent with SendInput through ctypes,
so nothing else to install. Characters from Chars are typed directly. Limits:
Windows ignores injected keys for programs running as administrator unless OSKewl
runs as administrator too; click sounds must be .wav files.

Steam Deck: works in Desktop Mode (KDE Plasma, X11 by default). Not in Game Mode.

The layout is the Windows OSK (Esc on the number row, Del/Home/PgUp etc. on
the right, arrows by the space bar) plus its own keys:
  Fn                     number row becomes F1-F12
  Fade / Numpad          two half-height keys sharing one slot: a see-through
                         toggle, and show/hide the numpad
  Options / Layout       same deal: settings dialog, Windows OSK <-> 104-key
  Mv Up / Mv Dn          move the window (X11 only, hidden on native Wayland)
  Dock                   sticks it to the bottom of the screen and stretches
                         it to the screen width; click again to alternate
                         between above the taskbar and the very bottom;
                         Shift+Dock only docks, keeping the width. Hidden on
                         native Wayland, like Mv Up / Mv Dn
  Chars                  a scrollable map of every character in the keyboard's
                         font; click one to type it (see Options -> Character
                         map for how non-ASCII characters are sent). Hover for
                         its name; Search finds characters by name, typed on
                         this keyboard

Modifiers (Shift, Ctrl, Alt, Super, Fn):
  click once            sticky: used on the next key, then released
  click again fast      held: stays down until you click it again
  click again slowly    just turns it off
  "Fast" is the double-click time in Options (400 ms by default, 0 = never lock).

The letter keys can be set to always show capitals, always show lowercase, or
follow Shift/Caps (Options -> Keys).

A keycap image can be tinted when the keys are translucent (Options -> Images).

Any key whose legend is longer than one character (Esc, Shift, Numpad, F1...)
can be renamed in the [labels] section of the settings file. The Options
dialog lists every key that can be renamed (Options -> Key labels).

Known problems:
  - Native Wayland: GTK can't keep a window on top, stop it from taking focus or
    move it, so Mv Up / Mv Dn / Dock are hidden there. That's why XWayland is
    used by default (see above). XWayland can look soft on fractionally scaled
    GNOME screens.
  - uinput sends scancodes, so what gets typed follows the xkb layout. The
    legends assume US ANSI.
"""
import bisect
import configparser
try:
    import fcntl
except ImportError:                  # Windows has no fcntl; it types with SendInput
    fcntl = None
import glob
import math
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import unicodedata
import wave

USAGE = """usage: oskewl.py [--x11 | --wayland]
  --x11      run through X11 / XWayland even on a Wayland session
  --wayland  stay a native Wayland client
"""


def _use_xwayland():
    # Chooses the GDK backend. This has to happen before GTK is imported.
    if "-h" in sys.argv[1:] or "--help" in sys.argv[1:]:
        print(USAGE)
        sys.exit(0)
    want = None
    for flag in ("--x11", "--wayland"):
        while flag in sys.argv:
            sys.argv.remove(flag)
            want = flag[2:]
    if want == "wayland" or os.environ.get("OSKEWL_REEXEC"):
        return False
    if want != "x11":
        wayland = (os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
                   or bool(os.environ.get("WAYLAND_DISPLAY")))
        if os.environ.get("GDK_BACKEND") or not (wayland and os.environ.get("DISPLAY")):
            return False                 # The user chose, or there is no XWayland
    os.environ["GDK_BACKEND"] = "x11,wayland"    # Tries X first, then Wayland
    return True


_FORCED_X11 = _use_xwayland()
_ARGV = list(sys.argv)


def _retry_native():
    # If forcing X11 left us with no display, start over and let GTK pick.
    if _FORCED_X11 and not os.environ.get("OSKEWL_REEXEC"):
        env = dict(os.environ, OSKEWL_REEXEC="1")
        env.pop("GDK_BACKEND", None)
        try:
            os.execve(sys.executable, [sys.executable] + _ARGV, env)
        except OSError:
            pass


_gtk_error = None
try:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gtk, Gdk, GLib, Pango  # noqa: E402
except (ImportError, ValueError, RuntimeError) as _e:
    _gtk_error = _e
if _gtk_error is not None or Gdk.Display.get_default() is None:
    _retry_native()
    if _gtk_error is None:
        sys.exit("OSKewl could not open a display. Start it from inside a "
                 "desktop session (on a Steam Deck: Desktop Mode).")
    sys.exit("OSKewl needs Python 3 with PyGObject and GTK 3 (%s).\n"
             "Usually already installed. If not, install them with your "
             "package manager:\n"
             "  Fedora / Bazzite : python3-gobject gtk3\n"
             "  Debian / Ubuntu  : python3-gi gir1.2-gtk-3.0\n"
             "  Windows          : install MSYS2 (msys2.org), then in its MINGW64 "
             "shell: pacman -S mingw-w64-x86_64-python "
             "mingw-w64-x86_64-python-gobject mingw-w64-x86_64-gtk3, and run "
             "OSKewl with that Python\n"
             "  Arch / SteamOS   : python-gobject gtk3  (SteamOS: run "
             "'sudo steamos-readonly disable' first; a SteamOS update removes "
             "it again)" % _gtk_error)
try:                                            # Should be there, but don't die without it
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf           # noqa: E402
except (ValueError, ImportError):
    GdkPixbuf = None


def cairo_ok():
    # The two image features paint with a cairo context in a "draw" handler. That
    # needs pycairo plus PyGObject's cairo support, which some distros ship as
    # separate packages (Debian / Ubuntu: python3-gi-cairo). Without them every
    # redraw raises "Couldn't find foreign struct converter for 'cairo.Context'".
    try:
        import cairo
        Gdk.cairo_set_source_rgba(
            cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1)), Gdk.RGBA())
        return True
    except (ImportError, TypeError):
        return False
    except Exception:           # Can't tell, so don't switch the images off
        return True


HAVE_CAIRO = cairo_ok()
NO_CAIRO_MSG = ("Warning: background / keycap images are switched off because "
                "pycairo or PyGObject's cairo support is missing (Debian / "
                "Ubuntu: python3-gi-cairo). Everything else works.")

if os.name == "nt":
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"),
                              "oskewl")
else:
    CONFIG_DIR = os.path.expanduser("~/.config/oskewl")
CONFIG_FILE = os.path.join(CONFIG_DIR, "settings.conf")

# evdev key codes, from linux/input-event-codes.h
KEY = {
    "ESC": 1, "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9,
    "9": 10, "0": 11, "MINUS": 12, "EQUAL": 13, "BACKSPACE": 14, "TAB": 15,
    "Q": 16, "W": 17, "E": 18, "R": 19, "T": 20, "Y": 21, "U": 22, "I": 23,
    "O": 24, "P": 25, "LEFTBRACE": 26, "RIGHTBRACE": 27, "ENTER": 28,
    "LEFTCTRL": 29, "A": 30, "S": 31, "D": 32, "F": 33, "G": 34, "H": 35,
    "J": 36, "K": 37, "L": 38, "SEMICOLON": 39, "APOSTROPHE": 40, "GRAVE": 41,
    "LEFTSHIFT": 42, "BACKSLASH": 43, "Z": 44, "X": 45, "C": 46, "V": 47,
    "B": 48, "N": 49, "M": 50, "COMMA": 51, "DOT": 52, "SLASH": 53,
    "RIGHTSHIFT": 54, "KPASTERISK": 55, "LEFTALT": 56, "SPACE": 57,
    "CAPSLOCK": 58, "NUMLOCK": 69, "SCROLLLOCK": 70,
    "KP7": 71, "KP8": 72, "KP9": 73, "KPMINUS": 74, "KP4": 75, "KP5": 76,
    "KP6": 77, "KPPLUS": 78, "KP1": 79, "KP2": 80, "KP3": 81, "KP0": 82,
    "KPDOT": 83, "KPENTER": 96, "RIGHTCTRL": 97, "KPSLASH": 98, "SYSRQ": 99,
    "RIGHTALT": 100, "HOME": 102, "UP": 103, "PAGEUP": 104, "LEFT": 105,
    "RIGHT": 106, "END": 107, "DOWN": 108, "PAGEDOWN": 109, "INSERT": 110,
    "DELETE": 111, "PAUSE": 119, "LEFTMETA": 125, "RIGHTMETA": 126,
    "COMPOSE": 127,
}
for _n, _c in enumerate(list(range(59, 69)) + [87, 88], 1):   # F1..F12
    KEY["F%d" % _n] = _c

CODE_NAME = {c: n.lower() for n, c in KEY.items()}   # 1 -> "esc", used as label ids

MOD_CODES = [KEY["LEFTSHIFT"], KEY["RIGHTSHIFT"], KEY["LEFTCTRL"],
             KEY["RIGHTCTRL"], KEY["LEFTALT"], KEY["RIGHTALT"],
             KEY["LEFTMETA"], KEY["RIGHTMETA"]]
SHIFT_CODES = (KEY["LEFTSHIFT"], KEY["RIGHTSHIFT"])


# Talking to /dev/uinput directly, no python-uinput needed
def _ioc(direction, nr, size):
    return (direction << 30) | (size << 16) | (ord("U") << 8) | nr


UI_DEV_CREATE = _ioc(0, 1, 0)
UI_DEV_DESTROY = _ioc(0, 2, 0)
UI_DEV_SETUP = _ioc(1, 3, 92)       # The struct uinput_setup is 92 bytes
UI_SET_EVBIT = _ioc(1, 100, 4)
UI_SET_KEYBIT = _ioc(1, 101, 4)
EV_SYN, EV_KEY = 0, 1
BUS_VIRTUAL = 0x06


UINPUT_PATHS = ("/dev/uinput", "/dev/input/uinput", "/dev/misc/uinput")
UDEV_RULE = 'KERNEL=="uinput", MODE="0660", GROUP="input", OPTIONS+="static_node=uinput"'


def _open_uinput():
    # Some distros put the node somewhere else. Keep the most useful error.
    err = None
    for path in UINPUT_PATHS:
        try:
            return os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as e:
            if err is None or (isinstance(e, PermissionError)
                               and not isinstance(err, PermissionError)):
                err = e
    raise err


def is_steamos():
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            return any(ln.strip().strip('"').lower() in ("id=steamos", "id=\"steamos\"")
                       for ln in f)
    except OSError:
        return False


def uinput_help(err):
    # What to tell the user when the virtual keyboard can't be created
    out = ["Could not set up the virtual keyboard (%s)." % err, ""]
    if isinstance(err, FileNotFoundError):
        out += ["The uinput kernel module is not loaded. Load it now with:",
                "  sudo modprobe uinput",
                "and keep it loaded after a reboot with:",
                "  echo uinput | sudo tee /etc/modules-load.d/uinput.conf"]
    else:
        out += ["OSKewl needs permission to write to /dev/uinput. One-time fix:",
                "  echo '%s' | sudo tee /etc/udev/rules.d/99-uinput.rules" % UDEV_RULE,
                "  sudo usermod -aG input $USER",
                "  sudo udevadm control --reload-rules && sudo udevadm trigger",
                "then log out and back in (the group change needs that).",
                "",
                "Stopgap until the next reboot (lets any local user inject "
                "keystrokes, so only for testing):",
                "  sudo chmod 666 /dev/uinput"]
    if is_steamos():
        out += ["",
                "Steam Deck: run these in Konsole in Desktop Mode. If sudo asks "
                "for a password you never set, run 'passwd' first. A SteamOS "
                "update can remove the rule, so repeat it if typing stops working."]
    return "\n".join(out)


class UInput:
    # Virtual keyboard. emit(code, 1) presses a key, emit(code, 0) releases it.

    def __init__(self, codes, name="OSKewl"):
        self.fd = _open_uinput()
        try:
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
            for code in codes:
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
            setup = struct.pack("HHHH80sI", BUS_VIRTUAL, 0, 0, 1,
                                name.encode(), 0)
            fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
        except OSError:
            os.close(self.fd)
            raise
        self._warned = False

    def emit(self, code, value):
        data = (struct.pack("llHHi", 0, 0, EV_KEY, code, value)
                + struct.pack("llHHi", 0, 0, EV_SYN, 0, 0))
        try:
            os.write(self.fd, data)
        except OSError as e:
            if not self._warned:
                print("Warning: uinput write failed (%s)" % e, file=sys.stderr)
                self._warned = True

    def tap(self, code, mods=()):
        for m in mods:
            self.emit(m, 1)
        self.emit(code, 1)
        self.emit(code, 0)
        for m in reversed(mods):
            self.emit(m, 0)

    def close(self):
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        except OSError:
            pass
        os.close(self.fd)


def _win_structs():
    import ctypes
    from ctypes import wintypes
    ptr = ctypes.c_size_t                      # ULONG_PTR

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ptr)]

    class MOUSEINPUT(ctypes.Structure):        # Only here so the union is the right size
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ptr)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                    ("wParamH", wintypes.WORD)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]
    return INPUT


class WinInput(UInput):
    # Windows: the same emit / tap interface, done with SendInput through ctypes.
    # Keys go in as scancodes, like on Linux, so the Windows keyboard layout decides
    # what gets typed. Our key codes are Linux ones; for the main block they are
    # the same numbers as PS/2 scancodes, and these are the ones that need the
    # "extended" (E0) flag:
    EXT = {97: 0x1D, 100: 0x38, 96: 0x1C, 98: 0x35, 99: 0x37, 102: 0x47,
           103: 0x48, 104: 0x49, 105: 0x4B, 106: 0x4D, 107: 0x4F, 108: 0x50,
           109: 0x51, 110: 0x52, 111: 0x53, 125: 0x5B, 126: 0x5C, 127: 0x5D}
    VK_ONLY = {69: (0x90, 1), 119: (0x13, 0)}    # NumLock, Pause: sent by virtual key

    def __init__(self, codes=None, name=None):
        import ctypes
        self._ct = ctypes
        self._INPUT = _win_structs()
        self._send = ctypes.windll.user32.SendInput
        self._send.argtypes = (ctypes.c_uint, ctypes.POINTER(self._INPUT), ctypes.c_int)
        self._send.restype = ctypes.c_uint
        self._warned = False

    def _key(self, vk, scan, flags):
        inp = self._INPUT(type=1)              # INPUT_KEYBOARD
        inp.ki.wVk, inp.ki.wScan, inp.ki.dwFlags = vk, scan, flags
        if not self._send(1, self._ct.byref(inp), self._ct.sizeof(self._INPUT)) \
                and not self._warned:
            print("Warning: SendInput failed", file=sys.stderr)
            self._warned = True

    def emit(self, code, value):
        up = 0 if value else 2                 # KEYEVENTF_KEYUP
        if code in self.VK_ONLY:
            vk, ext = self.VK_ONLY[code]
            self._key(vk, 0, up | ext)         # 1 = KEYEVENTF_EXTENDEDKEY
        elif code in self.EXT:
            self._key(0, self.EXT[code], 8 | 1 | up)    # 8 = KEYEVENTF_SCANCODE
        else:
            self._key(0, code, 8 | up)

    def type_unicode(self, cp):
        # Types any character directly, whatever the keyboard layout is
        data = chr(cp).encode("utf-16-le")
        for i in range(0, len(data), 2):
            unit = data[i] | (data[i + 1] << 8)
            self._key(0, unit, 4)              # 4 = KEYEVENTF_UNICODE
            self._key(0, unit, 4 | 2)

    def close(self):
        pass


def make_input(codes):
    return WinInput(codes) if os.name == "nt" else UInput(codes)


def read_led(name):
    # True/False from the keyboard LED ('capslock' / 'numlock'), or None if there
    # is no such LED (then we just keep track ourselves).
    if os.name == "nt":
        try:
            import ctypes
            vk = 0x14 if name == "capslock" else 0x90
            return bool(ctypes.windll.user32.GetKeyState(vk) & 1)
        except Exception:
            return None
    paths = glob.glob("/sys/class/leds/*::%s/brightness" % name)
    if not paths:
        return None
    for p in paths:
        try:
            with open(p) as f:
                if int((f.read() or "0").strip()) > 0:
                    return True
        except (OSError, ValueError):
            pass
    return False


# Click sound (stdlib only, shells out to whichever player is installed)
SOUND_VERSION = 1       # Bump this if you change a preset, because the old wavs are cached
DEFAULT_SOUND = "click"
# Short, quiet key sounds, made on first use (no files shipped).
#   tones : (Hz, decay secs, amplitude) decaying sines
#   sweep : (start Hz, end Hz, sweep time, decay, amplitude) pitch drop
#   noise : (amplitude, decay, low-pass 0..1; smaller = duller)
#   level : final peak volume, kept low on purpose (it was way too loud at first)
SOUNDS = {
    "click": dict(label="Soft click", len=0.035, level=0.40,
                  tones=[(2600, 0.0035, 0.50), (190, 0.009, 0.45)],
                  noise=(0.35, 0.0035, 1.0)),
    "tick":  dict(label="Tick", len=0.022, level=0.32,
                  tones=[(4200, 0.0012, 0.60)], noise=(0.25, 0.0010, 1.0)),
    "dink":  dict(label="Dink", len=0.10, level=0.30,
                  tones=[(1850, 0.028, 0.55), (5500, 0.010, 0.18)],
                  noise=(0.10, 0.0015, 1.0)),
    "tap":   dict(label="Wood tap", len=0.055, level=0.40,
                  tones=[(720, 0.007, 0.60), (1450, 0.004, 0.25)],
                  noise=(0.20, 0.003, 0.25)),
    "thock": dict(label="Thock", len=0.075, level=0.42,
                  tones=[(210, 0.013, 0.70), (430, 0.006, 0.20)],
                  noise=(0.18, 0.004, 0.12)),
    "pop":   dict(label="Pop", len=0.055, level=0.36, tones=[],
                  sweep=(1100, 320, 0.009, 0.012, 0.80),
                  noise=(0.08, 0.002, 1.0)),
    "tink":  dict(label="Glass tink", len=0.09, level=0.28,
                  tones=[(3300, 0.016, 0.50), (4950, 0.010, 0.25),
                         (7400, 0.005, 0.10)]),
    "ping":  dict(label="Soft ping", len=0.12, level=0.26,
                  tones=[(2400, 0.040, 0.60), (3600, 0.015, 0.12)]),
    "blip":  dict(label="Blip", len=0.03, level=0.30,
                  tones=[(1500, 0.006, 0.60), (3000, 0.003, 0.25)]),
    "bubble": dict(label="Bubble", len=0.06, level=0.32, tones=[],
                   sweep=(420, 1500, 0.012, 0.016, 0.80)),
    "drop":  dict(label="Water drop", len=0.07, level=0.30, tones=[],
                  sweep=(2200, 650, 0.006, 0.014, 0.80),
                  noise=(0.05, 0.001, 1.0)),
    "snap":  dict(label="Finger snap", len=0.03, level=0.34,
                  tones=[(3200, 0.0018, 0.35)], noise=(0.70, 0.0022, 1.0)),
    "rubber": dict(label="Rubber dome", len=0.06, level=0.40,
                   tones=[(140, 0.014, 0.70), (300, 0.005, 0.15)],
                   noise=(0.12, 0.004, 0.08)),
    "keycap": dict(label="Keycap", len=0.05, level=0.40,
                   tones=[(480, 0.008, 0.55), (960, 0.004, 0.20)],
                   noise=(0.25, 0.003, 0.35)),
    "typewriter": dict(label="Typewriter", len=0.06, level=0.38,
                       tones=[(900, 0.006, 0.40), (2100, 0.003, 0.25)],
                       noise=(0.50, 0.003, 0.7)),
    "clack": dict(label="Clack (down + up)", len=0.03, level=0.38,
                  tones=[(2600, 0.0035, 0.50), (190, 0.009, 0.45)],
                  noise=(0.35, 0.0035, 1.0), echo=[(0.028, 0.45)]),
}


def synth_sound(p, rate=44100):
    rng = random.Random(7)
    n = int(rate * p["len"])
    out, phase, lp = [], 0.0, 0.0
    tail = int(rate * 0.002)
    for i in range(n):
        t = i / rate
        s = 0.0
        for f, d, a in p["tones"]:
            s += a * math.sin(2 * math.pi * f * t) * math.exp(-t / d)
        if "sweep" in p:
            f0, f1, tau, d, a = p["sweep"]
            phase += 2 * math.pi * (f1 + (f0 - f1) * math.exp(-t / tau)) / rate
            s += a * math.sin(phase) * math.exp(-t / d)
        if "noise" in p:
            a, d, alpha = p["noise"]
            lp += alpha * ((rng.random() * 2 - 1) - lp)
            s += a * lp * math.exp(-t / d)
        if i < 16:
            s *= i / 16.0
        if n - i <= tail:
            s *= (n - i) / tail
        out.append(s)
    echoes = p.get("echo")
    if echoes:                      # Delayed, quieter copies; this fakes the key-up
        mixed = out + [0.0] * int(rate * max(d for d, _ in echoes))
        for delay, gain in echoes:
            off = int(rate * delay)
            for i, v in enumerate(out):
                mixed[off + i] += v * gain
        out = mixed
    k = p["level"] / max(1e-9, max(abs(x) for x in out)) * 32767
    return b"".join(struct.pack("<h", int(x * k)) for x in out)


class ClickPlayer:
    CANDIDATES = (["pw-play"], ["paplay"], ["aplay", "-q"],
                  ["canberra-gtk-play", "-f"], ["play", "-q"],
                  ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"])

    def __init__(self):
        self.cmds = [c for c in self.CANDIDATES if shutil.which(c[0])]
        if os.name == "nt":              # winsound is part of Python, but wav only
            self.cmds = [["winsound"]]
        self._procs = []                 # (Popen, start time)

    @property
    def cmd(self):                       # None if there's nothing to play with
        return self.cmds[0] if self.cmds else None

    def preset_file(self, preset):
        if preset not in SOUNDS:
            preset = DEFAULT_SOUND
        path = os.path.join(CONFIG_DIR, "sounds",
                            "%s_v%d.wav" % (preset, SOUND_VERSION))
        if os.path.isfile(path) and os.path.getsize(path) > 44:
            return path                  # 44 bytes is a header with no audio, so the file is broken
        tmp = path + ".tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with wave.open(tmp, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(44100)
                w.writeframes(synth_sound(SOUNDS[preset]))
            os.replace(tmp, path)        # So we never end up with half a wav
            return path
        except OSError:
            return None

    def _reap(self):
        # Clean up finished players, kill stuck ones, and move on to the next
        # player if this one errors out (pw-play without PipeWire).
        now = GLib.get_monotonic_time() / 1e6
        alive = []
        for proc, t0 in self._procs:
            rc = proc.poll()
            if rc is None:
                if now - t0 > 3.0:       # A click takes milliseconds, so this one is stuck
                    proc.kill()
                    proc.wait()
                else:
                    alive.append((proc, t0))
            elif rc != 0 and len(self.cmds) > 1:
                self.cmds.pop(0)
        self._procs = alive

    def play(self, path="", preset=DEFAULT_SOUND):
        # Custom file if there is one, otherwise the preset
        if not self.cmds:
            return
        if not (path and os.path.isfile(path)):
            path = self.preset_file(preset)
        if not path:
            return
        if os.name == "nt":
            try:
                import winsound
                winsound.PlaySound(path, winsound.SND_FILENAME
                                   | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            except Exception:
                pass
            return
        self._reap()
        if len(self._procs) >= 8:        # Don't stack up players while a key is repeating
            return
        try:
            self._procs.append((subprocess.Popen(
                self.cmds[0] + [path], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
                GLib.get_monotonic_time() / 1e6))
        except OSError:
            if len(self.cmds) > 1:       # Use the next player next time
                self.cmds.pop(0)


# Settings
DEFAULTS = {
    "layout": "windows",      # "windows" or "standard"
    "bg": "#1a1a1a",          # Window background (what shows between keys)
    "key": "#303030",         # Key face
    "text": "#ffffff",        # Legends
    "border": "#5e5e5e",      # Key borders
    "highlight": "#0078d7",   # Sticky / held / lock-on keys
    "border_px": 1,
    "spacing": 4,             # Gap between keys, in px
    "font": "Sans",
    "font_scale": 100,        # Percent of the auto-fit legend size
    "glyph_case": "auto",     # Letter keys: auto = follow Shift/Caps, upper, lower
    "lock_ms": 400,           # A 2nd click within this many ms locks a modifier, 0 = never
    "opacity": 1.0,           # Key faces
    "bg_opacity": 1.0,        # Window + gaps between keys, separate from key opacity
    "numpad": False,
    "sound": False,
    "sound_preset": DEFAULT_SOUND,   # Built-in sound
    "sound_file": "",         # Custom file; overrides the preset when set
    "bg_image": "",           # PNG / JPEG behind the keys
    "bg_scale": "cover",      # cover (fill + crop) | stretch | contain (fit)
    "keycap_image": "",       # PNG / JPEG used as every key's face
    "keycap_mode": "slice",   # slice (keep edges, stretch middle) | stretch
    "keycap_slice": 0,        # Edge size in image px for "slice"; 0 = auto
    "keycap_tint_on": False,  # Tint the keys when a keycap image is used and the keys are translucent
    "keycap_tint": "#000000", # Tint color
    "title": "OSKewl",   # Title bar text (empty = none)
    "title_px": 13,
    "title_h": 30,            # Title bar height, in px
    "width": 1100,
    "height": 340,
    "char_method": "unicode" if os.name == "nt" else "paste",   # How non-ASCII characters from the Chars map are typed
    "map_w": 760,             # Size of the Chars window
    "map_h": 400,
    "map_font": "",           # Font of the Chars window; empty = same as the legends
}
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def load_config():
    cfg = dict(DEFAULTS)
    cfg["labels"] = {}
    # strict=False so a duplicated line from hand-editing doesn't throw the whole file out
    p = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        p.read(CONFIG_FILE, encoding="utf-8")
    except (configparser.Error, UnicodeError) as e:
        print("Warning: cannot read %s (%s), using defaults. A copy of the "
              "file is kept as .bad" % (CONFIG_FILE, e), file=sys.stderr)
        try:
            shutil.copy2(CONFIG_FILE, CONFIG_FILE + ".bad")
        except OSError:
            pass
        return cfg
    cfg["labels"] = read_labels(p)
    for k, d in DEFAULTS.items():
        try:
            if isinstance(d, bool):
                cfg[k] = p.getboolean("oskewl", k)
            elif isinstance(d, int):
                cfg[k] = p.getint("oskewl", k)
            elif isinstance(d, float):
                cfg[k] = p.getfloat("oskewl", k)
            else:
                cfg[k] = p.get("oskewl", k)
        except (configparser.Error, ValueError):
            pass
    for k in ("bg", "key", "text", "border", "highlight", "keycap_tint"):
        if not _HEX.match(str(cfg[k])):
            cfg[k] = DEFAULTS[k]
    cfg["border_px"] = max(0, min(8, cfg["border_px"]))
    cfg["spacing"] = max(0, min(16, cfg["spacing"]))
    cfg["font_scale"] = max(50, min(200, cfg["font_scale"]))
    if cfg["glyph_case"] not in ("auto", "upper", "lower"):
        cfg["glyph_case"] = "auto"
    cfg["lock_ms"] = max(0, min(3000, cfg["lock_ms"]))
    cfg["opacity"] = max(0.2, min(1.0, cfg["opacity"]))
    cfg["bg_opacity"] = max(0.0, min(1.0, cfg["bg_opacity"]))
    if cfg["bg_scale"] not in ("cover", "stretch", "contain"):
        cfg["bg_scale"] = "cover"
    if cfg["keycap_mode"] not in ("slice", "stretch"):
        cfg["keycap_mode"] = "slice"
    cfg["keycap_slice"] = max(0, min(400, cfg["keycap_slice"]))
    if cfg["layout"] not in LAYOUTS:
        cfg["layout"] = "windows"
    if cfg["sound_preset"] not in SOUNDS:
        cfg["sound_preset"] = DEFAULT_SOUND
    cfg["title_px"] = max(8, min(24, cfg["title_px"]))
    cfg["title_h"] = max(18, min(60, cfg["title_h"]))
    cfg["width"] = max(300, cfg["width"])
    cfg["height"] = max(150, cfg["height"])
    if cfg["char_method"] not in ("paste", "termpaste", "unicode"):
        cfg["char_method"] = "paste"
    cfg["map_w"] = max(300, cfg["map_w"])
    cfg["map_h"] = max(200, cfg["map_h"])
    return cfg


LABELS_HELP = """
# Key legends. Put new text after the = sign to rename a key's legend, for
# example "numpad = Num". Leave a line empty to keep the default text.
# Only the text drawn on the key changes, not what it types.
# Edit this while OSKewl is closed: the file is rewritten when it quits.
"""


def save_config(cfg):
    p = configparser.ConfigParser(interpolation=None)
    p["oskewl"] = {k: str(v) for k, v in cfg.items() if k != "labels"}
    # Every renamable key is written out (empty = default) so the file works as a template
    labels = cfg.get("labels", {})
    lp = configparser.ConfigParser(interpolation=None)
    lp["labels"] = {k: labels.get(k, "") for k in label_catalog()}
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            p.write(f)
            f.write(LABELS_HELP)
            lp.write(f)
    except OSError as e:
        print("Warning: could not write settings (%s)" % e, file=sys.stderr)


# Color helpers
def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def rgb_hex(t):
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(c)))) for c in t)


def mix_hex(a, b, t):
    return rgb_hex([x + t * (y - x) for x, y in zip(hex_rgb(a), hex_rgb(b))])


def contrast_hex(bg):
    r, g, b = hex_rgb(bg)
    return "#000000" if 0.299 * r + 0.587 * g + 0.114 * b > 150 else "#ffffff"


def rgba_css(h, a):
    r, g, b = hex_rgb(h)
    return "rgba(%d,%d,%d,%.2f)" % (r, g, b, a)


def hex_to_rgba(h):
    c = Gdk.RGBA()
    c.parse(h)
    return c


def rgba_to_hex(c):
    return rgb_hex((c.red * 255, c.green * 255, c.blue * 255))


# Layouts. 1 grid column = 1/4 of a normal key, and a key row is 2 grid rows,
# so half-height keys and tall ones (numpad + and Enter) work out.
#   windows   = the Windows OSK
#   standard  = plain US 104-key keyboard
LAYOUTS = {"windows": "Windows OSK", "standard": "Standard 104-key"}
MOD_TIP = ("Click: next key only · click again quickly: hold · "
           "click again: release")
DOCK_TIP = ("Dock to the bottom of the screen and fill its width. "
            "Click again to switch between above the taskbar and the very "
            "bottom. Shift + click: dock without changing the width")
X11_ONLY = ("mvup", "mvdn", "dock")      # Hidden on native Wayland: no window moving there
CHARS_TIP = ("Open a map of every character in the keyboard's font. Click a "
             "character to type it")


def primary_monitor_size():
    try:
        d = Gdk.Display.get_default()
        g = (d.get_primary_monitor() or d.get_monitor(0)).get_geometry()
        return g.width, g.height
    except Exception:
        return None


def is_wayland():
    d = Gdk.Display.get_default()
    name = type(d).__name__ if d is not None else ""
    if "Wayland" in name:
        return True
    if "X11" in name:
        return False
    return os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"


def _ch(name, base, alt=None, w=4, **kw):
    return dict(kind="char", code=KEY[name], base=base, alt=alt, w=w, **kw)


def _letter(c):
    return _ch(c, c.lower(), c, letter=True)


def _mod(name, label, w=4, tip=MOD_TIP):
    return dict(kind="mod", code=KEY[name], base=label, alt=None, w=w, tip=tip)


def _act(name, label, tip, w=4, **kw):
    return dict(kind="action", code=None, action=name, base=label, alt=None,
                w=w, tip=tip, **kw)


def _split(L, r, col, top, bottom):
    # Two half-height keys stacked in the space of one normal key
    L.row(r, col, [top], rs=1)
    L.row(r + 1, col, [bottom], rs=1)


def _fade_numpad():
    return (_act("fade", "Fade", "Toggle translucent keyboard", rs=1),
            _act("numpad", "Numpad", "Show / hide the numeric keypad", rs=1))


def _opt_layout():
    return (_act("options", "Options", "Colors, spacing, font, sound", rs=1),
            _act("layout", "Layout", "Switch between the Windows OSK and the "
                 "standard 104-key layout", rs=1))


def _move_pair():
    return (_act("mvup", "Mv Up", "Move the keyboard up (not on native Wayland)", rs=1),
            _act("mvdn", "Mv Dn", "Move the keyboard down (not on native Wayland)", rs=1))


def _special(kind, name, label, w=4, tip=None):
    return dict(kind=kind, code=KEY[name], base=label, alt=None, w=w, tip=tip)


class _Layout:
    def __init__(self, cols, cols_num, units, wayland):
        self.cols, self.cols_num, self.units = cols, cols_num, units
        self.wayland = wayland
        self.keys = []       # (spec, col, row, colspan, rowspan, group)
        self.spacers = []    # (col, row, colspan, rowspan, group)

    def row(self, r, col, items, group="main", rs=2, expect=None):
        start = col
        for it in items:
            w = it if isinstance(it, int) else it["w"]
            if not isinstance(it, int) and not (
                    self.wayland and it.get("action") in X11_ONLY):
                self.keys.append((it, col, r, w, it.get("rs", rs), group))
            col += w
        if expect is not None:
            assert col - start == expect, (r, col - start, expect)

    def spacer(self, col, row, cs, rs, group="main"):
        self.spacers.append((col, row, cs, rs, group))


def _numrow():
    return [("GRAVE", "`", "~"), ("1", "1", "!"), ("2", "2", "@"),
            ("3", "3", "#"), ("4", "4", "$"), ("5", "5", "%"),
            ("6", "6", "^"), ("7", "7", "&"), ("8", "8", "*"),
            ("9", "9", "("), ("0", "0", ")"), ("MINUS", "-", "_"),
            ("EQUAL", "=", "+")]


def _layout_windows(wayland):
    L = _Layout(75, 88, 10, wayland)
    r0 = [_ch("ESC", "Esc")]
    for i, (n, b, a) in enumerate(_numrow()):
        kw = {"fn": ("F%d" % i, KEY["F%d" % i])} if i >= 1 else {}
        r0.append(_ch(n, b, a, **kw))
    r0.append(_ch("BACKSPACE", "⌫", w=6))
    r1 = ([_ch("TAB", "Tab", w=6)] + [_letter(c) for c in "QWERTYUIOP"]
          + [_ch("LEFTBRACE", "[", "{"), _ch("RIGHTBRACE", "]", "}"),
             _ch("BACKSLASH", "\\", "|"), _ch("DELETE", "Del")])
    r2 = ([_special("caps", "CAPSLOCK", "Caps", 8)]
          + [_letter(c) for c in "ASDFGHJKL"]
          + [_ch("SEMICOLON", ";", ":"), _ch("APOSTROPHE", "'", '"'),
             _ch("ENTER", "Enter", w=10)])
    r3 = ([_mod("LEFTSHIFT", "Shift", w=10)] + [_letter(c) for c in "ZXCVBNM"]
          + [_ch("COMMA", ",", "<"), _ch("DOT", ".", ">"), _ch("SLASH", "/", "?"),
             _ch("UP", "↑"), _mod("RIGHTSHIFT", "Shift", w=8)])
    r4 = [dict(kind="fn", code=None, base="Fn", alt=None, w=4,
               tip="Fn: number row becomes F1–F12. " + MOD_TIP),
          _mod("LEFTCTRL", "Ctrl"),
          _mod("LEFTMETA", "⊞", tip="Super / Windows key. " + MOD_TIP),
          _mod("LEFTALT", "Alt"),
          _ch("SPACE", "", w=22),
          _mod("RIGHTALT", "Alt"), _mod("RIGHTCTRL", "Ctrl"),
          _ch("LEFT", "←"), _ch("DOWN", "↓"), _ch("RIGHT", "→"),
          _ch("COMPOSE", "☰", tip="Menu")]
    for i, row in enumerate([r0, r1, r2, r3, r4]):
        L.row(2 * i, 0, row, expect=62)
    nav = [
        [_ch("HOME", "Home"), _ch("PAGEUP", "PgUp")],
        [_ch("END", "End"), _ch("PAGEDOWN", "PgDn")],
        [_ch("INSERT", "Insert"), _ch("PAUSE", "Pause")],
        [_ch("SYSRQ", "PrtScn"), _ch("SCROLLLOCK", "ScrLk")],
    ]
    L.spacer(62, 0, 1, 10)
    for i, row in enumerate(nav):
        L.row(2 * i, 63, row, expect=8)
    # The right-hand column is the OSK's own buttons
    _split(L, 0, 71, *_fade_numpad())
    _split(L, 2, 71, *_move_pair())
    _split(L, 4, 71, _act("dock", "Dock", DOCK_TIP, rs=1),
           _act("charmap", "Chars", CHARS_TIP, rs=1))
    _split(L, 6, 71, *_opt_layout())
    L.spacer(75, 0, 1, 10, "numpad")
    kp = lambda n, b, w=3: _ch(n, b, w=w)          # noqa: E731
    numpad = [
        [kp("KP7", "7"), kp("KP8", "8"), kp("KP9", "9"), kp("KPSLASH", "/")],
        [kp("KP4", "4"), kp("KP5", "5"), kp("KP6", "6"), kp("KPASTERISK", "*")],
        [kp("KP1", "1"), kp("KP2", "2"), kp("KP3", "3"), kp("KPMINUS", "-")],
        [kp("KP0", "0", 6), kp("KPDOT", "."), kp("KPPLUS", "+")],
        [kp("KPENTER", "Enter", 6), _special("numlock", "NUMLOCK", "NumLock", 6)],
    ]
    for i, row in enumerate(numpad):
        L.row(2 * i, 76, row, "numpad", expect=12)
    return L


def _layout_std(wayland):
    L = _Layout(74, 92, 13, wayland)
    fk = lambda a, b: [_ch("F%d" % i, "F%d" % i) for i in range(a, b + 1)]  # noqa: E731
    L.row(0, 0, [_ch("ESC", "Esc"), 4] + fk(1, 4) + [2] + fk(5, 8) + [2] + fk(9, 12),
          expect=60)
    L.row(3, 0, [_ch(n, b, a) for n, b, a in _numrow()]
          + [_ch("BACKSPACE", "Backspace", w=8)], expect=60)
    L.row(5, 0, [_ch("TAB", "Tab", w=6)] + [_letter(c) for c in "QWERTYUIOP"]
          + [_ch("LEFTBRACE", "[", "{"), _ch("RIGHTBRACE", "]", "}"),
             _ch("BACKSLASH", "\\", "|", w=6)], expect=60)
    L.row(7, 0, [_special("caps", "CAPSLOCK", "Caps Lock", 7)]
          + [_letter(c) for c in "ASDFGHJKL"]
          + [_ch("SEMICOLON", ";", ":"), _ch("APOSTROPHE", "'", '"'),
             _ch("ENTER", "Enter", w=9)], expect=60)
    L.row(9, 0, [_mod("LEFTSHIFT", "Shift", w=9)] + [_letter(c) for c in "ZXCVBNM"]
          + [_ch("COMMA", ",", "<"), _ch("DOT", ".", ">"), _ch("SLASH", "/", "?"),
             _mod("RIGHTSHIFT", "Shift", w=11)], expect=60)
    L.row(11, 0, [_mod("LEFTCTRL", "Ctrl", 5),
                  _mod("LEFTMETA", "⊞", 5, "Super / Windows key. " + MOD_TIP),
                  _mod("LEFTALT", "Alt", 5), _ch("SPACE", "", w=25),
                  _mod("RIGHTALT", "Alt", 5),
                  _mod("RIGHTMETA", "⊞", 5, "Super / Windows key. " + MOD_TIP),
                  _ch("COMPOSE", "☰", w=5, tip="Menu"),
                  _mod("RIGHTCTRL", "Ctrl", 5)], expect=60)
    # Nav block: PrtSc/ScrLk/Pause, Ins/Home/PgUp, Del/End/PgDn, arrows below.
    # The empty spots in the caps row hold the OSK buttons.
    L.row(0, 62, [_ch("SYSRQ", "PrtScn"), _ch("SCROLLLOCK", "ScrLk"),
                  _ch("PAUSE", "Pause")], expect=12)
    L.row(3, 62, [_ch("INSERT", "Insert"), _ch("HOME", "Home"),
                  _ch("PAGEUP", "PgUp")], expect=12)
    L.row(5, 62, [_ch("DELETE", "Del"), _ch("END", "End"),
                  _ch("PAGEDOWN", "PgDn")], expect=12)
    _split(L, 7, 62, *_opt_layout())
    _split(L, 7, 66, *_fade_numpad())
    # Dock sits under PgDn, in the gap beside the Options / Fade pairs
    _split(L, 7, 70, _act("dock", "Dock", DOCK_TIP, rs=1),
           _act("charmap", "Chars", CHARS_TIP, rs=1))
    L.row(9, 62, [4, _ch("UP", "↑")], expect=8)
    L.row(11, 62, [_ch("LEFT", "←"), _ch("DOWN", "↓"), _ch("RIGHT", "→")], expect=12)
    L.spacer(60, 0, 2, 13)
    L.spacer(0, 2, 74, 1)
    L.spacer(74, 0, 2, 13, "numpad")
    L.spacer(74, 2, 18, 1, "numpad")
    kp = lambda n, b, w=4, **kw: _ch(n, b, w=w, **kw)      # noqa: E731
    L.row(3, 76, [_special("numlock", "NUMLOCK", "NumLock", 4), kp("KPSLASH", "/"),
                  kp("KPASTERISK", "*"), kp("KPMINUS", "-")], "numpad", expect=16)
    L.row(5, 76, [kp("KP7", "7"), kp("KP8", "8"), kp("KP9", "9"),
                  kp("KPPLUS", "+", rs=4)], "numpad", expect=16)
    L.row(7, 76, [kp("KP4", "4"), kp("KP5", "5"), kp("KP6", "6"), 4],
          "numpad", expect=16)
    L.row(9, 76, [kp("KP1", "1"), kp("KP2", "2"), kp("KP3", "3"),
                  kp("KPENTER", "Enter", rs=4)], "numpad", expect=16)
    L.row(11, 76, [kp("KP0", "0", 8), kp("KPDOT", "."), 4], "numpad", expect=16)
    return L


def build_layout(name, wayland):
    return (_layout_std if name == "standard" else _layout_windows)(wayland)


# Renamable legends. A key can be renamed if its legend is longer than one
# character. Its id is the evdev name in lowercase ("esc", "leftshift", "kpenter"),
# or the action name for the OSK's own buttons ("numpad", "options", "dock").
# The F1-F12 shown on the number row while Fn is on use the ids "f1".."f12".
LABEL_MAX = 16          # Longest legend accepted, in characters
_CATALOG = None


def label_id(spec):
    if spec["kind"] == "action":
        return spec["action"]
    if spec["kind"] == "fn":
        return "fn"
    return CODE_NAME[spec["code"]]


def label_catalog():
    # {id: {"defaults": {layout: text}, "fn": layouts where it's only the Fn legend,
    #       "x11": True if the key only exists on X11}}, in layout order
    global _CATALOG
    if _CATALOG is None:
        cat = {}

        def note(kid, lid, text, fn=False, x11=False):
            e = cat.setdefault(kid, dict(defaults={}, fn=set(), x11=False))
            e["defaults"][lid] = text
            if fn:
                e["fn"].add(lid)
            e["x11"] = e["x11"] or x11
        for lid in LAYOUTS:
            for spec, *_ in build_layout(lid, False).keys:
                f = spec.get("fn")
                if f:
                    note(f[0].lower(), lid, f[0], fn=True)
                if len(spec["base"]) > 1:
                    note(label_id(spec), lid, spec["base"],
                         x11=spec.get("action") in X11_ONLY)
        _CATALOG = cat
    return _CATALOG


def read_labels(parser):
    out = {}
    if not parser.has_section("labels"):
        return out
    known = label_catalog()
    for k, v in parser.items("labels"):
        v = v.strip()[:LABEL_MAX]
        if k not in known:
            print("Warning: [labels] has an unknown key name '%s', ignored" % k,
                  file=sys.stderr)
        elif v:
            out[k] = v
    return out


def apply_labels(spec, labels):
    # A copy of the key spec with the user's legends swapped in
    if not labels:
        return spec
    new = {}
    f = spec.get("fn")
    if f and labels.get(f[0].lower()):
        new["fn"] = (labels[f[0].lower()], f[1])
    if len(spec["base"]) > 1 and labels.get(label_id(spec)):
        new["base"] = labels[label_id(spec)]
    return dict(spec, **new) if new else spec


# Keycap image scaling. GTK 3 CSS can't do a 9-slice center, so GdkPixbuf does it
def render_keycap(src, w, h, mode, slice_px, unit_h):
    # "stretch" squashes the whole image into w x h.
    # "slice" cuts it into 3x3: the corners and edges keep their shape and only
    # the middle stretches, so bevels stay sharp on wide keys (Space, Enter).
    # The edge size on screen is scaled as if the image were one key tall (unit_h).
    interp = GdkPixbuf.InterpType.BILINEAR
    sw, sh = src.get_width(), src.get_height()
    if mode != "slice" or w < 6 or h < 6:
        return src.scale_simple(w, h, interp)
    sl = slice_px or round(min(sw, sh) * 0.25)
    sl = max(1, min(sl, (sw - 1) // 2, (sh - 1) // 2))
    e = max(1, round(sl * unit_h / sh))
    ex, ey = min(e, w // 2), min(e, h // 2)
    xs, ys = [0, sl, sw - sl, sw], [0, sl, sh - sl, sh]
    xd, yd = [0, ex, w - ex, w], [0, ey, h - ey, h]
    dst = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, w, h)
    dst.fill(0)
    for iy in range(3):
        for ix in range(3):
            sx, sy = xs[ix], ys[iy]
            cw, chh = xs[ix + 1] - sx, ys[iy + 1] - sy
            dx, dy = xd[ix], yd[iy]
            dw, dh = xd[ix + 1] - dx, yd[iy + 1] - dy
            if cw <= 0 or chh <= 0 or dw <= 0 or dh <= 0:
                continue
            sub = src.new_subpixbuf(sx, sy, cw, chh)
            sub.scale(dst, dx, dy, dw, dh, dx, dy, dw / cw, dh / chh, interp)
    return dst


# A single key
class KeyButton:
    def __init__(self, spec):
        self.spec = spec
        base = spec["base"]
        self.is_text = len(base) > 1
        self.dual = bool(spec.get("alt")) and not spec.get("letter")
        self.half = spec.get("rs") == 1          # Half-height key, small centered text

        self.button = Gtk.Button()
        self.button.set_can_focus(False)
        self.button.get_style_context().add_class("key")
        if spec.get("tip"):
            self.button.set_tooltip_text(spec["tip"])

        self.main = Gtk.Label(label=base)
        self.main.set_ellipsize(Pango.EllipsizeMode.END)
        self.main.get_style_context().add_class(
            "key-half" if self.half else
            ("key-text" if self.is_text else "key-main"))
        if self.half:
            self.main.set_halign(Gtk.Align.CENTER)
            self.main.set_valign(Gtk.Align.CENTER)
        elif self.dual:                          # Dual-legend keys: the main one goes on the bottom
            self.main.set_halign(Gtk.Align.CENTER)
            self.main.set_valign(Gtk.Align.END)
            self.main.set_margin_bottom(5)
        elif self.is_text:                     # Named keys go top-left, like Windows
            self.main.set_halign(Gtk.Align.START)
            self.main.set_valign(Gtk.Align.START)
            self.main.set_margin_start(8)
            self.main.set_margin_top(6)
        else:
            self.main.set_halign(Gtk.Align.CENTER)
            self.main.set_valign(Gtk.Align.CENTER)

        self.alt = Gtk.Label(label="")
        self.alt.get_style_context().add_class("key-alt")
        self.alt.set_halign(Gtk.Align.START)
        self.alt.set_valign(Gtk.Align.START)
        self.alt.set_margin_start(7)
        self.alt.set_margin_top(4)
        self.alt.set_no_show_all(True)
        self.alt.set_visible(False)

        # Stack, bottom to top: keycap image (optional), tint (hover/pressed
        # color over the image), main legend, small legend.
        # The cap has to be a windowless widget, so it's an empty Box. My first
        # try was a DrawingArea and it ate the mouse: only the border strip
        # around it still reached the button (no hover or click in the middle
        # of a key).
        self.cap = Gtk.Box()                     # Paints the keycap; has no size of its own
        self.cap.set_size_request(1, 1)
        self.cap.set_no_show_all(True)
        self.cap.set_visible(False)
        self.tint = Gtk.Box()
        self.tint.get_style_context().add_class("key-tint")
        overlay = Gtk.Overlay()
        overlay.add(self.cap)
        for w in (self.tint, self.main, self.alt):
            overlay.add_overlay(w)
            overlay.set_overlay_pass_through(w, True)
        self.button.add(overlay)

        self._shown = (base, None)
        self._classes = set()

    def legends(self, shift, caps, fn_on, lcase="auto"):
        s = self.spec
        f = s.get("fn")
        if f and fn_on:
            return f[0], None
        if s.get("letter"):
            if lcase == "upper":              # Like a physical keycap
                return s["alt"], None
            if lcase == "lower":
                return s["base"], None
            return (s["alt"] if shift != caps else s["base"]), None
        if self.dual:
            return (s["alt"], s["base"]) if shift else (s["base"], s["alt"])
        return s["base"], None

    def refresh_legends(self, shift, caps, fn_on, lcase="auto"):
        main, alt = self.legends(shift, caps, fn_on, lcase)
        if (main, alt) == self._shown:
            return
        self._shown = (main, alt)
        self.main.set_text(main)
        self.alt.set_text(alt or "")
        self.alt.set_visible(bool(alt))

    def set_cap_active(self, on):
        self.cap.set_visible(on)
        self.set_classes(capped=on)
        self.cap.queue_draw()

    def set_classes(self, **flags):
        ctx = self.button.get_style_context()
        for name, on in flags.items():
            if on and name not in self._classes:
                ctx.add_class(name)
                self._classes.add(name)
            elif not on and name in self._classes:
                ctx.remove_class(name)
                self._classes.discard(name)


# Typing a single character
_ASCII = None


def ascii_key(ch):
    # (keycode, needs_shift) for a printable ASCII character on a US keyboard,
    # or None. Those are sent as ordinary key presses.
    global _ASCII
    if _ASCII is None:
        t = {" ": (KEY["SPACE"], False)}
        for name, base, alt in _numrow():
            t[base] = (KEY[name], False)
            t[alt] = (KEY[name], True)
        for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            t[c.lower()] = (KEY[c], False)
            t[c] = (KEY[c], True)
        for name, base, alt in (("LEFTBRACE", "[", "{"), ("RIGHTBRACE", "]", "}"),
                                ("BACKSLASH", "\\", "|"), ("SEMICOLON", ";", ":"),
                                ("APOSTROPHE", "'", '"'), ("COMMA", ",", "<"),
                                ("DOT", ".", ">"), ("SLASH", "/", "?")):
            t[base] = (KEY[name], False)
            t[alt] = (KEY[name], True)
        _ASCII = t
    return _ASCII.get(ch)


def hex_key(d):
    return KEY[d] if d.isdigit() else KEY[d.upper()]


def glyph_text(cp):
    # (text for the key, True if it should be drawn small). Combining marks get
    # a dotted circle to sit on, and invisible characters show their code.
    ch = chr(cp)
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me", "Mc"):
        return "◌" + ch, False
    if cat in ("Zs", "Cf", "Zl", "Zp"):
        return "%X" % cp, True
    return ch, False


def char_name(cp):
    ch = chr(cp)
    name = unicodedata.name(ch, "")
    if not name:
        name = "PRIVATE USE CHARACTER" if unicodedata.category(ch) == "Co" else "(no name)"
    return name


def char_info(cp):
    # What the hover line and tooltip show, e.g. "U+1F600   GRINNING FACE   (UTF-8: F0 9F 98 80)"
    utf8 = " ".join("%02X" % b for b in chr(cp).encode("utf-8"))
    return "U+%04X   %s   (UTF-8: %s)" % (cp, char_name(cp), utf8)


# The Chars window: a scrollable grid of every character the font has a glyph for.
# Only one screenful of keys exists. Scrolling just changes which characters they
# show, so a font with 50,000 glyphs costs no more than one with 200.
CM_COLS, CM_ROWS = 16, 8
CM_SCAN_LIMIT = 0x30000         # Planes 0-2: everything with real glyphs
CM_SKIP = ("Cc", "Cs", "Cn")    # Controls, surrogates, unassigned
CM_JUMPS = (("Basic", 0x20), ("Latin", 0xC0), ("Greek", 0x370), ("Cyrillic", 0x400),
            ("Arrows", 0x2190), ("Math", 0x2200), ("Boxes", 0x2500),
            ("Shapes", 0x25A0), ("Symbols", 0x2600), ("Dingbats", 0x2700),
            ("Kana", 0x3040), ("CJK", 0x4E00), ("Emoji", 0x1F300))


class CharMap(Gtk.Window):
    def __init__(self, app):
        super().__init__(title="Characters", name="toplevel")
        self.app = app
        n = CM_COLS * CM_ROWS
        self.chars = []                         # Code points the font has, ascending
        self.names = []                         # Their lowercase Unicode names, same order
        self.view = self.chars                  # What is shown: all of them, or the search results
        self.query = ""
        self.searching = False
        self.cps = [None] * n                   # What each key shows right now
        self._small = [False] * n
        self._cov = None
        self._scan_pos = 0x20
        self._scan_id = self._css_id = None
        self._px = 0
        self._font = self._effective_font()
        self._want_cp = None                    # Top character to return to after a font change
        self._fams = None                       # Installed font families, sorted
        self._chooser = None
        self._screen = self.get_screen()

        self.set_keep_above(True)
        self.set_focus_on_map(False)
        self.set_can_focus(False)
        self.set_accept_focus(False)           # So clicks type into the other app
        w, h = app.cfg["map_w"], app.cfg["map_h"]
        mon = primary_monitor_size()
        if mon:
            w, h = min(w, mon[0]), min(h, mon[1])
        self.set_default_size(w, h)
        visual = self._screen.get_rgba_visual()
        if visual is not None and self._screen.is_composited():
            self.set_visual(visual)
        self.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)

        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.set_decoration_layout(":close")
        header.set_title("Characters")
        self.set_titlebar(header)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.set_name("kbarea")
        self.add(outer)
        jumps = Gtk.Box()
        jumps.set_name("grid")
        for side in ("start", "end", "top"):
            getattr(jumps, "set_margin_" + side)(4)
        for text, cp in CM_JUMPS:
            b, _lab = self._button(text, "key-half")
            b.connect("clicked", lambda _w, cp=cp: self.jump(cp))
            jumps.pack_start(b, True, True, 0)
        outer.pack_start(jumps, False, False, 0)

        mid = Gtk.Box()
        outer.pack_start(mid, True, True, 0)
        self.grid = Gtk.Grid()
        self.grid.set_name("grid")
        self.grid.set_row_homogeneous(True)
        self.grid.set_column_homogeneous(True)
        for side in ("start", "end", "top", "bottom"):
            getattr(self.grid, "set_margin_" + side)(4)
        self.btns, self.labels = [], []
        for i in range(n):
            b, lab = self._button("", "cm-glyph")
            b.connect("clicked", self.on_pick, i)
            b.connect("enter-notify-event", self.on_enter, i)
            b.connect("leave-notify-event", lambda _w, _e: self._show_info(None))
            self.grid.attach(b, i % CM_COLS, i // CM_COLS, 1, 1)
            self.btns.append(b)
            self.labels.append(lab)
        mid.pack_start(self.grid, True, True, 0)
        self.adj = Gtk.Adjustment.new(0, 0, CM_ROWS, 1, CM_ROWS - 1, CM_ROWS)
        self.bar = Gtk.Scrollbar(orientation=Gtk.Orientation.VERTICAL,
                                 adjustment=self.adj)
        mid.pack_start(self.bar, False, False, 0)

        # Name of the key under the pointer (tooltips can't be relied on in a
        # window that never has focus)
        self.info = Gtk.Label(xalign=0)
        self.info.set_name("cminfo")
        self.info.set_ellipsize(Pango.EllipsizeMode.END)
        self.info.set_margin_start(6)
        self.info.set_margin_end(6)
        outer.pack_start(self.info, False, False, 0)

        # Search row. The box can't take keyboard focus (nothing in this window
        # can), so while Search is on, the OSK's own keys are routed into it.
        sbar = Gtk.Box()
        sbar.set_name("grid")
        for side in ("start", "end"):
            getattr(sbar, "set_margin_" + side)(4)
        self._search_btn, _l = self._button("Search", "key-half")
        self._search_btn.set_tooltip_text(
            "Find characters by name (the font's characters only). While Search "
            "is on, the keys you press on this keyboard go into the box instead "
            "of the other app. Note: you may NEED to use this on-screen keyboard "
            "to type in the search box, because a physical keyboard may not "
            "reach it. Enter or Search again finishes, Esc clears")
        self._search_btn.connect("clicked", lambda _w: self.set_searching(not self.searching))
        self.entry = Gtk.Entry()
        self.entry.set_editable(False)
        self.entry.set_can_focus(False)
        self.entry.connect("button-press-event", lambda _w, _e: self.set_searching(True))
        clear, _l = self._button("Clear", "key-half")
        clear.connect("clicked", lambda _w: self.set_query(""))
        sbar.pack_start(self._search_btn, False, False, 0)
        sbar.pack_start(self.entry, True, True, 0)
        sbar.pack_start(clear, False, False, 0)
        outer.pack_start(sbar, False, False, 0)
        self.set_searching(False)

        # Font bar: step through every installed font (or scroll the mouse wheel
        # over the name) and the map changes right away
        fbar = Gtk.Box()
        fbar.set_name("grid")
        for side in ("start", "end", "bottom"):
            getattr(fbar, "set_margin_" + side)(4)
        prev, _l = self._button("\u25c0", "key-half")
        prev.set_tooltip_text("Previous font")
        prev.connect("clicked", lambda _w: self.step_font(-1))
        nxt, _l = self._button("\u25b6", "key-half")
        nxt.set_tooltip_text("Next font")
        nxt.connect("clicked", lambda _w: self.step_font(1))
        self._name_btn, self._name_lab = self._button("", "key-half")
        self._name_btn.set_tooltip_text(
            "Click to choose a font from a list. Scroll the mouse wheel here to "
            "step through the fonts")
        self._name_btn.add_events(Gdk.EventMask.SCROLL_MASK
                                  | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self._name_btn.connect("clicked", self.choose_font)
        self._name_btn.connect("scroll-event", self.on_name_scroll)
        same, _l = self._button("Keys font", "key-half")
        same.set_tooltip_text("Use the same font as the keyboard's legends")
        same.connect("clicked", lambda _w: self.set_map_font(""))
        fbar.pack_start(prev, False, False, 0)
        fbar.pack_start(self._name_btn, True, True, 0)
        fbar.pack_start(nxt, False, False, 0)
        fbar.pack_start(same, False, False, 0)
        outer.pack_start(fbar, False, False, 0)
        self._update_font_label()

        self.provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            self._screen, self.provider, Gtk.STYLE_PROVIDER_PRIORITY_USER)
        self.adj.connect("value-changed", lambda _a: self._fill())
        self.grid.connect("size-allocate", self.on_grid_alloc)
        self.connect("scroll-event", self.on_scroll)
        self.connect("configure-event", self.on_configure)
        self.connect("destroy", self._on_destroy)
        self._begin_scan()

    def _button(self, text, label_class):
        # Looks like a key on the main keyboard (same CSS)
        b = Gtk.Button()
        b.set_can_focus(False)
        b.get_style_context().add_class("key")
        lab = Gtk.Label(label=text)
        lab.set_ellipsize(Pango.EllipsizeMode.END)
        lab.get_style_context().add_class(label_class)
        b.add(lab)
        # Same touch clean-up as the main keys
        b.connect("button-release-event", self.app.on_button_event)
        b.connect("touch-event", self.app.on_touch)
        return b, lab

    # Which characters the font has
    def _effective_font(self):
        return self.app.cfg["map_font"] or self.app.cfg["font"]

    def _begin_scan(self):
        cached = self.app._cm_cache.get(self._font)
        if cached is not None:                  # Seen this font already: instant
            self.chars, self.names = cached
            self._scan_pos = CM_SCAN_LIMIT
            self.view = self.chars
            self._refilter()
            self._apply_want()
            return
        self.chars, self.names, self._cov = [], [], None
        self.view, self._scan_pos = self.chars, 0x20
        try:
            desc = Pango.FontDescription.from_string(self._font)
            font = self.get_pango_context().load_font(desc)
            self._cov = font.get_coverage(Pango.Language.get_default())
        except Exception as e:
            print("Warning: cannot read the font's coverage (%s); the character "
                  "map lists every assigned character instead" % e, file=sys.stderr)
        self._scan_id = GLib.idle_add(self._scan_chunk)

    def _scan_chunk(self):
        end = min(self._scan_pos + 16384, CM_SCAN_LIMIT)
        out, names, cov = self.chars, self.names, self._cov
        cat, uname = unicodedata.category, unicodedata.name
        if cov is not None:
            get, none = cov.get, Pango.CoverageLevel.NONE
        for cp in range(self._scan_pos, end):
            if cov is not None and get(cp) == none:
                continue
            ch = chr(cp)
            if cat(ch) not in CM_SKIP:
                out.append(cp)
                names.append(uname(ch, "").lower())
        self._scan_pos = end
        if end >= CM_SCAN_LIMIT:
            self._scan_id = None                # So the hover line stops saying "reading"
        self._refilter()
        self._apply_want()
        if end >= CM_SCAN_LIMIT:
            cache = self.app._cm_cache
            cache[self._font] = (self.chars, self.names)
            while len(cache) > 8:               # Keep the last few fonts
                cache.pop(next(iter(cache)))
            return False
        return True

    def _apply_want(self):
        # After a font change, go back to the same part of the map once the scan
        # has got that far
        cp = self._want_cp
        if cp is not None and self._scan_pos > cp:
            self._want_cp = None
            self.jump(cp)

    def rescan(self):
        # The font changed (does nothing if it is the same one)
        font = self._effective_font()
        if font == self._font:
            return
        if self._scan_id:
            GLib.source_remove(self._scan_id)
            self._scan_id = None
        first = int(self.adj.get_value()) * CM_COLS
        if first < len(self.view):
            self._want_cp = self.view[first]
        self._font = font
        self.cps = [None] * len(self.cps)
        for btn, lab in zip(self.btns, self.labels):
            lab.set_text("")
            btn.set_sensitive(False)
        self._begin_scan()

    # Choosing the font
    def _family(self):
        desc = Pango.FontDescription.from_string(self._font)
        return (desc.get_family() or "Sans").split(",")[0].strip()

    def _update_font_label(self):
        fam = self._family()
        self._name_lab.set_text(fam if self.app.cfg["map_font"]
                                else fam + "  (keyboard font)")

    def refresh_font(self):
        # The setting changed somewhere else (Options, reset to defaults)
        self._update_font_label()
        self.rescan()
        self._apply_css()

    def set_map_font(self, font):
        self.app.cfg["map_font"] = font
        self.refresh_font()

    def _families(self):
        if self._fams is None:
            try:
                self._fams = sorted((f.get_name() for f in
                                     self.get_pango_context().list_families()),
                                    key=str.lower)
            except Exception:
                self._fams = []
        return self._fams

    def step_font(self, d):
        fams = self._families()
        if not fams:
            return
        low = [f.lower() for f in fams]
        cur = self._family().lower()
        i = low.index(cur) if cur in low else (-1 if d > 0 else 0)
        self.set_map_font(fams[(i + d) % len(fams)])

    def on_name_scroll(self, _w, ev):
        d = ev.direction
        if d == Gdk.ScrollDirection.UP:
            self.step_font(-1)
        elif d == Gdk.ScrollDirection.DOWN:
            self.step_font(1)
        elif d == Gdk.ScrollDirection.SMOOTH:
            dy = ev.get_scroll_deltas()[-1]
            if dy:
                self.step_font(1 if dy > 0 else -1)
        else:
            return False
        return True

    def choose_font(self, _w=None):
        # The list updates the map as you move through it. Close or Cancel puts
        # the old font back. Unlike this window the dialog takes focus, so the
        # keyboard can type into its search box.
        if self._chooser is not None:
            self._chooser.present()
            return
        before = self.app.cfg["map_font"]
        dlg = Gtk.FontChooserDialog(title="Character map font", transient_for=self)
        dlg.set_font(self._font)
        dlg.set_default_size(420, 480)

        def on_font(d, _param):
            f = d.get_font()
            if f:
                self.set_map_font(f)

        def on_response(d, resp):
            if resp != Gtk.ResponseType.OK:
                self.set_map_font(before)
            d.destroy()

        dlg.connect("notify::font", on_font)
        dlg.connect("response", on_response)
        dlg.connect("destroy", lambda _d: setattr(self, "_chooser", None))
        self._chooser = dlg
        dlg.show()

    def _update_range(self):
        rows = -(-len(self.view) // CM_COLS)
        self.adj.set_upper(max(rows, CM_ROWS))
        self._scroll_to(self.adj.get_value())   # Keep the position inside the new range

    # Showing them
    def _fill(self):
        first = int(self.adj.get_value()) * CM_COLS
        n = len(self.view)
        for i, (b, lab) in enumerate(zip(self.btns, self.labels)):
            idx = first + i
            cp = self.view[idx] if idx < n else None
            if cp == self.cps[i]:
                continue
            self.cps[i] = cp
            if cp is None:
                lab.set_text("")
                b.set_sensitive(False)
                b.set_tooltip_text(None)
                continue
            text, small = glyph_text(cp)
            lab.set_text(text)
            if small != self._small[i]:
                self._small[i] = small
                ctx = lab.get_style_context()
                ctx.add_class("key-half" if small else "cm-glyph")
                ctx.remove_class("cm-glyph" if small else "key-half")
            b.set_sensitive(True)
            b.set_tooltip_text(char_info(cp))

    # Searching by name
    def _refilter(self):
        q = self.query.strip().lower()
        if not q:
            self.view = self.chars
        else:
            hexq = q[2:].strip() if q.startswith(("u+", "0x")) else None
            words = q.split()
            if hexq is not None:                # "u+1f60" finds code points by hex
                self.view = [cp for cp in self.chars if ("%x" % cp).startswith(hexq)]
            else:                               # Every word has to be in the name
                self.view = [cp for cp, nm in zip(self.chars, self.names)
                             if all(w in nm for w in words)]
        self._update_range()
        self._fill()
        self._show_info(None)

    def set_query(self, q):
        self.query = q
        self.entry.set_text(q)
        self.adj.set_value(0)
        self._refilter()

    def set_searching(self, on):
        self.searching = on
        ctx = self._search_btn.get_style_context()
        (ctx.add_class if on else ctx.remove_class)("latched")
        self.entry.set_placeholder_text(
            "Use the on-screen keys to type a name, e.g. smile or arrow" if on
            else "Click Search, then use the on-screen keys (name, or u+1F60 for a code)")

    def search_key(self, kb):
        # Called for every typing key of the main keyboard while Search is on.
        # True = used here, so it is not typed into the other app.
        s = kb.spec
        code = s["code"]
        text = kb._shown[0] if kb._shown else ""
        if code == KEY["BACKSPACE"]:
            self.set_query(self.query[:-1])
        elif code in (KEY["ENTER"], KEY["KPENTER"]):
            self.set_searching(False)
        elif code == KEY["ESC"]:
            self.set_query("")
            self.set_searching(False)
        elif code == KEY["SPACE"]:
            self.set_query(self.query + " ")
        elif s["kind"] == "char" and len(text) == 1 and 32 < ord(text) < 127:
            self.set_query(self.query + text)
        else:
            return False
        return True

    def on_enter(self, _btn, _ev, i):
        if self.cps[i] is not None:
            self._show_info(self.cps[i])
        return False

    def _show_info(self, cp):
        if cp is not None:
            self.info.set_text(char_info(cp))
            return
        q, n = self.query.strip(), len(self.view)
        text = ('%d characters match "%s"' % (n, q) if q
                else "%d characters in this font" % n)
        self.info.set_text(text + ("   (reading the font...)" if self._scan_id else ""))

    def jump(self, cp):
        idx = bisect.bisect_left(self.view, cp)
        self._scroll_to(idx // CM_COLS)

    def _scroll_to(self, row):
        a = self.adj
        a.set_value(max(0, min(row, a.get_upper() - a.get_page_size())))

    def on_scroll(self, _w, ev):
        d = ev.direction
        if d == Gdk.ScrollDirection.UP:
            step = -3
        elif d == Gdk.ScrollDirection.DOWN:
            step = 3
        elif d == Gdk.ScrollDirection.SMOOTH:
            step = ev.get_scroll_deltas()[-1] * 3
        else:
            return False
        self._scroll_to(self.adj.get_value() + step)
        return True

    def on_pick(self, _btn, i):
        cp = self.cps[i]
        if cp is not None:
            self.app.play()
            self.app.type_char(cp)

    # Sizes
    def on_grid_alloc(self, _grid, alloc):
        cell = min(alloc.width / CM_COLS, alloc.height / CM_ROWS)
        px = max(9, int(cell * 0.45 * self.app.cfg["font_scale"] / 100.0))
        if px != self._px:
            self._px = px
            if not self._css_id:
                self._css_id = GLib.idle_add(self._apply_css)

    def _apply_css(self):
        self._css_id = None
        desc = Pango.FontDescription.from_string(self._font)
        fam = (desc.get_family() or "Sans").split(",")[0]
        fam = re.sub(r'["\\;{}]', "", fam).strip() or "Sans"
        style = "normal" if desc.get_style() == Pango.Style.NORMAL else "italic"
        css = ('#grid button.key label.cm-glyph { font-size: %dpx; font-family: '
               '"%s"; font-weight: %d; font-style: %s; }'
               % (self._px or 16, fam, int(desc.get_weight()), style))
        css += " #cminfo { color: %s; font-size: 12px; }" % self.app.cfg["text"]
        try:
            self.provider.load_from_data(css.encode("utf-8"))
        except GLib.GError as e:
            print("CSS error: %s" % e.message, file=sys.stderr)
        return False

    def on_configure(self, _w, _ev):
        self.app.cfg["map_w"], self.app.cfg["map_h"] = self.get_size()
        return False

    def _on_destroy(self, _w):
        for attr in ("_scan_id", "_css_id"):
            src = getattr(self, attr)
            if src:
                GLib.source_remove(src)
                setattr(self, attr, None)
        Gtk.StyleContext.remove_provider_for_screen(self._screen, self.provider)
        if self._chooser is not None:
            self._chooser.destroy()
        self.app._cm = None


# Main window
class OSKewl(Gtk.Window):
    def __init__(self, uin, player):
        super().__init__(title="OSKewl", name="toplevel")
        self.uin = uin
        self.player = player
        self.cfg = load_config()

        self.state = {c: 0 for c in MOD_CODES}      # 0 = off, 1 = sticky, 2 = held
        self.state["fn"] = 0
        self._sticky_time = {}                            # When each modifier went sticky
        self.caps_on = False
        self.num_on = False
        self.faded = False
        self._dock_low = False             # Next Dock click goes to the very bottom
        self._dock_id, self._dock_tries = None, 0
        self._cm, self._cm_cache = None, {}             # Chars window, glyph lists by font
        self._leds_ignore_till = 0.0
        self._px = (22, 14, 13)                     # Main / text / alt legend px
        self._css_queued = False
        self._opt = None
        self._numpad_chk = None
        self._layout_cmb = None
        self._label_cells = {}                      # Options dialog: id -> "shown now" label
        self._rep_delay_id = self._rep_id = None
        self._repeat_code, self._repeat_mods = None, []
        self.keys, self.btn_map, self.kp_widgets = [], {}, []
        self.wayland = is_wayland()
        self._cap_src, self._cap_cache, self._unit_h = None, {}, 50.0
        self._cols = self._cols_num = 1
        self._units = 1

        self.set_border_width(0)
        self.set_resizable(True)
        self.set_keep_above(True)
        self.set_modal(False)
        self.set_focus_on_map(False)
        self.set_can_focus(False)
        self.set_accept_focus(False)
        w, h = self.cfg["width"], self.cfg["height"]
        mon = primary_monitor_size()
        if mon:                          # Never open bigger than the screen
            w, h = min(w, mon[0]), min(h, mon[1])
        self.set_default_size(w, h)
        self.set_default_icon_name("preferences-desktop-keyboard")
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            # Need the RGBA visual for CSS alpha. Don't set_app_paintable(True)
            # here: I tried it and GTK stops painting the window background
            # completely, so the gaps between keys went see-through whatever
            # the opacity was set to.
            self.set_visual(visual)

        self.header = Gtk.HeaderBar()
        self.header.set_show_close_button(True)
        self.header.set_decoration_layout(":minimize,maximize,close")
        self._apply_title()
        self.set_titlebar(self.header)

        self.grid = Gtk.Grid()
        self.grid.set_name("grid")
        self.grid.set_row_homogeneous(True)
        self.grid.set_column_homogeneous(True)
        for side in ("start", "end", "top", "bottom"):
            getattr(self.grid, "set_margin_" + side)(4)
        # The bg image is drawn on this box instead of the window, so it covers
        # just the key area (margins too) and scales with it.
        self.area = Gtk.Box()
        self.area.set_name("kbarea")
        self.area.pack_start(self.grid, True, True, 0)
        # Our handler runs before the Box's own draw, so the image goes down
        # first and the keys get painted over it.
        if HAVE_CAIRO:
            self.area.connect("draw", self._on_bg_draw)
        self.add(self.area)
        self._bg_src, self._bg_cache = None, None
        self._load_bg()
        self._load_keycap()

        self._build_grid()

        self.provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            screen, self.provider, Gtk.STYLE_PROVIDER_PRIORITY_USER)
        self.apply_css()

        self.grid.connect("size-allocate", self.on_grid_alloc)
        self.connect("configure-event", self.on_configure)
        GLib.timeout_add(500, self._sync_leds)

    # Building
    def _build_grid(self):
        lay = build_layout(self.cfg["layout"], self.wayland)
        self._cols, self._cols_num, self._units = lay.cols, lay.cols_num, lay.units
        self.keys, self.btn_map, self.kp_widgets = [], {}, []
        for spec, col, row, cs, rs, group in lay.keys:
            kb = KeyButton(apply_labels(spec, self.cfg["labels"]))
            self.keys.append(kb)
            self.btn_map[kb.button] = kb
            b = kb.button
            if spec["kind"] == "action":
                b.connect("clicked", self.on_action, kb)
            else:
                b.connect("pressed", self.on_pressed)
                b.connect("released", self.on_released)
                b.connect("leave-notify-event", self.on_released)
            # Every key, the OSK's own buttons too, needs this: GTK never sends
            # a "leave" after a touch, so the key would stay highlighted
            b.connect("button-release-event", self.on_button_event)
            b.connect("touch-event", self.on_touch)
            if HAVE_CAIRO:
                kb.cap.connect("draw", self._on_cap_draw)
            kb.set_cap_active(self._cap_src is not None)
            self.grid.attach(b, col, row, cs, rs)
            if group == "numpad":
                self.kp_widgets.append(b)
        # Empty grid columns/rows collapse, so these invisible boxes hold the gaps open
        for col, row, cs, rs, group in lay.spacers:
            box = Gtk.Box()
            self.grid.attach(box, col, row, cs, rs)
            if group == "numpad":
                self.kp_widgets.append(box)
        for w in self.kp_widgets:
            w.show_all()                 # The labels inside the keys need this first
            w.set_no_show_all(True)      # Otherwise a later show_all skips them
        self._apply_cap_opacity()

    # Background image
    def _load_bg(self):
        self._bg_src, self._bg_cache = None, None
        path = self.cfg["bg_image"]
        if path and not HAVE_CAIRO:
            print(NO_CAIRO_MSG, file=sys.stderr)
        elif GdkPixbuf is not None and path and os.path.isfile(path):
            try:
                self._bg_src = GdkPixbuf.Pixbuf.new_from_file(path)
            except GLib.GError as e:
                print("Warning: cannot load background image (%s)" % e.message,
                      file=sys.stderr)
        self.area.queue_draw()

    def _bg_alpha(self):
        c = self.cfg
        return min(c["bg_opacity"], 0.35) if self.faded else c["bg_opacity"]

    def _on_bg_draw(self, widget, cr):
        src = self._bg_src
        alpha = self._bg_alpha()
        if src is None or alpha <= 0:
            return False
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        if w < 2 or h < 2:
            return False
        sw, sh = src.get_width(), src.get_height()
        mode = self.cfg["bg_scale"]
        if mode == "stretch":
            dw, dh = w, h
        else:
            f = (max if mode == "cover" else min)(w / sw, h / sh)
            dw, dh = max(1, round(sw * f)), max(1, round(sh * f))
        key = (dw, dh)
        if self._bg_cache is None or self._bg_cache[0] != key:
            try:
                pb = src.scale_simple(dw, dh, GdkPixbuf.InterpType.BILINEAR)
            except Exception as e:
                print("Warning: background draw failed (%s)" % e, file=sys.stderr)
                return False
            self._bg_cache = (key, pb)
        pb = self._bg_cache[1]
        cr.save()
        cr.rectangle(0, 0, w, h)
        cr.clip()
        Gdk.cairo_set_source_pixbuf(cr, pb, (w - dw) // 2, (h - dh) // 2)
        cr.paint_with_alpha(alpha)      # This is where the bg opacity slider takes effect
        cr.restore()
        return False

    # Keycap image
    def _load_keycap(self):
        self._cap_src, self._cap_cache = None, {}
        path = self.cfg["keycap_image"]
        if path and not HAVE_CAIRO:
            print(NO_CAIRO_MSG, file=sys.stderr)
            return
        if GdkPixbuf is None or not path or not os.path.isfile(path):
            return
        try:
            self._cap_src = GdkPixbuf.Pixbuf.new_from_file(path)
        except GLib.GError as e:
            print("Warning: cannot load keycap image (%s)" % e.message,
                  file=sys.stderr)

    def _apply_keycaps(self):
        on = self._cap_src is not None
        for kb in self.keys:
            kb.set_cap_active(on)
        self._apply_cap_opacity()
        self.apply_css()
        self.queue_resize()

    def _apply_cap_opacity(self):
        if self._cap_src is None:
            return
        c = self.cfg
        a = min(c["opacity"], 0.35) if self.faded else c["opacity"]
        for kb in self.keys:
            kb.cap.set_opacity(a)

    def _on_cap_draw(self, widget, cr):
        if self._cap_src is None:
            return False
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        if w < 2 or h < 2:
            return False
        mode, sl = self.cfg["keycap_mode"], self.cfg["keycap_slice"]
        key = (w, h, mode, sl, int(self._unit_h))
        pb = self._cap_cache.get(key)
        try:
            if pb is None:
                pb = render_keycap(self._cap_src, w, h, mode, sl, self._unit_h)
                if len(self._cap_cache) > 300:
                    self._cap_cache.clear()
                self._cap_cache[key] = pb
            Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
            cr.paint()
        except Exception as e:
            print("Warning: keycap draw failed (%s)" % e, file=sys.stderr)
        return False

    def _rerender_caps(self):
        self._cap_cache.clear()
        for kb in self.keys:
            kb.cap.queue_draw()

    def rebuild_layout(self):
        self._cancel_repeat()
        for child in self.grid.get_children():
            self.grid.remove(child)
        self.state["fn"] = 0
        self._build_grid()
        self.grid.show_all()
        self._apply_numpad()
        self.refresh()
        self._refresh_label_cells()
        self._px = (0, 0, 0)
        self.queue_resize()

    def _label_markup(self, kid):
        # What the key shows right now (custom legends in bold)
        custom = self.cfg["labels"].get(kid)
        if custom:
            return "<b>%s</b>" % GLib.markup_escape_text(custom)
        d = label_catalog()[kid]["defaults"]
        return GLib.markup_escape_text(
            d.get(self.cfg["layout"]) or next(iter(d.values())))

    def _refresh_label_cells(self):
        for kid, cell in self._label_cells.items():
            cell.set_markup(self._label_markup(kid))

    def _cols_now(self):
        return self._cols_num if self.cfg["numpad"] else self._cols

    def _set_layout(self, name):
        if name not in LAYOUTS or name == self.cfg["layout"]:
            return
        try:
            w, h = self.get_size()
            chrome = h - self.grid.get_allocated_height()
        except Exception:
            chrome = None
        self.cfg["layout"] = name
        save_config(self.cfg)
        self.rebuild_layout()
        if chrome is not None and not self.is_maximized():
            # Try to keep the keys roughly square after the switch
            body = (w - 8) * 2.0 * self._units / self._cols_now() + 8
            self.resize(w, int(body + chrome))
        if self._layout_cmb is not None:
            self._layout_cmb.set_active_id(name)

    def finish_show(self):
        # Call right after show_all()
        self._apply_numpad()
        self._sync_leds(force=True)
        self.refresh()

    def _apply_title(self):
        t = self.cfg["title"]
        self.header.set_title(t)
        self.set_title(t or "OSKewl")

    def _apply_numpad(self):
        for w in self.kp_widgets:
            w.set_visible(self.cfg["numpad"])

    # CSS
    def build_css(self):
        c = self.cfg
        a = min(c["opacity"], 0.35) if self.faded else c["opacity"]
        ab = min(c["bg_opacity"], 0.35) if self.faded else c["bg_opacity"]
        bg, key, text, hi = c["bg"], c["key"], c["text"], c["highlight"]
        edge = c["border"]
        hover = mix_hex(key, text, 0.12)
        hi_fg, press_fg = contrast_hex(hi), contrast_hex(text)

        desc = Pango.FontDescription.from_string(c["font"])
        fam = (desc.get_family() or "Sans").split(",")[0]
        fam = re.sub(r'["\\;{}]', "", fam).strip() or "Sans"
        weight = int(desc.get_weight())
        style = "normal" if desc.get_style() == Pango.Style.NORMAL else "italic"

        bw, sp = c["border_px"], c["spacing"]
        lo, hi_m = sp // 2, sp - sp // 2
        m_px, t_px, a_px = self._px
        h_px = max(7, int(t_px * 0.9))
        # Tint laid over the keycap image, only while the keys are translucent.
        # The more see-through the keys are, the stronger the tint.
        tint_bg = "transparent"
        if self._cap_src is not None and c["keycap_tint_on"] and a < 1.0:
            tint_bg = rgba_css(c["keycap_tint"], (1.0 - a) * 0.6)
        # The bg image is not done in CSS because GTK 3 CSS can't fade an image.
        # _on_bg_draw() paints it with the bg opacity instead.

        return f"""
        #toplevel {{ background-color: {rgba_css(bg, ab)}; }}
        headerbar {{
            background-image: none; background-color: {rgba_css(bg, ab)};
            border: 0px; box-shadow: none;
            min-height: {c["title_h"]}px; padding: 0px 2px; margin: 0px;
        }}
        headerbar .title {{
            color: {text}; font-size: {c["title_px"]}px; padding: 0px;
        }}
        headerbar button {{
            background-image: none; background-color: transparent;
            border: 0px; box-shadow: none; color: {text};
            min-height: 0px; min-width: 0px; padding: 0px 6px; margin: 0px;
        }}
        headerbar button:hover {{ background-color: alpha({text}, 0.15); }}
        #grid {{ background-color: transparent; }}
        #kbarea {{ background-color: transparent; }}

        #grid button.key {{
            background-image: none;
            background-color: {rgba_css(key, a)};
            border: {bw}px solid {rgba_css(edge, a)};
            border-radius: 0px;
            box-shadow: none; text-shadow: none; outline: none;
            padding: 0px;
            margin: {lo}px {hi_m}px {hi_m}px {lo}px;
            min-width: 0px; min-height: 0px;
        }}
        #grid button.key:hover, #grid button.key:focus {{
            background-image: none;
            background-color: {rgba_css(hover, a)};
            border-color: {hi};
        }}
        #grid button.key.latched, #grid button.key.latched:hover {{
            background-color: {rgba_css(hi, a)}; border-color: {hi};
        }}
        #grid button.key.locked, #grid button.key.locked:hover {{
            background-color: {rgba_css(hi, a)}; border-color: {hi};
            box-shadow: inset 0 -4px 0 0 {hi_fg};
        }}
        #grid button.key.pressed, #grid button.key.pressed:hover,
        #grid button.key:active {{
            background-color: {rgba_css(text, a)}; border-color: {text};
        }}

        /* The keycap image supplies the key face; the tint gives state feedback over it */
        #grid button.key.capped, #grid button.key.capped:hover,
        #grid button.key.capped:focus, #grid button.key.capped:active,
        #grid button.key.capped.latched, #grid button.key.capped.latched:hover,
        #grid button.key.capped.locked, #grid button.key.capped.locked:hover,
        #grid button.key.capped.pressed, #grid button.key.capped.pressed:hover {{
            background-image: none; background-color: transparent;
            border-color: transparent; box-shadow: none;
        }}
        #grid button.key .key-tint {{ background-color: {tint_bg}; }}
        #grid button.key.capped:hover .key-tint {{
            background-color: alpha({hi}, 0.28);
        }}
        #grid button.key.capped.latched .key-tint,
        #grid button.key.capped.locked .key-tint {{
            background-color: alpha({hi}, 0.65);
        }}
        #grid button.key.capped.locked .key-tint {{
            box-shadow: inset 0 -4px 0 0 {hi_fg};
        }}
        #grid button.key.capped.pressed .key-tint,
        #grid button.key.capped:active .key-tint {{
            background-color: alpha({text}, 0.55);
        }}

        #grid button.key label {{
            color: {text}; font-family: "{fam}";
            font-weight: {weight}; font-style: {style};
        }}
        #grid button.key label.key-main {{ font-size: {m_px}px; }}
        #grid button.key label.key-text {{ font-size: {t_px}px; }}
        #grid button.key label.key-half {{ font-size: {h_px}px; }}
        #grid button.key label.key-alt {{
            font-size: {a_px}px; color: alpha({text}, 0.55);
        }}
        #grid button.key.latched label, #grid button.key.locked label {{
            color: {hi_fg};
        }}
        #grid button.key.latched label.key-alt,
        #grid button.key.locked label.key-alt {{
            color: alpha({hi_fg}, 0.6);
        }}
        #grid button.key.pressed label, #grid button.key:active label {{
            color: {press_fg};
        }}
        #grid button.key.pressed label.key-alt,
        #grid button.key:active label.key-alt {{
            color: alpha({press_fg}, 0.6);
        }}
        """

    def apply_css(self):
        try:
            self.provider.load_from_data(self.build_css().encode("utf-8"))
        except GLib.GError as e:
            print("CSS error: %s" % e.message, file=sys.stderr)
        self._apply_cap_opacity()
        self.area.queue_draw()          # The bg image has to be redrawn too
        if self._cm is not None:
            self._cm._apply_css()

    def _schedule_css(self):
        if not self._css_queued:
            self._css_queued = True
            GLib.idle_add(self._css_idle)

    def _css_idle(self):
        self._css_queued = False
        self.apply_css()
        return False

    def on_grid_alloc(self, grid, alloc):
        # Legends scale with the keys so resizing doesn't look silly
        key_px = max(10.0, min(4.0 * alloc.width / self._cols_now(),
                               2.0 * alloc.height / self._units))
        self._unit_h = 2.0 * alloc.height / self._units
        s = self.cfg["font_scale"] / 100.0
        px = (max(8, int(key_px * 0.34 * s)), max(7, int(key_px * 0.21 * s)),
              max(7, int(key_px * 0.20 * s)))
        if px != self._px:
            self._px = px
            self._schedule_css()

    def on_configure(self, widget, event):
        if not self.is_maximized():
            self.cfg["width"], self.cfg["height"] = self.get_size()
        return False

    # State to visuals
    def refresh(self):
        shift = any(self.state[c] for c in SHIFT_CODES)
        fn_on = bool(self.state["fn"])
        lcase = self.cfg["glyph_case"]
        for kb in self.keys:
            kb.refresh_legends(shift, self.caps_on, fn_on, lcase)
            kind = kb.spec["kind"]
            if kind == "mod":
                st = self.state[kb.spec["code"]]
            elif kind == "fn":
                st = self.state["fn"]
            else:
                st = 0
            on = (kind == "caps" and self.caps_on) or \
                 (kind == "numlock" and self.num_on)
            kb.set_classes(latched=(st == 1) or on, locked=(st == 2))

    def _sync_leds(self, force=False):
        # Copy the real Caps/Num Lock LEDs so the labels stay right when a
        # physical keyboard toggles them. With no LED on this system, we just
        # track it ourselves.
        if force or GLib.get_monotonic_time() / 1e6 >= self._leds_ignore_till:
            changed = False
            for attr, name in (("caps_on", "capslock"), ("num_on", "numlock")):
                v = read_led(name)
                if v is not None and v != getattr(self, attr):
                    setattr(self, attr, v)
                    changed = True
            if changed:
                self.refresh()
        return True

    # Key input
    def play(self):
        if self.cfg["sound"]:
            self.player.play(self.cfg["sound_file"], self.cfg["sound_preset"])

    def on_pressed(self, widget):
        kb = self.btn_map[widget]
        kind = kb.spec["kind"]
        self.play()
        if kind in ("mod", "fn"):
            self.cycle_modifier(kb)
        elif kind in ("caps", "numlock"):
            self.toggle_lock(kind)
        else:
            kb.set_classes(pressed=True)
            self.type_key(kb)
            self._cancel_repeat()
            self._rep_delay_id = GLib.timeout_add(400, self._start_repeat)

    def on_released(self, widget, *args):
        self._cancel_repeat()
        kb = self.btn_map.get(widget)
        if kb is not None:
            kb.set_classes(pressed=False)
        return False

    @staticmethod
    def _is_touch(event):
        try:
            dev = event.get_source_device()
            return dev is not None and dev.get_source() == Gdk.InputSource.TOUCHSCREEN
        except Exception:
            return False

    def _unstick(self, widget):
        # Back to the plain look. Only used after a touch: a mouse still gets a
        # normal hover highlight.
        kb = self.btn_map.get(widget)
        if kb is not None:
            kb.set_classes(pressed=False)
        widget.unset_state_flags(Gtk.StateFlags.PRELIGHT | Gtk.StateFlags.ACTIVE)
        return False

    def _unstick_soon(self, widget):
        # GTK sets the hover state again while it finishes handling the release,
        # so clear it afterwards: once the event is done, and once more shortly
        # after in case a late synthesized crossing event sets it again.
        GLib.idle_add(self._unstick, widget)
        GLib.timeout_add(80, self._unstick, widget)

    def on_button_event(self, widget, event):
        if self._is_touch(event):
            self._unstick_soon(widget)
        return False

    def on_touch(self, widget, event):
        # A touch never "leaves" the key, so GTK keeps it in the hover state
        # until a real mouse crosses it. A canceled touch sends neither
        # "released" nor leave-notify, so count that as a release as well.
        if event.type in (Gdk.EventType.TOUCH_END, Gdk.EventType.TOUCH_CANCEL):
            self._cancel_repeat()
            self._unstick_soon(widget)
        return False

    def type_key(self, kb):
        cm = self._cm
        if cm is not None and cm.searching and cm.search_key(kb):
            self._repeat_code = None             # The key went into the search box
            for m in list(self.state):
                if self.state[m] == 1:
                    self.state[m] = 0
            self.refresh()
            return
        code = kb.spec["code"]
        fn = kb.spec.get("fn")
        if fn and self.state["fn"]:
            code = fn[1]
        sticky = [m for m in MOD_CODES if self.state[m] == 1]
        self.uin.tap(code, sticky)
        self._repeat_code, self._repeat_mods = code, sticky
        for m in list(self.state):                    # Sticky ones get used up
            if self.state[m] == 1:
                self.state[m] = 0
        self.refresh()

    def _start_repeat(self):
        self._rep_delay_id = None
        if self._repeat_code is None:
            return False
        self._rep_id = GLib.timeout_add(100, self._repeat_tick)
        return False

    def _repeat_tick(self):
        self.uin.tap(self._repeat_code, self._repeat_mods)
        self.play()
        return True

    def _cancel_repeat(self):
        for attr in ("_rep_delay_id", "_rep_id"):
            src = getattr(self, attr)
            if src:
                GLib.source_remove(src)
                setattr(self, attr, None)

    def cycle_modifier(self, kb):
        key = "fn" if kb.spec["kind"] == "fn" else kb.spec["code"]
        old = self.state[key]
        now = GLib.get_monotonic_time() / 1e6
        dbl = self.cfg["lock_ms"] / 1000.0
        if old == 0:                    # Start the double-click timer
            new = 1
            self._sticky_time[key] = now
        elif old == 1:                  # A fast 2nd click locks, a slow one cancels
            fast = dbl > 0 and now - self._sticky_time.get(key, 0.0) <= dbl
            new = 2 if fast else 0
        else:                           # Was held, so let go
            new = 0
        self.state[key] = new
        if key != "fn":                 # Held = actually press the key and keep it down
            if new == 2:
                self.uin.emit(key, 1)
            elif old == 2:
                self.uin.emit(key, 0)
        self.refresh()

    def toggle_lock(self, which):
        if which == "caps":
            self.caps_on = not self.caps_on
            code = KEY["CAPSLOCK"]
        else:
            self.num_on = not self.num_on
            code = KEY["NUMLOCK"]
        self._leds_ignore_till = GLib.get_monotonic_time() / 1e6 + 0.8
        self.uin.tap(code)
        self.refresh()

    # OSK-specific keys
    def on_action(self, widget, kb):
        self.play()
        {"mvup": lambda: self._nudge(-1),
         "mvdn": lambda: self._nudge(1),
         "dock": self.dock,
         "options": self.show_options,
         "fade": self.toggle_fade,
         "numpad": self.toggle_numpad,
         "layout": self.toggle_layout,
         "charmap": self.toggle_charmap}[kb.spec["action"]]()

    def set_numpad(self, on):
        if on == self.cfg["numpad"]:
            return
        self.cfg["numpad"] = on
        self._apply_numpad()
        if self._numpad_chk is not None:
            self._numpad_chk.set_active(on)
        save_config(self.cfg)

    def toggle_charmap(self):
        if self._cm is not None:
            self._cm.destroy()
            return
        self._cm = CharMap(self)
        try:                                     # Open just above the keyboard
            x, y = self.get_position()
            self._cm.move(x, max(0, y - self._cm.get_default_size()[1] - 40))
        except Exception:
            pass
        self._cm.show_all()

    # Typing a character that has no key of its own
    def type_char(self, cp):
        ch = chr(cp)
        hit = ascii_key(ch)
        if hit:                                  # Plain ASCII: just press the keys
            self.uin.tap(hit[0], [KEY["LEFTSHIFT"]] if hit[1] else [])
            return
        method = self.cfg["char_method"]
        if method == "unicode" and hasattr(self.uin, "type_unicode"):
            self.uin.type_unicode(cp)            # Windows: types it directly
        elif method == "unicode":                # Ctrl+Shift+U, hex digits, space
            steps = [(KEY["U"], [KEY["LEFTCTRL"], KEY["LEFTSHIFT"]])]
            steps += [(hex_key(d), []) for d in "%x" % cp]
            steps.append((KEY["SPACE"], []))
            GLib.timeout_add(15, self._run_steps, steps)
        else:                                    # Put it on the clipboard and paste
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(ch, -1)
            mods = [KEY["LEFTCTRL"]]
            if method == "termpaste":
                mods.append(KEY["LEFTSHIFT"])
            GLib.timeout_add(60, self._run_steps, [(KEY["V"], mods)])

    def _run_steps(self, steps):
        code, mods = steps.pop(0)
        self.uin.tap(code, mods)
        return bool(steps)

    def toggle_numpad(self):
        self.set_numpad(not self.cfg["numpad"])

    def toggle_layout(self):
        new = "standard" if self.cfg["layout"] == "windows" else "windows"
        GLib.idle_add(self._set_layout, new)   # Has to wait until this click is finished

    def toggle_fade(self):
        self.faded = not self.faded
        self.apply_css()

    def _nudge(self, direction):
        try:
            x, y = self.get_position()
            self.move(x, y + direction * max(40, self.get_size()[1] // 3))
        except Exception:
            pass

    def dock(self):
        # Moves to the bottom of the screen and stretches to its full width.
        # With Shift (the on-screen one, or a real Shift key) it only moves.
        shift = any(self.state[c] for c in SHIFT_CODES)
        try:
            shift = shift or bool(Gtk.get_current_event_state()[1]
                                  & Gdk.ModifierType.SHIFT_MASK)
        except Exception:
            pass
        used = False
        for c in SHIFT_CODES:                 # A sticky Shift is used up by this click
            if self.state[c] == 1:
                self.state[c] = 0
                used = True
        if used:
            self.refresh()
        try:
            mon = Gdk.Display.get_default().get_monitor_at_window(self.get_window())
            geo = mon.get_workarea()          # Screen minus panels / taskbars
            full = mon.get_geometry()         # The whole monitor
            w, h = self.get_size()
            # Each click alternates: above the taskbar, then the very bottom of
            # the screen, then above the taskbar again, and so on
            bottom = (full.y + full.height) if self._dock_low else (geo.y + geo.height)
            self._dock_low = not self._dock_low
            if self.is_maximized():
                self.unmaximize()
            if not shift and w != geo.width:
                self.resize(geo.width, h)
            # First guess. Where the window really ends up depends on the window
            # manager and on GTK's drop shadow, which changes with the window's
            # state, so _dock_fix() measures it and nudges it into place.
            self.move(geo.x if not shift else geo.x + (geo.width - w) // 2, bottom - h)
            self._dock_tries = 3
            if self._dock_id:
                GLib.source_remove(self._dock_id)
            self._dock_id = GLib.timeout_add(150, self._dock_fix, geo, bottom, not shift)
        except Exception:
            pass

    def _vis_rect(self):
        # (left, bottom, width) of the visible keyboard in screen coordinates,
        # measured from the key area rather than calculated from the window size
        try:
            res = self.get_window().get_origin()
            pt = self.area.translate_coordinates(self, 0, 0)
            a = self.area.get_allocation()
            return res[-2] + pt[0], res[-1] + pt[1] + a.height, a.width
        except Exception:
            return None

    def _dock_fix(self, geo, bottom, stretch):
        r = self._vis_rect()
        if r is None:
            self._dock_id = None
            return False
        left = geo.x if stretch else geo.x + (geo.width - r[2]) // 2
        dx, dy = left - r[0], bottom - r[1]
        self._dock_tries -= 1
        if (abs(dx) > 1 or abs(dy) > 1) and abs(dx) < 150 and abs(dy) < 150:
            try:
                x, y = self.get_position()
                self.move(x + dx, y + dy)
            except Exception:
                pass
            if self._dock_tries > 0:
                return True                 # Check again shortly
        self._dock_id = None
        return False

    # Options
    def _set(self, key, value):
        self.cfg[key] = value
        if key == "font_scale":
            self._px = (0, 0, 0)             # Makes on_grid_alloc redo the sizes
            self.queue_resize()
        if key == "glyph_case":
            self.refresh()
        if key == "font" and self._cm is not None:
            self._cm.refresh_font()
        if key == "title":
            self._apply_title()
        if key == "bg_image":
            self._load_bg()
        if key == "keycap_image":
            self._load_keycap()
            self._apply_keycaps()
        elif key in ("keycap_mode", "keycap_slice"):
            self._rerender_caps()
        self.apply_css()
        save_config(self.cfg)

    def _screen_height(self):
        try:
            d = Gdk.Display.get_default()
            gw = self.get_window()
            m = (d.get_monitor_at_window(gw) if gw is not None
                 else (d.get_primary_monitor() or d.get_monitor(0)))
            return m.get_geometry().height
        except Exception:
            return 768

    def _screen_width(self):
        try:
            d = Gdk.Display.get_default()
            gw = self.get_window()
            m = (d.get_monitor_at_window(gw) if gw is not None
                 else (d.get_primary_monitor() or d.get_monitor(0)))
            return m.get_geometry().width
        except Exception:
            return 1024

    def show_options(self):
        if self._opt is not None:
            self._opt.present()
            return
        dlg = Gtk.Dialog(title="Keyboard Options", transient_for=self, flags=0)
        dlg.add_button("Reset to defaults", Gtk.ResponseType.REJECT)
        dlg.add_button("Close", Gtk.ResponseType.CLOSE)
        grid = Gtk.Grid(column_spacing=12, row_spacing=8, margin=16)
        # Scrolled so everything is reachable on small screens. Reset/Close are
        # outside of it so they stay visible.
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.set_min_content_height(120)
        sw.set_vexpand(True)
        sw.add(grid)
        dlg.get_content_area().pack_start(sw, True, True, 0)
        # Wide enough for the Key labels table (4 columns) and the long notes, so
        # nothing is clipped on the sides before the dialog is resized
        dlg.set_default_size(min(1000, max(400, self._screen_width() - 40)),
                             min(680, max(260, self._screen_height() - 160)))
        row = [0]

        def sect(text):
            lbl = Gtk.Label(xalign=0)
            lbl.set_markup("<b>%s</b>" % text)
            lbl.set_margin_top(6 if row[0] else 0)
            grid.attach(lbl, 0, row[0], 2, 1)
            row[0] += 1

        def add(label, widget):
            if label:
                grid.attach(Gtk.Label(label=label, xalign=0), 0, row[0], 1, 1)
                widget.set_hexpand(True)
                grid.attach(widget, 1, row[0], 1, 1)
            else:
                grid.attach(widget, 0, row[0], 2, 1)
            row[0] += 1

        def spin(key, lo, hi, step=1):
            sb = Gtk.SpinButton.new_with_range(lo, hi, step)
            sb.set_value(self.cfg[key])
            sb.connect("value-changed", lambda w: self._set(key, int(w.get_value())))
            return sb

        def color(key):
            b = Gtk.ColorButton.new_with_rgba(hex_to_rgba(self.cfg[key]))
            b.connect("color-set",
                      lambda w: self._set(key, rgba_to_hex(w.get_rgba())))
            return b

        sect("Layout")
        lc = Gtk.ComboBoxText()
        for lid, lname in LAYOUTS.items():
            lc.append(lid, lname)
        lc.set_active_id(self.cfg["layout"])
        lc.connect("changed", lambda w: self._set_layout(w.get_active_id()))
        self._layout_cmb = lc
        add("Keyboard layout", lc)
        chk = Gtk.CheckButton(label="Show numeric keypad")
        chk.set_active(self.cfg["numpad"])
        chk.connect("toggled", lambda w: self.set_numpad(w.get_active()))
        self._numpad_chk = chk
        add(None, chk)

        def make_combo(key, choices):
            cb = Gtk.ComboBoxText()
            for cid, text in choices:
                cb.append(cid, text)
            cb.set_active_id(self.cfg[key])
            cb.connect("changed", lambda w: self._set(key, w.get_active_id()))
            return cb

        sect("Keys")
        gc = make_combo("glyph_case", [
            ("auto", "Follow Shift / Caps Lock"),
            ("upper", "Always capital (A B C…)"),
            ("lower", "Always lowercase (a b c…)")])
        gc.set_tooltip_text("Case of the letters drawn on the alphabet keys. "
                            "This only changes the legends, not what is typed.")
        add("Letter key glyphs", gc)
        add("Border thickness (px)", spin("border_px", 0, 8))
        add("Key spacing (px)", spin("spacing", 0, 16))
        fb = Gtk.FontButton.new_with_font(self.cfg["font"])
        fb.set_use_font(True)
        fb.set_show_size(False)
        fb.connect("font-set", lambda w: self._set("font", w.get_font()))
        add("Legend font", fb)
        add("Legend size (%)", spin("font_scale", 50, 200, 5))

        sect("Character map (the Chars key)")
        add("Typing non-ASCII characters", make_combo("char_method", [
            ("paste", "Paste with Ctrl+V (most apps)"),
            ("termpaste", "Paste with Ctrl+Shift+V (terminals)"),
            ("unicode", "Type it directly (any app)" if os.name == "nt" else
             "Unicode entry: Ctrl+Shift+U + hex (GTK / IBus apps)")]))
        cm_note = Gtk.Label(xalign=0)
        cm_note.set_line_wrap(True)
        cm_note.set_max_width_chars(80)
        cm_note.set_markup(
            "<small>Plain ASCII characters are typed as ordinary key presses. "
            "The paste methods replace whatever is on the clipboard. "
            + ("Typing it directly leaves the clipboard alone."
               if os.name == "nt" else
               "Unicode entry leaves the clipboard alone but only works in apps "
               "that support it.") + "</small>")
        add(None, cm_note)

        sect("Modifier keys (Shift, Ctrl, Alt, ⊞, Fn)")
        lk = spin("lock_ms", 0, 3000, 50)
        lk.set_tooltip_text(
            "Click a modifier once: it applies to the next key. Click it again "
            "within this time to lock it down; click it again after this time "
            "and it simply turns off. 0 = never lock (sticky / off only).")
        add("Double-click time to lock (ms, 0 = never)", lk)

        sect("Colors")
        add("Background", color("bg"))
        add("Key", color("key"))
        add("Text", color("text"))
        add("Key border", color("border"))
        add("Sticky / held highlight", color("highlight"))
        sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 20, 100, 5)
        sc.set_value(self.cfg["opacity"] * 100)
        sc.set_digits(0)
        sc.connect("value-changed",
                   lambda w: self._set("opacity", round(w.get_value() / 100, 2)))
        add("Key opacity (%)", sc)
        sb = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 5)
        sb.set_value(self.cfg["bg_opacity"] * 100)
        sb.set_digits(0)
        sb.set_tooltip_text("Window background and the gaps between keys")
        sb.connect("value-changed",
                   lambda w: self._set("bg_opacity", round(w.get_value() / 100, 2)))
        add("Background opacity (%)", sb)

        sect("Images (PNG / JPEG)")

        def image_row(key):
            box = Gtk.Box(spacing=6)
            btn, clr = Gtk.Button(), Gtk.Button(label="Clear")
            btn.set_hexpand(True)

            def lab():
                f = self.cfg[key]
                btn.set_label(os.path.basename(f) if f and os.path.isfile(f)
                              else "Choose an image…")
            lab()

            def pick(_w):
                d = Gtk.FileChooserDialog(title="Choose a PNG or JPEG image",
                                          transient_for=dlg,
                                          action=Gtk.FileChooserAction.OPEN)
                d.add_button("Cancel", Gtk.ResponseType.CANCEL)
                d.add_button("Open", Gtk.ResponseType.ACCEPT)
                flt = Gtk.FileFilter()
                flt.set_name("PNG / JPEG images")
                flt.add_mime_type("image/png")
                flt.add_mime_type("image/jpeg")
                d.add_filter(flt)
                cur = self.cfg[key]
                d.set_current_folder(os.path.dirname(cur) if cur and os.path.isfile(cur)
                                     else os.path.expanduser("~"))
                if d.run() == Gtk.ResponseType.ACCEPT and d.get_filename():
                    self._set(key, d.get_filename())
                    lab()
                d.destroy()

            def clear(_w):
                self._set(key, "")
                lab()
            btn.connect("clicked", pick)
            clr.connect("clicked", clear)
            box.pack_start(btn, True, True, 0)
            box.pack_start(clr, False, False, 0)
            return box

        img_rows = []                    # Grayed out when images can't be drawn

        def img(widget):
            img_rows.append(widget)
            return widget

        add("Background image", img(image_row("bg_image")))
        add("Background scaling", img(make_combo("bg_scale", [
            ("cover", "Fill (keep proportions, crop)"),
            ("stretch", "Stretch to window"),
            ("contain", "Fit (keep proportions, letterbox)")])))
        add("Keycap image", img(image_row("keycap_image")))
        add("Keycap scaling", img(make_combo("keycap_mode", [
            ("slice", "Keep edges, stretch middle (9-slice)"),
            ("stretch", "Stretch whole image")])))
        add("Keycap edge size (image px, 0 = auto)",
            img(spin("keycap_slice", 0, 400)))
        tint_row = Gtk.Box(spacing=8)
        tint_chk = Gtk.CheckButton(label="Tint keys")
        tint_chk.set_active(self.cfg["keycap_tint_on"])
        tint_chk.connect("toggled",
                         lambda w: self._set("keycap_tint_on", w.get_active()))
        tint_row.pack_start(tint_chk, False, False, 0)
        tint_row.pack_start(color("keycap_tint"), False, False, 0)
        tint_row.set_tooltip_text(
            "Only has an effect with a keycap image and key opacity below 100%. "
            "The more see-through the keys are, the stronger the tint.")
        add("Keycap tint color", img(tint_row))
        if GdkPixbuf is None:
            add(None, Gtk.Label(xalign=0, label="GdkPixbuf is not available - "
                                "keycap images are disabled."))
        elif not HAVE_CAIRO:
            nc = Gtk.Label(xalign=0)
            nc.set_line_wrap(True)
            nc.set_max_width_chars(80)
            nc.set_text("Images are switched off: pycairo or PyGObject's cairo "
                        "support is missing (Debian / Ubuntu: python3-gi-cairo).")
            add(None, nc)
        if GdkPixbuf is None or not HAVE_CAIRO:
            for w in img_rows:
                w.set_sensitive(False)

        sect("Title bar")
        ent = Gtk.Entry()
        ent.set_text(self.cfg["title"])
        ent.set_placeholder_text("(no title)")
        ent.connect("changed", lambda w: self._set("title", w.get_text()))
        add("Title text", ent)
        tbox = Gtk.Box(spacing=6)
        t_default = Gtk.Button(label="Reset to default")
        t_default.set_tooltip_text('Set the title back to "%s"' % DEFAULTS["title"])
        t_default.connect("clicked", lambda w: ent.set_text(DEFAULTS["title"]))
        t_blank = Gtk.Button(label="Blank")
        t_blank.set_tooltip_text("Remove the title text entirely")
        t_blank.connect("clicked", lambda w: ent.set_text(""))
        for b in (t_default, t_blank):
            b.set_relief(Gtk.ReliefStyle.NORMAL)
            tbox.pack_start(b, False, False, 0)
        add(None, tbox)
        note = Gtk.Label(xalign=0)
        note.set_line_wrap(True)
        note.set_max_width_chars(70)
        note.set_markup(
            "<small><b>Note:</b> this box usually can't be typed into while "
            "OSKewl is running, because the keyboard deliberately never takes "
            "focus (required for it to work correctly in Plasma). To set a "
            "custom title, close OSKewl and edit the <tt>title =</tt> line in "
            "<tt>%s</tt> by hand - the file is rewritten on exit, so edit it "
            "while OSKewl is closed. The buttons above work normally.</small>"
            % GLib.markup_escape_text(CONFIG_FILE))
        add(None, note)
        add("Title text size (px)", spin("title_px", 8, 24))
        add("Title bar height (px)", spin("title_h", 18, 60))

        sect("Sound")
        snd = Gtk.CheckButton(label="Play a click on every key")
        snd.set_active(self.cfg["sound"])
        snd.connect("toggled", lambda w: self._set("sound", w.get_active()))
        add(None, snd)
        # A plain button that opens the dialog only when clicked.
        # GtkFileChooserButton builds its dialog up front and spams
        # "Failed to measure available space".
        fc = Gtk.Button()

        def fc_label():
            f = self.cfg["sound_file"]
            fc.set_label(os.path.basename(f) if f and os.path.isfile(f)
                         else "Choose a file…")
        fc_label()

        def pick_file(_w):
            d = Gtk.FileChooserDialog(title="Choose a click sound",
                                      transient_for=dlg,
                                      action=Gtk.FileChooserAction.OPEN)
            d.add_button("Cancel", Gtk.ResponseType.CANCEL)
            d.add_button("Open", Gtk.ResponseType.ACCEPT)
            flt = Gtk.FileFilter()
            flt.set_name("Audio files (wav, ogg, flac…)")
            flt.add_mime_type("audio/*")
            d.add_filter(flt)
            cur = self.cfg["sound_file"]
            d.set_current_folder(os.path.dirname(cur) if cur and os.path.isfile(cur)
                                 else os.path.expanduser("~"))
            if d.run() == Gtk.ResponseType.ACCEPT and d.get_filename():
                self._set("sound_file", d.get_filename())
                fc_label()
            d.destroy()
        fc.connect("clicked", pick_file)

        combo = Gtk.ComboBoxText()
        for sid, sp in SOUNDS.items():
            combo.append(sid, sp["label"])
        combo.set_active_id(self.cfg["sound_preset"])

        def on_preset(w):
            self._set("sound_file", "")          # Choosing a built-in clears the custom file
            fc_label()
            self._set("sound_preset", w.get_active_id())
            self.player.play("", self.cfg["sound_preset"])
        combo.connect("changed", on_preset)
        add("Built-in sound", combo)

        add("Custom file (optional)", fc)
        btns = Gtk.Box(spacing=8)
        builtin = Gtk.Button(label="Use built-in sound")

        def use_builtin(_w):
            self._set("sound_file", "")
            fc_label()
        builtin.connect("clicked", use_builtin)
        test = Gtk.Button(label="Test")
        test.connect("clicked", lambda w: self.player.play(
            self.cfg["sound_file"], self.cfg["sound_preset"]))
        btns.pack_start(builtin, False, False, 0)
        btns.pack_start(test, False, False, 0)
        add(None, btns)
        if not self.player.cmd:
            note = Gtk.Label(xalign=0, label="No audio player found "
                             "(pw-play, paplay or aplay) - sound is unavailable.")
            add(None, note)

        sect("Key labels")
        cat = label_catalog()
        intro = Gtk.Label(xalign=0)
        intro.set_line_wrap(True)
        intro.set_max_width_chars(80)
        intro.set_markup(
            "<small>Every key whose legend is longer than one character (Esc, "
            "Shift, Numpad, Options, F1-F12 ...) can show different text. Like "
            "the title text, this can't be typed into this window, because "
            "OSKewl never takes keyboard focus. Instead:\n"
            "  1. Close OSKewl. The settings file is rewritten when it quits, "
            "so edits made while it runs are lost.\n"
            "  2. Open <tt>%s</tt> in a text editor and find the "
            "<tt>[labels]</tt> section. It has one line for each key name in "
            "the table below.\n"
            "  3. Type the new legend after the <tt>=</tt>, for example "
            "<tt>numpad = Num</tt>. An empty line keeps the default.\n"
            "  4. Save the file and start OSKewl again.\n\n"
            "Legends can be up to %d characters. This only changes the text "
            "drawn on the key, not what it types. Left and right Shift, Ctrl "
            "and Alt are separate keys (<tt>leftshift</tt>, "
            "<tt>rightshift</tt> ...). <tt>f1</tt> to <tt>f12</tt> are the "
            "keys on the standard layout and also the number row legends "
            "while Fn is on. A name that isn't in the table is ignored, with "
            "a warning on the terminal. \"Reset to defaults\" doesn't touch "
            "these.</small>" % (GLib.markup_escape_text(CONFIG_FILE), LABEL_MAX))
        add(None, intro)
        tbl = Gtk.Grid(column_spacing=16, row_spacing=3)
        for c, head in enumerate(("Key name", "Shown now", "Default", "Where")):
            h = Gtk.Label(xalign=0)
            h.set_markup("<b>%s</b>" % head)
            tbl.attach(h, c, 0, 1, 1)
        self._label_cells = {}
        for r, (kid, e) in enumerate(cat.items(), 1):
            defaults = e["defaults"]
            if len(set(defaults.values())) == 1:
                dtext = next(iter(defaults.values()))
            else:                             # Differs per layout, e.g. Caps / Caps Lock
                dtext = "   ".join("%s (%s)" % (t, LAYOUTS[l])
                                   for l, t in defaults.items())
            where = ", ".join(LAYOUTS[l] + (" (Fn layer)" if l in e["fn"] else "")
                              for l in defaults)
            if e["x11"]:
                where += " - hidden on native Wayland"
            kl = Gtk.Label(xalign=0)
            kl.set_markup("<tt>%s</tt>" % GLib.markup_escape_text(kid))
            cur = Gtk.Label(xalign=0)
            cur.set_markup(self._label_markup(kid))
            self._label_cells[kid] = cur
            tbl.attach(kl, 0, r, 1, 1)
            tbl.attach(cur, 1, r, 1, 1)
            tbl.attach(Gtk.Label(xalign=0, label=dtext), 2, r, 1, 1)
            tbl.attach(Gtk.Label(xalign=0, label=where), 3, r, 1, 1)
        add(None, tbl)

        def on_response(d, resp):
            if resp == Gtk.ResponseType.REJECT:
                keep = {k: self.cfg[k] for k in ("width", "height", "map_w", "map_h", "labels")}
                self.cfg = dict(DEFAULTS)
                self.cfg.update(keep)
                self._apply_title()
                self._load_bg()
                self._load_keycap()
                self.rebuild_layout()
                self.apply_css()
                if self._cm is not None:
                    self._cm.refresh_font()
                save_config(self.cfg)
                d.destroy()
                GLib.idle_add(self.show_options)
            else:
                d.destroy()

        def on_destroy(_d):
            self._opt = None
            self._numpad_chk = None
            self._layout_cmb = None
            self._label_cells = {}

        dlg.connect("response", on_response)
        dlg.connect("destroy", on_destroy)
        self._opt = dlg
        dlg.show_all()

    # Shutdown
    def on_destroy(self, *_):
        self._cancel_repeat()
        if self._cm is not None:
            self._cm.destroy()
        for m in MOD_CODES:                  # Don't leave a key stuck down
            if self.state[m] == 2:
                self.uin.emit(m, 0)
        save_config(self.cfg)
        self.uin.close()
        Gtk.main_quit()


def main():
    GLib.set_prgname("oskewl")
    GLib.set_application_name("OSKewl")
    try:
        uin = make_input(sorted(set(KEY.values())))
    except OSError as e:
        msg = uinput_help(e)
        print(msg, file=sys.stderr)
        try:
            d = Gtk.MessageDialog(message_type=Gtk.MessageType.ERROR,
                                  buttons=Gtk.ButtonsType.CLOSE,
                                  text="OSKewl is unavailable")
            d.format_secondary_text(msg)
            for child in d.get_message_area().get_children():
                if isinstance(child, Gtk.Label):
                    child.set_selectable(True)      # So the commands can be copied
            d.run()
        except Exception:
            pass
        return 1
    win = OSKewl(uin, ClickPlayer())
    win.connect("destroy", win.on_destroy)
    win.show_all()
    win.finish_show()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
