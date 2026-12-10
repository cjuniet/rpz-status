import os
import re
import subprocess
import tempfile
import time
import unittest

from rpz_status import *  # noqa: F401,F403


def strip(s):
    return re.sub(r"\x1b\[[0-9;]*m", "", s)


class ParserTests(unittest.TestCase):
    WIRELESS = ("Inter-| sta-|   Quality        |\n face | tus | link level noise |\n"
                " wlan0: 0000   62.  -48.  -256        0      0      0      0      0        0\n")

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
        j = ('{"BackendState":"Running","Self":{"TailscaleIPs":["fd7a::1","100.64.0.1"],'
             '"DNSName":"rpz.example.ts.net."}}')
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
        self.assertEqual(power_status(0x10000), ("warn", "low power seen"))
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


def sample_status():
    return {
        "hostname": "rpz",
        "wifi": {"state": "connected", "wpa_state": "COMPLETED", "ssid": "HomeNet",
                 "signal": -52, "ip": "192.168.1.20"},
        "ssh": True,
        "temp_c": 48.3, "cpu_mhz": 1000, "throttled": 0,
        "load": (0.12, 0.08, 0.03), "mem": (94, 462), "disk": (13.0, 59.0, 22),
        "uptime_s": 11520,
        "tailscale": {"state": "Running", "ip": "100.64.0.1", "dns": "rpz.example.ts.net"},
        "internet": True,
    }


NOW = time.struct_time((2026, 12, 10, 14, 2, 0, 3, 344, 0))


class RenderTests(unittest.TestCase):
    def assert_frame(self, lines):
        self.assertEqual(len(lines), 12)
        for line in lines:
            self.assertEqual(visible_len(line), 24, repr(line))

    def test_every_state_is_24x12(self):
        s = sample_status()
        for page in (0, 1):
            self.assert_frame(render(page, s, NOW))
        for cur in (0, 1, 2):
            self.assert_frame(render(0, s, NOW, menu=cur))
        self.assert_frame(render(0, s, NOW, message="Shutting down…"))
        broken = {k: None for k in s}
        broken["hostname"] = "rpz"
        broken["tailscale"] = {"state": "checking", "ip": None, "dns": None}
        for page in (0, 1):
            self.assert_frame(render(page, broken, NOW))

    def test_header_and_footer(self):
        lines = render(0, sample_status(), NOW)
        self.assertTrue(strip(lines[0]).startswith("rpz"))
        self.assertIn("14:02", lines[0])
        self.assertTrue(strip(lines[0]).endswith("● ·"))
        self.assertTrue(strip(render(1, sample_status(), NOW)[0]).endswith("· ●"))
        self.assertIn("◀▶ page", lines[11])
        self.assertIn("#6 power", lines[11])

    def test_network_page_content(self):
        txt = "\n".join(strip(x) for x in render(0, sample_status(), NOW))
        for want in ("● HomeNet", "-52 dBm", "192.168.1.20", "● Tailscale", "100.64.0.1",
                     "rpz.example", "● SSH :22", "● Internet"):
            self.assertIn(want, txt)
        self.assertNotIn(".ts.net", txt)

    def test_network_failure_states(self):
        s = sample_status()
        s["wifi"] = {"state": "down", "wpa_state": "DISCONNECTED", "ssid": None,
                     "signal": None, "ip": None}
        s["tailscale"] = {"state": "NeedsLogin", "ip": None, "dns": None}
        s["ssh"] = False
        s["internet"] = False
        txt = "\n".join(strip(x) for x in render(0, s, NOW))
        for want in ("● Wi-Fi not connected", "● Tailscale login needed", "run: tailscale up",
                     "● SSH not listening", "● Internet unreachable"):
            self.assertIn(want, txt)
        self.assertNotIn("dBm", txt)

    def test_long_values_truncated(self):
        s = sample_status()
        s["wifi"]["ssid"] = "X" * 60
        s["tailscale"]["dns"] = "h" * 60 + ".ts.net"
        lines = render(0, s, NOW)
        self.assert_frame(lines)
        self.assertIn("…", "".join(lines))

    def test_health_page_content(self):
        txt = "\n".join(strip(x) for x in render(1, sample_status(), NOW))
        for want in ("TEMP   ● 48.3 °C", "CPU    1000 MHz", "LOAD   0.12 0.08 0.03",
                     "POWER  ● OK", "MEM    94 / 462 MB", "DISK   13 / 59 GB 22%",
                     "UP     3 h 12 m"):
            self.assertIn(want, txt)

    def test_health_power_error(self):
        s = sample_status()
        s["throttled"] = None
        lines = render(1, s, NOW)
        power = next(x for x in lines if strip(x).startswith("POWER"))
        self.assertIn("error", power)
        self.assertIn("\x1b[31m", power)

    def test_transient_states(self):
        s = sample_status()
        s["wifi"] = {"state": "connecting", "wpa_state": "SCANNING", "ssid": None,
                     "signal": None, "ip": None}
        s["tailscale"] = {"state": "checking", "ip": None, "dns": None}
        s["internet"] = None
        txt = "\n".join(strip(x) for x in render(0, s, NOW))
        for want in ("● Wi-Fi connecting", "● Tailscale checking…", "● Internet checking…"):
            self.assertIn(want, txt)
        s["wifi"] = {"state": "no_ip", "wpa_state": "COMPLETED", "ssid": "HomeNet",
                     "signal": -60, "ip": None}
        txt = "\n".join(strip(x) for x in render(0, s, NOW))
        self.assertIn("● HomeNet", txt)
        self.assertIn("no IP yet", txt)

    def test_menu_footer_shows_cancel(self):
        footer = strip(render(0, sample_status(), NOW, menu=0)[11])
        self.assertTrue(footer.endswith("#5 cancel"))
        self.assertNotIn("#6 power", footer)
        self.assertNotIn("page", footer)

    def test_menu_cursor(self):
        txt = [strip(x) for x in render(0, sample_status(), NOW, menu=1)]
        self.assertTrue(any("> Shutdown" in x for x in txt))
        self.assertFalse(any("> Cancel" in x for x in txt))


