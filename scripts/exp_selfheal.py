"""Self-healing experiment.

Modes
  pod        delete one api pod; the ReplicaSet creates a replacement
  container  make one container fail its liveness probe; kubelet restarts it
  node       stop one kind worker node (docker stop); pods are evicted after
             tolerationSeconds and rescheduled on the remaining worker (kind only)

Every run records two views on the same time axis:
  Kubernetes view  readyReplicas of the api Deployment, sampled every 0.5 s
  client view      every request of a client calling the app through the frontend
and reports where they disagree (see lib.compare_views): failed requests while
Kubernetes reported all replicas ready (false positives) and failures that
continue after Kubernetes reported the recovery as complete (gap_s).

Examples
  python scripts/exp_selfheal.py --mode pod --runs 5
  python scripts/exp_selfheal.py --mode container --runs 5
  python scripts/exp_selfheal.py --mode node --runs 3 --toleration 30
  python scripts/exp_selfheal.py --mode node --runs 3 --toleration 300
"""
import argparse
import os
import subprocess
import time

from lib import (API_YAML, K8sView, LoadProbe, api_pods, compare_views, append_csv, desired_replicas, is_ready, kjson,
                 kubectl, now_iso, pod_name, print_stats, restart_count, rnd,
                 rollout_wait, wait_all_api_ready)

KIND_CLUSTER = os.environ.get("KIND_CLUSTER", "k8s-lab")
POLL = 0.25


def start_views():
    probe = LoadProbe().start()
    view = K8sView(probe).start()
    time.sleep(2)  # baseline before the failure
    return probe, view


def finish(probe, view, t0, k8s_ok):
    """Keep measuring until the client has seen 3 s without errors, then compare views."""
    probe.wait_stable(clean_seconds=3.0, timeout=180)
    view.stop()
    probe.stop()
    t_from = t0 - probe.t0
    return {**probe.summary(t_from=t_from), **compare_views(probe, view, t_from, k8s_ok)}


def run_pod(timeout):
    desired = desired_replicas()
    before = {pod_name(p) for p in api_pods()}
    victim = sorted(before)[0]
    probe, view = start_views()
    t0 = time.monotonic()
    kubectl("delete", "pod", victim, "--wait=false")
    t_new = t_ready = None
    while time.monotonic() - t0 < timeout:
        pods = api_pods()
        new = [p for p in pods if pod_name(p) not in before]
        el = time.monotonic() - t0
        if new and t_new is None:
            t_new = el
        if new and all(is_ready(p) for p in new) and sum(map(is_ready, pods)) >= desired:
            t_ready = el
            break
        time.sleep(POLL)
    return {"victim": victim, "t_detect_s": 0.0, "t_replacement_s": rnd(t_new),
            "t_recovered_s": rnd(t_ready), **finish(probe, view, t0, t_ready)}


def run_container(timeout):
    # Kubelet delays repeated restarts of the same container (CrashLoopBackOff,
    # 10 s doubling up to 5 min), so always break a container that has never
    # restarted; if none is left, roll the Deployment to get fresh pods.
    pods = api_pods()
    if min(restart_count(p) for p in pods) > 0:
        print("  all api containers have restarted before; rolling fresh pods ...")
        kubectl("rollout", "restart", "deployment/api")
        rollout_wait()
        wait_all_api_ready()
        time.sleep(3)
        pods = api_pods()
    victim = min(pods, key=lambda p: (restart_count(p), pod_name(p)))
    r0 = restart_count(victim)
    victim = pod_name(victim)
    probe, view = start_views()
    t0 = time.monotonic()
    kubectl("exec", victim, "-c", "api", "--", "python", "-c",
            "import urllib.request as u;"
            "u.urlopen(u.Request('http://127.0.0.1:8080/api/break', method='POST'))")
    t_restart = t_ready = None
    while time.monotonic() - t0 < timeout:
        p = kjson("get", "pod", victim)
        el = time.monotonic() - t0
        if t_restart is None and restart_count(p) > r0:
            t_restart = el
        if t_restart is not None and is_ready(p):
            t_ready = el
            break
        time.sleep(POLL)
    return {"victim": victim, "t_detect_s": rnd(t_restart), "t_replacement_s": rnd(t_restart),
            "t_recovered_s": rnd(t_ready), **finish(probe, view, t0, t_ready)}


def node_ready(name):
    node = kjson("get", "node", name, namespaced=False)
    return any(c["type"] == "Ready" and c["status"] == "True"
               for c in node["status"]["conditions"])


