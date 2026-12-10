#!/usr/bin/env python3
"""rpz-status: status panel for the Adafruit 1.3" TFT Bonnet console (tty1).

Two pages (Network, Health), a power menu on button #6, and a backlight
timeout. Standard library only. See docs/superpowers/specs/ for the design.
"""
from __future__ import annotations

import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import termios
import threading
import time
import tty

# ---------------------------------------------------------------- constants
IDLE_TIMEOUT = 30      # s without a key press before the backlight goes off
MENU_TIMEOUT = 10      # s without a key press before the power menu closes
REFRESH = 2            # s between screen refreshes
SLOW_INTERVAL = 10     # s between Tailscale / Internet checks
CMD_TIMEOUT = 2        # s timeout for every external command / connect
ESC_WAIT = 0.05        # s to wait after a bare ESC for an escape sequence
BACKLIGHT = "/sys/class/backlight/backlight_gpio/bl_power"   # "0" on, "4" off
PANEL_TTY = "/dev/tty1"
PANEL_FONT = "/usr/share/consolefonts/Uni2-Terminus20x10.psf.gz"   # 24x12 on 240x240
SHELL_FONT = "/usr/share/consolefonts/Uni2-Terminus12x6.psf.gz"    # console-setup font, 40x20


# ------------------------------------------------------------------ parsers
_WPA_ESCAPES = {"\\": b"\\", '"': b'"', "e": b"\x1b", "n": b"\n", "r": b"\r", "t": b"\t"}


def _unescape_wpa(value: str) -> str:
    """Decode wpa_cli's printf-style escaping (\\xNN etc.) into text."""
    out = bytearray()
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            if nxt == "x" and re.fullmatch(r"[0-9a-fA-F]{2}", value[i + 2:i + 4]):
                out.append(int(value[i + 2:i + 4], 16))
                i += 4
                continue
            if nxt in _WPA_ESCAPES:
                out += _WPA_ESCAPES[nxt]
                i += 2
                continue
        out += ch.encode("utf-8")
        i += 1
    text = out.decode("utf-8", errors="replace")
    return text.replace("’", "'").replace("‘", "'")


def parse_wpa_status(text: str) -> dict:
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key] = value
    ssid = fields.get("ssid")
    return {"wpa_state": fields.get("wpa_state"),
            "ssid": _unescape_wpa(ssid) if ssid else None}


_CONNECTING = {"SCANNING", "ASSOCIATING", "AUTHENTICATING", "ASSOCIATED",
               "4WAY_HANDSHAKE", "GROUP_HANDSHAKE"}


def wifi_state(wpa_state: str | None, ip: str | None) -> str:
    if wpa_state == "COMPLETED":
        return "connected" if ip else "no_ip"
    if wpa_state in _CONNECTING:
        return "connecting"
    return "down"


def parse_wireless_signal(text: str, iface: str = "wlan0") -> int | None:
    for line in text.splitlines():
        name, sep, rest = line.partition(":")
        if sep and name.strip() == iface:
            cols = rest.split()
            return int(float(cols[2]))
    return None


def parse_ip_json(text: str) -> str | None:
    for link in json.loads(text):
        for addr in link.get("addr_info", []):
            if addr.get("family") == "inet" and addr.get("local"):
                return addr["local"]
    return None


def parse_tailscale_json(text: str) -> dict:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(str(exc)) from exc
    if not isinstance(data, dict):
        raise ValueError("tailscale status is not an object")
    me = data.get("Self") or {}
    ips = me.get("TailscaleIPs") or []
    ip = next((a for a in ips if "." in a), ips[0] if ips else None)
    dns = (me.get("DNSName") or "").rstrip(".") or None
    return {"state": data.get("BackendState") or "error", "ip": ip, "dns": dns}


def parse_throttled(text: str) -> int:
    m = re.search(r"throttled=(0x[0-9a-fA-F]+)", text)
    if not m:
        raise ValueError(f"unexpected vcgencmd output: {text!r}")
    return int(m.group(1), 16)


