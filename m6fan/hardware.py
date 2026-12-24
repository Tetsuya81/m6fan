"""What the daemon and TUI need from the machine, behind one small interface.
MacHardware talks to the real SMC; FakeHardware is for tests and for trying
the TUI on any computer (`m6fan tui --fake`)."""
from __future__ import annotations

import math
import re
import subprocess
import time

from .macio import HIDTemps, SMC, SMCError, ThermalState, match_any


class Fan:
    __slots__ = ("id", "rpm", "target", "min", "max", "manual")

    def __init__(self, id, rpm, target, lo, hi, manual):
        self.id, self.rpm, self.target, self.min, self.max, self.manual = id, rpm, target, lo, hi, manual

    def as_dict(self):
        return {"id": self.id, "rpm": _r(self.rpm), "target": _r(self.target),
                "min": _r(self.min), "max": _r(self.max), "manual": self.manual}


def _r(v):
    return None if v is None else int(round(v))


class MacHardware:
    def __init__(self, write_method="md"):
        self.smc = SMC()
        self.write_method = write_method
        try:
            self.hid = HIDTemps()
        except Exception:
            self.hid = None
        try:
            self.thermal = ThermalState()
        except Exception:
            self.thermal = None
        self._tkeys = [k for k in self.smc.all_keys() if k.startswith("T")]
        self._tkeys = [k for k in self._tkeys if self._is_flt(k)]
        self.nfans = int(self.smc.read("FNum")) if self.smc.has("FNum") else 0
        self._fk = []
        for i in range(self.nfans):
            mk = f"F{i}Md" if self.smc.has(f"F{i}Md") else f"F{i}md"
            self._fk.append({"Ac": f"F{i}Ac", "Tg": f"F{i}Tg", "Mn": f"F{i}Mn",
                             "Mx": f"F{i}Mx", "Md": mk})
        self._limits = {}

    def _is_flt(self, k):
        try:
            return self.smc.key_info(k)[0] == "flt "
        except SMCError:
            return False

    def temps(self, patterns=None) -> dict:
        """All temperatures, or only names matching the patterns."""
        out = {}
        hid_wanted = patterns is None or any(p.startswith("hid:") for p in patterns)
        if self.hid and hid_wanted:
            for k, v in self.hid.read().items():
                out["hid:" + k] = v
        for k in self._tkeys:
            name = "smc:" + k
            if patterns is not None and not match_any(name, patterns):
                continue
            try:
                v = self.smc.read(k)
            except SMCError:
                continue
            if 0.0 < v < 150.0:
                out[name] = round(v, 2)
        if patterns is not None:
            out = {k: v for k, v in out.items() if match_any(k, patterns)}
        return out

    def fans(self) -> list:
        res = []
        for i, k in enumerate(self._fk):
            if i not in self._limits:
                self._limits[i] = (self.smc.read(k["Mn"]), self.smc.read(k["Mx"]))
            lo, hi = self._limits[i]
            rpm = self.smc.read(k["Ac"])
            tg = self.smc.read(k["Tg"])
            md = self.smc.read(k["Md"])
            res.append(Fan(i, rpm, tg, lo, hi, md == 1))
        return res

    def set_rpm(self, fan_id, rpm):
        k = self._fk[fan_id]
        if self.write_method == "ftst" and self.smc.has("Ftst"):
            self.smc.write("Ftst", 1)
        if self.smc.read(k["Md"]) != 1:
            self.smc.write(k["Md"], 1)
        self.smc.write(k["Tg"], float(rpm))

    def set_auto(self, fan_id):
        self.smc.write(self._fk[fan_id]["Md"], 0)
        if self.write_method == "ftst" and self.smc.has("Ftst") and \
                all(self.smc.read(k["Md"]) == 0 for k in self._fk):
            self.smc.write("Ftst", 0)

    def thermal_state(self):
        return self.thermal.read() if self.thermal else None

    def gpu_util(self):
        try:
            out = subprocess.run(["/usr/sbin/ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"],
                                 capture_output=True, text=True, timeout=3).stdout
        except Exception:
            return None
        m = re.search(r'"Device Utilization %"=(\d+)', out)
        return int(m.group(1)) if m else None


class FakeHardware:
    """A pretend Mac mini: GPU load comes in waves, the fan cools it."""

    def __init__(self, clock=time.time, fail_writes=False):
        self.clock = clock
        self.t0 = clock()
        self.fail_writes = fail_writes
        self.fan = Fan(0, 1000.0, 1000.0, 1000.0, 4900.0, False)
        self.gpu = 45.0
        self.cpu = None        # None: follows the GPU, 6°C cooler
        self.writes = []
        self._last = clock()

    def _sim(self):
        now = self.clock()
        dt = max(0.0, now - self._last)
        self._last = now
        load = 0.5 + 0.5 * math.sin((now - self.t0) / 60.0)
        auto_rpm = 1000 + max(0.0, self.gpu - 70) * 120
        want = self.fan.target if self.fan.manual else auto_rpm
        self.fan.rpm += (want - self.fan.rpm) * min(1.0, dt / 3.0)
        if not self.fan.manual:
            self.fan.target = auto_rpm
        heat = 40 + 55 * load - (self.fan.rpm - 1000) / 3900 * 18
        self.gpu += (heat - self.gpu) * min(1.0, dt / 20.0)

    def temps(self, patterns=None):
        self._sim()
        out = {"hid:GPU MTR Temp Sensor1": round(self.gpu, 2),
               "hid:pACC MTR Temp Sensor0": round(self.gpu - 6 if self.cpu is None else self.cpu, 2)}
        if patterns is not None:
            out = {k: v for k, v in out.items() if match_any(k, patterns)}
        return out

    def fans(self):
        self._sim()
        f = self.fan
        return [Fan(f.id, f.rpm, f.target, f.min, f.max, f.manual)]

    def set_rpm(self, fan_id, rpm):
        if self.fail_writes:
            raise SMCError("fake write refused", 0xE00002C1)
        self.writes.append(("set", fan_id, rpm))
        self.fan.manual, self.fan.target = True, float(rpm)

    def set_auto(self, fan_id):
        self.writes.append(("auto", fan_id))
        self.fan.manual = False

    def thermal_state(self):
        return "nominal" if self.gpu < 88 else "serious"

    def gpu_util(self):
        return None