INCLUDE_REDIS_NODE = False  # set from --include-redis-node


def pick_victim_node():
    """A worker that runs at least one api pod. Unless INCLUDE_REDIS_NODE, skip the
    node running Redis: losing Redis makes every api pod unready (single point of
    failure), which hides the api's own recovery time."""
    redis_nodes = {p["spec"].get("nodeName")
                   for p in kjson("get", "pods", "-l", "app=redis")["items"]}
    for attempt in range(2):
        api_nodes = sorted({p["spec"]["nodeName"] for p in api_pods()})
        if INCLUDE_REDIS_NODE:
            candidates = [n for n in api_nodes if n in redis_nodes]
        else:
            candidates = [n for n in api_nodes if n not in redis_nodes]
        if candidates:
            return candidates[0]
        if attempt == 0:
            print("  no suitable node has an api pod; restarting api to spread pods ...")
            kubectl("rollout", "restart", "deployment/api")
            rollout_wait()
            wait_all_api_ready()
    raise RuntimeError("could not find a worker node to stop (see pick_victim_node)")


def run_node(timeout):
    desired = desired_replicas()
    victim_node = pick_victim_node()
    probe, view = start_views()
    t0 = time.monotonic()
    subprocess.run(["docker", "stop", victim_node], check=True, capture_output=True)
    t_notready = t_recovered = None
    try:
        while time.monotonic() - t0 < timeout:
            el = time.monotonic() - t0
            if t_notready is None and not node_ready(victim_node):
                t_notready = el
            pods = api_pods()
            healthy = [p for p in pods
                       if is_ready(p) and p["spec"].get("nodeName") != victim_node]
            if len(healthy) >= desired:
                t_recovered = el
                break
            time.sleep(1.0)
        result = {"victim": victim_node, "t_detect_s": rnd(t_notready),
                  "t_replacement_s": rnd(t_recovered), "t_recovered_s": rnd(t_recovered),
                  **finish(probe, view, t0, t_recovered)}
    finally:
        print(f"  restarting node {victim_node} ...")
        subprocess.run(["docker", "start", victim_node], check=True, capture_output=True)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline and not node_ready(victim_node):
            time.sleep(2)
    return result


def set_toleration(seconds):
    patch = ('{"spec":{"template":{"spec":{"tolerations":['
             f'{{"key":"node.kubernetes.io/not-ready","operator":"Exists","effect":"NoExecute","tolerationSeconds":{seconds}}},'
             f'{{"key":"node.kubernetes.io/unreachable","operator":"Exists","effect":"NoExecute","tolerationSeconds":{seconds}}}'
             ']}}}}')
    kubectl("patch", "deployment", "api", "--type=merge", "-p", patch)
    rollout_wait()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["pod", "container", "node"], required=True)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--timeout", type=float, default=600)
    ap.add_argument("--toleration", type=int, default=None,
                    help="node mode: tolerationSeconds to set before the runs")
    ap.add_argument("--include-redis-node", action="store_true",
                    help="node mode: stop the node that runs Redis (single point of failure test)")
    args = ap.parse_args()

    global INCLUDE_REDIS_NODE
    INCLUDE_REDIS_NODE = args.include_redis_node
    variant = "default"
    if args.mode == "node":
        if args.toleration is not None:
            set_toleration(args.toleration)
        variant = f"toleration={args.toleration if args.toleration is not None else 'manifest'}"
        if args.include_redis_node:
            variant += ",redis-node"

    fn = {"pod": run_pod, "container": run_container, "node": run_node}[args.mode]
    recovered = []
    for i in range(1, args.runs + 1):
        wait_all_api_ready()
        time.sleep(3)
        print(f"[{args.mode}] run {i}/{args.runs} ...")
        res = fn(args.timeout)
        row = {"timestamp": now_iso(), "mode": args.mode, "variant": variant, "run": i, **res}
        append_csv("selfheal.csv", row)
        recovered.append(res["t_recovered_s"])
        print(f"  Kubernetes: recovered at {res['t_recovered_s']} s | client: failures until "
              f"{res['client_disrupted_s']} s, {res['errors']}/{res['requests']} failed, "
              f"{res['fp_errors']} while Kubernetes reported healthy (gap {res['gap_s']} s)")
    print_stats(f"{args.mode} recovery time (s)", recovered)

    if args.mode == "node" and args.toleration is not None:
        print("Restoring manifest tolerations: kubectl apply -f k8s/20-api.yaml")
        kubectl("apply", "-f", API_YAML, namespaced=False)


if __name__ == "__main__":
    main()