class ControllerTests(unittest.TestCase):
    def test_initial_state(self):
        c = Controller(now=0)
        self.assertEqual((c.page, c.menu, c.screen_on, c.halting), (0, None, True, False))

    def test_arrows_toggle_page(self):
        c = Controller(now=0)
        self.assertEqual(c.handle_key("right", 1), ["redraw"])
        self.assertEqual(c.page, 1)
        c.handle_key("left", 2)
        self.assertEqual(c.page, 0)
        c.handle_key("down", 3)
        self.assertEqual(c.page, 1)

    def test_other_keys_ignored(self):
        c = Controller(now=0)
        self.assertEqual(c.handle_key("enter", 1), [])
        self.assertEqual(c.handle_key("esc", 1), [])

    def test_menu_opens_on_cancel_and_moves(self):
        c = Controller(now=0)
        self.assertEqual(c.handle_key("tab", 1), ["redraw"])
        self.assertEqual(c.menu, 0)
        c.handle_key("up", 2)
        self.assertEqual(c.menu, 0)
        c.handle_key("down", 3)
        c.handle_key("down", 4)
        c.handle_key("down", 5)
        self.assertEqual(c.menu, 2)

    def test_menu_cancel_and_esc(self):
        c = Controller(now=0)
        c.handle_key("right", 0)
        c.handle_key("tab", 1)
        self.assertEqual(c.handle_key("enter", 2), ["redraw"])
        self.assertIsNone(c.menu)
        self.assertEqual(c.page, 1)
        c.handle_key("tab", 3)
        c.handle_key("esc", 4)
        self.assertIsNone(c.menu)

    def test_menu_shutdown_and_reboot(self):
        c = Controller(now=0)
        c.handle_key("tab", 1)
        c.handle_key("down", 2)
        self.assertEqual(c.handle_key("enter", 3), ["redraw", "poweroff"])
        self.assertEqual(c.message, SHUTDOWN_MSG)
        self.assertTrue(c.halting)
        self.assertEqual(c.handle_key("right", 4), [])
        self.assertEqual(c.tick(100), [])
        c = Controller(now=0)
        c.handle_key("tab", 1)
        c.handle_key("down", 2)
        c.handle_key("down", 3)
        self.assertEqual(c.handle_key("enter", 4), ["redraw", "reboot"])
        self.assertEqual(c.message, REBOOT_MSG)

    def test_menu_timeout(self):
        c = Controller(now=0)
        c.handle_key("tab", 1)
        c.handle_key("down", 5)
        self.assertEqual(c.tick(14.9), [])
        self.assertEqual(c.tick(15), ["redraw"])
        self.assertIsNone(c.menu)

    def test_idle_timeout(self):
        c = Controller(now=0)
        c.handle_key("right", 10)
        self.assertEqual(c.tick(39.9), [])
        self.assertEqual(c.tick(40), ["backlight_off"])
        self.assertFalse(c.screen_on)
        self.assertEqual(c.tick(100), [])

    def test_wake_key_only_wakes(self):
        c = Controller(now=0)
        c.handle_key("right", 1)
        c.tick(31)
        self.assertEqual(c.handle_key("tab", 50), ["backlight_on", "refresh", "redraw"])
        self.assertEqual((c.screen_on, c.page, c.menu), (True, 0, None))
        self.assertEqual(c.tick(79.9), [])
        self.assertEqual(c.tick(80), ["backlight_off"])


