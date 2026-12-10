# rpz-status Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the tty1 login prompt on the Pi's TFT with a two-page status panel, a power menu and a 30 s backlight timeout.

**Architecture:** One standard-library Python file. Pure parsers, a pure renderer and a pure controller (state machine with an injected clock) are unit-tested on the Mac. Thin I/O code (collectors, a background checker thread, the tty main loop) wraps them. systemd runs it on tty1 in place of `getty@tty1`.

**Tech Stack:** Python standard library only (`unittest`, `subprocess`, `termios`, `select`, `threading`, `json`, `socket`), systemd, bash for deployment.

**Spec:** `docs/superpowers/specs/2026-12-10-rpz-status-design.md`

## Global Constraints

- Standard library only; nothing installed on the Pi.
- Code must run on Python 3.9 (Mac, tests) and 3.13 (Pi): add `from __future__ import annotations`; no `match`; no `X | Y` at runtime.
- Screen is 40 columns × 20 rows. Every rendered line is exactly 40 visible characters; ANSI codes don't count.
- Only these non-ASCII glyphs exist in the console font: `● · • … ← ↑ → ↓ ─ █ ▲ ▶ ▼ ◀ °`. Do not use `○ ◄ ►`. Page indicator is `● ·` / `· ●`; footer arrows are `◀▶`.
- Colours: green `\x1b[32m` = ok, yellow `\x1b[33m` = warn, red `\x1b[31m` = bad, reset `\x1b[0m`.
- Values: `IDLE_TIMEOUT = 30`, `MENU_TIMEOUT = 10`, `REFRESH = 2`, `SLOW_INTERVAL = 10`, `CMD_TIMEOUT = 2`, `ESC_WAIT = 0.05`, `BACKLIGHT = "/sys/class/backlight/backlight_gpio/bl_power"` (`"0"` on, `"4"` off). All are module constants at the top of the file.
- Remote commands run through `ssh dietpi@rpz bash -s <<'EOF' … EOF`, because the Pi's login shell is fish.
- Tests: `python3 -m unittest -v test_rpz_status` from the repo root.

## Review Focus

