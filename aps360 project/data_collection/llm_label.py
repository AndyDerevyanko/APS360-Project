"""Label builds into our classes from their title/description/category with an LLM.

Backends:
  gemini  free-tier Google AI Studio key in env var GEMINI_API_KEY (https://aistudio.google.com/apikey);
          several keys comma-separated multiply the daily quota. --strong-only skips Flash-Lite / Gemma.
  ollama  local model, no key (ollama serve must be running)

Usage:
  py -3.13 llm_label.py --input "../training data/grabcraft/meta.jsonl" --backend gemini
  py -3.13 llm_label.py --input ... --backend ollama --model qwen2.5:7b
Resumable: ids already in the output file are skipped.
Output: <input dir>/llm_labels.jsonl  one line per build: id, group (fixed list in classes.json),
        specific (open-vocabulary name, e.g. "nuclear cooling tower"), style, reason
LLM labels are noisy: hand-check a random sample and report agreement before trusting them.
"""
import argparse
import json
import http.client
import os
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def build_prompt(classes, items):
    group_lines = "\n".join(f"- {g}: {desc}" for g, desc in classes["groups"].items())
    item_lines = "\n".join(
        json.dumps({"id": it["id"], "title": it.get("title", ""), "site_category": it.get("category", ""),
                    "tags": it.get("tags", []), "description": it.get("description", "")[:600]})
        for it in items)
    return (
        "You label Minecraft builds for a city-generation dataset. For each build give:\n"
        "1. group: exactly one of\n"
        f"{group_lines}\n"
        "2. specific: the most precise common name for what it is, 1-4 words, singular, lowercase, "
        "a real-world noun phrase (e.g. 'nuclear cooling tower', 'basketball court', 'city bus', 'lamp post', "
        "'sawmill', 't-intersection', 'gothic cathedral', 'suburban house'). Never just repeat the group name.\n"
        f"3. style: exactly one of {', '.join(classes['styles'])}.\n"
        "Use the title first, then the description; site_category is only a hint and can be wrong or vague.\n"
        'Answer with JSON only: {"labels": [{"id": "...", "group": "...", "specific": "...", "style": "...", '
        '"reason": "<max 8 words>"}]}\n\n'
        f"Builds:\n{item_lines}"
    )


def post_json(url, body, headers):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


def wait_for_network(host="generativelanguage.googleapis.com"):
    """Block until the API host is reachable again, so a Wi-Fi drop doesn't burn retries or skip batches."""
    first = True
    while True:
        try:
            socket.create_connection((host, 443), timeout=10).close()
            if not first:
                print("  network back", flush=True)
            return not first                             # True if we actually had to wait
        except OSError:
            if first:
                print("  network down; waiting for it to come back", flush=True)
                first = False
            time.sleep(30)


def gemini_keys():
    keys = [k.strip() for k in os.environ.get("GEMINI_API_KEY", "").split(",") if k.strip()]
    if not keys:
        raise SystemExit("Set GEMINI_API_KEY first (free key: https://aistudio.google.com/apikey); "
                         "several keys may be given comma-separated")
    return keys


def call_gemini(prompt, model, key):
    r = post_json(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                  {"contents": [{"parts": [{"text": prompt}]}],
                   "generationConfig": {"responseMimeType": "application/json", "temperature": 0, "maxOutputTokens": 32768}},
                  {"x-goog-api-key": key})
    return "".join(p.get("text", "") for p in r["candidates"][0]["content"]["parts"] if not p.get("thought"))


def call_ollama(prompt, model, key=None):
    r = post_json("http://localhost:11434/api/generate",
                  {"model": model, "prompt": prompt, "format": "json", "stream": False,
                   "options": {"temperature": 0}}, {})
    return r["response"]


GEMINI_STRONG = ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.5-flash", "gemini-3-flash-preview",
                 "gemini-flash-latest"]
