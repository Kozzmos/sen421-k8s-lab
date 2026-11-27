"""Shared helpers for the experiment scripts (standard library only)."""
import csv
import json
import os
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

NS = os.environ.get("K8S_NAMESPACE", "k8s-lab")
# 127.0.0.1 rather than localhost: on Windows "localhost" tries IPv6 (::1) first,
# which adds ~2 s to every new connection to the kind port mapping.
BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:30080")
ROOT = Path(__file__).resolve().parent.parent
RESULTS = Path(os.environ.get("RESULTS_DIR", ROOT / "results"))
API_YAML = str(ROOT / "k8s" / "20-api.yaml")


# --------------------------------------------------------------------------- kubectl

def kubectl(*args, check=True, namespaced=True):
    cmd = ["kubectl", *(["-n", NS] if namespaced else []), *args]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed:\n{res.stderr.strip()}")
    return res.stdout


def kjson(*args, namespaced=True):
    return json.loads(kubectl(*args, "-o", "json", namespaced=namespaced))


def api_pods():
    return kjson("get", "pods", "-l", "app=api")["items"]


def pod_name(pod):
    return pod["metadata"]["name"]


def is_ready(pod):
    if pod["metadata"].get("deletionTimestamp"):
        return False
    conds = pod.get("status", {}).get("conditions", [])
    return any(c["type"] == "Ready" and c["status"] == "True" for c in conds)


def restart_count(pod):
    statuses = pod.get("status", {}).get("containerStatuses", [])
    return sum(s.get("restartCount", 0) for s in statuses)


def desired_replicas(deploy="api"):
    return kjson("get", "deployment", deploy)["spec"]["replicas"]


def rollout_wait(deploy="api", timeout="300s"):
    kubectl("rollout", "status", f"deployment/{deploy}", f"--timeout={timeout}")


def wait_until(predicate, timeout, interval=0.25):
    """Poll predicate() until truthy. Returns seconds waited, or None on timeout."""
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if predicate():
            return time.monotonic() - start
        time.sleep(interval)
    return None


def wait_all_api_ready(timeout=300):
    def ok():
        pods = api_pods()
        want = desired_replicas()
        return len(pods) == want and all(is_ready(p) for p in pods)
    if wait_until(ok, timeout, 1.0) is None:
        raise RuntimeError("api pods did not become ready in time")


# --------------------------------------------------------------------------- HTTP load

class LoadProbe:
    """Sends HTTP GETs from several threads and records every result.

    rps=None -> closed loop (each thread fires as fast as responses return),
    otherwise each thread is paced so the total rate is about `rps`.
    """

    def __init__(self, path="/api/hit", rps=20, threads=4, timeout=2.0):
        self.url = BASE_URL + path
        self.rps = rps
        self.threads = threads
        self.timeout = timeout
        self.records = []  # (t_rel_s, ok, status, latency_ms, version)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._workers = []
        self.t0 = None

    def start(self):
        self.t0 = time.monotonic()
        for _ in range(self.threads):
            t = threading.Thread(target=self._run, daemon=True)
            t.start()
            self._workers.append(t)
        return self

    def stop(self):
        self._stop.set()
        for t in self._workers:
            t.join(timeout=self.timeout + 1)

    def _run(self):
        interval = self.threads / self.rps if self.rps else 0
        next_at = time.monotonic()
        while not self._stop.is_set():
            sent = time.monotonic()
            # perf_counter for latency: time.monotonic() ticks only every ~15.6 ms on Windows
            sent_hr = time.perf_counter()
            status, version = 0, None
            try:
                with urllib.request.urlopen(self.url, timeout=self.timeout) as resp:
                    status = resp.status
                    body = resp.read()
                try:
                    version = json.loads(body).get("version")
                except ValueError:
                    pass
            except urllib.error.HTTPError as e:
                status = e.code
            except Exception:  # connection refused, reset, timeout ...
                status = 0
            latency_ms = (time.perf_counter() - sent_hr) * 1000
            with self._lock:
                self.records.append((sent - self.t0, 200 <= status < 300, status,
                                     latency_ms, version))
            if interval:
                next_at += interval
                delay = next_at - time.monotonic()
                if delay > 0:
                    self._stop.wait(delay)
                else:
                    next_at = time.monotonic()

    def wait_stable(self, clean_seconds=3.0, timeout=120.0):
        """Block until the last `clean_seconds` contain responses and no errors.
        Returns False on timeout. Used so the measurement window covers the whole
        disruption, not just the time Kubernetes reports."""
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            now = time.monotonic() - self.t0
            recent = self.window(t_from=now - clean_seconds)
            if (time.monotonic() - start >= clean_seconds and recent
                    and all(r[1] for r in recent)):
                return True
            time.sleep(0.25)
        return False

    def window(self, t_from=None, t_to=None):
        with self._lock:
            recs = list(self.records)
        return [r for r in recs
                if (t_from is None or r[0] >= t_from) and (t_to is None or r[0] < t_to)]

    def summary(self, t_from=None, t_to=None):
        recs = self.window(t_from, t_to)
        lat = sorted(r[3] for r in recs if r[1])
        errors = sum(1 for r in recs if not r[1])
        return {
            "requests": len(recs),
            "errors": errors,
            "error_rate": round(errors / len(recs), 4) if recs else 0.0,
            "p50_ms": round(percentile(lat, 50), 1),
            "p95_ms": round(percentile(lat, 95), 1),
            "max_ms": round(lat[-1], 1) if lat else 0.0,
        }


