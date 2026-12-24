"""m6fan probe: find out what this Mac's SMC offers and whether fan writes work.

  probe                     read-only: fans, temperature sensors, all SMC keys
  probe --watch 120         read-only: sample every sensor each second, then
                            list the sensors that rose most (run a GPU job
                            meanwhile to find the GPU sensors)
  sudo probe --write-test   set the fan once to a fixed speed for a short
                            time, watch whether it follows, then give the fan
                            back to macOS
  sudo probe --restore      give every fan back to macOS (automatic)

Results are written as JSON next to the current directory (probe-*.json) so
they can be handed to Claude or another AI.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import signal
import subprocess
import sys
import time

# The standalone build pastes macio above this point; the try keeps both working.
try:
    from .macio import SMC, SMCError, HIDTemps, ThermalState, IS_MAC  # noqa: F401
except ImportError:  # pragma: no cover - standalone script
    pass


def _sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return ""


def system_info():
    return {
        "model": _sh(["sysctl", "-n", "hw.model"]),
        "chip": _sh(["sysctl", "-n", "machdep.cpu.brand_string"]),
        "macos": _sh(["sw_vers", "-productVersion"]),
        "build": _sh(["sw_vers", "-buildVersion"]),
        "python": platform.python_version(),
        "root": os.geteuid() == 0,
    }


def fan_keys(smc, i):
    keys = {}
    for suffix in ("Ac", "Tg", "Mn", "Mx", "Md", "md", "Sf", "ID"):
        k = f"F{i}{suffix}"
        if smc.has(k):
            keys[suffix] = k
    return keys


def mode_key(keys):
    return keys.get("Md") or keys.get("md")


def read_fans(smc):
    fans = []
    try:
        n = int(smc.read("FNum"))
    except SMCError:
        n = 0
    for i in range(n):
        keys = fan_keys(smc, i)
        f = {"id": i, "keys": {}}
        for suffix, k in keys.items():
            try:
                dtype, size = smc.key_info(k)
                f["keys"][k] = {"type": dtype, "size": size, "value": smc.read(k)}
            except SMCError as e:
                f["keys"][k] = {"error": str(e)}
        fans.append(f)
    return fans


def smc_temps(smc, keys):
    out = {}
    for k in keys:
        if not k.startswith("T"):
            continue
        try:
            dtype, _ = smc.key_info(k)
            if dtype != "flt ":
                continue
            v = smc.read(k)
        except SMCError:
            continue
        if isinstance(v, float) and 0.0 < v < 150.0:
            out[k] = round(v, 2)
    return out


def dump_keys(smc):
    rows = []
    for k in smc.all_keys():
        try:
            dtype, size = smc.key_info(k)
            row = {"key": k, "type": dtype, "size": size}
            if k[:1] in ("F", "T", "P", "#") or k in ("Ftst",):
                try:
                    v = smc.read(k)
                    row["value"] = v if not isinstance(v, float) else round(v, 3)
                except SMCError as e:
                    row["error"] = str(e)
            rows.append(row)
        except SMCError:
            rows.append({"key": k, "error": "no key info"})
    return rows


def save(name, data):
    path = os.path.abspath(f"probe-{name}-{time.strftime('%Y%m%d-%H%M%S')}.json")
    with open(path, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    return path


# ------------------------------------------------------------- read ----

def cmd_read():
    info = system_info()
    with SMC() as smc:
        keys = smc.all_keys()
        fans = read_fans(smc)
        stemps = smc_temps(smc, keys)
        all_keys = dump_keys(smc)
        has_ftst = smc.has("Ftst")
    try:
        hid = HIDTemps().read()
    except Exception as e:
        hid = {"error": str(e)}
    try:
        thermal = ThermalState().read()
    except Exception as e:
        thermal = f"error: {e}"
    data = {"kind": "probe-read", "system": info, "key_count": len(keys),
            "fans": fans, "has_Ftst": has_ftst, "thermal_state": thermal,
            "hid_temps": hid, "smc_temps": stemps, "all_keys": all_keys}
    path = save("read", data)

    print(f"Mac: {info['model']}  chip: {info['chip']}  macOS {info['macos']} ({info['build']})")
    print(f"SMC keys: {len(keys)}   Ftst key: {'yes' if has_ftst else 'no'}   thermal state: {thermal}")
    for f in fans:
        vals = {k: v.get("value", v.get("error")) for k, v in f["keys"].items()}
        print(f"fan {f['id']}: " + "  ".join(f"{k}={v}" for k, v in vals.items()))
    if not fans:
        print("no fans reported (FNum missing or 0)")
    gpu_hid = {k: v for k, v in hid.items() if "gpu" in k.lower()} if isinstance(hid, dict) else {}
    print(f"HID temperature sensors: {len(hid) if isinstance(hid, dict) else hid}"
          f"  (names with GPU: {len(gpu_hid)})")
    for k, v in sorted(gpu_hid.items()):
        print(f"  {k}: {v:.1f}°C")
    tg = {k: v for k, v in stemps.items() if k.startswith("Tg")}
    print(f"SMC temperature keys: {len(stemps)}  (Tg*: {', '.join(f'{k}={v:.1f}' for k, v in sorted(tg.items())) or 'none'})")
    print(f"\nfull result: {path}")


# ------------------------------------------------------------ watch ----

def cmd_watch(seconds, interval):
    print(f"Sampling every sensor every {interval}s for {seconds}s. "
          "Start a GPU-heavy job now (a game, a render, an ML run) to see which sensors follow the GPU.")
    try:
        hid = HIDTemps()
    except Exception as e:
        hid = None
        print(f"(HID sensors unavailable: {e})")
    samples = []
    with SMC() as smc:
        keys = [k for k in smc.all_keys() if k.startswith("T")]
        fans = read_fans(smc)
        ac_keys = [f["keys"] and next((k for k in f["keys"] if k.endswith("Ac")), None) for f in fans]
        end = time.time() + seconds
        while time.time() < end:
            t0 = time.time()
            s = {"ts": round(t0, 2)}
            if hid:
                s.update({"hid:" + k: v for k, v in hid.read().items()})
            s.update({"smc:" + k: v for k, v in smc_temps(smc, keys).items()})
            for i, k in enumerate(ac_keys):
                if k:
                    try:
                        s[f"fan{i}_rpm"] = round(smc.read(k))
                    except SMCError:
                        pass
            samples.append(s)
            sys.stdout.write(f"\r{len(samples)} samples"); sys.stdout.flush()
            time.sleep(max(0.0, interval - (time.time() - t0)))
    print()
    rises = []
    names = {k for s in samples for k in s if k.startswith(("hid:", "smc:"))}
    for n in names:
        vals = [s[n] for s in samples if n in s]
        if len(vals) >= 3:
            rises.append((max(vals) - vals[0], n, vals[0], max(vals)))
    rises.sort(reverse=True)
    print("sensors that rose most (rise, name, first, peak):")
    for r, n, a, b in rises[:15]:
        print(f"  +{r:5.1f}  {n:32s} {a:6.1f} -> {b:6.1f}")
    path = save("watch", {"kind": "probe-watch", "system": system_info(),
                          "interval_s": interval, "samples": samples,
                          "top_rises": [{"name": n, "rise": round(r, 2), "first": a, "peak": b}
                                        for r, n, a, b in rises[:30]]})
    print(f"\nfull result: {path}")


# ------------------------------------------------------- write test ----

def restore_auto(smc, fans, used_ftst):
    """Give every fan back to macOS. Safe to call more than once."""
    errors = []
    for f in fans:
        mk = mode_key(f)
        if mk:
            try:
                smc.write(mk, 0)
            except SMCError as e:
                errors.append(f"{mk}: {e}")
    if used_ftst and smc.has("Ftst"):
        try:
            smc.write("Ftst", 0)
        except SMCError as e:
            errors.append(f"Ftst: {e}")
    return errors


def _observe(smc, keys, target, hold, log):
    """Sample the fan once a second; return (followed, samples)."""
    t_end = time.time() + hold
    samples = []
    while time.time() < t_end:
        time.sleep(1)
        s = {"t": round(hold - (t_end - time.time()), 1)}
        for suffix in ("Ac", "Tg"):
            if suffix in keys:
                s[suffix] = round(smc.read(keys[suffix]))
        mk = mode_key(keys)
        if mk:
            s["Md"] = smc.read(mk)
        samples.append(s)
        log(f"    t={s['t']:>5}s  rpm={s.get('Ac')}  target={s.get('Tg')}  mode={s.get('Md')}")
    ac = [s["Ac"] for s in samples if "Ac" in s]
    start = ac[0] if ac else 0
    last = ac[-1] if ac else 0
    close = target and abs(last - target) <= max(250, 0.12 * target)
    moved = abs(last - start) >= 400 and (last - start) * (target - start) > 0
    mode_held = all(s.get("Md", 1) == 1 for s in samples[-3:])
    return bool((close or moved) and mode_held), samples


def cmd_write_test(rpm, hold, yes, only_method=None):
    if os.geteuid() != 0:
        sys.exit("The write test needs root: run it with sudo.")
    log = print
    result = {"kind": "probe-write-test", "system": system_info(), "methods": []}
    with SMC() as smc:
        n = int(smc.read("FNum"))
        fans = [fan_keys(smc, i) for i in range(n)]
        if not fans or "Ac" not in fans[0] or not mode_key(fans[0]) or "Tg" not in fans[0]:
            sys.exit(f"Fan 0 lacks the keys needed for a test: {fans[:1]}")
        k = fans[0]
        lo, hi = smc.read(k["Mn"]) if "Mn" in k else 0.0, smc.read(k["Mx"]) if "Mx" in k else 0.0
        before = {"rpm": round(smc.read(k["Ac"])), "mode": smc.read(mode_key(k)), "min": lo, "max": hi}
        target = rpm or int(round((lo + hi) / 2 / 100) * 100) or 2500
        if hi and not (lo <= target <= hi):
            sys.exit(f"{target} rpm is outside this fan's range {lo:.0f}-{hi:.0f}")
        result.update(before=before, target_rpm=target, hold_s=hold)
        print(f"fan 0 now: {before['rpm']} rpm, mode {before['mode']}, range {lo:.0f}-{hi:.0f} rpm")
        print(f"Test: hold fan 0 at {target} rpm for {hold}s per method, then give it back to macOS.")
        if not yes:
            if input("Type yes to go on: ").strip().lower() != "yes":
                sys.exit("cancelled, nothing written")

        used_ftst = False

        def bail(signum, _frame):
            errs = restore_auto(smc, fans, True)
            print(f"\ninterrupted; fans given back to macOS{' with errors: ' + str(errs) if errs else ''}")
            sys.exit(1)

        signal.signal(signal.SIGINT, bail)
        signal.signal(signal.SIGTERM, bail)

        methods = ["md", "ftst"] if smc.has("Ftst") else ["md"]
        if only_method:
            methods = [m for m in methods if m == only_method]
        try:
            for m in methods:
                log(f"\n== method {m}: " + ("Ftst=1, then " if m == "ftst" else "") +
                    f"{mode_key(k)}=1, {k['Tg']}={target}")
                entry = {"method": m}
                try:
                    if m == "ftst":
                        smc.write("Ftst", 1)
                        used_ftst = True
                        time.sleep(1)
                    smc.write(mode_key(k), 1)
                    smc.write(k["Tg"], float(target))
                except SMCError as e:
                    entry.update(ok=False, error=str(e))
                    log(f"   write refused: {e}")
                    result["methods"].append(entry)
                    restore_auto(smc, fans, used_ftst)
                    continue
                ok, samples = _observe(smc, k, target, hold, log)
                entry.update(ok=ok, samples=samples)
                result["methods"].append(entry)
                errs = restore_auto(smc, fans, used_ftst)
                used_ftst = False
                log(f"   -> {'fan followed' if ok else 'fan did not follow'}; given back to macOS"
                    + (f" (errors: {errs})" if errs else ""))
                if ok:
                    break
                time.sleep(5)
        finally:
            restore_auto(smc, fans, True)
        time.sleep(5)
        after = {"rpm": round(smc.read(k["Ac"])), "mode": smc.read(mode_key(k))}
        result["after"] = after
    good = next((m["method"] for m in result["methods"] if m.get("ok")), None)
    result["recommended_write_method"] = good
    print(f"\nafter restore: {after['rpm']} rpm, mode {after['mode']} (0 = macOS automatic)")
    print("RESULT: " + (f"fan writes work; use write_method \"{good}\"" if good
                        else "fan writes did not take effect on this Mac"))
    print(f"full result: {save('write', result)}")


def cmd_restore():
    if os.geteuid() != 0:
        sys.exit("Needs root: run it with sudo.")
    with SMC() as smc:
        n = int(smc.read("FNum"))
        errs = restore_auto(smc, [fan_keys(smc, i) for i in range(n)], True)
    print("fans given back to macOS" + (f" with errors: {errs}" if errs else ""))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="m6fan probe", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--watch", type=int, metavar="SECONDS")
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--write-test", action="store_true")
    ap.add_argument("--rpm", type=int, default=0, help="target for --write-test (default: middle of range)")
    ap.add_argument("--hold", type=int, default=20, help="seconds per method in --write-test")
    ap.add_argument("--method", choices=["md", "ftst"], help="try only this write method")
    ap.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    ap.add_argument("--restore", action="store_true")
    a = ap.parse_args(argv)
    if not IS_MAC:
        sys.exit("This probe runs on macOS only.")
    if a.restore:
        cmd_restore()
    elif a.write_test:
        cmd_write_test(a.rpm, a.hold, a.yes, a.method)
    elif a.watch:
        cmd_watch(a.watch, a.interval)
    else:
        cmd_read()


if __name__ == "__main__":
    main()
