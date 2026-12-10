# rpz-status

A status panel for a pocket Raspberry Pi with an
[Adafruit 1.3" 240x240 TFT Bonnet](https://www.adafruit.com/product/4506).

The Pi is meant to live in a bag as a Tailscale node you SSH into from a phone
or tablet. Instead of a useless login prompt, the screen answers *is it online,
is Tailscale up, and what do I SSH to?* It also gives you a safe shutdown button,
so the SD card survives being unplugged.

```
rpz        15:19     ● ·        rpz        15:19     · ●
● HomeNet        -48 dBm        TEMP   ● 35.4 °C
  192.168.1.20                  CPU    600 MHz
● Tailscale                     LOAD   0.08 0.08 0.06
  100.64.0.1                    POWER  ● OK
  rpz.example                   MEM    86 / 462 MB
● SSH :22                       DISK   13 / 58 GB 22%
● Internet                      UP     9 m

◀▶ page         #6 power        ◀▶ page         #6 power
```

The dots are green, yellow or red. When something is wrong, the panel says so
in words: `Wi-Fi not connected`, `Tailscale login needed`, `run: tailscale up`,
`Internet unreachable`, `POWER ● UNDER-VOLTAGE`, and so on.

It is a single Python file using only the standard library. It runs on tty1,
in place of the login prompt, as a text-mode app with the console's own font.

## Controls

| Input | Action |
|---|---|
| Joystick left/right/up/down | Switch between the Network and Health pages |
| Button #6 | Open the power menu (cursor starts on **Cancel**) |
| Joystick up/down, then press | Choose Cancel / Shutdown / Reboot in the menu |
| Button #5 | Close the menu (it also closes after 10 s) |

- The backlight turns off after 30 s without a key press.
- While the screen is dark, the first key press only wakes it, on the Network page; the key itself isn't acted on.
- Shutdown shows "unplug when the green LED stops blinking".

## Hardware and software

- Raspberry Pi Zero 2W (any Pi with the 40-pin header should do).
- Adafruit 1.3" TFT Bonnet: ST7789V 240x240 display, 5-way joystick, two buttons.
  Pins: DC = GPIO25, backlight = GPIO26, joystick U/D/L/R/press =
  GPIO17/22/27/23/4, buttons = GPIO5/6. No reset line.
- Tested on DietPi (Debian 13) with kernel 6.18. Raspberry Pi OS should work
  the same, since the paths are the standard `/boot/firmware` ones.
- On the Pi: `python3` (3.9 or newer), `wpa_supplicant` (`wpa_cli`), `vcgencmd`,
  `kbd` and `console-setup` (fonts, `setfont`), and optionally `tailscale`.
  Nothing else needs to be installed.

## 1. Use the bonnet's screen as the console

This uses the mainline `panel-mipi-dbi` DRM driver through the `mipi-dbi-spi`
overlay. The screen becomes `fb1` and the kernel console is mapped onto it.

**Panel init file.** The driver loads the ST7789V init sequence from
`/lib/firmware/panel.bin`. The format is the magic `MIPI DBI` plus 7 NUL bytes,
a version byte, then `<command> <length> <params…>`, where command `0x00` is a
delay in milliseconds:

```bash
printf 'MIPI DBI\0\0\0\0\0\0\0\x01'\
'\x01\x00''\x00\x01\x78'\
'\x11\x00''\x00\x01\x78'\
'\x3a\x01\x55'\
'\x36\x01\x00'\
'\x21\x00'\
'\x13\x00'\
'\x29\x00' | sudo tee /lib/firmware/panel.bin >/dev/null
```

The commands, in order:
- software reset, then wait 120 ms
- sleep out, then wait 120 ms
- 16-bit colour
- normal orientation (MADCTL 0x00)
- inversion on (this panel needs it)
- normal mode
- display on

**`/boot/firmware/config.txt`**, appended:

```ini
#-------Adafruit 1.3" TFT Bonnet (ST7789V 240x240)-------
dtparam=spi=on
dtoverlay=mipi-dbi-spi,spi0-0,speed=48000000
dtparam=width=240,height=240,write-only
dtparam=dc-gpio=25,backlight-gpio=26
# Bonnet joystick (arrows + Enter) and buttons #5=Esc, #6=Tab
dtoverlay=gpio-key,gpio=17,keycode=103,label="UP"
dtoverlay=gpio-key,gpio=22,keycode=108,label="DOWN"
dtoverlay=gpio-key,gpio=27,keycode=105,label="LEFT"
dtoverlay=gpio-key,gpio=23,keycode=106,label="RIGHT"
dtoverlay=gpio-key,gpio=4,keycode=28,label="ENTER"
dtoverlay=gpio-key,gpio=5,keycode=1,label="ESC"
dtoverlay=gpio-key,gpio=6,keycode=15,label="TAB"
```

**`/boot/firmware/cmdline.txt`**: add to the single existing line:

```
fbcon=map:100000 consoleblank=0
```

- `fbcon=map:100000` puts tty1 on the TFT (`fb1`) and tty2–tty6 on HDMI
  (`fb0`). If SSH ever fails, a monitor and USB keyboard still get you a login
  on Alt+F2. Use `fbcon=map:1` to put every console on the TFT.
- `consoleblank=0` stops the kernel's console blanking from fighting the
  panel's own backlight timeout.

**Optional, to bring the screen up sooner:** load the drivers before udev runs.
This took the console on the panel from about 8 s to about 6 s after power-on
on a Zero 2W.

```bash
printf 'spi_bcm2835\ngpio_backlight\npanel_mipi_dbi\n' | sudo tee /etc/modules-load.d/tft-bonnet.conf
```

Reboot. `cat /sys/class/graphics/fb1/name` should print `panel-mipi-dbid`.

## 2. Install the panel

From this repository on your computer:

```bash
RPZ_HOST=user@your-pi ./deploy.sh
```

`deploy.sh` runs the tests, copies `rpz_status.py` and `rpz-status.service` to
the Pi, installs them as `/usr/local/bin/rpz-status` and
`/etc/systemd/system/rpz-status.service`, and restarts the service. Run it
again after every change.

The first time only, swap the login prompt on tty1 for the panel:

```bash
ssh user@your-pi
sudo systemctl disable --now getty@tty1
sudo systemctl enable --now rpz-status
```

What the service does:

- **Starts early,** about 0.3 s after the console appears on the TFT. It uses
  `DefaultDependencies=no` and doesn't wait for the network, so you can watch
  Wi-Fi and Tailscale come up.
- **Owns tty1's font.** It switches tty1 to Terminus 10x20, which gives a
  24x12 layout, and puts it back if `console-setup` resets it during boot. On
  exit, including shutdown and reboot, it restores the 6x12 shell font.
  Other consoles are never touched.
- **Restarts if it ever crashes,** and never gives up (`StartLimitIntervalSec=0`).

## Development

```bash
python3 -m unittest -v test_rpz_status
```

The tests run anywhere with Python 3.9 or newer; no Pi needed. `rpz_status.py`
is laid out in sections:

| Section | What it does | Tested with |
|---|---|---|
| Parsers | Pure functions over `wpa_cli`, `/proc`, `ip -j`, `tailscale status --json` and `vcgencmd` output | sample text |
| Renderer | `render(page, status, now, menu, message)` returns 12 lines of exactly 24 visible characters | sample status dicts |
| Controller | Pages, power menu and timeouts as a state machine with an injected clock | fake times |
| Collectors | Run the commands with 2 s timeouts. A failure only marks its own field as `error`. Tailscale and the Internet check run in a background thread. | fakes |
| Main loop | Raw tty input, key decoding, redraws every 2 s, backlight and power actions | — |

To see what the panel shows without looking at it, read tty1's screen
buffer on the Pi:

```bash
sudo python3 -c '
t = open("/dev/vcsu1", "rb").read().decode("utf-32-le")
print("\n".join(t[i:i+24] for i in range(0, len(t), 24)))'
```

`sudo journalctl -u rpz-status -b` shows service starts and crashes.

Design notes are in [`docs/superpowers/specs/`](docs/superpowers/specs/) and
the implementation plan is in [`docs/superpowers/plans/`](docs/superpowers/plans/).

## Uninstall

```bash
sudo systemctl disable --now rpz-status
sudo systemctl enable --now getty@tty1
sudo rm /usr/local/bin/rpz-status /etc/systemd/system/rpz-status.service
sudo systemctl daemon-reload
```

To give the screen back as a plain console, keep step 1 as it is. To remove
the display setup entirely, delete the bonnet block from `config.txt`, remove
the `fbcon=…` and `consoleblank=0` options from `cmdline.txt`, delete
`/lib/firmware/panel.bin` and `/etc/modules-load.d/tft-bonnet.conf`, and reboot.
