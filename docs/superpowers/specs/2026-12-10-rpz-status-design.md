# rpz-status: TFT status panel for the pocket Tailscale node

Date: 10 December 2026
Status: design approved in conversation, pending written-spec review

## Purpose

`rpz` is a Raspberry Pi Zero 2W (DietPi, kernel 6.18) carried in a bag as a
general-purpose Tailscale node. The user powers it from a power bank or USB
port and SSHes into it from an iPhone/iPad. The Adafruit 1.3" TFT Bonnet
(ST7789V, 240x240) already works as the kernel console (`fb1`, Terminus 6x12,
40x20 characters); boot currently ends at a login prompt that is useless with
only a joystick and two buttons.

Replace the tty1 login prompt with a status panel that answers, within seconds
of the panel lighting up: *is it online, which network, is Tailscale up, and
what address do I SSH to?* It also offers a safe shutdown/reboot from the
buttons, so the SD card is protected when the Pi goes back in the bag.

### Success criteria

- The status panel appears on tty1 as soon as the console is on the TFT
  (about 6 s into boot), with no login prompt on tty1.
- Network page shows Wi-Fi network, signal, LAN IP, Tailscale state, Tailscale
  IP and DNS name, SSH listener and Internet reachability, with failure
  states shown plainly instead of blank fields.
- Health page shows temperature, CPU clock, under-voltage/throttling, load,
  memory, disk and uptime.
- Shutdown or reboot needs three deliberate key presses and cannot be
  triggered while the screen is dark.
- Backlight turns off after 30 s without key input; any key wakes it.
- No new packages installed on the Pi.

### Out of scope

- Switching Wi-Fi networks or adding new ones (wpa_supplicant priorities
  already handle roaming between saved networks).
- Log page (dropped during design).
- Battery level (no hardware to read it).
- Pixel graphics (could be added later as a different renderer; see
  "Units").

## Hardware facts this depends on

| Item | Value |
|---|---|
| Display | `/dev/fb1`, console on tty1 via `fbcon=map:1`, 40x20 characters |
| Backlight | `/sys/class/backlight/backlight_gpio/` (GPIO26), `bl_power` 0 = on, 4 = off |
| Keys on tty1 | Joystick Up/Down/Left/Right = arrow keys (autorepeat), joystick press = Enter, button #5 = Esc, button #6 = Tab |

Esc and Tab do not autorepeat, so a long press cannot be detected through the
tty. Power actions use a menu instead of a hold.

## Screen layout

40x20 characters. Line 1 is the header: hostname, clock (HH:MM) and page
indicator (`● ○` / `○ ●`). Line 20 is the footer with key hints. Lines 2–19
hold content. Status dots use colour: green = OK, yellow = degraded/transient,
red = down.

### Page 1: Network (default page, shown at boot and on every wake)

```
rpz                    14:02        ● ○
WIFI       ● <ssid>           -52 dBm
           192.168.1.20
TAILSCALE  ● Running
           100.x.y.z
           rpz.<tailnet>.ts.net
SSH        ● listening :22
INTERNET   ● reachable

◄► page                       #6 power
```

States:

- Wi-Fi: connected (green, SSID + signal + IPv4), associating/scanning
  (yellow, the `wpa_state` value), disconnected or interface down (red).
  Connected but no IPv4 yet → yellow `no IP`.
- Tailscale: `Running` (green, IP + DNS name), `Starting` (yellow),
  `NeedsLogin` (red, "login required: run `tailscale up` from SSH"),
  `Stopped` (red), daemon not responding (red `not responding`).
- SSH: green `listening :22` if a TCP listener exists on port 22, else red
  `not listening`.
- Internet: green `reachable` / red `unreachable`, from the last check.

Long values (SSID, DNS name) are truncated to fit with a trailing `…`.

### Page 2: Health

```
rpz                    14:02        ○ ●
TEMP       ● 48.3 °C
CPU        1000 MHz   load 0.12 0.08 0.03
POWER      ● OK
MEMORY     94 / 462 MB
DISK       13 / 59 GB  (22%)
UPTIME     3 h 12 m

◄► page                       #6 power
```

POWER decodes `vcgencmd get_throttled`:

