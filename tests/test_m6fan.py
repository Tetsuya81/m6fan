import ctypes
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from m6fan import config, macio
from m6fan.control import Controller, pick_control_temp
from m6fan.daemon import Daemon
from m6fan.hardware import FakeHardware
from m6fan.logjsonl import JsonlLog, read_records
from m6fan.report import summarize
from m6fan.tui import ask, render_lines


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def cfg(**kw):
    c = config.load(None)
    c.update(kw)
    return c


class TestMacio(unittest.TestCase):
    def test_struct_size(self):
        self.assertEqual(ctypes.sizeof(macio.SMCParam), 80)
        self.assertEqual(macio.SMCParam.keyInfo.offset, 28)
        self.assertEqual(macio.SMCParam.bytes.offset, 48)

    def test_fourcc(self):
        self.assertEqual(macio.from_fourcc(macio.fourcc("F0Ac")), "F0Ac")
        self.assertEqual(macio.fourcc("#KEY"), 0x234B4559)

    def test_codec(self):
        b = macio.encode("flt ", 4, 2500.0)
        self.assertEqual(macio.decode("flt ", b), 2500.0)
        self.assertEqual(macio.decode("ui8 ", macio.encode("ui8 ", 1, 1)), 1)
        self.assertEqual(macio.decode("ui32", b"\x00\x00\x01\x00"), 256)
        self.assertEqual(macio.decode("sp78", b"\x28\x80"), 40.5)


class TestConfig(unittest.TestCase):
    def test_defaults_valid(self):
        config.validate(config.load(None))

    def test_rejects_bad_curve(self):
        c = config.load(None)
        c["curve"] = [[60, "min"], [80, 3000]]
        with self.assertRaises(config.ConfigError):
            config.validate(c)
        c["curve"] = [[70, "min"], [60, "max"]]
        with self.assertRaises(config.ConfigError):
            config.validate(c)

    def test_unknown_key(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"nope": 1}, f)
        with self.assertRaises(config.ConfigError):
            config.load(f.name)


class TestController(unittest.TestCase):
    LO, HI = 1000.0, 4900.0

    def test_cool_leaves_macos_in_charge(self):
        c = Controller(cfg())
        d = c.step(0, 50.0, self.LO, self.HI)
        self.assertEqual(d.action, "auto")
        self.assertFalse(d.engaged)

    def test_engage_and_interpolate(self):
        c = Controller(cfg())
        d = c.step(0, 74.0, self.LO, self.HI)
        self.assertEqual(d.action, "set")
        self.assertAlmostEqual(d.rpm, 2700.0)
        self.assertEqual(c.pop_events()[0]["type"], "engage")

    def test_hysteresis_and_ramp_down(self):
        c = Controller(cfg())
        c.step(0, 80.0, self.LO, self.HI)
        first = c.last_rpm
        d = c.step(2, 79.0, self.LO, self.HI)       # within hysteresis: hold
        self.assertEqual(d.rpm, first)
        d = c.step(4, 72.0, self.LO, self.HI)       # falling: limited by ramp
        self.assertAlmostEqual(d.rpm, first - 60 * 2)

    def test_release_after_cool_period(self):
        c = Controller(cfg())
        c.step(0, 75.0, self.LO, self.HI)
        t = 0
        for _ in range(200):
            t += 2
            d = c.step(t, 50.0, self.LO, self.HI)
            if d.action == "auto":
                break
        self.assertEqual(d.reason, "release")
        self.assertGreaterEqual(t, 90)

    def test_emergency_overrides_auto(self):
        c = Controller(cfg())
        c.set_mode("auto", 0)
        d = c.step(1, 96.0, self.LO, self.HI)
        self.assertEqual((d.action, d.rpm), ("set", self.HI))

    def test_missing_sensor_gives_back(self):
        c = Controller(cfg())
        c.step(0, 80.0, self.LO, self.HI)
        d = c.step(2, None, self.LO, self.HI)
        self.assertEqual(d.action, "auto")

    def test_manual_expires(self):
        c = Controller(cfg())
        c.set_mode("manual", 0, rpm=9000, minutes=1)
        d = c.step(1, 50.0, self.LO, self.HI)
        self.assertEqual(d.rpm, self.HI)                # clamped
        d = c.step(61, 50.0, self.LO, self.HI)
        self.assertEqual(c.mode, "curve")


