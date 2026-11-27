"""Horizontal Pod Autoscaler experiment.

Applies k8s/extras/hpa.yaml with the chosen CPU target, generates CPU-heavy load
on /api/work, and records a timeline of desired/ready replicas and CPU usage
during scale-out and, after the load stops, during scale-in.

Kubernetes view vs client view: at every sample the client's 95th percentile
latency over the last sample interval is stored next to what the HPA reports.
  t_metric_above_s   when the HPA's CPU reading first exceeded the target (metric lag)
  slow_s             seconds the client was slower than --slo-ms during the load
  slow_hpa_idle_s    part of slow_s in which the HPA asked for no extra pods
                     (desired == current < max): users slow, autoscaler idle

Example (compare two thresholds)
  python scripts/exp_hpa.py --cpu-target 50 --runs 3
  python scripts/exp_hpa.py --cpu-target 80 --runs 3
"""
import argparse
import time

from lib import (ROOT, LoadProbe, api_pods, append_csv, is_ready, kjson, kubectl, now_iso,
                 percentile,
                 print_stats, rnd, wait_until)

SAMPLE = 2.0


def hpa_status():
    h = kjson("get", "hpa", "api")
    st = h.get("status", {})
    cpu = None
    for m in st.get("currentMetrics") or []:
        res = m.get("resource", {})
        if res.get("name") == "cpu":
            cpu = res.get("current", {}).get("averageUtilization")
    return st.get("currentReplicas", 0), st.get("desiredReplicas", 0), cpu


def ready_count():
    return sum(1 for p in api_pods() if is_ready(p))


def setup(cpu_target, min_r, max_r):
    kubectl("apply", "-f", str(ROOT / "k8s" / "extras" / "hpa.yaml"), namespaced=False)
    kubectl("patch", "hpa", "api", "--type=merge", "-p",
            f'{{"spec":{{"minReplicas":{min_r},"maxReplicas":{max_r},"metrics":[{{"type":"Resource",'
            f'"resource":{{"name":"cpu","target":{{"type":"Utilization",'
            f'"averageUtilization":{cpu_target}}}}}}}]}}}}')
    print("Waiting for metrics-server to report CPU for the HPA ...")
    if wait_until(lambda: hpa_status()[2] is not None, 300, 5) is None:
        raise RuntimeError("HPA has no CPU metric. Is metrics-server running? "
                           "kubectl top pods -n k8s-lab")