def power_status(bits: int) -> tuple[str, str]:
    if bits & 0x1:
        return ("bad", "UNDER-VOLTAGE")
    if bits & 0x4:
        return ("bad", "THROTTLED")
    if bits & 0x2:
        return ("warn", "freq capped")
    if bits & 0x10000:
        return ("warn", "low power seen")
    return ("ok", "OK")


def temp_level(celsius: float) -> str:
    if celsius >= 80:
        return "bad"
    if celsius >= 70:
        return "warn"
    return "ok"


def parse_meminfo(text: str) -> tuple[int, int]:
    kb = {}
    for line in text.splitlines():
        key, sep, rest = line.partition(":")
        if sep:
            kb[key] = int(rest.split()[0])
    total = kb["MemTotal"]
    return ((total - kb["MemAvailable"]) // 1024, total // 1024)


def parse_loadavg(text: str) -> tuple[float, float, float]:
    a, b, c = text.split()[:3]
    return (float(a), float(b), float(c))


def parse_uptime(text: str) -> float:
    return float(text.split()[0])


def format_uptime(seconds: float) -> str:
    minutes = int(seconds // 60)
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {minutes} m"
    return f"{minutes} m"


# ----------------------------------------------------------------- renderer
WIDTH, HEIGHT = 24, 12        # tty1 runs Terminus 10x20 on the 240x240 panel
LABEL_W = 7                   # Health page label column
MENU_ITEMS = ("Cancel", "Shutdown", "Reboot")
_COLOR = {"ok": "\x1b[32m", "warn": "\x1b[33m", "bad": "\x1b[31m"}
_RESET = "\x1b[0m"
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def visible_len(s: str) -> int:
    return len(_ANSI.sub("", s))


def fit(text: str, width: int) -> str:
    if width <= 0:
        return ""
    return text if len(text) <= width else text[:width - 1] + "…"


def _pad(s: str) -> str:
    return s + " " * (WIDTH - visible_len(s))


def _paint(level: str | None, text: str) -> str:
    return f"{_COLOR[level]}{text}{_RESET}" if level else text


def _stat(level: str, text: str, right: str = "") -> str:
    """Network page status line: coloured dot + text, optional right-aligned value."""
    avail = WIDTH - 2
    if right:
        text = fit(text, avail - len(right) - 1).ljust(avail - len(right)) + right
    return _paint(level, "● " + fit(text, avail))


def _sub(text: str) -> str:
    """Indented detail line under a status line."""
    return "  " + fit(text, WIDTH - 2)


def _wifi_lines(w: dict | None) -> list[str]:
    if w is None:
        return [_stat("bad", "Wi-Fi error")]
    state = w["state"]
    sig = f"{w['signal']} dBm" if w.get("signal") is not None else ""
    if state == "connected":
        return [_stat("ok", w.get("ssid") or "?", sig), _sub(w.get("ip") or "")]
    if state == "no_ip":
        return [_stat("warn", w.get("ssid") or "?", sig), _sub("no IP yet")]
    if state == "connecting":
        return [_stat("warn", "Wi-Fi connecting"), _sub((w.get("wpa_state") or "").lower())]
    return [_stat("bad", "Wi-Fi not connected")]


def _short_dns(dns: str | None) -> str:
    dns = dns or ""
    return dns[:-len(".ts.net")] if dns.endswith(".ts.net") else dns


def _tailscale_lines(t: dict) -> list[str]:
    state = t.get("state")
    if state == "Running":
        return [_stat("ok", "Tailscale"), _sub(t.get("ip") or ""),
                _sub(_short_dns(t.get("dns")))]
    if state == "NeedsLogin":
        return [_stat("bad", "Tailscale login needed"), _sub("run: tailscale up")]
    if state == "checking":
        return [_stat("warn", "Tailscale checking…")]
    if state == "Starting":
        return [_stat("warn", "Tailscale starting")]
    return [_stat("bad", f"Tailscale {str(state).lower()}")]


def _network_page(s: dict) -> list[str]:
    lines = _wifi_lines(s.get("wifi"))
    lines += _tailscale_lines(s.get("tailscale") or {"state": "error"})
    ssh = s.get("ssh")
    lines.append(_stat("bad", "SSH error") if ssh is None else
                 _stat("ok", "SSH :22") if ssh else _stat("bad", "SSH not listening"))
    net = s.get("internet")
    lines.append(_stat("warn", "Internet checking…") if net is None else
                 _stat("ok", "Internet") if net else _stat("bad", "Internet unreachable"))
    return lines


def _row(label: str, level: str | None, value: str) -> str:
    """Health page row: label column + value; a level adds a coloured dot."""
    lead = label.ljust(LABEL_W)
    if level:
        return lead + _paint(level, "● " + fit(value, WIDTH - LABEL_W - 2))
    return lead + fit(value, WIDTH - LABEL_W)


def _error(label: str) -> str:
    return _row(label, "bad", "error")


def _health_page(s: dict) -> list[str]:
    def plain(label, value, fmt):
        return _error(label) if value is None else _row(label, None, fmt(value))

    temp = s.get("temp_c")
    lines = [_error("TEMP") if temp is None else
             _row("TEMP", temp_level(temp), f"{temp:.1f} °C")]
    lines.append(plain("CPU", s.get("cpu_mhz"), lambda v: f"{v} MHz"))
    lines.append(plain("LOAD", s.get("load"), lambda v: "{:.2f} {:.2f} {:.2f}".format(*v)))
    bits = s.get("throttled")
    lines.append(_error("POWER") if bits is None else _row("POWER", *power_status(bits)))
    lines.append(plain("MEM", s.get("mem"), lambda v: f"{v[0]} / {v[1]} MB"))
    lines.append(plain("DISK", s.get("disk"), lambda v: f"{v[0]:.0f} / {v[1]:.0f} GB {v[2]}%"))
    lines.append(plain("UP", s.get("uptime_s"), format_uptime))
    return lines


def _centered(texts: list[str]) -> list[str]:
    return [t.center(WIDTH).rstrip() for t in texts]


def _menu_block(cursor: int) -> list[str]:
    items = [("> " if i == cursor else "  ") + name.ljust(8) for i, name in enumerate(MENU_ITEMS)]
    return [""] + _centered(["POWER", ""] + items + ["", "▲▼ select", "press joystick: OK"])


def render(page: int, status: dict, now, menu: int | None = None,
           message: str | None = None) -> list[str]:
    content_h = HEIGHT - 2
    dots = "● ·" if page == 0 else "· ●"
    header = fit(status.get("hostname") or "?", 10).ljust(11) + time.strftime("%H:%M", now)
    header = header.ljust(WIDTH - 3) + dots
    footer = "◀▶ page".ljust(WIDTH - 8) + "#6 power"
    if message is not None:
        msg = [fit(m, WIDTH) for m in message.split("\n")]
        top = (content_h - len(msg)) // 2
        body = [""] * top + _centered(msg)
        footer = ""
    elif menu is not None:
        body = _menu_block(menu)
        footer = "#5 cancel".rjust(WIDTH)    # left/right don't page inside the menu
    else:
        body = _network_page(status) if page == 0 else _health_page(status)
    body = (body + [""] * content_h)[:content_h]
    return [_pad(line) for line in [header] + body + [footer]]


# --------------------------------------------------------------- controller
SHUTDOWN_MSG = "Shutting down…\nunplug when the green\nLED stops blinking"
REBOOT_MSG = "Rebooting…"
POWER_FAILED_MSG = "Power action failed"
POWER_FAILED_SHOW = 5      # s the failure message stays up
_PAGE_KEYS = {"up", "down", "left", "right"}


class Controller:
    """Pages, power menu and timeouts. Pure: returns actions, does no I/O."""

    def __init__(self, now: float, idle_timeout: float = IDLE_TIMEOUT,
                 menu_timeout: float = MENU_TIMEOUT):
        self.idle_timeout = idle_timeout
        self.menu_timeout = menu_timeout
        self.page = 0
        self.menu: int | None = None
        self.screen_on = True
        self.message: str | None = None
        self.halting = False
        self.message_until = 0.0
        self.last_key = now

    def handle_key(self, key: str, now: float) -> list[str]:
        if self.halting:
            return []
        self.last_key = now
        self.message = None
        if not self.screen_on:
            self.screen_on = True
            self.page = 0
            self.menu = None
            return ["backlight_on", "refresh", "redraw"]
        if self.menu is not None:
            return self._menu_key(key)
        if key in _PAGE_KEYS:
            self.page = 1 - self.page
            return ["redraw"]
        if key == "tab":
            self.menu = 0
            return ["redraw"]
        return []

    def _menu_key(self, key: str) -> list[str]:
        if key == "up":
            self.menu = max(0, self.menu - 1)
            return ["redraw"]
        if key == "down":
            self.menu = min(len(MENU_ITEMS) - 1, self.menu + 1)
            return ["redraw"]
        if key == "esc":
            self.menu = None
            return ["redraw"]
        if key == "enter":
            choice = MENU_ITEMS[self.menu]
            self.menu = None
            if choice == "Shutdown":
                self.halting, self.message = True, SHUTDOWN_MSG
                return ["redraw", "poweroff"]
            if choice == "Reboot":
                self.halting, self.message = True, REBOOT_MSG
                return ["redraw", "reboot"]
            return ["redraw"]
        return []

    def power_failed(self, now: float) -> list[str]:
        """systemctl poweroff/reboot failed: leave the halting state and say so."""
        self.halting = False
        self.message = POWER_FAILED_MSG
        self.message_until = now + POWER_FAILED_SHOW
        self.last_key = now
        return ["redraw"]

    def tick(self, now: float) -> list[str]:
        if self.halting or not self.screen_on:
            return []
        if self.message is not None and now >= self.message_until:
            self.message = None
            return ["redraw"]
        idle = now - self.last_key
        if idle >= self.idle_timeout:
            self.screen_on = False
            self.menu = None
            return ["backlight_off"]
        if self.menu is not None and idle >= self.menu_timeout:
            self.menu = None
            return ["redraw"]
        return []


# --------------------------------------------------------------- collectors
def run(cmd: list[str]) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=CMD_TIMEOUT,
                          check=True).stdout


def read(path: str) -> str:
    with open(path) as f:
        return f.read()


def _safe(fn):
    try:
        return fn()
    except Exception:
        return None


def _collect_wifi(run, read) -> dict:
    wpa = parse_wpa_status(run(["wpa_cli", "-i", "wlan0", "status"]))
    ip = _safe(lambda: parse_ip_json(run(["ip", "-j", "-4", "addr", "show", "wlan0"])))
    signal = _safe(lambda: parse_wireless_signal(read("/proc/net/wireless")))
    return {"state": wifi_state(wpa["wpa_state"], ip), "wpa_state": wpa["wpa_state"],
            "ssid": wpa["ssid"], "signal": signal, "ip": ip}


def _disk(st) -> tuple[float, float, int]:
    used = (st.f_blocks - st.f_bfree) * st.f_frsize / 2**30
    total = st.f_blocks * st.f_frsize / 2**30
    return (used, total, round(100 * used / total))


def collect_fast(run=run, read=read, statvfs=os.statvfs,
                 hostname=socket.gethostname) -> dict:
    return {
        "hostname": _safe(hostname),
        "wifi": _safe(lambda: _collect_wifi(run, read)),
        "ssh": _safe(lambda: bool(run(["ss", "-Hltn", "sport", "=", ":22"]).strip())),
        "temp_c": _safe(lambda: round(
            int(read("/sys/class/thermal/thermal_zone0/temp")) / 1000, 1)),
        "cpu_mhz": _safe(lambda: int(
            read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")) // 1000),
        "throttled": _safe(lambda: parse_throttled(run(["vcgencmd", "get_throttled"]))),
        "load": _safe(lambda: parse_loadavg(read("/proc/loadavg"))),
        "mem": _safe(lambda: parse_meminfo(read("/proc/meminfo"))),
        "disk": _safe(lambda: _disk(statvfs("/"))),
        "uptime_s": _safe(lambda: parse_uptime(read("/proc/uptime"))),
    }


def _collect_tailscale(run) -> dict:
    try:
        return parse_tailscale_json(run(["tailscale", "status", "--json"]))
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError, FileNotFoundError):
        return {"state": "not responding", "ip": None, "dns": None}
    except Exception:
        return {"state": "error", "ip": None, "dns": None}


def _internet(connect) -> bool:
    try:
        connect(("1.1.1.1", 443), timeout=CMD_TIMEOUT).close()
        return True
    except Exception:
        return False


def collect_slow(run=run, connect=socket.create_connection) -> dict:
    return {"tailscale": _collect_tailscale(run), "internet": _internet(connect)}


class SlowChecker(threading.Thread):
    """Runs the slow checks in the background; latest() never blocks."""

    def __init__(self, collect=collect_slow, interval: float = SLOW_INTERVAL):
        super().__init__(daemon=True)
        self._collect = collect
        self._interval = interval
        self._lock = threading.Lock()
        self._poke = threading.Event()
        self._active = threading.Event()
        self._active.set()
        self._gen = 0
        self._latest = {"tailscale": {"state": "checking", "ip": None, "dns": None},
                        "internet": None}

    def latest(self) -> dict:
        with self._lock:
            return dict(self._latest)

    def poke(self) -> None:
        self._poke.set()

    def pause(self) -> None:
        self._active.clear()

    def resume(self) -> None:
        with self._lock:          # results from before the pause may be hours old
            self._gen += 1
            self._latest = {"tailscale": {"state": "checking", "ip": None, "dns": None},
                            "internet": None}
        self._active.set()
        self._poke.set()

    def run(self) -> None:
        while True:
            self._active.wait()
            self._poke.clear()
            with self._lock:
                gen = self._gen
            try:
                result = self._collect()
            except Exception:
                result = {"tailscale": {"state": "error", "ip": None, "dns": None},
                          "internet": False}
            with self._lock:
                if gen == self._gen:
                    self._latest = result
            self._poke.wait(self._interval)


# ---------------------------------------------------------------- main loop
_ARROWS = {"A": "up", "B": "down", "C": "right", "D": "left"}


def decode_keys(data: bytes) -> list[str]:
    keys = []
    i = 0
    while i < len(data):
        b = data[i]
        if b == 0x1B:
            if i + 1 < len(data) and data[i + 1] in b"[O":
                j = i + 2
                while j < len(data) and not 0x40 <= data[j] <= 0x7E:
                    j += 1
                if j < len(data) and chr(data[j]) in _ARROWS:
                    keys.append(_ARROWS[chr(data[j])])
                i = j + 1
                continue
            keys.append("esc")
        elif b in (0x0D, 0x0A):
            keys.append("enter")
        elif b == 0x09:
            keys.append("tab")
        i += 1
    return keys


def process_keys(ctl: Controller, keys: list[str], now: float) -> list[str]:
    if not ctl.screen_on:
        keys = keys[:1]          # a wake press must not act; drop the rest of the burst
    actions: list[str] = []
    for key in keys:
        for action in ctl.handle_key(key, now):
            if action not in actions:
                actions.append(action)
    return actions


def run_power(verb: str, runner=subprocess.run) -> bool:
    """Run `systemctl poweroff|reboot`; True if systemd accepted it."""
    try:
        return runner(["systemctl", verb], stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL).returncode == 0
    except Exception:
        return False


def set_tty_font(run=run) -> None:
    run(["setfont", "-C", PANEL_TTY, PANEL_FONT])


def restore_tty_font(run=run) -> None:
    """Put tty1 back on the shell font when the panel exits (shutdown, reboot, stop)."""
    try:
        run(["setfont", "-C", PANEL_TTY, SHELL_FONT])
    except Exception:
        pass


def exit_screen(message: str | None) -> str:
    """Terminal reset written on exit; while halting, the message is reprinted on top."""
    out = "\x1b[?7h\x1b[?25h\x1b[0m\x1b[2J\x1b[H"
    return out + (message.replace("\n", "\r\n") + "\r\n" if message else "")


def ensure_font(size: tuple[int, int], apply) -> bool:
    """Re-apply the panel font if tty1 isn't WIDTHxHEIGHT (console-setup resets it
    during boot). Returns True if the font was (re)applied."""
    if size == (WIDTH, HEIGHT):
        return False
    try:
        apply()
        return True
    except Exception:
        return False


def set_backlight(on: bool, path: str = BACKLIGHT) -> None:
    try:
        with open(path, "w") as f:
            f.write("0" if on else "4")
    except OSError:
        pass


def _write(text: str) -> None:
    os.write(1, text.encode("utf-8"))


def _read_keys(fd: int) -> bytes:
    data = os.read(fd, 64)
    if data == b"\x1b" and select.select([fd], [], [], ESC_WAIT)[0]:
        data += os.read(fd, 64)
    return data


def main() -> None:
    fd = 0
    saved = termios.tcgetattr(fd)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    ctl = Controller(time.monotonic())
    checker = SlowChecker()
    status: dict = {}

    def refresh() -> None:
        try:
            size = os.get_terminal_size(fd)
            if ensure_font((size.columns, size.lines), set_tty_font):
                _write("\x1b[2J")
        except OSError:
            pass
        status.clear()
        status.update(collect_fast())
        status.update(checker.latest())

    def draw() -> None:
        frame = render(ctl.page, status, time.localtime(), ctl.menu, ctl.message)
        _write("\x1b[H" + "\r\n".join(frame))

    try:
        tty.setraw(fd)
        _write("\x1b[?25l\x1b[?7l\x1b[2J")
        set_backlight(True)
        checker.start()
        refresh()
        draw()
        next_refresh = time.monotonic() + REFRESH
        while True:
            active = ctl.screen_on and not ctl.halting
            timeout = max(0.0, min(next_refresh - time.monotonic(), 1.0)) if active else None
            readable = select.select([fd], [], [], timeout)[0]
            now = time.monotonic()
            actions: list[str] = []
            if readable:
                data = _read_keys(fd)
                if not data:
                    return       # tty hung up; systemd restarts us
                actions += process_keys(ctl, decode_keys(data), now)
            actions += ctl.tick(now)
            if "backlight_on" in actions:
                checker.resume()     # drop pre-sleep slow results before refreshing
            if "refresh" in actions:
                checker.poke()
                refresh()
                next_refresh = now + REFRESH
            if "redraw" in actions:
                draw()
            if "backlight_on" in actions:
                set_backlight(True)
            if "backlight_off" in actions:
                set_backlight(False)
                checker.pause()
            for verb in ("poweroff", "reboot"):
                if verb in actions and not run_power(verb):
                    ctl.power_failed(time.monotonic())
                    draw()
            if ctl.screen_on and not ctl.halting and now >= next_refresh:
                refresh()
                draw()
                next_refresh = now + REFRESH
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        restore_tty_font()
        _write(exit_screen(ctl.message if ctl.halting else None))
        set_backlight(True)


if __name__ == "__main__":
    main()