class TestConfigFile(unittest.TestCase):
    def write(self, data):
        p = os.path.join(tempfile.mkdtemp(), "config.json")
        with open(p, "w") as f:
            json.dump(data, f)
        return p

    def test_default_path_follows_xdg(self):
        with mock.patch.dict(os.environ, {"HOME": "/h", "XDG_CONFIG_HOME": "/x"}):
            self.assertEqual(config.default_path(), "/x/m6fan/config.json")
            for ignored in ("", "relative"):
                os.environ["XDG_CONFIG_HOME"] = ignored
                self.assertEqual(config.default_path(), "/h/.config/m6fan/config.json")
            del os.environ["XDG_CONFIG_HOME"]
            self.assertEqual(config.default_path(), "/h/.config/m6fan/config.json")

    def test_missing_file(self):
        self.assertEqual(config.load("/nonexistent/c.json", missing_ok=True), config.DEFAULTS)
        with self.assertRaises(FileNotFoundError):
            config.load("/nonexistent/c.json")

    def test_user_file_cannot_move_root_owned_paths(self):
        for k in config.SYSTEM_KEYS:
            with self.assertRaises(config.ConfigError):
                config.load(self.write({k: "/etc/x"}))

    def test_reload_applies_file_and_keeps_system_paths(self):
        tmp = tempfile.mkdtemp()
        p = self.write({"hysteresis_c": 5.0})
        d = Daemon(cfg(log_dir=tmp, socket_path="/custom.sock"), FakeHardware(), None, config_path=p)
        d._reload()
        self.assertEqual(d.ctrl.cfg["hysteresis_c"], 5.0)
        self.assertEqual((d.cfg["log_dir"], d.cfg["socket_path"]), (tmp, "/custom.sock"))


