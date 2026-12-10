"""Click-through check of the Gemini labels in a 3D viewer: orbit/zoom/cut through a build, press Correct or Wrong,
get the accuracy figure.

  py -3.13 label_check.py                 # opens the checker in its own window (resumes where you stopped)
  py -3.13 label_check.py --figure-only   # just redraw the figure from the saved answers

The viewer is the Minecraft-Tools structureViewer (three.js, real block textures from the local Minecraft jar),
served from a small local web server (127.0.0.1 only) and opened as an Edge/Chrome app window.
Keys: Y = correct, N = wrong, S = skip (can't tell), B = back, [ and ] = lower/raise the cut-away height.
If the label is wrong you may click the right group instead of N (optional, used for the confusion list).
Sample: a fixed random set, the same number per group, from all 9 sources (builds up to 100k blocks,
excluding the check100 builds), shown round-robin over the groups so stopping early stays balanced.
Writes ../training data/clean/gemini_check/{sample.csv, answers.csv, summary.json}
and ../figures/gemini_accuracy.{png,pdf}
"""
import argparse
import csv
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent.parent                      # Minecraft-Tools root: structureViewer.py + its template
DATA = HERE.parent / "training data"
CLEAN = DATA / "clean"
OUT = CLEAN / "gemini_check"
FIG = HERE.parent / "figures" / "gemini_accuracy"
MAX_BLOCKS = 100_000
PREFETCH = 3
PANEL = 430                                     # px reserved on the right for the label panel
IDLE_STOP = 600                                 # long, because browsers throttle a minimised window's timers

NAMES = {"residential": "Residential", "tall_tower": "Tall tower", "fortification_military": "Fortification / military",
         "religious_funerary": "Religious / funerary", "civic_public": "Civic / public", "commercial": "Commercial",
         "industrial_energy": "Industrial / energy", "transport_infrastructure": "Transport infrastructure",
         "vehicle": "Vehicle", "street_furniture": "Street furniture", "recreation_sports": "Recreation / sports",
         "agricultural": "Agricultural", "landscape_decor": "Landscape / decor", "monument_landmark": "Monument / landmark",
         "discard": "Discard"}


# ── sample + answers + figure ─────────────────────────────────────────────────

def make_sample(per_group, seed):
    manifest = {f"{r['source']}:{r['id']}": r for r in csv.DictReader(open(CLEAN / "manifest.csv", encoding="utf-8"))
                if r["status"] == "kept"}
    meta = {}
    for line in open(CLEAN / "label_input.jsonl", encoding="utf-8"):
        m = json.loads(line)
        meta[str(m["id"])] = m
    skip = {r["id"] for r in csv.DictReader(open(CLEAN / "check100" / "check.csv", encoding="utf-8"))}
    by_group = defaultdict(list)
    for line in open(CLEAN / "llm_labels.jsonl", encoding="utf-8"):
        lab = json.loads(line)
        row = manifest.get(lab["id"])
        if lab["group"] in NAMES and row and int(row["blocks"]) <= MAX_BLOCKS and lab["id"] not in skip:
            by_group[lab["group"]].append(lab)
    rng = random.Random(seed)
    picks = {g: rng.sample(sorted(v, key=lambda l: l["id"]), min(per_group, len(v))) for g, v in by_group.items()}
    order = list(NAMES)
    rng.shuffle(order)
    rows = []
    for k in range(per_group):
        for g in order:
            if k < len(picks.get(g, [])):
                lab = picks[g][k]
                m, man = meta.get(lab["id"], {}), manifest[lab["id"]]
                rows.append({"id": lab["id"], "group": lab["group"], "specific": lab.get("specific", ""),
                             "style": lab.get("style", ""), "model": lab.get("model", ""),
                             "title": m.get("title", man["title"]), "category": m.get("category", ""),
                             "tags": ", ".join(map(str, m.get("tags", [])))[:300],
                             "description": m.get("description", "")[:1200], "blocks": man["blocks"],
                             "dims": f"{man['dx']}x{man['dy']}x{man['dz']}"})
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "sample.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return rows


def load_answers():
    p = OUT / "answers.csv"
    if not p.exists():
        return {}
    return {r["id"]: r for r in csv.DictReader(open(p, encoding="utf-8"))}


