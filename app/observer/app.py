"""Observer: reads the cluster state from the Kubernetes API for the dashboard and
offers a few demo actions (delete a pod, break a container, rolling update, load, HPA).

It runs inside the cluster and authenticates with its own ServiceAccount token;
what it may do is limited by the RBAC rules in k8s/25-observer.yaml.

  GET  /cluster/state                 everything the dashboard draws, as one JSON
  POST /cluster/actions/delete-pod    {"pod": "<name>"}
  POST /cluster/actions/break         {"pod": "<api pod name>"}   liveness will fail
  POST /cluster/actions/rollout       switch the api image 1.0 <-> 2.0
  POST /cluster/actions/scale         {"replicas": N}
  POST /cluster/actions/hpa           {"enabled": true|false, "cpu_target": 50}
  POST /cluster/actions/load          {"running": true|false, "rps": 8, "work_ms": 50}
"""
import os
import threading
import time
from datetime import datetime, timezone

import requests
from flask import Flask, jsonify, request

NS = os.environ.get("NAMESPACE", "k8s-lab")
API = "https://kubernetes.default.svc"
SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
ACTIONS_ENABLED = os.environ.get("ENABLE_ACTIONS", "1") == "1"
SELF_POD = os.environ.get("POD_NAME", "")
API_IMAGES = ["cloudproj/api:1.0", "cloudproj/api:2.0"]
API_SERVICE = os.environ.get("API_SERVICE", "http://api:8080")

app = Flask(__name__)
http = requests.Session()


# --------------------------------------------------------------------------- Kubernetes API

def k8s(method, path, body=None, content_type="application/json"):
    with open(f"{SA_DIR}/token") as f:  # re-read: the token is rotated by the kubelet
        token = f.read()
    resp = http.request(
        method, API + path, json=body, timeout=5, verify=f"{SA_DIR}/ca.crt",
        headers={"Authorization": f"Bearer {token}", "Content-Type": content_type})
    resp.raise_for_status()
    return resp.json()


CORE = f"/api/v1/namespaces/{NS}"
APPS = f"/apis/apps/v1/namespaces/{NS}"
HPA = f"/apis/autoscaling/v2/namespaces/{NS}/horizontalpodautoscalers"
MERGE = "application/merge-patch+json"
STRATEGIC = "application/strategic-merge-patch+json"


def parse_cpu(q):
    """Kubernetes CPU quantity -> millicores."""
    if q.endswith("n"):
        return int(q[:-1]) / 1e6
    if q.endswith("u"):
        return int(q[:-1]) / 1e3
    if q.endswith("m"):
        return float(q[:-1])
    return float(q) * 1000


def parse_mem(q):
    """Kubernetes memory quantity -> MiB."""
    units = {"Ki": 1 / 1024, "Mi": 1, "Gi": 1024, "K": 1 / 1048.576, "M": 1 / 1.048576}
    for suffix, factor in units.items():
        if q.endswith(suffix):
            return float(q[:-len(suffix)]) * factor
    return float(q) / 1048576


def age_seconds(ts):
    if not ts:
        return None
    t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return round((datetime.now(timezone.utc) - t).total_seconds())


def is_ready(obj):
    return any(c["type"] == "Ready" and c["status"] == "True"
               for c in obj.get("status", {}).get("conditions", []))


def pod_state(pod, node_ready):
    """One word for the dashboard; see the legend in the UI."""
    if pod["metadata"].get("deletionTimestamp"):
        return "Terminating"
    status = pod.get("status", {})
    containers = status.get("containerStatuses", [])
    for c in containers:
        waiting = c.get("state", {}).get("waiting")
        if waiting and waiting.get("reason") in (
                "CrashLoopBackOff", "ErrImagePull", "ImagePullBackOff",
                "CreateContainerConfigError", "RunContainerError"):
            return "Crashing"
    if not node_ready:
        return "Unreachable"
    if status.get("phase") == "Pending":
        return "Pending"
    if status.get("phase") == "Failed":
        return "Failed"
    if is_ready(pod):
        return "Ready"
    if any(not c.get("started", False) for c in containers):
        return "Starting"
    return "NotReady"


# --------------------------------------------------------------------------- state

_metrics = {"at": 0.0, "pods": {}, "nodes": {}}
_state = {"at": 0.0, "data": None}
_lock = threading.Lock()


def refresh_metrics():
    if time.monotonic() - _metrics["at"] < 5:
        return
    _metrics["at"] = time.monotonic()
    try:
        pods = k8s("GET", f"/apis/metrics.k8s.io/v1beta1/namespaces/{NS}/pods")
        _metrics["pods"] = {
            p["metadata"]["name"]: (
                sum(parse_cpu(c["usage"]["cpu"]) for c in p["containers"]),
                sum(parse_mem(c["usage"]["memory"]) for c in p["containers"]))
            for p in pods["items"]}
        nodes = k8s("GET", "/apis/metrics.k8s.io/v1beta1/nodes")
        _metrics["nodes"] = {
            n["metadata"]["name"]: (parse_cpu(n["usage"]["cpu"]), parse_mem(n["usage"]["memory"]))
            for n in nodes["items"]}
    except requests.RequestException:
        pass  # metrics-server not ready yet; keep the last values