def wait_at_min(min_r, timeout):
    def ok():
        cur, des, _ = hpa_status()
        return des == min_r and cur == min_r and ready_count() == min_r
    return wait_until(ok, timeout, 5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cpu-target", type=int, default=50)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--min", type=int, default=2)
    ap.add_argument("--max", type=int, default=10)
    # Open-loop load: a fixed request rate, so the offered CPU demand is known
    # (rps * work_ms / 1000 cores) and does not grow as pods are added.
    # Default 8 rps * 50 ms = 0.4 cores -> about 8 pods at 50 %, 5 pods at 80 %
    # of the 100m CPU request.
    ap.add_argument("--rps", type=float, default=8, help="requests per second (open loop)")
    ap.add_argument("--threads", type=int, default=16, help="sender threads")
    ap.add_argument("--work-ms", type=int, default=50, help="CPU time per request")
    ap.add_argument("--load-seconds", type=int, default=180)
    ap.add_argument("--scale-in-timeout", type=int, default=600)
    ap.add_argument("--slo-ms", type=float, default=200,
                    help="client latency objective; one request alone takes ~work_ms + 10 ms")
    args = ap.parse_args()

    setup(args.cpu_target, args.min, args.max)
    first_scale, scaled_out, scale_in = [], [], []
    try:
        for i in range(1, args.runs + 1):
            print(f"[cpu={args.cpu_target}%] run {i}/{args.runs}: waiting for {args.min} replicas ...")
            if wait_at_min(args.min, args.scale_in_timeout) is None:
                raise RuntimeError("deployment did not return to minReplicas")
            time.sleep(10)

            load = LoadProbe(path=f"/api/work?ms={args.work_ms}", rps=args.rps,
                             threads=args.threads, timeout=10).start()
            t0 = time.monotonic()
            t_first = None
            peak_desired = args.min
            t_metric = None
            slow_s = slow_idle_s = 0.0
            rows = []
            while time.monotonic() - t0 < args.load_seconds:
                cur, des, cpu = hpa_status()
                ready = ready_count()
                el = time.monotonic() - t0
                peak_desired = max(peak_desired, des)
                if t_first is None and des > args.min:
                    t_first = el
                if t_metric is None and cpu is not None and cpu > args.cpu_target:
                    t_metric = el
                # client view over the last sample interval
                now_p = time.monotonic() - load.t0
                recent = load.window(t_from=now_p - SAMPLE, t_to=now_p)
                lat = sorted(r[3] for r in recent if r[1])
                p95 = round(percentile(lat, 95), 1) if lat else None
                errs = sum(1 for r in recent if not r[1])
                interval = el - rows[-1][1] if rows else 0.0
                if (p95 is not None and p95 > args.slo_ms) or errs:
                    slow_s += interval
                    if des == cur < args.max:
                        slow_idle_s += interval
                rows.append(("load", el, des, cur, ready, cpu, p95, errs))
                print(f"  t={el:6.1f}s desired={des:2} ready={ready:2} cpu={cpu}%  client p95={p95} ms")
                time.sleep(SAMPLE)
            load.stop()
            t_stop = time.monotonic() - t0

            # time until ready pods first reached the peak desired count
            t_out = next((r[1] for r in rows if r[0] == "load" and r[4] >= peak_desired
                          and peak_desired > args.min), None)

            print("  load stopped, waiting for scale-in ...")
            t_in = None
            while time.monotonic() - t0 - t_stop < args.scale_in_timeout:
                cur, des, cpu = hpa_status()
                ready = ready_count()
                el = time.monotonic() - t0
                rows.append(("cooldown", el, des, cur, ready, cpu, None, None))
                if des == args.min and ready == args.min:
                    t_in = el - t_stop
                    break
                time.sleep(SAMPLE * 2.5)

            for phase, el, des, cur, ready, cpu, p95, errs in rows:
                append_csv("hpa_timeline.csv", {
                    "cpu_target": args.cpu_target, "run": i, "phase": phase,
                    "t_s": rnd(el, 1), "desired": des, "current": cur,
                    "ready": ready, "cpu_pct": cpu, "client_p95_ms": p95,
                    "client_errors": errs})

            early = load.summary(t_to=30)
            late = load.summary(t_from=max(0, args.load_seconds - 30))
            append_csv("hpa_summary.csv", {
                "timestamp": now_iso(), "cpu_target": args.cpu_target, "run": i,
                "min": args.min, "max": args.max, "peak_desired": peak_desired,
                "t_first_scale_s": rnd(t_first), "t_scaled_out_s": rnd(t_out),
                "t_scale_in_s": rnd(t_in), "requests": len(load.records),
                "errors": sum(1 for r in load.records if not r[1]),
                "p95_first30s_ms": early["p95_ms"], "p95_last30s_ms": late["p95_ms"],
                "slo_ms": args.slo_ms, "t_metric_above_s": rnd(t_metric),
                "slow_s": rnd(slow_s), "slow_hpa_idle_s": rnd(slow_idle_s)})
            first_scale.append(t_first)
            scaled_out.append(t_out)
            scale_in.append(t_in)
            print(f"  first scale-up decision {rnd(t_first)} s, reached {peak_desired} ready at "
                  f"{rnd(t_out)} s, back to {args.min} after {rnd(t_in)} s; "
                  f"p95 {early['p95_ms']} -> {late['p95_ms']} ms")
            print(f"  HPA saw CPU above target at {rnd(t_metric)} s; client slower than "
                  f"{args.slo_ms:g} ms for {slow_s:.0f} s, {slow_idle_s:.0f} s of it with the HPA idle")
    finally:
        print("Removing HPA and restoring 3 replicas ...")
        kubectl("delete", "hpa", "api", "--ignore-not-found")
        kubectl("scale", "deployment", "api", "--replicas=3")

    print_stats("time to first scale-up decision (s)", first_scale)
    print_stats("time until peak replicas ready (s)", scaled_out)
    print_stats("scale-in time after load stops (s)", scale_in)


if __name__ == "__main__":
    main()
