# APS360 Project - classification baseline: CLIP (no training) on isometric renders
# AI assistance (Claude) was used in writing this file.
#
# Usage: py -3.13 clip_baseline.py sample [--n 100]   pick the test builds, render 2 views of each and
#                                                     make contact sheets (then fill in checked_group
#                                                     in training data/clean/check100/check.csv)
#        py -3.13 clip_baseline.py run                score CLIP ViT-B/32 on those builds

import argparse
import csv
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "data_collection"))
DATA = HERE.parent / "training data"
OUT = DATA / "clean" / "check100"
CLASSES = json.load(open(HERE.parent / "data_collection" / "classes.json", encoding="utf-8"))
GROUPS = list(CLASSES["groups"])


def load_labels():
    labels = {}
    for line in open(DATA / "clean" / "llm_labels.jsonl", encoding="utf-8"):
        d = json.loads(line)
        labels[d["id"]] = d
    return labels


def safe(i):
    # Build id -> file name
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in i)[:120]


###############################################################################
# Test Set Sample

def sample(n, seed):
    # Pick n labelled builds (an equal number per group), render them and write check.csv
    from extractor_check import load_batch
    from iso_render import render_iso
    from PIL import Image, ImageDraw
    labels = load_labels()
    rows = {}
    for r in csv.DictReader(open(DATA / "clean" / "manifest.csv", encoding="utf-8")):
        if r["status"] == "kept" and int(r["blocks"] or 0) <= 60_000:
            rows[f"{r['source']}:{r['id']}"] = r
    pool = [i for i in labels if i in rows and labels[i]["group"] in GROUPS]
    rng = random.Random(seed)
    rng.shuffle(pool)

    by_group = defaultdict(list)
    for i in pool:
        by_group[labels[i]["group"]].append(i)
    per = n // len(GROUPS)
    pick = [i for g in GROUPS for i in by_group[g][:per]]
    rest = [i for i in pool if i not in set(pick)]
    pick += rest[: n - len(pick)]

    # two isometric views of each build
    (OUT / "renders").mkdir(parents=True, exist_ok=True)
    order = sorted(pick, key=lambda i: (rows[i]["source"], rows[i]["path"]))
    for i in order:
        for row, blocks in load_batch([rows[i]]):
            for v in (0, 2):
                render_iso(blocks, OUT / "renders" / f"{safe(i)}_v{v}.png", azim=v)

    with open(OUT / "check.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["n", "id", "title", "llm_group", "llm_specific", "checked_group", "note"])
        for k, i in enumerate(pick):
            writer.writerow([k, i, rows[i]["title"], labels[i]["group"], labels[i]["specific"], "", ""])

    # contact sheets of 12 builds each, for checking the labels
    for s in range(0, len(pick), 12):
        sheet = Image.new("RGB", (4 * 300, 3 * 340), "white")
        draw = ImageDraw.Draw(sheet)
        for k, i in enumerate(pick[s:s + 12]):
            im = Image.open(OUT / "renders" / f"{safe(i)}_v0.png").resize((280, 280))
            x, y = (k % 4) * 300 + 10, (k // 4) * 340 + 5
            sheet.paste(im, (x, y + 50))
            draw.text((x, y), f"#{s + k} {rows[i]['title'][:40]}", fill="black")
            draw.text((x, y + 16), f"{labels[i]['group']}", fill="blue")
            draw.text((x, y + 32), f"{labels[i]['specific'][:40]}", fill="blue")
        sheet.save(OUT / f"sheet_{s // 12:02d}.png")
    print(f"sampled {len(pick)}: {Counter(labels[i]['group'] for i in pick)}")


###############################################################################
# CLIP Baseline

def macro_f1(y, p, classes):
    # Mean F1 over the classes that appear in y
    f1s = []
    for c in classes:
        tp = sum(a == c and b == c for a, b in zip(y, p))
        fp = sum(a != c and b == c for a, b in zip(y, p))
        fn = sum(a == c and b != c for a, b in zip(y, p))
        if tp + fn == 0:
            continue
        f1s.append(2 * tp / max(2 * tp + fp + fn, 1))
    return float(np.mean(f1s))


def run():
    # Score CLIP on the sampled builds against the LLM labels and the checked labels
    import open_clip
    import torch
    from PIL import Image
    model, _, preprocess = open_clip.create_model_and_transforms("ViT-B-32", pretrained="laion2b_s34b_b79k")
    tokenizer = open_clip.get_tokenizer("ViT-B-32")
    model.eval()

    # one text embedding per group: the average over the example nouns in classes.json
    with torch.no_grad():
        text = []
        for g in GROUPS:
            nouns = [x.strip() for x in CLASSES["groups"][g].split(":")[-1].split(",")]
            t = model.encode_text(tokenizer([f"an isometric render of a Minecraft build of a {x}" for x in nouns]))
            t = t / t.norm(dim=-1, keepdim=True)
            text.append(t.mean(0))
        text = torch.stack(text)
        text = text / text.norm(dim=-1, keepdim=True)

    # each build is the average of its 2 views; pick the closest group
    rows = list(csv.DictReader(open(OUT / "check.csv", encoding="utf-8")))
    preds = []
    with torch.no_grad():
        for r in rows:
            images = torch.stack([preprocess(Image.open(OUT / "renders" / f"{safe(r['id'])}_v{v}.png").convert("RGB"))
                                  for v in (0, 2)])
            e = model.encode_image(images)
            e = (e / e.norm(dim=-1, keepdim=True)).mean(0)
            preds.append(GROUPS[int((text @ e).argmax())])

    llm = [r["llm_group"] for r in rows]
    checked = [r["checked_group"] or r["llm_group"] for r in rows]
    n_checked = sum(bool(r["checked_group"]) for r in rows)
    results = {"n": len(rows), "n_hand_checked": n_checked,
               "llm_agreement_with_check": float(np.mean([a == b for a, b in zip(llm, checked)])),
               "clip_accuracy_vs_checked": float(np.mean([a == b for a, b in zip(checked, preds)])),
               "clip_macro_f1_vs_checked": macro_f1(checked, preds, GROUPS),
               "clip_accuracy_vs_llm": float(np.mean([a == b for a, b in zip(llm, preds)])),
               "clip_macro_f1_vs_llm": macro_f1(llm, preds, GROUPS),
               "majority_class_accuracy": Counter(checked).most_common(1)[0][1] / len(rows),
               "predicted_counts": Counter(preds)}
    with open(OUT / "clip_predictions.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "title", "checked_group", "clip_group"])
        for r, c, p in zip(rows, checked, preds):
            writer.writerow([r["id"], r["title"], c, p])
    json.dump(results, open(OUT / "clip_results.json", "w"), indent=2)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("cmd", choices=["sample", "run"])
    parser.add_argument("--n", type=int, default=100)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    if args.cmd == "sample":
        sample(args.n, args.seed)
    else:
        run()
