"use strict";
// Dashboard logic: polls /cluster/state once per second, draws nodes and pods,
// sends real client traffic to /api/hit, and narrates changes between snapshots.

const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
};
const clock = (d = new Date()) => d.toLocaleTimeString("en-GB");
const shortName = (name) => name.split("-").pop();
const podColor = (name) => {
  let h = 0;
  for (const c of name) h = (h * 31 + c.charCodeAt(0)) % 360;
  return `hsl(${h} 65% 48%)`;
};

async function getJSON(url, timeoutMs, options = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(url, { ...options, signal: ctrl.signal, cache: "no-store" });
    const body = await res.json().catch(() => ({}));
    return { ok: res.ok, status: res.status, body };
  } finally {
    clearTimeout(timer);
  }
}

// ------------------------------------------------------------------ cluster map

const podEls = new Map(); // pod name -> element

function renderNodes(state) {
  const root = $("nodes");
  for (const node of state.nodes) {
    let box = root.querySelector(`[data-node="${node.name}"]`);
    if (!box) {
      box = el("div", "node");
      box.dataset.node = node.name;
      const head = el("div", "node-head");
      head.append(el("span", "node-name", node.name), el("span", "node-role", node.role),
                  el("span", "node-status"));
      box.append(head, el("div", "node-meta"), el("div", "pods"));
      root.append(box);
    }
    box.classList.toggle("down", !node.ready);
    box.querySelector(".node-status").textContent = node.ready ? "Ready" : "NotReady";
    const count = state.pods.filter((p) => p.node === node.name).length;
    const cpu = node.cpu_m == null ? "" : ` · CPU ${(node.cpu_m / 1000).toFixed(2)} of ${node.cpu_capacity_m / 1000} cores`;
    box.querySelector(".node-meta").textContent = `${count} pod${count === 1 ? "" : "s"} in k8s-lab${cpu}`;
  }

  const seen = new Set();
  for (const pod of state.pods) {
    if (!pod.node) continue; // not scheduled yet
    seen.add(pod.name);
    let card = podEls.get(pod.name);
    if (!card) {
      card = buildPod(pod);
      podEls.set(pod.name, card);
    }
    const target = root.querySelector(`[data-node="${pod.node}"] .pods`);
    if (target && card.parentElement !== target) target.append(card);
    updatePod(card, pod);
  }
  for (const [name, card] of podEls) {
    if (!seen.has(name)) { card.remove(); podEls.delete(name); }
  }
}

function buildPod(pod) {
  const card = el("div", "pod");
  card.title = pod.name;
  const mid = el("div");
  mid.append(el("div", "name", shortName(pod.name)), el("div", "state"));
  const acts = el("div", "acts");
  if (!pod.is_observer) {
    const kill = el("button", "danger", "kill");
    kill.title = "Delete this pod. Its ReplicaSet will create a replacement.";
    kill.onclick = () => act("delete-pod", { pod: pod.name });
    acts.append(kill);
  }
  if (pod.app === "api") {
    const brk = el("button", "danger", "break");
    brk.title = "Make /healthz fail. The liveness probe will restart the container.";
    brk.onclick = () => act("break", { pod: pod.name });
    acts.append(brk);
  }
  card.append(el("span", `app ${pod.app}`, pod.app), mid, el("div", "right"), acts);
  return card;
}

function updatePod(card, pod) {
  card.className = `pod ${pod.state}`;
  card.querySelector(".state").textContent = pod.state + (pod.age_s != null && pod.age_s < 120 ? ` · ${pod.age_s}s old` : "");
  const right = card.querySelector(".right");
  right.replaceChildren();
  if (pod.restarts) right.append(el("span", "restarts", `↻${pod.restarts} `));
  if (pod.cpu_m != null) right.append(el("span", "", `${pod.cpu_m}m `));
  if (pod.app === "api") right.append(el("span", `ver ${pod.version === "2.0" ? "v2" : ""}`, `v${pod.version}`));
}

// ------------------------------------------------------------------ workloads