def save_answers(answers):
    tmp = OUT / "answers.csv.tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["id", "gemini_group", "verdict", "correct_group", "time"])
        w.writeheader()
        w.writerows(answers.values())
    tmp.replace(OUT / "answers.csv")


def wilson(k, n, z=1.96):
    if n == 0:
        return 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def make_figure(answers):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    judged = [a for a in answers.values() if a["verdict"] in ("correct", "wrong")]
    if not judged:
        print("no answers yet, no figure")
        return None
    per = defaultdict(lambda: [0, 0])
    for a in judged:
        per[a["gemini_group"]][1] += 1
        per[a["gemini_group"]][0] += a["verdict"] == "correct"
    k_all, n_all = sum(v[0] for v in per.values()), sum(v[1] for v in per.values())
    acc_all = k_all / n_all
    groups = sorted(per, key=lambda g: (per[g][0] / per[g][1], NAMES[g]))
    acc = [per[g][0] / per[g][1] for g in groups]
    lo_hi = [wilson(*per[g]) for g in groups]

    ink, ink2, grid, blue = "#0b0b0b", "#52514e", "#e1e0d9", "#2a78d6"
    plt.rcParams.update({"font.size": 9, "font.family": "DejaVu Sans"})
    fig, ax = plt.subplots(figsize=(6.5, 0.26 * len(groups) + 0.9))
    y = range(len(groups))
    ax.barh(y, [a * 100 for a in acc], height=0.62, color=blue, zorder=2)
    ax.errorbar([a * 100 for a in acc], y,
                xerr=[[(a - l) * 100 for a, (l, h) in zip(acc, lo_hi)], [(h - a) * 100 for a, (l, h) in zip(acc, lo_hi)]],
                fmt="none", ecolor=ink2, elinewidth=1, capsize=2, zorder=3)
    for i, g in enumerate(groups):
        ax.text(101.5, i, f"{per[g][0]}/{per[g][1]}", va="center", ha="left", color=ink2, fontsize=8)
    ax.axvline(acc_all * 100, color=ink, linestyle=(0, (4, 3)), linewidth=1, zorder=4)
    ax.text(acc_all * 100, len(groups) - 0.35, f" overall {acc_all:.0%} ({k_all}/{n_all})", va="bottom", ha="left",
            color=ink, fontsize=8)
    ax.set_yticks(list(y), [NAMES[g] for g in groups], color=ink)
    ax.set_xlim(0, 100)
    ax.set_ylim(-0.6, len(groups) - 0.4 + 0.5)
    ax.set_xlabel("Gemini label judged correct (%);  whiskers: 95% Wilson interval", color=ink2)
    ax.xaxis.grid(True, color=grid, linewidth=0.6, zorder=0)
    ax.tick_params(colors=ink2, length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    fig.tight_layout()
    FIG.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(FIG.with_suffix(".png"), dpi=200)
    fig.savefig(FIG.with_suffix(".pdf"))
    plt.close(fig)

    confusions = defaultdict(int)
    for a in judged:
        if a["verdict"] == "wrong" and a["correct_group"]:
            confusions[f"{a['gemini_group']} -> {a['correct_group']}"] += 1
    summary = {"checked": n_all, "correct": k_all, "accuracy": round(acc_all, 4),
               "accuracy_95ci": [round(v, 4) for v in wilson(k_all, n_all)],
               "skipped": sum(a["verdict"] == "skip" for a in answers.values()),
               "per_group": {g: {"correct": per[g][0], "checked": per[g][1]} for g in groups},
               "wrong_label_to_right_group": dict(sorted(confusions.items(), key=lambda kv: -kv[1]))}
    json.dump(summary, open(OUT / "summary.json", "w"), indent=2)
    print(f"accuracy {acc_all:.1%} ({k_all}/{n_all}); figure -> {FIG.with_suffix('.png')}", flush=True)
    return summary


# ── build -> structureViewer structure ────────────────────────────────────────

AIRISH = re.compile(r"^(air|cave_air|void_air|structure_void|jigsaw|barrier)$")


def parse_name(raw):
    """'minecraft:oak_stairs[facing=east]' / 'Green Wool' -> ('oak_stairs', {'facing': 'east'})"""
    raw = str(raw).strip()
    kv = {}
    if "[" in raw and raw.endswith("]"):
        raw, props = raw[:-1].split("[", 1)
        for pair in props.split(","):
            if "=" in pair:
                k, v = pair.split("=", 1)
                kv[k.strip()] = v.strip()
    name = raw.split(":")[-1].strip().lower().replace(" ", "_")
    return name, kv


def to_structure(blocks):
    import structureViewer as SV
    out, seen = [], set()
    for b in blocks:
        name, raw_kv = parse_name(b[3])
        pos = (int(b[0]), int(b[1]), int(b[2]))
        if AIRISH.match(name) or pos in seen:
            continue
        seen.add(pos)
        color, top = SV.base_color(name)
        if len(b) > 4 and b[4]:                  # GrabCraft gives display names plus the block's real colour
            color, top = "#" + str(b[4]).lstrip("#")[:6], None
        blk = {"x": pos[0], "y": pos[1], "z": pos[2], "n": name, "s": SV.classify_shape(name), "c": color}
        if top:
            blk["t"] = top
        kv = SV.filtered_props(raw_kv)
        if kv:
            blk["p"] = kv
        side, tp, bottom = SV.block_face_stems(name, raw_kv)
        if side:
            tex = {"s": side}
            if tp != side:
                tex["t"] = tp
            if bottom != tp:
                tex["b"] = bottom
            blk["tex"] = tex
        m6 = SV.mushroom_face_stems(name, raw_kv)
        if m6:
            blk["tex6"] = m6
        plant = SV.potted_plant_stem(name)
        if plant:
            blk["plantTex"] = plant
        out.append(blk)
    if not out:
        raise ValueError("no solid blocks")
    mx, my, mz = (min(b[k] for b in out) for k in "xyz")
    for b in out:
        b["x"] -= mx
        b["y"] -= my
        b["z"] -= mz
    s = SV.make_structure(0, out)
    return {"structure": s, "textures": SV._collect_texture_atlas([s])}


class Builds:
    """Loads + converts builds on a small thread pool, prefetching the next few so Next is instant."""

    def __init__(self, rows):
        sys.path.insert(0, str(HERE))
        sys.path.insert(0, str(TOOLS))
        import structureViewer as SV
        SV._load_jar()
        self.rows = rows
        self.manifest = {f"{r['source']}:{r['id']}": r
                         for r in csv.DictReader(open(CLEAN / "manifest.csv", encoding="utf-8"))}
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.jobs, self.lock = {}, threading.Lock()

    def _build(self, i):
        from extractor_check import load_batch
        for _, blocks in load_batch([self.manifest[self.rows[i]["id"]]]):
            return json.dumps(to_structure(blocks), separators=(",", ":")).encode()
        raise ValueError("build file not found")

    def get(self, i):
        with self.lock:
            for k in [k for k in self.jobs if not i - 2 <= k <= i + PREFETCH]:
                del self.jobs[k]
            for k in range(i, min(i + PREFETCH + 1, len(self.rows))):
                if k not in self.jobs:
                    self.jobs[k] = self.pool.submit(self._build, k)
            job = self.jobs[i]
        return job.result()


# ── page ──────────────────────────────────────────────────────────────────────

PANEL_HTML = """
<style>
  #hud { right: __PANEL__px; }
  #prevBtn, #nextBtn, #counter, #worldTitle { display: none; }
  #hint { right: __PANEL__px; }
  #pickInfo { right: calc(__PANEL__px + 16px); }
  #viewport { right: __PANEL__px; }
  #panel { position: fixed; top: 0; right: 0; bottom: 0; width: __PANEL__px; box-sizing: border-box; padding: 14px 16px;
           background: #f7f7f5; color: #0b0b0b; font: 14px Segoe UI, Arial, sans-serif; overflow-y: auto; z-index: 20;
           display: flex; flex-direction: column; gap: 8px; }
  #panel .muted { color: #52514e; font-size: 12px; }
  #glabel { font-size: 26px; font-weight: 700; line-height: 1.15; }
  #gspec { font-size: 15px; }
  #meta { background: #fff; border: 1px solid #e1e0d9; border-radius: 6px; padding: 8px 10px; font-size: 13px;
          white-space: pre-wrap; max-height: 30vh; overflow-y: auto; }
  .row { display: flex; gap: 8px; }
  .big { flex: 1; font: 700 17px Segoe UI, Arial, sans-serif; padding: 12px 6px; border-radius: 6px; cursor: pointer;
         border: 1px solid #b9b8b0; }
  #ok { background: #cdeccd; } #ok:hover { background: #b6e2b6; }
  #bad { background: #f4cccc; } #bad:hover { background: #eab6b6; }
  .small { padding: 6px 10px; border-radius: 5px; border: 1px solid #c9c8c0; background: #fff; cursor: pointer;
           font: 13px Segoe UI, Arial, sans-serif; }
  .small:hover { background: #eeeee9; }
  #groups { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; }
  #groups button { text-align: left; }
  #groups button.gem { outline: 2px solid #2a78d6; }
  #cutbox { background: #fff; border: 1px solid #e1e0d9; border-radius: 6px; padding: 6px 10px; }
  #cut { width: 100%; }
  #loading { position: fixed; left: 0; right: __PANEL__px; top: 45%; text-align: center; color: #e8e8ea;
             font: 18px Segoe UI, Arial, sans-serif; z-index: 15; pointer-events: none; }
</style>
<div id="loading">loading…</div>
<div id="panel">
  <div class="muted" id="progress"></div>
  <div class="muted">Gemini says</div>
  <div id="glabel"></div>
  <div id="gspec"></div>
  <div id="you" class="muted"></div>
  <div class="row">
    <button class="big" id="ok">&#10003; Correct (Y)</button>
    <button class="big" id="bad">&#10007; Wrong (N)</button>
  </div>
  <div class="row">
    <button class="small" id="back">&larr; Back (B)</button>
    <button class="small" id="skip">Skip / can't tell (S)</button>
    <button class="small" id="fig" style="margin-left:auto">Make figure</button>
  </div>
  <div id="cutbox">
    <div class="muted">Cut-away height (see inside): <span id="cutval"></span> &nbsp; keys [ and ]</div>
    <input type="range" id="cut" min="0" max="1" step="1" value="1">
  </div>
  <div id="meta"></div>
  <div class="muted">Optional, if wrong: click the right group (blue = Gemini's)</div>
  <div id="groups"></div>
</div>
"""

HOOK_JS = r"""
const cutPlane = new THREE.Plane(new THREE.Vector3(0, -1, 0), 1e9);
renderer.clippingPlanes = [cutPlane];
window.viewer = {
  show(s, textures) {
    Object.assign(TEXTURES, textures);
    STRUCTURES.length = 0;
    STRUCTURES.push(s);
    loadStructure(0);
  },
  setCut(level) {                       // keep blocks whose local y < level
    cutPlane.constant = group ? level + group.position.y : 1e9;
  },
};
window.dispatchEvent(new Event('viewer-ready'));
"""

APP_JS = r"""
<script>
(function () {
  const NAMES = __NAMES__;
  let rows = [], answers = {}, i = 0, maxY = 1, busy = false, viewerReady = false, pending = null;
  const $ = (id) => document.getElementById(id);

  function stats() {
    const j = Object.values(answers).filter(a => a.verdict === 'correct' || a.verdict === 'wrong');
    const ok = j.filter(a => a.verdict === 'correct').length;
    return `checked ${j.length} · correct ${ok}` + (j.length ? ` (${Math.round(100 * ok / j.length)}%)` : '');
  }

  function setCut(v) {
    $('cut').value = v;
    $('cutval').textContent = v >= maxY ? 'off (whole build)' : `${v} of ${maxY} layers`;
    if (viewerReady) window.viewer.setCut(Number(v));
  }

  async function show() {
    const r = rows[i];
    $('progress').textContent = `Build ${i + 1} / ${rows.length}  ·  ${stats()}`;
    $('glabel').textContent = NAMES[r.group];
    $('gspec').textContent = `${r.specific}  ·  style: ${r.style}`;
    const prev = answers[r.id];
    $('you').textContent = prev ? `you said: ${prev.verdict}` + (prev.correct_group ? ` → ${NAMES[prev.correct_group]}` : '') : '';
    let meta = `${r.title}\n\n${r.blocks} blocks, ${r.dims} (x·y·z)\nid: ${r.id}`;
    if (r.category) meta += `\nsite category: ${r.category}`;
    if (r.tags) meta += `\ntags: ${r.tags}`;
    if (r.description) meta += `\n\n${r.description}`;
    $('meta').textContent = meta;
    document.querySelectorAll('#groups button').forEach(b => b.classList.toggle('gem', b.dataset.g === r.group));
    $('loading').style.display = 'block';
    $('loading').textContent = 'loading…';
    const want = i;
    try {
      const res = await fetch(`/api/build?i=${i}`);
      if (want !== i) return;
      if (!res.ok) throw new Error(await res.text());
      const d = await res.json();
      if (want !== i) return;
      const bb = d.structure.bbox;
      maxY = bb[4] - bb[1] + 1;
      $('cut').max = maxY;
      const draw = () => { window.viewer.show(d.structure, d.textures);
        const hc = /cut=(\d+)/.exec(location.hash);
        setCut(hc ? Math.min(maxY, Number(hc[1])) : maxY); $('loading').style.display = 'none'; };
      if (viewerReady) draw(); else pending = draw;
    } catch (e) {
      if (want === i) $('loading').textContent = `Could not load this build (${e.message.slice(0, 160)}). Judge from the text or press S.`;
    }
  }

  async function record(verdict, correct_group) {
    if (busy) return;
    busy = true;
    try {
      const r = rows[i];
      const res = await fetch('/api/answer', { method: 'POST', body: JSON.stringify({ i, verdict, correct_group: correct_group || '' }) });
      answers = await res.json();
      if (i < rows.length - 1) i += 1; else await makeFigure();
      await show();
    } finally { busy = false; }
  }

  async function makeFigure() {
    const res = await fetch('/api/figure', { method: 'POST' });
    const s = await res.json();
    if (s && s.accuracy != null) alert(`Figure saved: ${Math.round(100 * s.accuracy)}% of ${s.checked} correct.\nfigures/gemini_accuracy.pdf`);
  }

  function back() { if (i > 0) { i -= 1; show(); } }

  window.addEventListener('viewer-ready', () => { viewerReady = true; if (pending) { pending(); pending = null; } });

  async function start() {
    for (const g of Object.keys(NAMES)) {
      const b = document.createElement('button');
      b.className = 'small'; b.textContent = NAMES[g]; b.dataset.g = g;
      b.onclick = () => record(g === rows[i].group ? 'correct' : 'wrong', g);
      $('groups').appendChild(b);
    }
    $('ok').onclick = () => record('correct');
    $('bad').onclick = () => record('wrong');
    $('skip').onclick = () => record('skip');
    $('back').onclick = back;
    $('fig').onclick = makeFigure;
    $('cut').oninput = (e) => setCut(Number(e.target.value));
    window.addEventListener('keydown', (e) => {
      const k = e.key.toLowerCase();
      if (k === 'y' || k === '1') record('correct');
      else if (k === 'n' || k === '2') record('wrong');
      else if (k === 's') record('skip');
      else if (k === 'b' || k === 'backspace') back();
      else if (k === '[') setCut(Math.max(1, Number($('cut').value) - 1));
      else if (k === ']') setCut(Math.min(maxY, Number($('cut').value) + 1));
    });
    setInterval(() => fetch('/api/ping', { method: 'POST' }).catch(() => {}), 5000);
    window.addEventListener('pagehide', () => navigator.sendBeacon('/api/bye'));
    const st = await (await fetch('/api/state')).json();
    rows = st.rows; answers = st.answers; i = st.start;
    show();
  }
  start();
})();
</script>
"""


def build_page():
    html = (TOOLS / "structureViewer_template.html").read_text(encoding="utf-8")
    html = (html.replace("__STRUCTURES_JSON__", "[]").replace("__TEXTURE_ATLAS_JSON__", "{}")
                .replace("__WORLD_NAME__", "Gemini label check"))
    # the viewer fills the window; leave room for the label panel on the right
    html = html.replace("window.innerWidth", f"(window.innerWidth - {PANEL})")
    # the template's arrow keys step through its own structure list; here they would just reset the camera
    html = re.sub(r"window\.addEventListener\('keydown', \(e\) => \{.*?\n  \}\);\n", "", html, flags=re.S)
    tail = "init();\nloadStructure(0);\nanimate();"
    if tail not in html:
        raise SystemExit("structureViewer_template.html changed: can't find its start-up lines to hook into")
    html = html.replace(tail, "init();\n" + HOOK_JS + "animate();")
    html = html.replace("Arrow keys: prev/next structure &middot; Click: identify block",
                        "Click: identify block &middot; [ and ]: cut-away height")
    html = html.replace("</body>", PANEL_HTML.replace("__PANEL__", str(PANEL))
                        + APP_JS.replace("__NAMES__", json.dumps(NAMES)) + "</body>")
    return html.encode("utf-8")


# ── server ────────────────────────────────────────────────────────────────────

def serve(rows, open_window=True):
    answers = load_answers()
    builds = Builds(rows)
    page = build_page()
    last_ping = [time.time()]
    start = next((k for k, r in enumerate(rows) if r["id"] not in answers), len(rows) - 1)
    alock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, body, ctype="application/json", code=200):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            last_ping[0] = time.time()
            if self.path == "/":
                self.send(page, "text/html; charset=utf-8")
            elif self.path == "/api/state":
                self.send(json.dumps({"rows": rows, "answers": answers, "start": start}).encode())
            elif self.path.startswith("/api/build?i="):
                try:
                    self.send(builds.get(int(self.path.split("=", 1)[1])))
                except Exception as e:
                    self.send(str(e)[:300].encode(), "text/plain", 500)
            else:
                self.send(b"not found", "text/plain", 404)

        def do_POST(self):
            last_ping[0] = time.time()
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path == "/api/answer":
                d = json.loads(body)
                r = rows[int(d["i"])]
                with alock:
                    answers[r["id"]] = {"id": r["id"], "gemini_group": r["group"], "verdict": d["verdict"],
                                        "correct_group": d.get("correct_group", ""),
                                        "time": time.strftime("%Y-%m-%d %H:%M:%S")}
                    save_answers(answers)
                    self.send(json.dumps(answers).encode())
            elif self.path == "/api/figure":
                with alock:
                    self.send(json.dumps(make_figure(answers)).encode())
            elif self.path == "/api/ping":
                self.send(b"{}")
            elif self.path == "/api/bye":            # window closed: stop soon unless it was only a reload
                last_ping[0] = time.time() - IDLE_STOP + 15
                self.send(b"{}")
            else:
                self.send(b"not found", "text/plain", 404)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{httpd.server_port}/"
    print(f"label checker at {url}  (closing its window stops this; Ctrl+C also works)", flush=True)

    def watchdog():
        while time.time() - last_ping[0] < IDLE_STOP:
            time.sleep(5)
        print("window closed", flush=True)
        httpd.shutdown()

    threading.Thread(target=watchdog, daemon=True).start()
    if open_window:
        open_app_window(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    if any(a["verdict"] in ("correct", "wrong") for a in answers.values()):
        make_figure(answers)


def open_app_window(url):
    candidates = [shutil.which("msedge"), shutil.which("chrome"),
                  os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
                  os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
                  os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
                  os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe")]
    for exe in candidates:
        if exe and os.path.isfile(exe):
            subprocess.Popen([exe, f"--app={url}", "--start-maximized"])
            return
    webbrowser.open(url)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-group", type=int, default=10)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--figure-only", action="store_true")
    ap.add_argument("--no-window", action="store_true", help="only start the server (open the printed URL yourself)")
    args = ap.parse_args()
    if args.figure_only:
        make_figure(load_answers())
        return
    if (OUT / "sample.csv").exists():
        rows = list(csv.DictReader(open(OUT / "sample.csv", encoding="utf-8")))
    else:
        rows = make_sample(args.per_group, args.seed)
    serve(rows, open_window=not args.no_window)


if __name__ == "__main__":
    main()
