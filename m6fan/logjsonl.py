"""One JSON object per line, one file per local day. Schema: docs/LOGS.md."""
from __future__ import annotations

import glob
import json
import os
import time

SCHEMA_VERSION = 1


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t))


class JsonlLog:
    def __init__(self, directory: str, keep_days: int = 14, clock=time.time):
        self.dir = directory
        self.keep_days = keep_days
        self.clock = clock
        self._day = None
        self._f = None
        os.makedirs(directory, exist_ok=True)
        try:
            os.chmod(directory, 0o755)
        except OSError:
            pass

    def path_for(self, t: float) -> str:
        return os.path.join(self.dir, time.strftime("m6fan-%Y-%m-%d.jsonl", time.localtime(t)))

    def _open(self, t):
        day = time.strftime("%Y-%m-%d", time.localtime(t))
        if day == self._day and self._f:
            return
        if self._f:
            self._f.close()
        path = self.path_for(t)
        self._f = open(path, "a", buffering=1)
        try:
            os.chmod(path, 0o644)
        except OSError:
            pass
        self._day = day
        self.prune(t)

    def prune(self, t):
        oldest = time.strftime("m6fan-%Y-%m-%d.jsonl", time.localtime(t - self.keep_days * 86400))
        for p in glob.glob(os.path.join(self.dir, "m6fan-????-??-??.jsonl")):
            if os.path.basename(p) < oldest:
                try:
                    os.remove(p)
                except OSError:
                    pass

    def write(self, kind: str, **fields):
        t = self.clock()
        rec = {"v": SCHEMA_VERSION, "ts": iso(t), "t": round(t, 1), "kind": kind}
        rec.update(fields)
        self._open(t)
        self._f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        return rec

    def close(self):
        if self._f:
            self._f.close()
            self._f = None


def read_records(directory: str, since: float | None = None):
    files = sorted(glob.glob(os.path.join(directory, "m6fan-*.jsonl")))
    for p in files:
        with open(p, errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if since is not None and r.get("t", 0) < since:
                    continue
                yield r