class CollectorTests(unittest.TestCase):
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
        files.update(over.get("files", {}))
        cmds.update(over.get("cmds", {}))

        def run(cmd):
            out = cmds[cmd[0]]
            if isinstance(out, Exception):
                raise out
            return out

        def read(p):
            v = files[p]
            if isinstance(v, Exception):
                raise v
            return v

        st = os.statvfs_result((4096, 4096, 15466496, 12058624, 12058624, 0, 0, 0, 0, 255))
        return dict(run=run, read=read, statvfs=lambda p: st, hostname=lambda: "rpz")

    def test_collect_fast_healthy(self):
        s = collect_fast(**self.fake_env())
        self.assertEqual(s["wifi"], {"state": "connected", "wpa_state": "COMPLETED",
                                     "ssid": "HomeNet", "signal": -48, "ip": "192.168.1.20"})
        self.assertEqual((s["ssh"], s["temp_c"], s["cpu_mhz"], s["throttled"]),
                         (True, 48.3, 1000, 0))
        self.assertEqual(s["mem"], (94, 462))
        self.assertEqual(s["disk"][2], 22)
        self.assertEqual(s["hostname"], "rpz")

    def test_collect_fast_isolates_failures(self):
        env = self.fake_env(cmds={"vcgencmd": FileNotFoundError("vcgencmd"), "ss": ""},
                            files={"/proc/net/wireless": "Inter-|\n"})
        s = collect_fast(**env)
        self.assertIsNone(s["throttled"])
        self.assertFalse(s["ssh"])
        self.assertIsNone(s["wifi"]["signal"])
        self.assertEqual(s["temp_c"], 48.3)

    def test_collect_fast_garbage_throttled(self):
        env = self.fake_env(cmds={"vcgencmd": "VCHI initialization failed\n"})
        self.assertIsNone(collect_fast(**env)["throttled"])

    def test_collect_slow(self):
        ok = ('{"BackendState":"Running","Self":{"TailscaleIPs":["100.64.0.1"],'
              '"DNSName":"rpz.example.ts.net."}}')

        class Sock:
            def close(self):
                pass

        s = collect_slow(run=lambda c: ok, connect=lambda addr, timeout: Sock())
        self.assertEqual(s, {"tailscale": {"state": "Running", "ip": "100.64.0.1",
                                           "dns": "rpz.example.ts.net"},
                             "internet": True})

    def test_collect_slow_failures(self):
        def boom(*a, **k):
            raise OSError("down")

        def hang(c):
            raise subprocess.TimeoutExpired(c, 2)

        s = collect_slow(run=hang, connect=boom)
        self.assertEqual(s["tailscale"]["state"], "not responding")
        self.assertFalse(s["internet"])
        self.assertEqual(collect_slow(run=lambda c: "junk", connect=boom)["tailscale"]["state"],
                         "error")

    def test_slow_checker_poke(self):
        calls = []

        def collect():
            calls.append(1)
            return {"tailscale": {"state": "Running", "ip": None, "dns": None}, "internet": True}

        ch = SlowChecker(collect=collect, interval=3600)
        self.assertEqual(ch.latest()["tailscale"]["state"], "checking")
        ch.start()
        deadline = time.time() + 2
        while not calls and time.time() < deadline:
            time.sleep(0.01)
        ch.poke()
        while len(calls) < 2 and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(calls), 2)
        self.assertTrue(ch.latest()["internet"])


class MainTests(unittest.TestCase):
    def test_decode_keys(self):
        self.assertEqual(decode_keys(b"\x1b[A\x1b[B\x1b[C\x1b[D"), ["up", "down", "right", "left"])
        self.assertEqual(decode_keys(b"\x1bOA"), ["up"])
        self.assertEqual(decode_keys(b"\r\n\t"), ["enter", "enter", "tab"])
        self.assertEqual(decode_keys(b"\x1b"), ["esc"])
        self.assertEqual(decode_keys(b"\x1b\t"), ["esc", "tab"])
        self.assertEqual(decode_keys(b"xyz\x1b[5~"), [])

    def test_process_keys_drops_burst_after_wake(self):
        c = Controller(now=0)
        c.tick(30)
        acts = process_keys(c, ["right", "right", "right"], 31)
        self.assertEqual(acts, ["backlight_on", "refresh", "redraw"])
        self.assertEqual(c.page, 0)

    def test_process_keys_normal_batch(self):
        c = Controller(now=0)
        self.assertEqual(process_keys(c, ["right", "right", "right"], 1), ["redraw"])
        self.assertEqual(c.page, 1)

    def test_set_backlight(self):
        with tempfile.NamedTemporaryFile("r+") as f:
            set_backlight(False, f.name)
            with open(f.name) as g:
                self.assertEqual(g.read(), "4")
            set_backlight(True, f.name)
            with open(f.name) as g:
                self.assertEqual(g.read(), "0")
        set_backlight(True, "/nonexistent/bl_power")


