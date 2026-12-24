"""Summarise the JSONL logs: what a person or an AI needs to judge whether
the fan settings work. `m6fan report --hours 24 [--json]`."""
from __future__ import annotations

import collections
import json
import time

from .logjsonl import read_records

ANOMALIES = {"write_error", "writes_disabled", "fan_not_following", "manual_lost",
             "sensor_missing", "sensor_error", "over_temp", "tick_error",
             "thermal_state", "config_error"}


def pct(vals, p):
    if not vals:
        return None
    v = sorted(vals)
    i = min(len(v) - 1, max(0, int(round(p / 100 * (len(v) - 1)))))
    return v[i]


def summarize(records, emergency_c=95.0):
    samples = [r for r in records if r.get("kind") == "sample"]
    events = [r for r in records if r.get("kind") == "event"]
    out = {"samples": len(samples), "events": len(events)}
    if samples:
        out["from"], out["to"] = samples[0]["ts"], samples[-1]["ts"]
    # time weight of each sample = gap to the previous one, capped
    weights = []
    prev = None
    for s in samples:
        gap = 10.0 if prev is None else min(60.0, max(0.0, s["t"] - prev))
        weights.append(gap / 60.0)
        prev = s["t"]

    def minutes(pred):
        return round(sum(w for s, w in zip(samples, weights) if pred(s)), 1)

    gpu = [s["gpu_c_max"] for s in samples if s.get("gpu_c_max") is not None]
    cpu = [s["cpu_c_max"] for s in samples if s.get("cpu_c_max") is not None]
    rpm = [s["fans"][0]["rpm"] for s in samples if s.get("fans")]
    out["cpu_c"] = {"p50": pct(cpu, 50), "p95": pct(cpu, 95), "max": max(cpu) if cpu else None}
    out["minutes_cpu_at_or_above"] = {str(t): minutes(lambda s, t=t: (s.get("cpu_c_max") or 0) >= t)
                                      for t in (70, 80, 85, 90, emergency_c)}
    out["minutes_engaged_by_source"] = {src: minutes(
        lambda s, src=src: s.get("engaged") and s.get("control_source") == src) for src in ("gpu", "cpu")}
    out["gpu_c"] = {"p50": pct(gpu, 50), "p95": pct(gpu, 95), "max": max(gpu) if gpu else None}
    out["minutes_gpu_at_or_above"] = {str(t): minutes(lambda s, t=t: (s.get("gpu_c_max") or 0) >= t)
                                      for t in (70, 80, 85, 90, emergency_c)}
    out["fan_rpm"] = {"p50": pct(rpm, 50), "p95": pct(rpm, 95), "max": max(rpm) if rpm else None}
    out["minutes_fan_at_max"] = minutes(
        lambda s: bool(s.get("fans")) and s["fans"][0]["rpm"] >= s["fans"][0]["max"] - 150)
    out["minutes_engaged"] = minutes(lambda s: s.get("engaged"))
    modes = collections.Counter()
    for s, w in zip(samples, weights):
        modes[s.get("mode")] += w
    out["minutes_by_mode"] = {k: round(v, 1) for k, v in modes.items()}
    hot_states = [s for s in samples if s.get("thermal") in ("serious", "critical")]
    out["minutes_thermal_serious_or_worse"] = minutes(lambda s: s.get("thermal") in ("serious", "critical"))
    if hot_states:
        g = [s["gpu_c_max"] for s in hot_states if s.get("gpu_c_max") is not None]
        # logs from before the CPU drove the fan have no control_c_max
        g2 = [v for v in (s.get("control_c_max", s.get("gpu_c_max")) for s in hot_states) if v is not None]
        r = [s["fans"][0]["rpm"] for s in hot_states if s.get("fans")]
        out["while_thermal_serious"] = {"gpu_c_min": min(g) if g else None,
                                        "control_c_min": min(g2) if g2 else None,
                                        "fan_rpm_min": min(r) if r else None}
    out["event_counts"] = dict(collections.Counter(e.get("type") for e in events))
    out["anomalies"] = [{k: v for k, v in e.items() if k not in ("v", "kind", "config")}
                        for e in events if e.get("type") in ANOMALIES][-20:]
    loop = [s.get("loop_ms") for s in samples if s.get("loop_ms") is not None]
    out["loop_ms_max"] = max(loop) if loop else None
    out["hints"] = hints(out, samples)
    return out


def hints(out, samples):
    h = []
    ev = out["event_counts"]
    ts = out.get("while_thermal_serious")
    if ts and ts.get("fan_rpm_min") is not None and samples:
        fmax = samples[-1]["fans"][0]["max"] if samples[-1].get("fans") else None
        if fmax and ts["fan_rpm_min"] < fmax - 150:
            h.append(f"macOS reported serious thermal pressure while the fan was at "
                     f"{ts['fan_rpm_min']} rpm, below its max {fmax}: start the curve earlier "
                     f"or reach max below {ts.get('control_c_min')}°C.")
    if ev.get("fan_not_following") or ev.get("manual_lost", 0) > 3:
        h.append("The fan did not keep the speed m6fan set: re-run `probe --write-test` and "
                 "check write_method (md vs ftst).")
    if ev.get("sensor_missing"):
        h.append("GPU or CPU sensors were missing at times (see source in the event), and macOS had the "
                 "fan meanwhile: run `probe --watch` under load and fix gpu_sensors or cpu_sensors.")
    if ev.get("writes_disabled"):
        h.append("Writes were disabled after repeated errors; the daemon only monitored afterwards.")
    if out["samples"] and out["minutes_engaged"] == 0 and (out["gpu_c"]["max"] or 0) > 0:
        h.append("The curve never engaged; that is fine if the GPU and CPU stayed cool.")
    if (out["loop_ms_max"] or 0) > 200:
        h.append("A control step took over 200 ms; consider a longer control_interval_s.")
    return h


def main(args):
    since = time.time() - args.hours * 3600 if args.hours else None
    recs = list(read_records(args.log_dir, since))
    s = summarize(recs)
    if args.json:
        print(json.dumps(s, ensure_ascii=False, indent=1))
        return
    print(f"m6fan report: {s['samples']} samples, {s['events']} events"
          + (f", {s['from']} to {s['to']}" if s.get("from") else ""))
    for k in ("gpu_c", "minutes_gpu_at_or_above", "cpu_c", "minutes_cpu_at_or_above", "fan_rpm", "minutes_fan_at_max",
              "minutes_engaged", "minutes_engaged_by_source", "minutes_by_mode", "minutes_thermal_serious_or_worse",
              "while_thermal_serious", "event_counts", "loop_ms_max"):
        if k in s:
            print(f"{k}: {json.dumps(s[k], ensure_ascii=False)}")
    if s["anomalies"]:
        print("anomalies (latest last):")
        for a in s["anomalies"]:
            print("  " + json.dumps(a, ensure_ascii=False))
    for x in s["hints"]:
        print("hint: " + x)
