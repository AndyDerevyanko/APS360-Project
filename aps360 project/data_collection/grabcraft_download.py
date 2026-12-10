# AI-written: this scraper/downloader script was generated with an AI coding assistant.
"""Download block data + title/description for every build in index.csv.

Usage: py -3.13 grabcraft_download.py [--limit N] [--delay SECONDS]
Resumable: builds already in meta.jsonl are skipped.
Writes: ../training data/grabcraft/models/<id>.json  (GrabCraft render_object: level -> x -> z -> block)
        ../training data/grabcraft/meta.jsonl          (one line per build: id, slug, category, title, description)
        ../training data/grabcraft/failed.jsonl
"""
import argparse
import csv
import html
import json
import re
import time
import urllib.request
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "training data" / "grabcraft"
UA = "Mozilla/5.0 (APS360 student research crawler; contact via course)"


def get(url, retries=3):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            return urllib.request.urlopen(req, timeout=60).read()
        except Exception as e:
            if attempt == retries - 1:
                raise
            time.sleep(5 * (attempt + 1))


def text_of(pattern, page):
    m = re.search(pattern, page, re.S)
    return html.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).split() if m else []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--delay", type=float, default=1.0)
    args = ap.parse_args()

    (DATA / "models").mkdir(parents=True, exist_ok=True)
    meta_path, fail_path = DATA / "meta.jsonl", DATA / "failed.jsonl"
    done = set()
    if meta_path.exists():
        done = {json.loads(l)["slug"] for l in meta_path.open(encoding="utf-8")}

    rows = [r for r in csv.DictReader(open(DATA / "index.csv", encoding="utf-8")) if r["slug"] not in done]
    if args.limit:
        rows = rows[:args.limit]
    print(f"{len(done)} already done, {len(rows)} to go", flush=True)

    with meta_path.open("a", encoding="utf-8") as meta, fail_path.open("a", encoding="utf-8") as fail:
        for i, r in enumerate(rows, 1):
            try:
                page = get(r["url"]).decode("utf-8", "replace")
                m = re.search(r"files/products/3dmodel/(\d+)\.json", page)
                if not m:
                    raise ValueError("no 3d model id on page")
                bid = m.group(1)
                time.sleep(args.delay)
                model = get(f"https://assets.grabcraft.com/files/products/3dmodel/{bid}.json")
                d = json.loads(model)
                ro = d["render_object"] if isinstance(d, dict) and "render_object" in d else d
                (DATA / "models" / f"{bid}.json").write_text(json.dumps(ro), encoding="utf-8")
                meta.write(json.dumps({
                    "id": bid, "slug": r["slug"], "category": r["category"], "url": r["url"],
                    "title": " ".join(text_of(r'<h1 id="content-title"[^>]*>(.*?)</h1>', page)),
                    "description": " ".join(text_of(r'<div class="description" itemprop="description">(.*?)<a ', page)),
                }) + "\n")
                meta.flush()
            except Exception as e:
                fail.write(json.dumps({"slug": r["slug"], "url": r["url"], "error": str(e)}) + "\n")
                fail.flush()
            if i % 50 == 0:
                print(f"{i}/{len(rows)}", flush=True)
            time.sleep(args.delay)
    print("done", flush=True)


if __name__ == "__main__":
    main()