1. iPhone hotspot SSIDs such as `Alex’s iPhone`: `wpa_cli` prints non-ASCII bytes as `\xNN` escapes. The parser must decode them to UTF-8 and map `’`/`‘` to `'` (that glyph isn't in the font). Test in Task 1.
2. Tailscale logged out or stopped: `Self` may be `null` and `TailscaleIPs` missing. The parser must return the state with `ip`/`dns` set to `None`, not raise. Test in Task 1.
3. Wi-Fi interface down: `/proc/net/wireless` has no `wlan0` row. Signal must be `None`, and the renderer shows no `dBm`. Tests in Tasks 1 and 2.
4. A joystick held while the screen is dark sends an autorepeat burst. Only the wake happens; the remaining keys in that same read batch are discarded. Test in Task 5.
5. `vcgencmd` missing or printing garbage: POWER shows red `error`, the rest of the page still renders. Tests in Tasks 1 and 4.

## File Structure

| File | Responsibility |
|---|---|
| `rpz_status.py` | Whole app: constants, parsers, renderer, controller, collectors, main loop |
| `test_rpz_status.py` | All unit tests |
| `rpz-status.service` | systemd unit |
| `deploy.sh` | Test, copy, install, restart |

The spec fixes a single file for the app, and it stays well under ~500 lines. Sections inside it follow the order of the tasks.

---

### Task 1: Parsers

**Files:**
- Create: `rpz_status.py` (header, constants, parser section)
- Create: `test_rpz_status.py`

**Interfaces:**
- Produces (all pure, in `rpz_status`):
  - `parse_wpa_status(text: str) -> dict` → `{"wpa_state": str | None, "ssid": str | None}`
  - `wifi_state(wpa_state: str | None, ip: str | None) -> str` → `"connected" | "no_ip" | "connecting" | "down"`
  - `parse_wireless_signal(text: str, iface: str = "wlan0") -> int | None`
  - `parse_ip_json(text: str) -> str | None`
  - `parse_tailscale_json(text: str) -> dict` → `{"state": str, "ip": str | None, "dns": str | None}`; raises `ValueError` on invalid JSON
  - `parse_throttled(text: str) -> int`; raises `ValueError`
  - `power_status(bits: int) -> tuple[str, str]` → `(level, text)`, level in `"ok" | "warn" | "bad"`
  - `temp_level(celsius: float) -> str`
  - `parse_meminfo(text: str) -> tuple[int, int]` → `(used_mb, total_mb)`
  - `parse_loadavg(text: str) -> tuple[float, float, float]`
  - `parse_uptime(text: str) -> float`
  - `format_uptime(seconds: float) -> str`

- [ ] **Step 1: Write the failing tests** in `test_rpz_status.py`, class `ParserTests`:

```python
def test_wpa_status_basic(self):
    r = parse_wpa_status("bssid=aa:bb\nssid=HomeNet\nwpa_state=COMPLETED\n")
    self.assertEqual(r, {"wpa_state": "COMPLETED", "ssid": "HomeNet"})
def test_wpa_status_escaped_utf8_and_apostrophe(self):
    r = parse_wpa_status("ssid=Alex\\xe2\\x80\\x99s iPhone\nwpa_state=COMPLETED\n")
    self.assertEqual(r["ssid"], "Alex's iPhone")
def test_wpa_status_disconnected(self):
    self.assertEqual(parse_wpa_status("wpa_state=DISCONNECTED\n"),
                     {"wpa_state": "DISCONNECTED", "ssid": None})
def test_wifi_state(self):
    self.assertEqual(wifi_state("COMPLETED", "192.168.1.20"), "connected")
    self.assertEqual(wifi_state("COMPLETED", None), "no_ip")
    for s in ("SCANNING", "ASSOCIATING", "AUTHENTICATING", "ASSOCIATED",
              "4WAY_HANDSHAKE", "GROUP_HANDSHAKE"):
        self.assertEqual(wifi_state(s, None), "connecting")
    for s in ("DISCONNECTED", "INACTIVE", "INTERFACE_DISABLED", None):
        self.assertEqual(wifi_state(s, None), "down")
WIRELESS = ("Inter-| sta-|   Quality        |\n face | tus | link level noise |\n"
            " wlan0: 0000   62.  -48.  -256        0      0      0      0      0        0\n")
def test_wireless_signal(self):
    self.assertEqual(parse_wireless_signal(self.WIRELESS), -48)
def test_wireless_signal_missing_row(self):
    self.assertIsNone(parse_wireless_signal(self.WIRELESS.splitlines(True)[0]))
def test_ip_json(self):
    j = '[{"ifname":"wlan0","addr_info":[{"family":"inet","local":"192.168.1.20","prefixlen":24}]}]'
    self.assertEqual(parse_ip_json(j), "192.168.1.20")
    self.assertIsNone(parse_ip_json("[]"))
    self.assertIsNone(parse_ip_json('[{"ifname":"wlan0","addr_info":[]}]'))
def test_tailscale_running(self):
    j = '{"BackendState":"Running","Self":{"TailscaleIPs":["fd7a::1","100.64.0.1"],"DNSName":"rpz.example.ts.net."}}'
    self.assertEqual(parse_tailscale_json(j),
                     {"state": "Running", "ip": "100.64.0.1", "dns": "rpz.example.ts.net"})
def test_tailscale_needs_login_null_self(self):
    self.assertEqual(parse_tailscale_json('{"BackendState":"NeedsLogin","Self":null}'),
                     {"state": "NeedsLogin", "ip": None, "dns": None})
def test_tailscale_ipv6_only_and_empty_dns(self):
    j = '{"BackendState":"Running","Self":{"TailscaleIPs":["fd7a::1"],"DNSName":""}}'
    self.assertEqual(parse_tailscale_json(j), {"state": "Running", "ip": "fd7a::1", "dns": None})
def test_tailscale_garbage(self):
    with self.assertRaises(ValueError):
        parse_tailscale_json("not json")
def test_throttled(self):
    self.assertEqual(parse_throttled("throttled=0x50005\n"), 0x50005)
    with self.assertRaises(ValueError):
        parse_throttled("VCHI initialization failed")
def test_power_status(self):
    self.assertEqual(power_status(0), ("ok", "OK"))
    self.assertEqual(power_status(0x1), ("bad", "UNDER-VOLTAGE"))
    self.assertEqual(power_status(0x4), ("bad", "THROTTLED"))
    self.assertEqual(power_status(0x5), ("bad", "UNDER-VOLTAGE"))
    self.assertEqual(power_status(0x2), ("warn", "freq capped"))
    self.assertEqual(power_status(0x10000), ("warn", "under-voltage since boot"))
    self.assertEqual(power_status(0x10002), ("warn", "freq capped"))
def test_temp_level(self):
    self.assertEqual(temp_level(69.9), "ok")
    self.assertEqual(temp_level(70.0), "warn")
    self.assertEqual(temp_level(80.0), "bad")
def test_meminfo(self):
    t = "MemTotal:  473088 kB\nMemFree: 1 kB\nMemAvailable:  376832 kB\n"
    self.assertEqual(parse_meminfo(t), (94, 462))
def test_loadavg_uptime(self):
    self.assertEqual(parse_loadavg("0.12 0.08 0.03 1/90 1234\n"), (0.12, 0.08, 0.03))
    self.assertEqual(parse_uptime("11520.55 40000.00\n"), 11520.55)
def test_format_uptime(self):
    self.assertEqual(format_uptime(59), "0 m")
    self.assertEqual(format_uptime(5 * 60), "5 m")
    self.assertEqual(format_uptime(3 * 3600 + 12 * 60), "3 h 12 m")
    self.assertEqual(format_uptime(2 * 86400 + 4 * 3600 + 7 * 60), "2 d 4 h")
```

- [ ] **Step 2: Run tests, verify they fail**

Run: `python3 -m unittest -v test_rpz_status`
Expected: ERROR, `ImportError` / `ModuleNotFoundError` for `rpz_status`.

- [ ] **Step 3: Implement the parsers** with the signatures above. Notes:
  - SSID unescape: `wpa_cli` emits printf-style escapes (`\xNN`, `\\`, `\"`, `\e`, `\n`, `\r`, `\t`). Convert to bytes, decode UTF-8 with `errors="replace"`, then replace `’` and `‘` with `'`.
  - Megabytes are `kB // 1024`. Used memory is `MemTotal − MemAvailable`.
  - `parse_tailscale_json`: wrap `json.JSONDecodeError` as `ValueError`. `ip` is the first entry containing `.`, else the first entry, else `None`. `dns` has its trailing `.` stripped; empty becomes `None`.
  - `power_status` priority: bit 0, then bit 2, then bit 1, then bit 16, then OK.

- [ ] **Step 4: Run tests, verify they pass**

Run: `python3 -m unittest -v test_rpz_status`
Expected: all `ParserTests` OK.

- [ ] **Step 5: Commit**

```bash
git add rpz_status.py test_rpz_status.py
git commit -m "Add rpz-status parsers"
```

---

### Task 2: Renderer

**Files:**
- Modify: `rpz_status.py` (renderer section)
- Modify: `test_rpz_status.py` (class `RenderTests`)

**Interfaces:**
- Consumes: `power_status`, `temp_level`, `format_uptime` from Task 1.
- Produces:
  - Status dict shape, shared with Task 4:
    ```python
    {
      "hostname": str,
      "wifi": {"state": "connected"|"no_ip"|"connecting"|"down", "wpa_state": str|None,
               "ssid": str|None, "signal": int|None, "ip": str|None} | None,
      "ssh": bool | None,
      "temp_c": float | None, "cpu_mhz": int | None, "throttled": int | None,
      "load": tuple[float, float, float] | None, "mem": tuple[int, int] | None,
      "disk": tuple[float, float, int] | None,   # used_gb, total_gb, percent
      "uptime_s": float | None,
      "tailscale": {"state": str, "ip": str|None, "dns": str|None},  # state may be "checking", "not responding", "error"
      "internet": bool | None,                   # None = still checking
    }
    ```
    `None` for a synchronous field means its collector failed, and it renders as red `error`.
  - `visible_len(s: str) -> int`: length without ANSI escapes.
  - `fit(text: str, width: int) -> str`: truncate to `width` with a trailing `…` when longer.
  - `render(page: int, status: dict, now: time.struct_time, menu: int | None = None, message: str | None = None) -> list[str]`. `page` 0 = Network, 1 = Health. `menu` is the cursor index (0 Cancel, 1 Shutdown, 2 Reboot) and replaces the content area. `message` replaces the content area, centred, with the footer blank.
  - `MENU_ITEMS = ("Cancel", "Shutdown", "Reboot")`

- [ ] **Step 1: Write the failing tests**, using a `sample_status()` helper that returns the healthy dict above (SSID `HomeNet`, signal -52, IP `192.168.1.20`, Tailscale `Running` / `100.64.0.1` / `rpz.example.ts.net`, ssh True, internet True, temp 48.3, cpu 1000, throttled 0, load (0.12, 0.08, 0.03), mem (94, 462), disk (13.0, 59.0, 22), uptime 11520):

```python
NOW = time.struct_time((2026, 12, 10, 14, 2, 0, 3, 344, 0))
def assert_frame(self, lines):
    self.assertEqual(len(lines), 20)
    for l in lines:
        self.assertEqual(visible_len(l), 40, repr(l))
def test_every_state_is_40x20(self):
    s = sample_status()
    for page in (0, 1):
        self.assert_frame(render(page, s, NOW))
    for cur in (0, 1, 2):
        self.assert_frame(render(0, s, NOW, menu=cur))
    self.assert_frame(render(0, s, NOW, message="Shutting down…"))
    broken = {k: None for k in s}; broken["hostname"] = "rpz"
    broken["tailscale"] = {"state": "checking", "ip": None, "dns": None}
    for page in (0, 1):
        self.assert_frame(render(page, broken, NOW))
def test_header_and_footer(self):
    l = render(0, sample_status(), NOW)
    self.assertTrue(strip(l[0]).startswith("rpz"))
    self.assertIn("14:02", l[0]); self.assertTrue(strip(l[0]).endswith("● ·"))
    self.assertTrue(strip(render(1, sample_status(), NOW)[0]).endswith("· ●"))
    self.assertIn("◀▶ page", l[19]); self.assertIn("#6 power", l[19])
def test_network_page_content(self):
    txt = "\n".join(strip(x) for x in render(0, sample_status(), NOW))
    for want in ("HomeNet", "-52 dBm", "192.168.1.20", "Running", "100.64.0.1",
                 "rpz.example.ts.net", "listening :22", "reachable"):
        self.assertIn(want, txt)
def test_network_failure_states(self):
    s = sample_status()
    s["wifi"] = {"state": "down", "wpa_state": "DISCONNECTED", "ssid": None, "signal": None, "ip": None}
    s["tailscale"] = {"state": "NeedsLogin", "ip": None, "dns": None}
    s["ssh"] = False; s["internet"] = False
    txt = "\n".join(strip(x) for x in render(0, s, NOW))
    for want in ("not connected", "login required", "tailscale up", "not listening", "unreachable"):
        self.assertIn(want, txt)
    self.assertNotIn("dBm", txt)
def test_long_values_truncated(self):
    s = sample_status(); s["wifi"]["ssid"] = "X" * 60; s["tailscale"]["dns"] = "h" * 60 + ".ts.net"
    lines = render(0, s, NOW); self.assert_frame(lines)
    self.assertIn("…", "".join(lines))
def test_health_page_content(self):
    txt = "\n".join(strip(x) for x in render(1, sample_status(), NOW))
    for want in ("48.3 °C", "1000 MHz", "0.12 0.08 0.03", "OK", "94 / 462 MB", "13 / 59 GB", "(22%)", "3 h 12 m"):
        self.assertIn(want, txt)
def test_health_power_error(self):
    s = sample_status(); s["throttled"] = None
    lines = render(1, s, NOW)
    power = next(x for x in lines if strip(x).startswith("POWER"))
    self.assertIn("error", power); self.assertIn("\x1b[31m", power)
def test_menu_cursor(self):
    txt = [strip(x) for x in render(0, sample_status(), NOW, menu=1)]
    self.assertTrue(any("> Shutdown" in x for x in txt))
    self.assertFalse(any("> Cancel" in x for x in txt))
```
`strip(s)` is a test helper that removes ANSI codes (`re.sub(r"\x1b\[[0-9;]*m", "", s)`).

- [ ] **Step 2: Run tests, verify they fail**: `python3 -m unittest -v test_rpz_status` → `RenderTests` fail with `ImportError`/`NameError`.

- [ ] **Step 3: Implement `visible_len`, `fit`, `render`** following the spec's mock-ups, labels padded to column 11 (`"WIFI       "`). Exact copy:
  - Wi-Fi: `connecting (<wpa_state lowercased>)` yellow, `connected, no IP` yellow, `not connected` red.
  - Tailscale: `Running` green; `Starting` / `checking…` yellow; `NeedsLogin` → `login required` red plus a next line `run: tailscale up (via SSH)`; `Stopped`, `not responding`, `error` red.
  - SSH: `listening :22` / `not listening`. Internet: `reachable` / `unreachable` / `checking…` yellow.
  - Menu block: title `POWER`, items prefixed `> ` (selected) or two spaces, hint `▲▼ select  press joystick: OK`.
  - Pad each line to 40 visible characters after colouring; truncate the content with `fit` before colouring.

- [ ] **Step 4: Run tests, verify they pass**: all `ParserTests` and `RenderTests` OK.

- [ ] **Step 5: Commit**: `git add rpz_status.py test_rpz_status.py && git commit -m "Add rpz-status renderer"`

---

### Task 3: Controller

**Files:**
- Modify: `rpz_status.py` (controller section)
- Modify: `test_rpz_status.py` (class `ControllerTests`)

**Interfaces:**
- Consumes: `MENU_ITEMS`, `IDLE_TIMEOUT`, `MENU_TIMEOUT`.
- Produces: `class Controller` with
  - `__init__(self, now: float, idle_timeout: float = IDLE_TIMEOUT, menu_timeout: float = MENU_TIMEOUT)`
  - attributes `page: int`, `menu: int | None`, `screen_on: bool`, `message: str | None`, `halting: bool`
  - `handle_key(self, key: str, now: float) -> list[str]`, keys `"up" "down" "left" "right" "enter" "esc" "tab"`
  - `tick(self, now: float) -> list[str]`
  - Actions: `"redraw" "backlight_on" "backlight_off" "refresh" "poweroff" "reboot"`. `"refresh"` asks the main loop to collect data immediately.
  - Constants `SHUTDOWN_MSG = "Shutting down…\nunplug when the green\nLED stops blinking"` and `REBOOT_MSG = "Rebooting…"`.

- [ ] **Step 1: Write the failing tests** (`c = Controller(now=0)`):

```python
def test_initial_state(self):
    c = Controller(now=0)
    self.assertEqual((c.page, c.menu, c.screen_on, c.halting), (0, None, True, False))
def test_arrows_toggle_page(self):
    c = Controller(now=0)
    self.assertEqual(c.handle_key("right", 1), ["redraw"]); self.assertEqual(c.page, 1)
    c.handle_key("left", 2); self.assertEqual(c.page, 0)
    c.handle_key("down", 3); self.assertEqual(c.page, 1)
def test_other_keys_ignored(self):
    c = Controller(now=0)
    self.assertEqual(c.handle_key("enter", 1), []); self.assertEqual(c.handle_key("esc", 1), [])
def test_menu_opens_on_cancel_and_moves(self):
    c = Controller(now=0)
    self.assertEqual(c.handle_key("tab", 1), ["redraw"]); self.assertEqual(c.menu, 0)
    c.handle_key("up", 2); self.assertEqual(c.menu, 0)        # clamps
    c.handle_key("down", 3); c.handle_key("down", 4); c.handle_key("down", 5)
    self.assertEqual(c.menu, 2)                              # clamps
def test_menu_cancel_and_esc(self):
    c = Controller(now=0); c.handle_key("right", 0); c.handle_key("tab", 1)
    self.assertEqual(c.handle_key("enter", 2), ["redraw"]); self.assertIsNone(c.menu)
    self.assertEqual(c.page, 1)                              # back to previous page
    c.handle_key("tab", 3); c.handle_key("esc", 4); self.assertIsNone(c.menu)
def test_menu_shutdown_and_reboot(self):
    c = Controller(now=0); c.handle_key("tab", 1); c.handle_key("down", 2)
    self.assertEqual(c.handle_key("enter", 3), ["redraw", "poweroff"])
    self.assertEqual(c.message, SHUTDOWN_MSG); self.assertTrue(c.halting)
    self.assertEqual(c.handle_key("right", 4), []); self.assertEqual(c.tick(100), [])
    c = Controller(now=0); c.handle_key("tab", 1); c.handle_key("down", 2); c.handle_key("down", 3)
    self.assertEqual(c.handle_key("enter", 4), ["redraw", "reboot"]); self.assertEqual(c.message, REBOOT_MSG)
def test_menu_timeout(self):
    c = Controller(now=0); c.handle_key("tab", 1); c.handle_key("down", 5)
    self.assertEqual(c.tick(14.9), []); self.assertEqual(c.tick(15), ["redraw"]); self.assertIsNone(c.menu)
def test_idle_timeout(self):
    c = Controller(now=0); c.handle_key("right", 10)
    self.assertEqual(c.tick(39.9), []); self.assertEqual(c.tick(40), ["backlight_off"])
    self.assertFalse(c.screen_on); self.assertEqual(c.tick(100), [])
def test_wake_key_only_wakes(self):
    c = Controller(now=0); c.handle_key("right", 1); c.tick(31)
    self.assertEqual(c.handle_key("tab", 50), ["backlight_on", "refresh", "redraw"])
    self.assertEqual((c.screen_on, c.page, c.menu), (True, 0, None))
    self.assertEqual(c.tick(79.9), []); self.assertEqual(c.tick(80), ["backlight_off"])
```

- [ ] **Step 2: Run, verify `ControllerTests` fail** (`NameError: Controller`).

- [ ] **Step 3: Implement `Controller`.** Every key updates `last_key = now`, including ignored keys and the wake key. The menu timeout is `now - last_key >= menu_timeout`; the idle timeout is `now - last_key >= idle_timeout`. Closing the menu leaves `page` unchanged. When halting, everything returns `[]`.

- [ ] **Step 4: Run, verify all tests pass.**

- [ ] **Step 5: Commit**: `git commit -am "Add rpz-status controller"`

---

### Task 4: Collectors and background checker

**Files:**
- Modify: `rpz_status.py` (collector section)
- Modify: `test_rpz_status.py` (class `CollectorTests`)

**Interfaces:**
- Consumes: all Task 1 parsers; the status dict shape from Task 2.
- Produces:
  - `run(cmd: list[str]) -> str`: `subprocess.run(cmd, capture_output=True, text=True, timeout=CMD_TIMEOUT, check=True).stdout`
  - `read(path: str) -> str`
  - `collect_fast(run=run, read=read, statvfs=os.statvfs, hostname=socket.gethostname) -> dict`: every synchronous key of the status dict
  - `collect_slow(run=run, connect=socket.create_connection) -> dict`: `{"tailscale": {...}, "internet": bool}`
  - `class SlowChecker(threading.Thread)`: `__init__(self, collect=collect_slow, interval=SLOW_INTERVAL)`, `latest() -> dict` (initially `{"tailscale": {"state": "checking", "ip": None, "dns": None}, "internet": None}`), `poke()` (check now), `pause()`, `resume()`. Daemon thread. While paused it does nothing until `resume()`.

- [ ] **Step 1: Write the failing tests** with fake `run`/`read`/`statvfs` built from dicts:

```python
def fake_env(self, **over):
    files = {"/proc/net/wireless": ParserTests.WIRELESS,
             "/sys/class/thermal/thermal_zone0/temp": "48312\n",
             "/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq": "1000000\n",
             "/proc/loadavg": "0.12 0.08 0.03 1/90 1\n",
             "/proc/meminfo": "MemTotal: 473088 kB\nMemAvailable: 376832 kB\n",
             "/proc/uptime": "11520.5 1\n"}
    cmds = {"wpa_cli": "ssid=HomeNet\nwpa_state=COMPLETED\n",
            "ip": '[{"addr_info":[{"family":"inet","local":"192.168.1.20"}]}]',
            "ss": "LISTEN 0 10 0.0.0.0:22 0.0.0.0:*\n",
            "vcgencmd": "throttled=0x0\n"}
    files.update(over.get("files", {})); cmds.update(over.get("cmds", {}))
    def run(cmd):
        out = cmds[cmd[0]]
        if isinstance(out, Exception): raise out
        return out
    def read(p):
        v = files[p]
        if isinstance(v, Exception): raise v
        return v
    st = os.statvfs_result((4096, 4096, 15466496, 12058624, 12058624, 0, 0, 0, 0, 255))
    return dict(run=run, read=read, statvfs=lambda p: st, hostname=lambda: "rpz")
def test_collect_fast_healthy(self):
    s = collect_fast(**self.fake_env())
    self.assertEqual(s["wifi"], {"state": "connected", "wpa_state": "COMPLETED", "ssid": "HomeNet",
                                 "signal": -48, "ip": "192.168.1.20"})
    self.assertEqual((s["ssh"], s["temp_c"], s["cpu_mhz"], s["throttled"]), (True, 48.3, 1000, 0))
    self.assertEqual(s["mem"], (94, 462)); self.assertEqual(s["disk"][2], 22); self.assertEqual(s["hostname"], "rpz")
def test_collect_fast_isolates_failures(self):
    env = self.fake_env(cmds={"vcgencmd": FileNotFoundError("vcgencmd"), "ss": ""},
                        files={"/proc/net/wireless": "Inter-|\n"})
    s = collect_fast(**env)
    self.assertIsNone(s["throttled"]); self.assertFalse(s["ssh"]); self.assertIsNone(s["wifi"]["signal"])
    self.assertEqual(s["temp_c"], 48.3)
def test_collect_fast_garbage_throttled(self):
    self.assertIsNone(collect_fast(**self.fake_env(cmds={"vcgencmd": "VCHI initialization failed\n"}))["throttled"])
def test_collect_slow(self):
    ok = '{"BackendState":"Running","Self":{"TailscaleIPs":["100.64.0.1"],"DNSName":"rpz.example.ts.net."}}'
    class Sock:
        def close(self): pass
    s = collect_slow(run=lambda c: ok, connect=lambda addr, timeout: Sock())
    self.assertEqual(s, {"tailscale": {"state": "Running", "ip": "100.64.0.1", "dns": "rpz.example.ts.net"},
                         "internet": True})
def test_collect_slow_failures(self):
    def boom(*a, **k): raise OSError("down")
    def hang(c): raise subprocess.TimeoutExpired(c, 2)
    s = collect_slow(run=hang, connect=boom)
    self.assertEqual(s["tailscale"]["state"], "not responding"); self.assertFalse(s["internet"])
    self.assertEqual(collect_slow(run=lambda c: "junk", connect=boom)["tailscale"]["state"], "error")
def test_slow_checker_poke(self):
    calls = []
    def collect():
        calls.append(1); return {"tailscale": {"state": "Running", "ip": None, "dns": None}, "internet": True}
    ch = SlowChecker(collect=collect, interval=3600)
    self.assertEqual(ch.latest()["tailscale"]["state"], "checking")
    ch.start()
    deadline = time.time() + 2
    while not calls and time.time() < deadline: time.sleep(0.01)
    ch.poke()
    while len(calls) < 2 and time.time() < deadline: time.sleep(0.01)
    self.assertEqual(len(calls), 2); self.assertTrue(ch.latest()["internet"])
```
The statvfs fixture gives `used = (blocks − bfree) × frsize`: 3407872 × 4096 B ≈ 13.0 GiB of 59.0 GiB, so 22%.

- [ ] **Step 2: Run, verify `CollectorTests` fail.**

- [ ] **Step 3: Implement.**
  - Commands:
    - `["wpa_cli", "-i", "wlan0", "status"]`
    - `["ip", "-j", "-4", "addr", "show", "wlan0"]`
    - `["ss", "-Hltn", "sport", "=", ":22"]`, where SSH is True iff the output contains non-blank text
    - `["vcgencmd", "get_throttled"]`
    - `["tailscale", "status", "--json"]`
  - Internet check: `connect(("1.1.1.1", 443), timeout=CMD_TIMEOUT)`, then close the socket.
  - Each field goes through `_safe(fn)`, which returns `None` on any exception.
  - Unit conversions: `temp_c = round(millideg / 1000, 1)`, `cpu_mhz = kHz // 1000`.
  - Wi-Fi assembly: a failure in the signal or IP part sets just that subfield to `None`. A failed `wpa_cli` makes the whole `wifi` value `None`.
  - Disk: `used_gb = (f_blocks − f_bfree) × f_frsize / 2**30`, `total_gb = f_blocks × f_frsize / 2**30`, `pct = round(100 × used / total)`.
  - `collect_slow` maps `subprocess.TimeoutExpired`, `CalledProcessError` and `FileNotFoundError` to `"not responding"`, and `ValueError` to `"error"`.
  - `SlowChecker`: a `threading.Event` for poke, another for resume, and a lock around `latest`.

- [ ] **Step 4: Run, verify all tests pass.**

- [ ] **Step 5: Commit**: `git commit -am "Add rpz-status collectors and background checker"`

---

### Task 5: tty main loop and key handling

**Files:**
- Modify: `rpz_status.py` (main section, `if __name__ == "__main__": main()`)
- Modify: `test_rpz_status.py` (class `MainTests`)

**Interfaces:**
- Consumes: `render`, `Controller`, `collect_fast`, `SlowChecker`, constants.
- Produces:
  - `decode_keys(data: bytes) -> list[str]`
  - `process_keys(ctl: Controller, keys: list[str], now: float) -> list[str]`: feeds keys to `ctl.handle_key`. If the screen was off at the start of the batch, only the first key is delivered (the wake) and the rest are dropped. Returns the concatenated actions, de-duplicated in order.
  - `set_backlight(on: bool, path: str = BACKLIGHT) -> None`: writes `"0"`/`"4"` and ignores `OSError`.
  - `main() -> None`

- [ ] **Step 1: Write the failing tests:**

```python
def test_decode_keys(self):
    self.assertEqual(decode_keys(b"\x1b[A\x1b[B\x1b[C\x1b[D"), ["up", "down", "right", "left"])
    self.assertEqual(decode_keys(b"\x1bOA"), ["up"])
    self.assertEqual(decode_keys(b"\r\n\t"), ["enter", "enter", "tab"])
    self.assertEqual(decode_keys(b"\x1b"), ["esc"])
    self.assertEqual(decode_keys(b"\x1b\t"), ["esc", "tab"])
    self.assertEqual(decode_keys(b"xyz\x1b[5~"), [])
def test_process_keys_drops_burst_after_wake(self):
    c = Controller(now=0); c.tick(30)
    acts = process_keys(c, ["right", "right", "right"], 31)
    self.assertEqual(acts, ["backlight_on", "refresh", "redraw"]); self.assertEqual(c.page, 0)
def test_process_keys_normal_batch(self):
    c = Controller(now=0)
    self.assertEqual(process_keys(c, ["right", "right", "right"], 1), ["redraw"]); self.assertEqual(c.page, 1)
def test_set_backlight(self):
    with tempfile.NamedTemporaryFile("r+") as f:
        set_backlight(False, f.name); self.assertEqual(open(f.name).read(), "4")
        set_backlight(True, f.name); self.assertEqual(open(f.name).read(), "0")
    set_backlight(True, "/nonexistent/bl_power")   # must not raise
```
`\r\n` decodes to two Enters. That's harmless, because the tty in raw mode sends `\r` alone. Decoding rules:
- `ESC [` or `ESC O` starts a sequence that runs to its final byte (0x40–0x7E). `A B C D` map to up, down, right, left; any other sequence is dropped whole.
- `ESC` followed by anything else, or at the end of the data, is `esc`.
- Other bytes are ignored.

- [ ] **Step 2: Run, verify `MainTests` fail.**

- [ ] **Step 3: Implement `decode_keys`, `process_keys`, `set_backlight`, `main`.** `main`:
  - **Setup:** save the `termios` attributes of fd 0, then `tty.setraw(0)`. Write `\x1b[?25l\x1b[?7l\x1b[2J` (hide cursor, disable autowrap, clear). Call `set_backlight(True)` and start `SlowChecker`.
  - **Loop:** `select([0], [], [], timeout)`, with timeout = time to the next `REFRESH` while the screen is on, else `None`. Read with `os.read(0, 64)`. If the data is exactly `b"\x1b"`, wait `ESC_WAIT` and append any further bytes. Then decode the keys and call `process_keys`, followed by `ctl.tick(time.monotonic())`.
  - **Actions:**
    - `refresh`: `checker.poke()` plus `collect_fast()`
    - `backlight_off`: `set_backlight(False)` and `checker.pause()`
    - `backlight_on`: `set_backlight(True)` and `checker.resume()`
    - `redraw`: write `"\x1b[H" + "\r\n".join(render(...))`
    - `poweroff` / `reboot`: draw first, then `subprocess.run(["systemctl", "poweroff"|"reboot"])`
  - **Periodic refresh** (screen on): `collect_fast()`, merge `checker.latest()`, redraw.
  - **Exit:** `try/finally` restores the termios settings, writes `\x1b[?7h\x1b[?25h\x1b[0m\x1b[2J`, and calls `set_backlight(True)`.

- [ ] **Step 4: Run, verify all tests pass.** Also run `python3 -c "import rpz_status"` to check that importing has no side effects.

- [ ] **Step 5: Commit**: `git commit -am "Add rpz-status main loop and key decoding"`

---

### Task 6: systemd unit, deployment and on-Pi verification

**Files:**
- Create: `rpz-status.service`
- Create: `deploy.sh` (mode 755)
- Remote: `/usr/local/bin/rpz-status`, `/etc/systemd/system/rpz-status.service`, `/boot/firmware/cmdline.txt`

**Interfaces:**
- Consumes: `rpz_status.py` (Task 5 entry point, run by `python3`).
- Produces: running service on the Pi.

- [ ] **Step 1: Write `rpz-status.service`** with exactly the spec's directives:

```ini
[Unit]
Description=TFT status panel on tty1
After=systemd-user-sessions.service
Conflicts=getty@tty1.service

[Service]
Type=simple
ExecStart=/usr/bin/python3 /usr/local/bin/rpz-status
StandardInput=tty
StandardOutput=tty
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
```

- [ ] **Step 2: Write `deploy.sh`**, which must:
  1. use `set -euo pipefail`
  2. run `python3 -m unittest test_rpz_status` and stop on failure
  3. `scp rpz_status.py rpz-status.service dietpi@rpz:/tmp/`
  4. remotely run `sudo install -m 755 /tmp/rpz_status.py /usr/local/bin/rpz-status`, `sudo install -m 644 /tmp/rpz-status.service /etc/systemd/system/`, `sudo systemctl daemon-reload` and `sudo systemctl restart rpz-status`

  Enabling the service and disabling getty are one-time steps, done in Step 3 rather than here.

- [ ] **Step 3: First install** (one-time, remote):

```bash
./deploy.sh
ssh dietpi@rpz bash -s <<'EOF'
set -e
sudo systemctl disable --now getty@tty1
sudo systemctl enable --now rpz-status
grep -q consoleblank=0 /boot/firmware/cmdline.txt || sudo sed -i '1 s/$/ consoleblank=0/' /boot/firmware/cmdline.txt
EOF
```

- [ ] **Step 4: Verify live.** Run remotely: `systemctl is-active rpz-status` should print `active`; `sudo cat /dev/vcs1 | fold -w 40` should show the header with `rpz`, the Network page lines and the footer; `cat /sys/class/backlight/backlight_gpio/bl_power` should print `0`. Wait 35 s without key input, then read `bl_power` again: it should print `4`.

- [ ] **Step 5: Verify after reboot.** Reboot, then check:
  - `systemctl is-active rpz-status` prints `active`
  - `systemctl is-active getty@tty1` prints `inactive`
  - `cat /sys/module/kernel/parameters/consoleblank` prints `0`
  - `/dev/vcs1` shows the panel
  - `dmesg` shows the console switching to the panel at about 6 s, as before

- [ ] **Step 6: Commit**: `git add rpz-status.service deploy.sh && git commit -m "Add systemd unit and deploy script"`

- [ ] **Step 7: Hand off physical checks to the user:**
  - joystick switches pages
  - #6 opens the menu on Cancel; #5 and a 10 s wait both close it
  - after 30 s the screen goes dark; the first key wakes it on the Network page without acting
  - Reboot from the menu works
  - Shutdown from the menu works and shows the message before power-off