def build_state():
    refresh_metrics()
    nodes_raw = k8s("GET", "/api/v1/nodes")["items"]
    nodes = []
    for n in nodes_raw:
        name = n["metadata"]["name"]
        labels = n["metadata"].get("labels", {})
        cpu, mem = _metrics["nodes"].get(name, (None, None))
        nodes.append({
            "name": name,
            "role": "control-plane" if "node-role.kubernetes.io/control-plane" in labels else "worker",
            "ready": is_ready(n),
            "cpu_m": cpu and round(cpu), "mem_mi": mem and round(mem),
            "cpu_capacity_m": round(parse_cpu(n["status"]["capacity"]["cpu"])),
        })
    nodes.sort(key=lambda n: (n["role"] != "control-plane", n["name"]))
    node_ready = {n["name"]: n["ready"] for n in nodes}

    pods = []
    for p in k8s("GET", f"{CORE}/pods")["items"]:
        name = p["metadata"]["name"]
        node = p["spec"].get("nodeName")
        image = p["spec"]["containers"][0]["image"]
        cpu, mem = _metrics["pods"].get(name, (None, None))
        pods.append({
            "name": name,
            "app": p["metadata"].get("labels", {}).get("app", "?"),
            "node": node,
            "state": pod_state(p, node_ready.get(node, True)),
            "restarts": sum(c.get("restartCount", 0)
                            for c in p.get("status", {}).get("containerStatuses", [])),
            "version": image.rsplit(":", 1)[-1],
            "age_s": age_seconds(p["metadata"].get("creationTimestamp")),
            "cpu_m": cpu and round(cpu), "mem_mi": mem and round(mem),
            "is_observer": name == SELF_POD,
        })
    pods.sort(key=lambda p: (p["app"], p["name"]))

    deployments = []
    for d in k8s("GET", f"{APPS}/deployments")["items"]:
        st, strat = d.get("status", {}), d["spec"].get("strategy", {})
        ru = strat.get("rollingUpdate") or {}
        deployments.append({
            "name": d["metadata"]["name"],
            "desired": d["spec"].get("replicas", 0),
            "total": st.get("replicas", 0),  # includes old-version pods during an update
            "ready": st.get("readyReplicas", 0),
            "updated": st.get("updatedReplicas", 0),
            "available": st.get("availableReplicas", 0),
            "strategy": strat.get("type"),
            "max_surge": ru.get("maxSurge"), "max_unavailable": ru.get("maxUnavailable"),
            "image": d["spec"]["template"]["spec"]["containers"][0]["image"],
        })
    deployments.sort(key=lambda d: d["name"])

    hpa = None
    for h in k8s("GET", HPA)["items"]:
        st = h.get("status", {})
        current = None
        for m in st.get("currentMetrics") or []:
            if m.get("resource", {}).get("name") == "cpu":
                current = m["resource"]["current"].get("averageUtilization")
        hpa = {
            "target": h["spec"]["scaleTargetRef"]["name"],
            "min": h["spec"].get("minReplicas", 1), "max": h["spec"]["maxReplicas"],
            "current": st.get("currentReplicas"), "desired": st.get("desiredReplicas"),
            "cpu_target": h["spec"]["metrics"][0]["resource"]["target"]["averageUtilization"],
            "cpu_current": current,
        }

    events = []
    for e in k8s("GET", f"{CORE}/events?limit=300")["items"]:
        ts = e.get("lastTimestamp") or e.get("eventTime") or e["metadata"].get("creationTimestamp")
        events.append({
            "time": ts, "type": e.get("type"), "reason": e.get("reason"),
            "kind": e.get("involvedObject", {}).get("kind"),
            "name": e.get("involvedObject", {}).get("name"),
            "message": e.get("message"), "count": e.get("count", 1),
        })
    events.sort(key=lambda e: e["time"] or "", reverse=True)

    return {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "namespace": NS, "nodes": nodes, "pods": pods, "deployments": deployments,
        "hpa": hpa, "events": events[:40], "load": load.status(),
        "actions_enabled": ACTIONS_ENABLED,
    }


@app.get("/healthz")
def healthz():
    return "ok"


@app.get("/cluster/state")
def state():
    with _lock:  # several browser tabs share one snapshot instead of each querying the API
        if _state["data"] is None or time.monotonic() - _state["at"] > 0.7:
            try:
                _state["data"] = build_state()
                _state["at"] = time.monotonic()
            except requests.RequestException as e:
                return jsonify(error=f"Kubernetes API not reachable: {e}"), 503
        return jsonify(_state["data"])


# --------------------------------------------------------------------------- load generator

