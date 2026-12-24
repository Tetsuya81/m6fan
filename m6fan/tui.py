"""m6fan TUI: watch temperatures and fan speed, switch modes.

Keys: c curve (default)  a give fan to macOS  x max for 30 min
      m manual at the current speed, then + / - to change by 200 rpm
      q quit
Without the daemon it shows readings only.
"""
from __future__ import annotations

import curses
import json
import socket
import time

SPARK = " ▁▂▃▄▅▆▇█"


def ask(path, req, timeout=1.0):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(path)
        s.sendall((json.dumps(req) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf.decode())
    finally:
        s.close()


def sparkline(values, width, lo=None, hi=None):
    vals = [v for v in values if v is not None][-width:]
    if not vals:
        return ""
    lo = min(vals) if lo is None else lo
    hi = max(vals) if hi is None else hi
    span = max(1e-6, hi - lo)
    return "".join(SPARK[max(0, min(8, int(round((v - lo) / span * 8))))] for v in vals)


def bar(value, lo, hi, width):
    if value is None or hi <= lo:
        return " " * width
    n = int(round(max(0.0, min(1.0, (value - lo) / (hi - lo))) * width))
    return "█" * n + "·" * (width - n)


def fmt_c(v):
    return "  --  " if v is None else f"{v:5.1f}°C"


def render_lines(st: dict, width: int = 78, connected: bool = True, msg: str = "") -> list[str]:
    w = max(40, width)
    L = []
    head = "m6fan  " + ("daemon connected" if connected else "daemon not running: readings only")
    L.append(head[:w])
    if connected:
        mode = st.get("mode", "?")
        until = st.get("mode_until")
        left = f" ({max(0, int((until - time.time()) / 60))} min left)" if until else ""
        holder = "m6fan holds the fan" if st.get("engaged") else "macOS controls the fan"
        if not st.get("writes_enabled", True):
            holder = "monitoring only (no fan writes)"
        L.append(f"mode: {mode}{left}   {holder}   [{st.get('reason', '')}]"[:w])
    L.append("")
    L.append(f"GPU {fmt_c(st.get('gpu_c'))}   CPU {fmt_c(st.get('cpu_c'))}   "
             f"thermal: {st.get('thermal') or '--'}"[:w])
    for side in ("gpu", "cpu"):
        if st.get(f"{side}_sensor"):
            mark = "  <- drives the fan" if st.get("control_source") == side else ""
            L.append(f"  {side.upper()} sensor: {st[f'{side}_sensor']}{mark}"[:w])
    for f in st.get("fans", []):
        bw = max(10, w - 44)
        tgt = f.get("target")
        L.append(f"fan {f['id']} {f.get('rpm') or 0:5d} rpm |{bar(f.get('rpm'), f.get('min') or 0, f.get('max') or 1, bw)}| "
                 f"target {tgt if tgt is not None else '--'}  {'manual' if f.get('manual') else 'auto'}"[:w])
        L.append(f"      range {f.get('min')}-{f.get('max')} rpm"[:w])
    hist = st.get("history") or []
    if hist:
        sw = max(10, w - 14)
        L.append("")
        L.append(f"hotter  {sparkline([h.get('temp') for h in hist], sw)}"[:w])
        L.append(f"fan rpm {sparkline([h.get('rpm') for h in hist], sw)}"[:w])
        shown = hist[-sw:]
        span = (shown[-1].get("t", 0) - shown[0].get("t", 0)) / 60 if shown[0].get("t") else len(shown) * 2 / 60
        L.append(f"        last {span:.1f} min"[:w])
    curve = st.get("curve")
    if curve:
        L.append("")
        L.append(("curve: " + "  ".join(f"{t}°C→{r}" for t, r in curve) +
                  f"   emergency {st.get('emergency_c')}°C")[:w])
    ev = st.get("recent_events") or []
    if ev:
        L.append("")
        L.append("recent events:")
        for e in ev[-5:]:
            ts = e.get("ts", "")[11:19] or time.strftime("%H:%M:%S", time.localtime(e.get("t", 0)))
            extra = {k: v for k, v in e.items() if k not in ("v", "ts", "t", "kind", "type", "config")}
            L.append(f"  {ts} {e.get('type')} {json.dumps(extra, ensure_ascii=False)}"[:w])
    L.append("")
    if connected:
        L.append("c curve  a macOS  x max  m manual (+/-)  q quit"[:w])
    else:
        L.append("q quit"[:w])
    if msg:
        L.append(msg[:w])
    return L


class DirectReader:
    """Readings without the daemon (no root needed)."""

    def __init__(self, cfg, fake=False):
        if fake:
            from .hardware import FakeHardware
            self.hw = FakeHardware()
        else:
            from .hardware import MacHardware
            self.hw = MacHardware()
        self.cfg = cfg
        self.history = []

    def status(self):
        g = self.hw.temps(self.cfg["gpu_sensors"])
        c = self.hw.temps(self.cfg["cpu_sensors"])
        fans = [f.as_dict() for f in self.hw.fans()]
        gname = max(g, key=g.get) if g else None
        cname = max(c, key=c.get) if c else None
        st = {"gpu_c": g.get(gname) if gname else None, "gpu_sensor": gname,
              "cpu_c": c.get(cname) if cname else None, "cpu_sensor": cname, "fans": fans,
              "thermal": self.hw.thermal_state()}
        self.history.append({"gpu": st["gpu_c"],
                             "temp": max((v for v in (st["gpu_c"], st["cpu_c"]) if v is not None), default=None),
                             "rpm": fans[0]["rpm"] if fans else None})
        self.history = self.history[-600:]
        st["history"] = self.history
        return st


def run(cfg, socket_path, fake=False):
    direct = None

    def loop(scr):
        nonlocal direct
        try:
            curses.curs_set(0)
        except curses.error:   # some terminals cannot hide the cursor
            pass
        scr.timeout(2000)
        msg = ""
        while True:
            connected = True
            try:
                st = ask(socket_path, {"cmd": "status", "history": True})["status"]
            except OSError:
                connected = False
                if direct is None:
                    direct = DirectReader(cfg, fake)
                st = direct.status()
            scr.erase()
            h, w = scr.getmaxyx()
            for i, line in enumerate(render_lines(st, w - 1, connected, msg)[: h - 1]):
                try:
                    scr.addstr(i, 0, line)
                except curses.error:
                    pass
            scr.refresh()
            k = scr.getch()
            if k in (ord("q"), 27):
                return
            if not connected or k == -1:
                continue
            req = None
            fans = st.get("fans") or [{}]
            cur = st.get("cmd_rpm") or fans[0].get("rpm") or 2000
            if k == ord("c"):
                req = {"cmd": "set_mode", "mode": "curve"}
            elif k == ord("a"):
                req = {"cmd": "set_mode", "mode": "auto"}
            elif k == ord("x"):
                req = {"cmd": "set_mode", "mode": "max"}
            elif k == ord("m"):
                req = {"cmd": "set_mode", "mode": "manual", "rpm": int(round(cur / 100) * 100)}
            elif k in (ord("+"), ord("=")) and st.get("mode") == "manual":
                req = {"cmd": "set_mode", "mode": "manual", "rpm": int(cur) + 200}
            elif k in (ord("-"), ord("_")) and st.get("mode") == "manual":
                req = {"cmd": "set_mode", "mode": "manual", "rpm": max(0, int(cur) - 200)}
            if req:
                try:
                    r = ask(socket_path, req)
                    msg = "ok" if r.get("ok") else f"refused: {r.get('error')}"
                except OSError as e:
                    if getattr(e, "errno", None) == 13:
                        msg = "not allowed: your user must be in the socket's group (admin)"
                    else:
                        msg = f"could not reach the daemon: {e}"

    curses.wrapper(loop)