# --------------------------------------------------------------------------- Kubernetes view

class K8sView:
    """Records what Kubernetes itself reports about the api Deployment while a
    LoadProbe records what the client experiences, on the same time axis.

    Each sample is (t_rel_s, ready_replicas, desired_replicas, healthy) where
    healthy = status.readyReplicas >= spec.replicas, i.e. the Deployment
    controller's own view built from the pods' Ready conditions. This is the
    signal that `kubectl get deploy`, dashboards and many studies rely on.
    """

    def __init__(self, probe, deploy="api", interval=0.5):
        self.probe = probe
        self.deploy = deploy
        self.interval = interval
        self.samples = []
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)

    def _run(self):
        while not self._stop.is_set():
            t_send = time.monotonic()
            try:
                d = kjson("get", "deployment", self.deploy)
                ready = d.get("status", {}).get("readyReplicas", 0) or 0
                desired = d["spec"]["replicas"]
                # timestamp = middle of the kubectl call
                t = (t_send + time.monotonic()) / 2 - self.probe.t0
                self.samples.append((t, ready, desired, ready >= desired))
            except (RuntimeError, ValueError, KeyError):
                pass  # API server briefly unreachable: no sample
            self._stop.wait(max(0.0, self.interval - (time.monotonic() - t_send)))

    def healthy_at(self, t):
        """Kubernetes' verdict at time t: the latest sample taken at or before t."""
        verdict = self.samples[0][3] if self.samples else True
        for s in self.samples:
            if s[0] > t:
                break
            verdict = s[3]
        return verdict


def compare_views(probe, view, t_from, k8s_ok_s):
    """Kubernetes view vs client view after t_from (seconds on the probe's clock).

    k8s_ok_s: when Kubernetes declared the event over, relative to t_from
              (recovery reached / rollout finished).

    Returns
      k8s_unhealthy_s     time Kubernetes itself reported fewer ready replicas than desired
      client_disrupted_s  time of the last failed request, relative to t_from (0 = none)
      gap_s               client_disrupted_s - k8s_ok_s; > 0 means users still saw
                          failures after Kubernetes reported the event as over,
                          < 0 means the client had recovered before Kubernetes said so;
                          empty when the client saw no failures at all
      fp_errors           failed requests sent while Kubernetes reported healthy
                          (false positive: "all replicas ready" but requests fail)
      fp_share            fp_errors / all failed requests
      fp_seconds          1-second intervals with failures while Kubernetes reported healthy
    """
    samples = [s for s in view.samples if s[0] >= t_from]
    unhealthy = 0.0
    for a, b in zip(samples, samples[1:]):
        if not a[3]:
            unhealthy += b[0] - a[0]

    failed = [r for r in probe.window(t_from=t_from) if not r[1]]
    fp = [r for r in failed if view.healthy_at(r[0])]
    last_err = max((r[0] for r in failed), default=None)
    client_disrupted = (last_err - t_from) if last_err is not None else 0.0
    return {
        "k8s_ok_s": rnd(k8s_ok_s),
        "k8s_unhealthy_s": rnd(unhealthy),
        "client_disrupted_s": rnd(client_disrupted),
        # no failures -> no gap to measure
        "gap_s": (rnd(client_disrupted - k8s_ok_s)
                  if k8s_ok_s is not None and last_err is not None else None),
        "fp_errors": len(fp),
        "fp_share": round(len(fp) / len(failed), 4) if failed else 0.0,
        "fp_seconds": len({int(r[0]) for r in fp}),
    }


def percentile(sorted_vals, p):
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p / 100
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


# --------------------------------------------------------------------------- output

def append_csv(name, row):
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / name
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row.keys()))
        if new:
            w.writeheader()
        w.writerow(row)


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def rnd(x, n=2):
    return None if x is None else round(x, n)


def print_stats(label, values):
    vals = [v for v in values if v is not None]
    if not vals:
        print(f"{label}: no data")
        return
    sd = statistics.stdev(vals) if len(vals) > 1 else 0.0
    print(f"{label}: mean={statistics.mean(vals):.2f}  sd={sd:.2f}  "
          f"min={min(vals):.2f}  max={max(vals):.2f}  n={len(vals)}")
