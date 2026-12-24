"""The m6fan daemon: read the GPU temperature, raise the fan before macOS
starts limiting the GPU, hand the fan back to macOS when cool, and keep a
light JSONL log for people and AIs to review.

Runs as root under launchd. Talks to the TUI over a Unix socket.
"""
from __future__ import annotations

import collections
import grp
import json
import os
import selectors
import signal
import socket
import time

from . import config as config_mod
from .control import Controller
from .logjsonl import JsonlLog
from .macio import SMCError, match_any


class Daemon:
    def __init__(self, cfg, hw, log: JsonlLog | None, clock=time.time, config_path=None):
        self.cfg = cfg
        self.hw = hw
        self.log = log
        self.clock = clock
        self.config_path = config_path
        self.ctrl = Controller(cfg)
        if cfg["start_mode"] != "curve":
            self.ctrl.set_mode(cfg["start_mode"], clock())
            self.ctrl.pop_events()
        self.writes_enabled = not cfg["monitor_only"]
        self.holding = False
        self.last_written: dict[int, float] = {}
        self.write_failures = 0
        self._lost_reported_t = -1e18
        self.lag_since: dict[int, float] = {}
        self.lag_reported: set[int] = set()
        self.sensor_missing = False
        self.over_temp = False
        self.thermal = None
        self.history = collections.deque(maxlen=600)
        self.recent_events = collections.deque(maxlen=20)
        self.counters = collections.Counter()
        self.window = []
        self.window_start = clock()
        self.snapshot = {}
        self.stop = False
        self.reload = False

    # ------------------------------------------------------------ log --
    def event(self, type_, **f):
        rec = {"type": type_, **f}
        self.counters[type_] += 1
        if self.log:
            rec = self.log.write("event", **rec)
        else:
            rec = {"t": round(self.clock(), 1), "kind": "event", **rec}
        self.recent_events.append(rec)

    # ----------------------------------------------------------- tick --
    def tick(self):
        t_start = time.perf_counter()
        now = self.clock()
        gpu, gpu_name, cpu = None, None, None
        try:   # one read for both sets of sensors
            temps = self.hw.temps(list(self.cfg["gpu_sensors"]) + list(self.cfg["cpu_sensors"]))
            g = {k: v for k, v in temps.items() if match_any(k, self.cfg["gpu_sensors"])}
            c = [v for k, v in temps.items() if match_any(k, self.cfg["cpu_sensors"])]
            if g:
                gpu_name = max(g, key=g.get)
                gpu = g[gpu_name]
            cpu = max(c) if c else None
        except Exception as e:  # sensor read failed: treat as missing
            self.event("sensor_error", error=str(e))
        fans = self.hw.fans()
        lo = min(f.min for f in fans) if fans else 0
        hi = max(f.max for f in fans) if fans else 0

        if gpu is None and not self.sensor_missing:
            self.event("sensor_missing", patterns=self.cfg["gpu_sensors"])
        elif gpu is not None and self.sensor_missing:
            self.event("sensor_back", sensor=gpu_name)
        self.sensor_missing = gpu is None

        hot = gpu is not None and gpu >= float(self.cfg["emergency_c"])
        if hot and not self.over_temp:
            self.event("over_temp", gpu_c=gpu, sensor=gpu_name)
        self.over_temp = hot

        d = self.ctrl.step(now, gpu, lo, hi)
        for ev in self.ctrl.pop_events():
            self.event(ev.pop("type"), **ev, gpu_c=gpu)
        self._apply(d, fans, now)
        self._check_follow(fans, now)

        thermal = self._thermal()
        if thermal != self.thermal:
            if self.thermal is not None or thermal not in (None, "nominal"):
                self.event("thermal_state", state=thermal, previous=self.thermal, gpu_c=gpu)
            self.thermal = thermal

        loop_ms = (time.perf_counter() - t_start) * 1000
        sample = {"t": now, "gpu": gpu, "cpu": cpu, "fans": [f.as_dict() for f in fans],
                  "decision": d, "loop_ms": loop_ms}
        self.window.append(sample)
        self.history.append({"t": round(now, 1), "gpu": gpu,
                             "rpm": round(fans[0].rpm) if fans else None})
        self.snapshot = {
            "t": round(now, 1), "mode": self.ctrl.mode, "mode_until": self.ctrl.mode_until,
            "engaged": d.engaged, "action": d.action, "reason": d.reason,
            "cmd_rpm": None if d.rpm is None else round(d.rpm),
            "gpu_c": gpu, "gpu_sensor": gpu_name, "cpu_c": cpu,
            "fans": [f.as_dict() for f in fans], "thermal": thermal,
            "writes_enabled": self.writes_enabled,
            "curve": self.cfg["curve"], "emergency_c": self.cfg["emergency_c"],
        }
        if now - self.window_start >= float(self.cfg["log_interval_s"]):
            self._flush_window(now)

    def _thermal(self):
        try:
            return self.hw.thermal_state()
        except Exception:
            return None

    def _apply(self, d, fans, now):
        if not self.writes_enabled:
            return
        try:
            if d.action == "auto":
                if self.holding or any(f.manual for f in fans):
                    for f in fans:
                        self.hw.set_auto(f.id)
                    self.holding = False
                    self.last_written.clear()
            else:
                for f in fans:
                    rpm = max(f.min, min(f.max, d.rpm))
                    prev = self.last_written.get(f.id)
                    lost = self.holding and not f.manual
                    if lost and now - self._lost_reported_t >= 60:
                        self.event("manual_lost", fan=f.id, rpm=round(f.rpm),
                                   note="macOS took the fan back; set again")
                        self._lost_reported_t = now
                    if (prev is None or lost or abs(rpm - prev) >= float(self.cfg["min_change_rpm"])
                            or (rpm in (f.min, f.max) and rpm != prev)):
                        self.hw.set_rpm(f.id, rpm)
                        self.last_written[f.id] = rpm
                self.holding = True
            self.write_failures = 0
        except SMCError as e:
            self.write_failures += 1
            self.event("write_error", error=str(e), action=d.action, rpm=d.rpm)
            if self.write_failures >= 3:
                self.writes_enabled = False
                self.event("writes_disabled", reason="3 write errors in a row; monitoring only")
                try:
                    for f in fans:
                        self.hw.set_auto(f.id)
                except SMCError:
                    pass

    def _check_follow(self, fans, now):
        if not self.holding:
            self.lag_since.clear()
            self.lag_reported.clear()
            return
        tol = float(self.cfg["fan_follow_tolerance_rpm"])
        for f in fans:
            want = self.last_written.get(f.id)
            if want is None:
                continue
            if abs(f.rpm - want) > tol:
                self.lag_since.setdefault(f.id, now)
                if (now - self.lag_since[f.id] >= float(self.cfg["fan_follow_grace_s"])
                        and f.id not in self.lag_reported):
                    self.event("fan_not_following", fan=f.id, rpm=round(f.rpm),
                               target=round(want), for_s=round(now - self.lag_since[f.id]))
                    self.lag_reported.add(f.id)
            else:
                self.lag_since.pop(f.id, None)
                self.lag_reported.discard(f.id)

    def _flush_window(self, now):
        w, self.window, self.window_start = self.window, [], now
        if not w or not self.log:
            return
        gpus = [s["gpu"] for s in w if s["gpu"] is not None]
        cpus = [s["cpu"] for s in w if s["cpu"] is not None]
        last = w[-1]
        d = last["decision"]
        util = None
        if self.cfg["log_gpu_util"]:
            try:
                util = self.hw.gpu_util()
            except Exception:
                util = None
        self.log.write(
            "sample", mode=self.ctrl.mode, engaged=d.engaged, reason=d.reason,
            gpu_c=last["gpu"], gpu_c_max=max(gpus) if gpus else None,
            gpu_c_avg=round(sum(gpus) / len(gpus), 2) if gpus else None,
            gpu_sensor=self.snapshot.get("gpu_sensor"),
            cpu_c_max=max(cpus) if cpus else None,
            fans=last["fans"], cmd_rpm=None if d.rpm is None else round(d.rpm),
            thermal=self.thermal, gpu_util=util, writes=self.writes_enabled,
            n=len(w), loop_ms=round(max(s["loop_ms"] for s in w), 2))

    # ------------------------------------------------------- commands --
    def handle(self, req: dict) -> dict:
        cmd = req.get("cmd")
        if cmd == "status":
            out = dict(self.snapshot)
            out["recent_events"] = list(self.recent_events)[-8:]
            if req.get("history"):
                out["history"] = list(self.history)
            return {"ok": True, "status": out}
        if cmd == "set_mode":
            try:
                self.ctrl.set_mode(req["mode"], self.clock(), req.get("rpm"), req.get("minutes"))
            except (KeyError, ValueError) as e:
                return {"ok": False, "error": str(e)}
            for ev in self.ctrl.pop_events():
                self.event(ev.pop("type"), **ev, by="tui")
            return {"ok": True}
        return {"ok": False, "error": f"unknown cmd {cmd!r}"}

    # ------------------------------------------------------------ run --
    def _serve_socket(self):
        path = self.cfg["socket_path"]
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(path)
        os.chmod(path, 0o660)
        if os.geteuid() == 0:
            try:
                os.chown(path, 0, grp.getgrnam(self.cfg["socket_group"]).gr_gid)
            except KeyError:
                pass
        s.listen(4)
        s.setblocking(False)
        return s

    def _answer(self, conn):
        conn.settimeout(0.5)
        try:
            buf = b""
            while b"\n" not in buf and len(buf) < 4096:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                buf += chunk
            try:
                resp = self.handle(json.loads(buf.decode() or "{}"))
            except ValueError:
                resp = {"ok": False, "error": "bad json"}
            conn.sendall((json.dumps(resp) + "\n").encode())
        except OSError:
            pass
        finally:
            conn.close()

    def release_all(self, why):
        try:
            for f in self.hw.fans():
                self.hw.set_auto(f.id)
        except Exception as e:
            self.event("write_error", error=str(e), action="release_all")
        self.holding = False
        self.last_written.clear()
        if why:
            self.event("released", reason=why)

    def run(self):
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "stop", True))
        signal.signal(signal.SIGINT, lambda *_: setattr(self, "stop", True))
        signal.signal(signal.SIGHUP, lambda *_: setattr(self, "reload", True))
        self.event("start", pid=os.getpid(), config=self.cfg)
        if self.writes_enabled:
            self.release_all("startup")       # clear anything left by a crash
        sock = self._serve_socket()
        sel = selectors.DefaultSelector()
        sel.register(sock, selectors.EVENT_READ)
        interval = float(self.cfg["control_interval_s"])
        next_tick = time.monotonic()
        try:
            while not self.stop:
                if self.reload:
                    self.reload = False
                    self._reload()
                now = time.monotonic()
                if now >= next_tick:
                    try:
                        self.tick()
                    except Exception as e:      # never die holding the fan
                        self.event("tick_error", error=repr(e))
                        if self.writes_enabled:
                            self.release_all("tick_error")
                    next_tick = max(next_tick + interval, time.monotonic())
                for _key, _ in sel.select(timeout=max(0.0, next_tick - time.monotonic())):
                    try:
                        conn, _ = sock.accept()
                    except OSError:
                        continue
                    self._answer(conn)
        finally:
            if self.writes_enabled:
                self.release_all(None)
            self.event("stop")
            sel.close()
            sock.close()
            try:
                os.unlink(self.cfg["socket_path"])
            except OSError:
                pass
            if self.log:
                self.log.close()

    def _reload(self):
        try:
            new = config_mod.load(self.config_path)
        except Exception as e:
            self.event("config_error", error=str(e))
            return
        self.cfg = new
        self.ctrl.cfg = new
        if hasattr(self.hw, "write_method"):
            self.hw.write_method = new["write_method"]
        self.event("config_reloaded", config=new)


def main(args):
    cfg = config_mod.load(args.config)
    if args.monitor_only:
        cfg["monitor_only"] = True
    if args.fake:
        from .hardware import FakeHardware
        hw = FakeHardware()
    else:
        from .hardware import MacHardware
        hw = MacHardware(cfg["write_method"])
    if args.log_dir:
        cfg["log_dir"] = args.log_dir
    if args.socket:
        cfg["socket_path"] = args.socket
    log = JsonlLog(cfg["log_dir"], cfg["log_keep_days"])
    Daemon(cfg, hw, log, config_path=args.config).run()