class ReviewFixTests(unittest.TestCase):
    def test_power_failed_recovers(self):
        c = Controller(now=0)
        c.handle_key("tab", 1)
        c.handle_key("down", 2)
        c.handle_key("enter", 3)
        self.assertEqual(c.power_failed(4), ["redraw"])
        self.assertFalse(c.halting)
        self.assertEqual(c.message, POWER_FAILED_MSG)
        self.assertEqual(c.tick(8.9), [])
        self.assertEqual(c.tick(9), ["redraw"])
        self.assertIsNone(c.message)
        self.assertEqual(c.handle_key("right", 10), ["redraw"])

    def test_run_power(self):
        calls = []

        def runner(cmd, **kw):
            calls.append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 1)

        self.assertFalse(run_power("poweroff", runner=runner))
        self.assertEqual(calls[0][0], ["systemctl", "poweroff"])
        self.assertEqual(calls[0][1].get("stdout"), subprocess.DEVNULL)
        self.assertEqual(calls[0][1].get("stderr"), subprocess.DEVNULL)
        self.assertTrue(run_power("reboot",
                                  runner=lambda c, **k: subprocess.CompletedProcess(c, 0)))

        def boom(cmd, **kw):
            raise FileNotFoundError("systemctl")

        self.assertFalse(run_power("reboot", runner=boom))

    def test_resume_discards_stale_slow_results(self):
        import threading
        gate = threading.Event()
        calls = []

        def collect():
            calls.append(1)
            if len(calls) > 1:
                gate.wait(2)
            return {"tailscale": {"state": "Running", "ip": None, "dns": None}, "internet": True}

        ch = SlowChecker(collect=collect, interval=3600)
        ch.start()
        deadline = time.time() + 2
        while ch.latest()["internet"] is None and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(ch.latest()["internet"])
        ch.pause()
        ch.resume()
        self.assertIsNone(ch.latest()["internet"])
        self.assertEqual(ch.latest()["tailscale"]["state"], "checking")
        gate.set()


class FontTests(unittest.TestCase):
    def test_ensure_font_reapplies_when_size_wrong(self):
        calls = []
        self.assertTrue(ensure_font((40, 20), lambda: calls.append(1)))
        self.assertEqual(calls, [1])

    def test_ensure_font_noop_when_size_right(self):
        calls = []
        self.assertFalse(ensure_font((WIDTH, HEIGHT), lambda: calls.append(1)))
        self.assertEqual(calls, [])

    def test_ensure_font_survives_apply_failure(self):
        def boom():
            raise subprocess.CalledProcessError(1, "setfont")
        self.assertFalse(ensure_font((40, 20), boom))

    def test_set_tty_font_command(self):
        calls = []
        set_tty_font(run=lambda cmd: calls.append(cmd) or "")
        self.assertEqual(calls, [["setfont", "-C", "/dev/tty1", PANEL_FONT]])


class ExitTests(unittest.TestCase):
    def test_restore_tty_font_command(self):
        calls = []
        restore_tty_font(run=lambda cmd: calls.append(cmd) or "")
        self.assertEqual(calls, [["setfont", "-C", "/dev/tty1", SHELL_FONT]])

    def test_restore_tty_font_survives_failure(self):
        def boom(cmd):
            raise FileNotFoundError("setfont")
        restore_tty_font(run=boom)          # must not raise

    def test_exit_screen_while_halting_reprints_message(self):
        out = exit_screen(SHUTDOWN_MSG)
        self.assertTrue(out.startswith("\x1b[?7h\x1b[?25h\x1b[0m\x1b[2J\x1b[H"))
        self.assertIn("Shutting down…\r\nunplug when the green\r\nLED stops blinking", out)

    def test_exit_screen_normal_clears(self):
        self.assertEqual(exit_screen(None), "\x1b[?7h\x1b[?25h\x1b[0m\x1b[2J\x1b[H")


if __name__ == "__main__":
    unittest.main()