class TestDaemon(unittest.TestCase):
    def make(self, **kw):
        clock = Clock()
        tmp = tempfile.mkdtemp()
        hw = FakeHardware(clock=clock, fail_writes=kw.pop("fail_writes", False))
        c = cfg(log_dir=tmp, **kw)
        log = JsonlLog(tmp, clock=clock)
        return Daemon(c, hw, log, clock=clock), hw, clock, tmp

    def run_ticks(self, d, clock, n, gpu=None):
        for _ in range(n):
            if gpu is not None:
                d.hw.gpu = gpu
            clock.t += 2
            d.tick()

    def test_hot_gpu_raises_fan_and_logs(self):
        d, hw, clock, tmp = self.make()
        self.run_ticks(d, clock, 30, gpu=80.0)
        self.assertTrue(hw.fan.manual)
        self.assertGreater(hw.fan.target, 2500)
        recs = list(read_records(tmp))
        samples = [r for r in recs if r["kind"] == "sample"]
        self.assertGreaterEqual(len(samples), 5)
        s = samples[-1]
        for k in ("v", "ts", "mode", "engaged", "gpu_c", "gpu_c_max", "fans", "cmd_rpm", "thermal"):
            self.assertIn(k, s)
        self.assertIn("engage", [r.get("type") for r in recs if r["kind"] == "event"])
        # writes are rare: not one per tick
        self.assertLess(len(hw.writes), 10)

    def test_cool_gpu_hands_back(self):
        d, hw, clock, tmp = self.make()
        self.run_ticks(d, clock, 5, gpu=80.0)
        self.run_ticks(d, clock, 80, gpu=45.0)
        self.assertFalse(hw.fan.manual)
        self.assertEqual(hw.writes[-1][0], "auto")

    def test_hotter_side_wins(self):
        both = ["gpu", "cpu"]
        self.assertEqual(pick_control_temp({"gpu": 60.0, "cpu": 80.0}, both), (80.0, "cpu"))
        self.assertEqual(pick_control_temp({"gpu": 81.0, "cpu": 80.0}, both), (81.0, "gpu"))
        self.assertEqual(pick_control_temp({"gpu": 81.0, "cpu": None}, both), (None, None))
        self.assertEqual(pick_control_temp({"gpu": 61.0, "cpu": None}, ["gpu"]), (61.0, "gpu"))

    def test_hot_cpu_raises_fan_while_gpu_is_cool(self):
        d, hw, clock, tmp = self.make()
        hw.cpu = 80.0
        self.run_ticks(d, clock, 20, gpu=45.0)
        self.assertTrue(hw.fan.manual)
        self.assertGreater(hw.fan.target, 3200)
        s = [r for r in read_records(tmp) if r["kind"] == "sample"][-1]
        self.assertEqual((s["control_source"], s["control_c"]), ("cpu", 80.0))
        self.assertGreater(summarize(list(read_records(tmp)))["minutes_engaged_by_source"]["cpu"], 0)
        hw.cpu = 40.0
        self.run_ticks(d, clock, 100, gpu=45.0)
        self.assertFalse(hw.fan.manual)

    def test_cpu_rise_lifts_fan_already_held_for_gpu(self):
        d, hw, clock, tmp = self.make()
        hw.cpu = 50.0
        self.run_ticks(d, clock, 5, gpu=62.0)
        self.assertLess(hw.fan.target, 1500)
        hw.cpu = 96.0
        self.run_ticks(d, clock, 1, gpu=62.0)
        self.assertEqual(hw.fan.target, 4900.0)
        self.assertIn("over_temp", [r.get("type") for r in read_records(tmp)])

    def test_missing_cpu_sensor_hands_back(self):
        d, hw, clock, tmp = self.make()
        self.run_ticks(d, clock, 5, gpu=80.0)
        self.assertTrue(hw.fan.manual)
        d.cfg["cpu_sensors"] = ["smc:none*"]
        self.run_ticks(d, clock, 1, gpu=80.0)
        self.assertFalse(hw.fan.manual)
        ev = [r for r in read_records(tmp) if r.get("type") == "sensor_missing"]
        self.assertEqual([e["source"] for e in ev], ["cpu"])

    def test_monitor_only_never_writes(self):
        d, hw, clock, tmp = self.make(monitor_only=True)
        self.run_ticks(d, clock, 20, gpu=90.0)
        self.assertEqual(hw.writes, [])

    def test_write_errors_disable_writes(self):
        d, hw, clock, tmp = self.make(fail_writes=True)
        self.run_ticks(d, clock, 10, gpu=85.0)
        self.assertFalse(d.writes_enabled)
        types = [r.get("type") for r in read_records(tmp)]
        self.assertIn("writes_disabled", types)

    def test_fan_not_following_detected(self):
        d, hw, clock, tmp = self.make()
        orig = hw._sim
        def stuck():
            orig()
            hw.fan.rpm = 1000.0
        hw._sim = stuck
        self.run_ticks(d, clock, 20, gpu=82.0)
        types = [r.get("type") for r in read_records(tmp)]
        self.assertIn("fan_not_following", types)
        rep = summarize(list(read_records(tmp)))
        self.assertTrue(any("write-test" in h for h in rep["hints"]))

    def test_socket_and_tui_render(self):
        d, hw, clock, tmp = self.make(socket_path=os.path.join(tempfile.mkdtemp(), "s.sock"),
                                      control_interval_s=0.5, log_interval_s=1.0)
        d.clock = time.time
        d.ctrl.last_time = None
        th = threading.Thread(target=d.run, daemon=True)
        import signal as _s
        orig = _s.signal
        _s.signal = lambda *a: None       # signals only work on the main thread
        try:
            th.start()
            path = d.cfg["socket_path"]
            for _ in range(50):
                if os.path.exists(path) and d.snapshot:
                    break
                time.sleep(0.05)
            r = ask(path, {"cmd": "set_mode", "mode": "max"})
            self.assertTrue(r["ok"])
            time.sleep(0.6)
            st = ask(path, {"cmd": "status", "history": True})["status"]
            self.assertEqual(st["mode"], "max")
            lines = render_lines(st, 80)
            self.assertTrue(any("fan 0" in l for l in lines))
            self.assertTrue(all(len(l) <= 80 for l in lines))
        finally:
            d.stop = True
            th.join(3)
            _s.signal = orig
        self.assertFalse(hw.fan.manual)     # released on stop


if __name__ == "__main__":
    unittest.main()