- red `UNDER-VOLTAGE` if bit 0 (now) is set
- red `THROTTLED` if bit 2 is set
- yellow `freq capped` if bit 1 is set
- yellow `under-voltage since boot` if bit 16 is set and no current flag is set
- green `OK` otherwise

TEMP dot: green < 70 °C, yellow 70–80 °C, red ≥ 80 °C.

## Controls

### Normal view (screen on)

| Key | Action |
|---|---|
| Left/Right/Up/Down | Toggle between the two pages |
| #6 (Tab) | Open power menu |
| anything else | Ignored (resets idle timer) |

### Power menu

```
              POWER
            > Cancel
              Shutdown
              Reboot

  ▲▼ select     press joystick: OK
```

- Opens with the cursor on **Cancel**.
- Up/Down move the cursor; Enter (joystick press) confirms.
- Esc (#5) closes the menu. So does 10 s without input.
- Confirm Cancel → back to the previous page.
- Confirm Shutdown → screen shows "Shutting down… unplug when the green LED
  stops blinking", then runs `systemctl poweroff`.
- Confirm Reboot → screen shows "Rebooting…", then runs `systemctl reboot`.

### Screen timeout

- 30 s after the last key press (`IDLE_TIMEOUT = 30`, configurable at the top
  of the script) the backlight is switched off (`bl_power = 4`) and refresh
  and data collection stop.
- The first key press while dark only switches the backlight on, returns to
  the Network page and triggers an immediate refresh. The key is not
  otherwise acted on.
- A power menu that is open when the screen times out is closed (it is
  already closed by its own 10 s timeout before that).
- Status changes do not wake the screen.
- On startup the backlight is forced on.

## Data sources

All are available on the Pi; nothing to install. The app runs as root.

| Field | Source | Refresh |
|---|---|---|
| Wi-Fi state, SSID | `wpa_cli -i wlan0 status` (`wpa_state`, `ssid`) | 2 s |
| Signal | `/proc/net/wireless`, `wlan0` row, level column (dBm) | 2 s |
| IPv4 | `ip -j -4 addr show wlan0` | 2 s |
| Tailscale | `tailscale status --json`: `BackendState`, `Self.TailscaleIPs` (first IPv4), `Self.DNSName` (trailing dot stripped) | 10 s, background |
| SSH | `ss -Hltn sport = :22` returns any row | 2 s |
| Internet | TCP connect to `1.1.1.1:443`, 2 s timeout, nothing sent | 10 s, background |
| Temperature | `/sys/class/thermal/thermal_zone0/temp` (millidegrees) | 2 s |
| CPU clock | `/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq` (kHz) | 2 s |
| Throttling | `vcgencmd get_throttled` (`throttled=0x…`) | 2 s |
| Load | `/proc/loadavg` | 2 s |
| Memory | `/proc/meminfo`: `MemTotal − MemAvailable` | 2 s |
| Disk | `os.statvfs("/")` | 2 s |
| Uptime | `/proc/uptime` | 2 s |

## Error handling

- Each field has its own collector returning a value or an explicit state.
  If a collector raises, its field shows red `error` and the app carries on.
- Every subprocess runs with a 2 s timeout. A timeout counts as an error for
  that field only.
- Tailscale and Internet checks run in one background thread. The UI renders
  the last known result (initially `checking…`, yellow).
- On an unhandled exception the app exits non-zero; systemd restarts it after
  2 s (`Restart=always`, `RestartSec=2`). On exit the app restores terminal
  settings and the cursor, and switches the backlight on.
- Every redraw repaints the whole screen, so stray kernel messages written
  to tty1 are overwritten within one refresh.

## Units

`rpz_status.py`, standard library only, Python 3.13:

- **Parsers** (pure functions, string in → value out): `parse_wpa_status`,
  `parse_wireless_signal`, `parse_ip_json`, `parse_tailscale_json`,
  `parse_throttled`, `parse_meminfo`, `parse_loadavg`, `parse_uptime`.
- **Collectors**: run commands/read files and pass the output to the parsers.
  They return a `Status` dict and catch every exception per field.
- **Renderer**: `render(page, status, now, menu) -> list[str]`, 20 lines
  containing ANSI colour codes, each exactly 40 visible characters.
  Pure function; no I/O.
- **Controller**: a state machine with an injected clock:
  `handle_key(key, now)` and `tick(now)` return actions (`redraw`,
  `backlight_on`, `backlight_off`, `poweroff`, `reboot`). Pure; no I/O.
- **Main loop**: puts tty1 in raw mode, hides the cursor, reads keys with
  `select` (decoding `ESC [ A/B/C/D`, `\r`/`\n`, `\t`, bare `ESC`), drives the
  controller, writes frames, applies backlight and power actions.

A bare Esc is told apart from an arrow-key sequence by waiting 50 ms for
following bytes.

## Deployment

- Repo: `/Users/chris/work/rpz/` (git). Files: `rpz_status.py`,
  `test_rpz_status.py`, `rpz-status.service`, `deploy.sh`.
- On the Pi:
  - `/usr/local/bin/rpz-status` (mode 755)
  - `/etc/systemd/system/rpz-status.service`:
    - `Type=simple`, `ExecStart=/usr/local/bin/rpz-status`
    - `StandardInput=tty`, `StandardOutput=tty`, `TTYPath=/dev/tty1`,
      `TTYReset=yes`, `TTYVHangup=yes`
    - `Restart=always`, `RestartSec=2`
    - `Conflicts=getty@tty1.service`, `After=systemd-user-sessions.service`
    - `WantedBy=multi-user.target`
  - `systemctl disable getty@tty1`, `systemctl enable --now rpz-status`
  - Kernel console blanking off: `consoleblank=0` appended to `cmdline.txt`.
- logind still spawns a getty on tty2–tty6 on demand, so Alt+F2 on a USB
  keyboard gives a login.
- `deploy.sh` (run on the Mac): runs the tests, `scp`s the files, installs
  them with `sudo install`, then `daemon-reload` and restarts the service.
- Rollback: `systemctl disable --now rpz-status && systemctl enable --now
  getty@tty1`.

## Testing

Automated (`python3 -m unittest`, on the Mac, written test-first):

- Parsers: normal output, empty output, malformed output and each Tailscale
  `BackendState`; throttle bit combinations; missing `wlan0` row.
- Renderer: every page and menu state yields 20 lines of exactly 40 visible
  characters; truncation of long SSID/DNS names; each failure state shows
  the expected text.
- Controller (fake clock): page toggling; menu opens on Cancel; Esc closes
  it; 10 s menu timeout; Enter on Shutdown/Reboot returns the action; idle
  timeout at 30 s yields `backlight_off`; the first key while dark yields
  only `backlight_on` + Network page; keys reset the idle timer.

On the Pi (done by Claude via SSH):

- Service active after deploy and after a reboot; getty absent on tty1.
- Screen content verified by reading `/dev/vcs1`.
- Backlight state verified via `bl_power` before and after the 30 s timeout.
- Console appears at about the same boot time as before (about 6 s).

By the user (physical):

- Joystick and button behaviour, power menu, wake-from-dark behaviour.
  The shutdown and reboot actions each tested once.

## Amendment, 10 December 2026: larger text, no autorepeat

After the first on-device test the 40x20 layout only filled the top third
of the panel, and joystick autorepeat was impractical.

- tty1 uses Terminus 10x20 (`Uni2-Terminus20x10.psf.gz`): **24x12**
  characters. The app owns this font. On every refresh it checks the tty
  size and re-applies the font with `setfont -C /dev/tty1` if it isn't 24x12,
  because console-setup's cached boot script resets every console's font
  at about 9–13 s. Other consoles keep the 6x12 shell font.
- Network page: status dot plus name, no label column (`● <ssid>  -48 dBm`,
  `● Tailscale`, `● SSH :22`, `● Internet`, with the IP and short DNS name
  below). The `.ts.net` ending is dropped from the DNS name. Failure text:
  `Wi-Fi not connected`, `Wi-Fi connecting`, `no IP yet`,
  `Tailscale login needed` / `run: tailscale up`, `Tailscale stopped`,
  `SSH not listening`, `Internet unreachable`, `… checking…`.
- Health page: 7-column labels `TEMP CPU LOAD POWER MEM DISK UP`. The
  "under-voltage since boot" warning reads `low power seen`.
- Joystick `gpio-key` overlays have no `autorepeat`: one push, one key.
- The unit starts with `DefaultDependencies=no`,
  `After=systemd-remount-fs.service` and `StartLimitIntervalSec=0`, so the
  panel comes up at about 6.3 s.
