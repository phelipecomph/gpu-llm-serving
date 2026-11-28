"""Tiny Prometheus query helpers shared by experiments and benchmarks."""

import json
import math
import os
import urllib.parse
import urllib.request

PROM = os.environ.get("PROMETHEUS_URL", "http://localhost:30090")


def instant(expr: str, at: float | None = None) -> float | None:
    params = {"query": expr}
    if at is not None:
        params["time"] = f"{at:.3f}"
    with urllib.request.urlopen(f"{PROM}/api/v1/query?{urllib.parse.urlencode(params)}", timeout=30) as r:
        res = json.load(r)["data"]["result"]
    if not res:
        return None
    v = float(res[0]["value"][1])
    return None if math.isnan(v) or math.isinf(v) else v


def _window(fn: str, expr: str, t0: float, t1: float, step: str = "5s") -> float | None:
    # Subquery over exactly the run window, evaluated at its end.
    dur = max(10, int(round(t1 - t0)))
    return instant(f"{fn}(({expr})[{dur}s:{step}])", at=t1)


def window_avg(expr, t0, t1):
    return _window("avg_over_time", expr, t0, t1)


def window_max(expr, t0, t1):
    return _window("max_over_time", expr, t0, t1)