function renderWorkloads(state) {
  const table = $("deployments");
  table.replaceChildren();
  const head = el("tr");
  for (const h of ["Deployment", "Ready", "Updated", "Strategy"]) head.append(el("th", "", h));
  table.append(head);
  for (const d of state.deployments) {
    const tr = el("tr");
    const strategy = d.strategy === "RollingUpdate"
      ? `Rolling (surge ${d.max_surge}, unavail ${d.max_unavailable})` : d.strategy;
    for (const v of [d.name, `${d.ready}/${d.desired}`, `${d.updated}/${d.desired}`, strategy]) tr.append(el("td", "", v));
    table.append(tr);
  }

  const hpa = $("hpa");
  hpa.replaceChildren();
  if (state.hpa) {
    const h = state.hpa;
    const cur = h.cpu_current == null ? "waiting for metrics" : `${h.cpu_current}%`;
    hpa.append(el("div", "", `HPA on ${h.target}: ${h.current ?? "?"} → ${h.desired ?? "?"} replicas (min ${h.min}, max ${h.max})`));
    const bar = el("div", "bar");
    const fill = el("i");
    fill.style.width = `${Math.min(100, (h.cpu_current || 0) / 2)}%`; // bar spans 0-200 %
    const mark = el("u");
    mark.style.left = `${h.cpu_target / 2}%`;
    bar.append(fill, mark);
    hpa.append(bar, el("div", "hint", `CPU now ${cur} of request · target ${h.cpu_target}% (red line)`));
  } else {
    hpa.append(el("div", "hint", "No autoscaler: the replica count is fixed."));
  }

  const l = state.load;
  $("load").textContent = l.running
    ? `Load generator: ${l.rps} req/s × ${l.work_ms} ms CPU each ≈ ${(l.rps * l.work_ms / 1000).toFixed(2)} cores · sent ${l.sent}, failed ${l.errors}`
    : "Load generator: off";
  $("btnLoad").textContent = l.running ? "Stop CPU load" : "Start CPU load";
  $("btnLoad").classList.toggle("on", l.running);
  $("btnHpa").textContent = state.hpa ? "Disable autoscaler (HPA)" : "Enable autoscaler (HPA)";
  $("btnHpa").classList.toggle("on", !!state.hpa);
  $("btnScale").disabled = $("replicas").disabled = !!state.hpa;
}

function renderEvents(state) {
  const list = $("events");
  list.replaceChildren();
  for (const e of state.events.slice(0, 25)) {
    const li = el("li", e.type === "Warning" ? "Warning" : "");
    const t = el("time", "", e.time ? clock(new Date(e.time)) : "");
    li.append(t, el("span", "reason", `${e.reason} `),
              el("span", "", `${(e.kind || "").toLowerCase()}/${shortName(e.name || "")}: ${e.message || ""}`));
    list.append(li);
  }
}

// ------------------------------------------------------------------ narrator

let prev = null;
let actionAt = null;      // when the user last triggered something
let rolloutStart = null;

function say(text, cls = "info") {
  const li = el("li", cls);
  const since = actionAt ? ` +${((Date.now() - actionAt) / 1000).toFixed(0)}s` : "";
  li.append(el("time", "", clock() + since), el("span", "", text));
  const list = $("story");
  list.prepend(li);
  while (list.children.length > 60) list.lastChild.remove();
}

function narrate(state) {
  if (!prev) { prev = state; return; }
  const before = new Map(prev.pods.map((p) => [p.name, p]));
  const now = new Map(state.pods.map((p) => [p.name, p]));

  for (const n of state.nodes) {
    const old = prev.nodes.find((x) => x.name === n.name);
    if (old && old.ready && !n.ready) say(`Node ${n.name} stopped reporting: marked NotReady. Its pods are unreachable and will be evicted after their toleration time.`, "badline");
    if (old && !old.ready && n.ready) say(`Node ${n.name} is Ready again.`, "good");
  }
  for (const [name, p] of now) {
    const old = before.get(name);
    const id = `${p.app} pod ${shortName(name)}`;
    if (!old) {
      const where = p.node || "(not scheduled yet)";
      const api = state.deployments.find((d) => d.name === "api");
      const updating = p.app === "api" && api && api.updated < api.total;
      say(updating || (p.app === "api" && rolloutStart)
        ? `New ${id} (v${p.version}) created on ${where} as part of the update.`
        : `New ${id} created on ${where} by its ReplicaSet to reach the desired replica count.`);
      continue;
    }
    if (p.restarts > old.restarts) say(`Container in ${id} was restarted by the kubelet (restart #${p.restarts}).`, "badline");
    if (old.state === p.state) continue;
    if (p.state === "Ready") say(`${id} is Ready and receives traffic${p.age_s != null && p.age_s < 300 ? ` (${p.age_s}s after creation)` : ""}.`, "good");
    else if (p.state === "Terminating") say(`${id} is terminating (removed from the Service, then stopped).`);
    else if (p.state === "NotReady") say(`${id} failed its readiness check: removed from the Service, no traffic.`, "badline");
    else if (p.state === "Crashing") say(`${id} keeps crashing; Kubernetes retries with increasing back-off.`, "badline");
    else if (p.state === "Unreachable") say(`${id} is on an unreachable node.`, "badline");
    else if (p.state === "Starting") say(`${id} is starting; the startup probe has not passed yet.`);
  }
  for (const [name, p] of before) if (!now.has(name)) say(`${p.app} pod ${shortName(name)} is gone.`);

  for (const d of state.deployments) {
    const old = prev.deployments.find((x) => x.name === d.name);
    if (!old) continue;
    if (old.image !== d.image) { rolloutStart = Date.now(); say(`Deployment ${d.name}: image changed to ${d.image}. Update started (${d.strategy}).`); }
    if (old.desired !== d.desired) say(`Deployment ${d.name}: desired replicas ${old.desired} → ${d.desired}${state.hpa ? " (decided by the HPA)" : ""}.`);
    const done = (x) => x.total === x.desired && x.updated === x.desired && x.ready === x.desired && x.available === x.desired;
    if (d.name === "api" && rolloutStart && done(d) && !done(old)) {
      say(`Update of ${d.name} finished in about ${((Date.now() - rolloutStart) / 1000).toFixed(0)} s; all pods run ${d.image}.`, "good");
      rolloutStart = null;
    }
  }
  if (state.hpa && !prev.hpa) say(`HPA created: keeps average CPU near ${state.hpa.cpu_target}% using ${state.hpa.min}-${state.hpa.max} replicas.`);
  if (!state.hpa && prev.hpa) say("HPA removed.");
  if (state.hpa && prev.hpa && state.hpa.desired !== prev.hpa.desired && state.hpa.cpu_current != null)
    say(`HPA: CPU ${state.hpa.cpu_current}% vs target ${state.hpa.cpu_target}% → wants ${state.hpa.desired} replicas.`);
  prev = state;
}

