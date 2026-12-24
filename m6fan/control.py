"""Fan decision logic. Pure: no I/O, so it can be tested anywhere.

The daemon passes in the hotter of the GPU and CPU temperatures. While that
is on the curve we hold the fan, and macOS cannot raise it itself; when it
is cool the fan goes back to macOS ("auto").
"""
from __future__ import annotations

from dataclasses import dataclass, field

MODES = ("curve", "auto", "manual", "max")


def pick_control_temp(temps: dict, wanted) -> tuple:
    """(temperature, source) that drives the fan: the hottest of `wanted`.

    If any wanted side cannot be read the answer is (None, None), which hands
    the fan to macOS: holding it could hide heat on the side we cannot see.
    """
    if not wanted or any(temps.get(s) is None for s in wanted):
        return None, None
    src = max(wanted, key=lambda s: temps[s])
    return temps[src], src


@dataclass
class Decision:
    action: str            # "auto" (macOS controls) or "set" (we hold rpm)
    rpm: float | None
    reason: str
    engaged: bool


@dataclass
class Controller:
    cfg: dict
    mode: str = "curve"
    manual_rpm: float = 0.0
    mode_until: float | None = None
    engaged: bool = False
    last_rpm: float | None = None
    last_time: float | None = None
    below_since: float | None = None
    events: list = field(default_factory=list)

    # --- curve -------------------------------------------------------
    def _rpm_value(self, v, lo, hi):
        if v == "min":
            return lo
        if v == "max":
            return hi
        return float(v)

    def curve_rpm(self, temp, lo, hi):
        pts = [(float(t), self._rpm_value(r, lo, hi)) for t, r in self.cfg["curve"]]
        if temp < pts[0][0]:
            return None
        if temp >= pts[-1][0]:
            return hi
        for (t0, r0), (t1, r1) in zip(pts, pts[1:]):
            if t0 <= temp < t1:
                return r0 + (r1 - r0) * (temp - t0) / (t1 - t0)
        return hi

    # --- mode changes (from the TUI) -----------------------------------
    def set_mode(self, mode, now, rpm=None, minutes=None):
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r}")
        self.mode = mode
        if mode == "manual":
            if rpm is None:
                raise ValueError("manual mode needs rpm")
            self.manual_rpm = float(rpm)
        if mode in ("manual", "max"):
            mins = self.cfg["manual_timeout_min"] if minutes is None else minutes
            self.mode_until = now + 60.0 * float(mins)
        else:
            self.mode_until = None
        self.events.append({"type": "mode_change", "mode": mode,
                            "rpm": rpm, "until": self.mode_until})

    # --- one control step ---------------------------------------------
    def step(self, now, temp, lo, hi) -> Decision:
        dt = 0.0 if self.last_time is None else max(0.0, now - self.last_time)
        self.last_time = now
        clamp = lambda r: max(lo, min(hi, r))  # noqa: E731

        if self.mode_until is not None and now >= self.mode_until:
            self.events.append({"type": "mode_expired", "mode": self.mode})
            self.mode, self.mode_until = "curve", None

        if temp is None:
            return self._out(Decision("auto", None, "no_sensor", False))
        if temp >= float(self.cfg["emergency_c"]):
            return self._out(Decision("set", hi, "emergency", True))
        if self.mode == "auto":
            return self._out(Decision("auto", None, "mode_auto", False))
        if self.mode == "max":
            return self._out(Decision("set", hi, "mode_max", True))
        if self.mode == "manual":
            return self._out(Decision("set", clamp(self.manual_rpm), "mode_manual", True))

        # curve mode
        hyst = float(self.cfg["hysteresis_c"])
        up = self.curve_rpm(temp, lo, hi)
        if not self.engaged:
            if up is None:
                return self._out(Decision("auto", None, "below_curve", False))
            self.below_since = None
            return self._out(Decision("set", clamp(up), "engage", True))

        down = self.curve_rpm(temp + hyst, lo, hi)
        last = self.last_rpm if self.last_rpm is not None else lo
        if down is None:
            if self.below_since is None:
                self.below_since = now
            if now - self.below_since >= float(self.cfg["release_after_s"]):
                self.below_since = None
                return self._out(Decision("auto", None, "release", False))
            target, reason = lo, "cooling"
        else:
            self.below_since = None
            if up is not None and up > last:
                target, reason = up, "rising"
            elif down < last:
                target, reason = down, "falling"
            else:
                target, reason = last, "hold"
        if target < last:
            target = max(target, last - float(self.cfg["ramp_down_rpm_per_s"]) * dt)
        return self._out(Decision("set", clamp(target), reason, True))

    def _out(self, d: Decision) -> Decision:
        if d.engaged != self.engaged:
            self.events.append({"type": "engage" if d.engaged else "release", "reason": d.reason})
        self.engaged = d.engaged
        self.last_rpm = d.rpm if d.action == "set" else None
        return d

    def pop_events(self):
        ev, self.events = self.events, []
        return ev
