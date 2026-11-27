"""Rolling update experiment.

Switches the api image between cloudproj/api:1.0 and :2.0 while a client keeps
calling the app, and measures rollout time, failed requests and how long both
versions were served at the same time.

Variants (applied on top of k8s/20-api.yaml)
  rolling   baseline: RollingUpdate maxSurge=1 maxUnavailable=0, probes + preStop
  noprobe   same strategy, but without startup/readiness probes and preStop hook
  recreate  Recreate strategy (all old pods stop before new ones start)
  fast      RollingUpdate maxSurge=100% maxUnavailable=0 (all new pods at once)

Example
  python scripts/exp_rolling.py --variant rolling --runs 5
"""
import argparse
import json
import time

from lib import (API_YAML, K8sView, LoadProbe, append_csv, compare_views, kjson, kubectl, now_iso, print_stats, rnd,
                 rollout_wait, wait_all_api_ready)

IMAGES = ["cloudproj/api:1.0", "cloudproj/api:2.0"]

PATCHES = {
    "rolling": None,
    "noprobe": ("json", json.dumps([
        {"op": "remove", "path": "/spec/template/spec/containers/0/startupProbe"},
        {"op": "remove", "path": "/spec/template/spec/containers/0/readinessProbe"},
        {"op": "remove", "path": "/spec/template/spec/containers/0/lifecycle"},
    ])),
    "recreate": ("merge", json.dumps(
        {"spec": {"strategy": {"type": "Recreate", "rollingUpdate": None}}})),
    "fast": ("merge", json.dumps(
        {"spec": {"strategy": {"rollingUpdate": {"maxSurge": "100%", "maxUnavailable": 0}}}})),
}


def prepare(variant):
    print(f"Preparing variant '{variant}' ...")
    kubectl("apply", "-f", API_YAML, namespaced=False)
    rollout_wait()
    patch = PATCHES[variant]
    if patch:
        kind, body = patch
        kubectl("patch", "deployment", "api", f"--type={kind}", "-p", body)
        rollout_wait()
    wait_all_api_ready()


def current_image():
    d = kjson("get", "deployment", "api")
    return d["spec"]["template"]["spec"]["containers"][0]["image"]


def mixed_window(probe, t_from, old_v, new_v):
    """Seconds between the first new-version answer and the last old-version answer."""
    recs = probe.window(t_from=t_from)
    first_new = next((r[0] for r in recs if r[4] == new_v), None)
    last_old = max((r[0] for r in recs if r[4] == old_v), default=None)
    if first_new is None or last_old is None or last_old < first_new:
        return 0.0
    return last_old - first_new


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", choices=list(PATCHES), required=True)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--rps", type=float, default=20)
    args = ap.parse_args()

    prepare(args.variant)
    durations = []
    for i in range(1, args.runs + 1):
        wait_all_api_ready()
        time.sleep(3)
        old = current_image()
        new = IMAGES[1] if old == IMAGES[0] else IMAGES[0]
        old_v, new_v = old.split(":")[1], new.split(":")[1]
        print(f"[{args.variant}] run {i}/{args.runs}: {old} -> {new}")

        probe = LoadProbe(rps=args.rps).start()
        view = K8sView(probe).start()
        time.sleep(3)
        t0 = time.monotonic()
        kubectl("set", "image", "deployment/api", f"api={new}")
        rollout_wait(timeout="600s")  # Kubernetes' verdict: "successfully rolled out"
        duration = time.monotonic() - t0
        # Kubernetes may report "rolled out" before the app really serves
        # (e.g. without readiness probes), so keep measuring until 3 s are clean.
        probe.wait_stable(clean_seconds=3.0)
        view.stop()
        probe.stop()

        t_from = t0 - probe.t0
        s = probe.summary(t_from=t_from)
        c = compare_views(probe, view, t_from, duration)
        row = {"timestamp": now_iso(), "variant": args.variant, "run": i,
               "from_image": old, "to_image": new, "rollout_s": rnd(duration),
               "mixed_versions_s": rnd(mixed_window(probe, t_from, old_v, new_v)), **s, **c}
        append_csv("rolling.csv", row)
        durations.append(duration)
        print(f"  Kubernetes: rolled out in {duration:.1f} s | client: failures until "
              f"{c['client_disrupted_s']} s, {s['errors']}/{s['requests']} failed, "
              f"{c['fp_errors']} while Kubernetes reported healthy (gap {c['gap_s']} s), "
              f"p95 {s['p95_ms']} ms")
    print_stats(f"{args.variant} rollout time (s)", durations)

    if args.variant != "rolling":
        print("Restoring baseline: kubectl apply -f k8s/20-api.yaml")
        kubectl("apply", "-f", API_YAML, namespaced=False)


if __name__ == "__main__":
    main()