GEMINI_MODELS = GEMINI_STRONG + ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.1-flash-lite-preview",
                                 "gemini-flash-lite-latest", "gemma-4-31b-it", "gemma-4-26b-a4b-it"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--backend", choices=["gemini", "ollama"], default="gemini")
    ap.add_argument("--model", default=None, help="default: rotate through GEMINI_MODELS / qwen2.5:7b")
    ap.add_argument("--batch", type=int, default=100, help="builds per request")
    ap.add_argument("--delay", type=float, default=7.0, help="seconds between requests (free tier is rate limited)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--strong-only", action="store_true",
                    help="rotate only through full Flash models (no Flash-Lite / Gemma)")
    args = ap.parse_args()

    # free tier: ~20 requests/day per model per key, so rotate (key, model) pairs when one runs out
    if args.model:
        names = [args.model]
    elif args.backend == "gemini":
        names = GEMINI_STRONG if args.strong_only else GEMINI_MODELS
    else:
        names = ["qwen2.5:7b"]
    keys = gemini_keys() if args.backend == "gemini" else [None]
    models = [(k, n) for n in names for k in keys]
    call = call_gemini if args.backend == "gemini" else call_ollama
    classes = json.load(open(HERE / "classes.json", encoding="utf-8"))
    inp = Path(args.input)
    out = inp.parent / "llm_labels.jsonl"
    items = []
    for line in inp.open(encoding="utf-8"):
        try:
            items.append(json.loads(line))
        except json.JSONDecodeError:
            pass  # the downloader may be mid-write on the last line
    # models are in preference order (full Flash first); every batch starts again from the most preferred
    # pair that is neither out of quota nor cooling down after an overload, so Flash-Lite is only a fallback
    exhausted, cool = set(), {}

    def pick():
        live = [p for p in models if p not in exhausted]
        if not live:
            print("  every model is out of quota; sleeping 30 min", flush=True)
            time.sleep(1800)
            exhausted.clear()
            live = list(models)
        ready = [p for p in live if cool.get(p, 0) <= time.time()]
        if ready:
            return ready[0]
        first = min(live, key=lambda p: cool.get(p, 0))
        wait = cool[first] - time.time()
        print(f"  every model is overloaded; waiting {wait / 60:.0f} min", flush=True)
        time.sleep(max(0, wait))
        return first

    prev_left = None
    for _ in range(10):                                  # later passes pick up builds a response skipped
        done = {json.loads(l)["id"] for l in out.open(encoding="utf-8")} if out.exists() else set()
        todo = [it for it in items if str(it["id"]) not in done]
        if args.limit:
            todo = todo[:args.limit]
        print(f"{len(done)} already labelled, {len(todo)} to go", flush=True)
        if not todo or len(todo) == prev_left:          # finished, or a whole pass made no progress
            break
        prev_left = len(todo)
        with out.open("a", encoding="utf-8") as f:
            for start in range(0, len(todo), args.batch):
                batch = todo[start:start + args.batch]
                ids = {str(it["id"]) for it in batch}
                labels = None
                attempt = 0
                while attempt < 3 * len(models):
                    attempt += 1
                    key, model = pair = pick()
                    try:
                        labels = json.loads(call(build_prompt(classes, batch), model, key))["labels"]
                        break
                    except urllib.error.HTTPError as e:
                        print(f"  {model} (key {keys.index(key) + 1 if key else '-'}): HTTP {e.code}", flush=True)
                        if e.code in (429, 404, 400):
                            exhausted.add(pair)
                        else:
                            cool[pair] = time.time() + 600
                        time.sleep(5)
                    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
                        # connection-level failure (Wi-Fi drop, DNS, timeout): not the model's fault, so wait
                        # for the network and retry the same model without using up an attempt
                        print(f"  {model}: connection error ({str(e)[:80]})", flush=True)
                        if wait_for_network():
                            attempt -= 1
                        else:                            # network fine: a slow/stuck model, try the next one
                            cool[pair] = time.time() + 600
                            time.sleep(5)
                    except Exception as e:
                        print(f"  {model}: {str(e)[:120]}", flush=True)
                        cool[pair] = time.time() + 600
                        time.sleep(5)
                if labels is None:
                    print("  giving up on this batch", flush=True)
                    continue
                for lab in labels:
                    lid = str(lab.get("id"))
                    if lid not in ids:
                        continue
                    group = lab.get("group") if lab.get("group") in classes["groups"] else "unsure"
                    style = lab.get("style") if lab.get("style") in classes["styles"] else "other"
                    specific = " ".join(str(lab.get("specific", "")).lower().split())
                    f.write(json.dumps({"id": lid, "group": group, "specific": specific, "style": style,
                                        "reason": lab.get("reason", ""), "model": model}) + "\n")
                    ids.discard(lid)
                f.flush()
                print(f"{min(start + args.batch, len(todo))}/{len(todo)} ({model})", flush=True)
                time.sleep(args.delay)


if __name__ == "__main__":
    main()
