"""Small demo API used for the Kubernetes orchestration experiments.

Endpoints
  GET  /healthz    liveness: 200 while the process is healthy, 500 after /api/break
  GET  /readyz     readiness: 200 only if Redis answers
  GET  /api/hit    increments a shared Redis counter, returns version + pod name
  GET  /api/work   burns CPU for ?ms=N milliseconds (used to trigger the HPA)
  POST /api/break  makes /healthz fail so the liveness probe restarts the container
                   (enabled only when ALLOW_BREAK=1)
"""
import hashlib
import os
import socket
import time

import redis
from flask import Flask, jsonify, request

VERSION = os.environ.get("APP_VERSION", "dev")
POD = os.environ.get("POD_NAME", socket.gethostname())
ALLOW_BREAK = os.environ.get("ALLOW_BREAK", "0") == "1"
MAX_WORK_MS = 2000

r = redis.Redis(
    host=os.environ.get("REDIS_HOST", "redis"),
    port=int(os.environ.get("REDIS_PORT", "6379")),
    socket_timeout=1,
    socket_connect_timeout=1,
)

app = Flask(__name__)
state = {"healthy": True}


@app.get("/healthz")
def healthz():
    if state["healthy"]:
        return "ok", 200
    return "broken", 500


@app.get("/readyz")
def readyz():
    try:
        r.ping()
        return "ready", 200
    except redis.RedisError:
        return "redis unavailable", 503


@app.get("/api/hit")
def hit():
    try:
        count = r.incr("hits")
    except redis.RedisError:
        return jsonify(error="redis unavailable", version=VERSION, pod=POD), 503
    return jsonify(version=VERSION, pod=POD, count=count)


@app.get("/api/work")
def work():
    ms = min(max(int(request.args.get("ms", "50")), 1), MAX_WORK_MS)
    deadline = time.perf_counter() + ms / 1000
    digest = b"x"
    while time.perf_counter() < deadline:
        digest = hashlib.sha256(digest).digest()
    return jsonify(version=VERSION, pod=POD, ms=ms)


@app.post("/api/break")
def break_me():
    if not ALLOW_BREAK:
        return "disabled", 403
    state["healthy"] = False
    return "liveness will now fail", 200