class Load:
    """Fixed-rate (open loop) CPU load against the api Service."""

    def __init__(self):
        self.running = False
        self.rps, self.work_ms = 8.0, 50
        self.sent = self.errors = 0
        self._stop = threading.Event()
        self._threads = []

    def start(self, rps, work_ms, threads=16):
        self.stop()
        self.rps, self.work_ms = rps, work_ms
        self.sent = self.errors = 0
        self._stop = threading.Event()
        self.running = True
        self._threads = [threading.Thread(target=self._run, args=(self._stop, threads), daemon=True)
                         for _ in range(threads)]
        for t in self._threads:
            t.start()

    def stop(self):
        self._stop.set()
        self.running = False

    def _run(self, stop, threads):
        interval = threads / self.rps
        next_at = time.monotonic()
        while not stop.is_set():
            try:
                ok = requests.get(f"{API_SERVICE}/api/work?ms={self.work_ms}", timeout=10).ok
            except requests.RequestException:
                ok = False
            self.sent += 1
            self.errors += 0 if ok else 1
            next_at += interval
            delay = next_at - time.monotonic()
            if delay > 0:
                stop.wait(delay)
            else:
                next_at = time.monotonic()

    def status(self):
        return {"running": self.running, "rps": self.rps, "work_ms": self.work_ms,
                "sent": self.sent, "errors": self.errors}


load = Load()


# --------------------------------------------------------------------------- actions

def action(fn):
    def wrapper():
        if not ACTIONS_ENABLED:
            return jsonify(error="actions are disabled"), 403
        try:
            return jsonify(ok=True, message=fn(request.get_json(silent=True) or {}))
        except requests.HTTPError as e:
            return jsonify(error=f"Kubernetes API refused: {e.response.status_code} "
                                 f"{e.response.json().get('message', '')}"), 502
        except (requests.RequestException, KeyError, ValueError) as e:
            return jsonify(error=str(e)), 400
    wrapper.__name__ = fn.__name__
    return wrapper


@app.post("/cluster/actions/delete-pod")
@action
def delete_pod(body):
    name = body["pod"]
    if name == SELF_POD:
        raise ValueError("the observer will not delete itself")
    k8s("DELETE", f"{CORE}/pods/{name}")
    return f"pod {name} deleted"


@app.post("/cluster/actions/break")
@action
def break_container(body):
    pod = k8s("GET", f"{CORE}/pods/{body['pod']}")
    if pod["metadata"].get("labels", {}).get("app") != "api":
        raise ValueError("only api pods can be broken")
    requests.post(f"http://{pod['status']['podIP']}:8080/api/break", timeout=3).raise_for_status()
    return f"{body['pod']}: /healthz now returns 500; the liveness probe will restart it"


@app.post("/cluster/actions/rollout")
@action
def rollout(body):
    dep = k8s("GET", f"{APPS}/deployments/api")
    old = dep["spec"]["template"]["spec"]["containers"][0]["image"]
    new = API_IMAGES[1] if old == API_IMAGES[0] else API_IMAGES[0]
    k8s("PATCH", f"{APPS}/deployments/api", content_type=STRATEGIC, body={
        "spec": {"template": {"spec": {"containers": [{"name": "api", "image": new}]}}}})
    return f"rolling update started: {old} -> {new}"


@app.post("/cluster/actions/scale")
@action
def scale(body):
    replicas = int(body["replicas"])
    if not 1 <= replicas <= 10:
        raise ValueError("replicas must be between 1 and 10")
    k8s("PATCH", f"{APPS}/deployments/api", content_type=MERGE, body={"spec": {"replicas": replicas}})
    return f"api scaled to {replicas} replicas"


@app.post("/cluster/actions/hpa")
@action
def hpa(body):
    if not body.get("enabled"):
        try:
            k8s("DELETE", f"{HPA}/api")
        except requests.HTTPError as e:
            if e.response.status_code != 404:
                raise
        k8s("PATCH", f"{APPS}/deployments/api", content_type=MERGE, body={"spec": {"replicas": 3}})
        return "HPA removed; api back to 3 replicas"
    target = int(body.get("cpu_target", 50))
    if not 10 <= target <= 95:
        raise ValueError("cpu_target must be between 10 and 95")
    spec = {
        "scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "api"},
        "minReplicas": 2, "maxReplicas": 10,
        "metrics": [{"type": "Resource", "resource": {
            "name": "cpu", "target": {"type": "Utilization", "averageUtilization": target}}}],
        "behavior": {"scaleUp": {"stabilizationWindowSeconds": 0},
                     "scaleDown": {"stabilizationWindowSeconds": 60}},
    }
    try:
        k8s("POST", HPA, body={"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
                               "metadata": {"name": "api"}, "spec": spec})
    except requests.HTTPError as e:
        if e.response.status_code != 409:
            raise
        k8s("PATCH", f"{HPA}/api", content_type=MERGE, body={"spec": spec})
    return f"HPA enabled: 2-10 replicas, CPU target {target}%"


@app.post("/cluster/actions/load")
@action
def set_load(body):
    if not body.get("running"):
        load.stop()
        return "load stopped"
    rps, work_ms = float(body.get("rps", 8)), int(body.get("work_ms", 50))
    if not (0 < rps <= 50 and 1 <= work_ms <= 500):
        raise ValueError("rps must be 1-50 and work_ms 1-500")
    load.start(rps, work_ms)
    return f"load started: {rps:g} req/s x {work_ms} ms = {rps * work_ms / 1000:.2f} CPU cores"
