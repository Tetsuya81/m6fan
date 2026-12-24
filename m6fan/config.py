"""Settings for the m6fan daemon. A JSON file overrides any of DEFAULTS.

Every knob is documented in docs/CONFIG.md, which is also what an AI should
read before suggesting a change after looking at the logs.
"""
from __future__ import annotations

import copy
import json
import os

DEFAULTS = {
    # Which temperatures drive the fan: the hotter of GPU and CPU. Names are
    # "hid:<sensor>" or "smc:<key>", with shell-style wildcards. The hottest
    # match in each list is used. An empty list leaves that side out.
    # Set these from `m6fan probe --watch` on your own Mac.
    "gpu_sensors": ["hid:*GPU*", "smc:Tg*"],
    "cpu_sensors": ["hid:pACC*", "smc:Tp*", "smc:Te*"],
    # Fan curve: [temperature °C, rpm]. rpm may be "min" or "max" (the
    # fan's own limits). Below the first point the fan is left to macOS.
    "curve": [[60, "min"], [70, 2200], [78, 3200], [85, "max"]],
    "hysteresis_c": 3.0,          # cool this far below a point before slowing
    "release_after_s": 90,        # stay below the curve this long before handing back to macOS
    "ramp_down_rpm_per_s": 60,    # slow down gently; speeding up is immediate
    "min_change_rpm": 100,        # ignore smaller changes (fewer SMC writes)
    "emergency_c": 95.0,          # at or above this: max rpm, whatever the mode
    "start_mode": "curve",        # curve | auto (macOS only, just log) | max
    "monitor_only": False,        # True: never write to the SMC, only log
    "write_method": "md",         # "md" or "ftst", from `probe --write-test`
    "control_interval_s": 2.0,    # how often temperatures are read
    "log_interval_s": 10.0,       # one summary line per this many seconds
    "log_dir": "/var/log/m6fan",
    "log_keep_days": 14,
    "socket_path": "/var/run/m6fan.sock",
    "socket_group": "admin",      # members may change the mode from the TUI
    "manual_timeout_min": 30,     # manual/max fall back to curve after this
    "fan_follow_tolerance_rpm": 300,
    "fan_follow_grace_s": 20,     # how long the fan may lag before it is an anomaly
    "log_gpu_util": True,         # read GPU utilisation with ioreg at each log line
}


# The settings file belongs to an ordinary user but the daemon runs as root,
# so it may not choose where root creates or deletes files, or who may talk to
# the daemon. Paths are changed with --log-dir and --socket.
SYSTEM_KEYS = ("log_dir", "socket_path", "socket_group")


class ConfigError(ValueError):
    pass


def default_path() -> str:
    """$XDG_CONFIG_HOME/m6fan/config.json, or ~/.config/m6fan/config.json."""
    base = os.environ.get("XDG_CONFIG_HOME", "")
    if not os.path.isabs(base):      # the XDG spec says to ignore relative paths
        base = os.path.expanduser("~/.config")
    return os.path.join(base, "m6fan", "config.json")


def load(path: str | None, missing_ok: bool = False) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    if path and not (missing_ok and not os.path.exists(path)):
        with open(path) as f:
            user = json.load(f)
        if not isinstance(user, dict):
            raise ConfigError("the settings file must hold a JSON object")
        unknown = set(user) - set(DEFAULTS)
        if unknown:
            raise ConfigError(f"unknown settings: {', '.join(sorted(unknown))}")
        system = set(user) & set(SYSTEM_KEYS)
        if system:
            raise ConfigError(f"not allowed in the settings file: {', '.join(sorted(system))}")
        cfg.update(user)
    validate(cfg)
    return cfg


def validate(cfg: dict) -> None:
    for k in ("gpu_sensors", "cpu_sensors"):
        if not isinstance(cfg[k], list) or not all(isinstance(p, str) for p in cfg[k]):
            raise ConfigError(f"{k} must be a list of sensor names")
    if not cfg["gpu_sensors"] and not cfg["cpu_sensors"]:
        raise ConfigError("gpu_sensors and cpu_sensors cannot both be empty")
    curve = cfg["curve"]
    if not isinstance(curve, list) or len(curve) < 2:
        raise ConfigError("curve needs at least two points")
    temps = [p[0] for p in curve]
    if temps != sorted(temps) or len(set(temps)) != len(temps):
        raise ConfigError("curve temperatures must strictly increase")
    for t, r in curve:
        if not isinstance(t, (int, float)):
            raise ConfigError(f"curve temperature {t!r} is not a number")
        if not (r in ("min", "max") or isinstance(r, (int, float))):
            raise ConfigError(f"curve rpm {r!r} must be a number, 'min' or 'max'")
    if curve[-1][1] != "max" or curve[-1][0] > 92:
        raise ConfigError("the last curve point must be 'max' at 92°C or lower")
    if not 70 <= float(cfg["emergency_c"]) <= 100:
        raise ConfigError("emergency_c must be between 70 and 100")
    if cfg["start_mode"] not in ("curve", "auto", "max"):
        raise ConfigError("start_mode must be 'curve', 'auto' or 'max'")
    if cfg["write_method"] not in ("md", "ftst"):
        raise ConfigError("write_method must be 'md' or 'ftst'")
    if float(cfg["control_interval_s"]) < 0.5:
        raise ConfigError("control_interval_s must be at least 0.5")
    if float(cfg["log_interval_s"]) < float(cfg["control_interval_s"]):
        raise ConfigError("log_interval_s must not be shorter than control_interval_s")
