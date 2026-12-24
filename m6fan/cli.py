"""m6fan command line: probe, daemon, tui, status, report, check-config."""
from __future__ import annotations

import argparse
import json
import sys

from . import config as config_mod

DEFAULT_CONFIG = "/etc/m6fan/config.json"


def _config_path(p):
    import os
    if p:
        return p
    return DEFAULT_CONFIG if os.path.exists(DEFAULT_CONFIG) else None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["probe"]:
        from .probe import main as probe_main
        return probe_main(argv[1:])

    ap = argparse.ArgumentParser(prog="m6fan")
    ap.add_argument("--config", help=f"settings JSON (default {DEFAULT_CONFIG} if it exists)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe", help="check what the SMC offers (see `m6fan probe -h`)")
    d = sub.add_parser("daemon", help="run the controller (root, under launchd)")
    d.add_argument("--monitor-only", action="store_true", help="never write to the SMC")
    d.add_argument("--fake", action="store_true", help="simulated Mac, for testing")
    d.add_argument("--log-dir")
    d.add_argument("--socket")
    t = sub.add_parser("tui", help="watch and switch modes")
    t.add_argument("--fake", action="store_true")
    t.add_argument("--socket")
    s = sub.add_parser("status", help="print the daemon's status as JSON")
    s.add_argument("--socket")
    m = sub.add_parser("mode", help="set the mode: curve | auto | max | manual RPM")
    m.add_argument("mode", choices=["curve", "auto", "max", "manual"])
    m.add_argument("rpm", nargs="?", type=int)
    m.add_argument("--minutes", type=float)
    m.add_argument("--socket")
    r = sub.add_parser("report", help="summarise the logs")
    r.add_argument("--hours", type=float, default=24)
    r.add_argument("--json", action="store_true")
    r.add_argument("--log-dir")
    sub.add_parser("check-config", help="validate the settings and print them")
    a = ap.parse_args(argv)

    cfg_path = _config_path(a.config)
    cfg = config_mod.load(cfg_path)
    sock = getattr(a, "socket", None) or cfg["socket_path"]

    if a.cmd == "daemon":
        a.config = cfg_path
        from .daemon import main as daemon_main
        return daemon_main(a)
    if a.cmd == "tui":
        from .tui import run
        return run(cfg, sock, fake=a.fake)
    if a.cmd == "status":
        from .tui import ask
        print(json.dumps(ask(sock, {"cmd": "status"}), ensure_ascii=False, indent=1))
        return
    if a.cmd == "mode":
        from .tui import ask
        req = {"cmd": "set_mode", "mode": a.mode, "rpm": a.rpm, "minutes": a.minutes}
        print(json.dumps(ask(sock, req)))
        return
    if a.cmd == "report":
        a.log_dir = a.log_dir or cfg["log_dir"]
        from .report import main as report_main
        return report_main(a)
    if a.cmd == "check-config":
        print(json.dumps(cfg, ensure_ascii=False, indent=1))