// ------------------------------------------------------------------ polling

async function poll() {
  const conn = $("conn");
  try {
    const { ok, body } = await getJSON("/cluster/state", 3000);
    if (!ok) throw new Error(body.error || "observer error");
    conn.textContent = `live · ${clock()}`;
    conn.className = "pill ok";
    renderNodes(body);
    renderWorkloads(body);
    renderEvents(body);
    narrate(body);
  } catch (e) {
    conn.textContent = "connection lost – retrying";
    conn.className = "pill bad";
  }
  setTimeout(poll, 1000);
}

// ------------------------------------------------------------------ client traffic

const hits = []; // {t, ok, pod, ms}

async function hit() {
  const t0 = performance.now();
  let rec = { t: Date.now(), ok: false, pod: null, ms: 0 };
  try {
    const { ok, body } = await getJSON("/api/hit", 2000);
    rec.ok = ok;
    rec.pod = body.pod || null;
  } catch (e) { /* timeout or network error counts as a failed request */ }
  rec.ms = performance.now() - t0;
  hits.push(rec);
  while (hits.length > 600) hits.shift();

  const sq = el("div", "sq" + (rec.ok ? "" : " err"));
  sq.title = rec.ok ? `${clock(new Date(rec.t))} ${rec.pod} ${rec.ms.toFixed(0)} ms` : `${clock(new Date(rec.t))} FAILED`;
  if (rec.ok) sq.style.background = podColor(rec.pod);
  const strip = $("traffic");
  strip.append(sq);
  while (strip.children.length > 240) strip.firstChild.remove();
}

function renderTrafficStats() {
  const recent = hits.filter((h) => h.t > Date.now() - 60000);
  if (!recent.length) return;
  const okOnes = recent.filter((h) => h.ok);
  $("okRate").textContent = `${(100 * okOnes.length / recent.length).toFixed(1)}%`;
  $("errCount").textContent = recent.length - okOnes.length;
  const lat = okOnes.map((h) => h.ms).sort((a, b) => a - b);
  $("latency").textContent = lat.length ? `${lat[Math.floor(lat.length / 2)].toFixed(0)} ms` : "–";
  const share = new Map();
  for (const h of okOnes) share.set(h.pod, (share.get(h.pod) || 0) + 1);
  const box = $("share");
  box.replaceChildren();
  for (const [pod, n] of [...share].sort()) {
    const s = el("span");
    const dot = el("i", "dot");
    dot.style.background = podColor(pod);
    s.append(dot, document.createTextNode(`${shortName(pod)} ${Math.round(100 * n / okOnes.length)}%`));
    box.append(s);
  }
}

// ------------------------------------------------------------------ actions

async function act(name, payload) {
  const toast = $("toast");
  actionAt = Date.now();
  try {
    const { ok, body } = await getJSON(`/cluster/actions/${name}`, 8000, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload || {}),
    });
    toast.className = ok ? "toast" : "toast err";
    toast.textContent = ok ? body.message : (body.error || "action failed");
    if (ok) say(`You: ${body.message}`);
  } catch (e) {
    toast.className = "toast err";
    toast.textContent = "action failed: no answer from the observer";
  }
}

$("btnRollout").onclick = () => act("rollout");
$("btnLoad").onclick = () => act("load", { running: !(prev && prev.load.running), rps: 8, work_ms: 50 });
$("btnHpa").onclick = () => act("hpa", { enabled: !(prev && prev.hpa), cpu_target: 50 });
$("btnScale").onclick = () => act("scale", { replicas: Number($("replicas").value) });

poll();
setInterval(hit, 250);
setInterval(renderTrafficStats, 1000);
