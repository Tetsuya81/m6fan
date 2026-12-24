"""m6fan command line: probe, daemon, tui, status, report, check-config."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import config as config_mod


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["probe"]:
        from .probe import main as probe_main
        return probe_main(argv[1:])

    ap = argparse.ArgumentParser(prog="m6fan")
    ap.add_argument("--config", help="settings JSON (default $XDG_CONFIG_HOME/m6fan/config.json, "
                                     "else ~/.config/m6fan/config.json)")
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

    cfg_path = a.config or config_mod.default_path()
    # The daemon starts on the defaults until the user writes a file; anyone
    # else naming a file with --config wants to hear that it is not there.
    cfg = config_mod.load(cfg_path, missing_ok=a.cmd == "daemon" or not a.config)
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
        note = "" if os.path.exists(cfg_path) else " (not there: defaults only)"
        print(f"settings file: {cfg_path}{note}", file=sys.stderr)
        print(json.dumps(cfg, ensure_ascii=False, indent=1))
