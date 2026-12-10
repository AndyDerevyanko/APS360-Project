# APS360 Project - training the U-Net's classification head (15 building groups),
# trained together with the repair task, starting from a repair checkpoint
# AI assistance (Claude) was used in writing this file.
#
# Usage: py -3.13 train_classify.py --prepare                 cache the labelled builds
#        py -3.13 train_classify.py --minutes 90 [--init ../runs/repair_local/best.pt]

import argparse
import csv
import json
import math
import pickle
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
import torch.optim as optim

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "data_collection"))
sys.path.insert(0, str(HERE))
import train_repair as R
from model import StructureUNet

DATA = HERE.parent / "training data"
CACHE = DATA / "cache" / "classify_builds.pkl"
CHECK = DATA / "clean" / "check100" / "check.csv"  # the 100 checked test builds
GROUPS = list(json.load(open(HERE.parent / "data_collection" / "classes.json", encoding="utf-8"))["groups"])
SIDE = 32


###############################################################################
# Data Loading

def downscale(xyz, names, side=SIDE):
    # Shrink a build by a whole-number factor so every side fits in `side`.
    # Each cell takes the most common block in its region
    f = max(1, math.ceil((xyz.max(0) + 1).max() / side))
    if f == 1:
        return xyz.astype(np.int8), names
    cells = defaultdict(Counter)
    for (x, y, z), n in zip((xyz // f).tolist(), names):
        cells[(x, y, z)][n] += 1
    keys = list(cells)
    return np.array(keys, dtype=np.int8), [cells[k].most_common(1)[0][0] for k in keys]


def load_rows(batch_rows):
    # Load one batch of manifest rows (run in a worker process)
    from extractor_check import load_batch
    from preview import AIRISH
    out = []
    try:
        for row, blocks in load_batch(batch_rows):
            blocks = [b for b in blocks if not AIRISH.search(b[3].lower())]
            if len(blocks) < 20:
                continue
            xyz = np.array([b[:3] for b in blocks], dtype=np.int64)
            xyz -= xyz.min(0)
            dims = xyz.max(0) + 1
            full = [R.bare(b[3]) for b in blocks]
            small, names = downscale(xyz, full)
            # store names as a small palette plus int16 indices so 44k builds fit in RAM
            pal = sorted(set(names))
            pid = {n: i for i, n in enumerate(pal)}
            out.append({"id": f"{row['source']}:{row['id']}", "xyz": small, "pal": pal,
                        "ids": np.array([pid[n] for n in names], dtype=np.int16),
                        "counts": dict(Counter(full)),
                        "size": [float(np.log1p(d)) for d in dims] + [float(np.log1p(len(blocks)))]})
    except Exception as e:
        print(f"  batch failed: {e}", flush=True)
    return out


def prepare(max_builds, workers):
    # Cache every labelled build (downscaled to fit 32^3) with its group
    from multiprocessing import Pool
    from extractor_check import make_batches
    labels = {}
    for line in open(DATA / "clean" / "llm_labels.jsonl", encoding="utf-8"):
        d = json.loads(line)
        if d["group"] in GROUPS:
            labels[d["id"]] = d["group"]
    rows = []
    for r in csv.DictReader(open(DATA / "clean" / "manifest.csv", encoding="utf-8")):
        if r["status"] == "kept" and f"{r['source']}:{r['id']}" in labels and int(r["blocks"] or 0) <= 100_000:
            rows.append(r)
    random.Random(0).shuffle(rows)
    if CHECK.exists():
        test_ids = {r["id"] for r in csv.DictReader(open(CHECK, encoding="utf-8"))}
    else:
        test_ids = set()
    rows.sort(key=lambda r: f"{r['source']}:{r['id']}" not in test_ids)  # test builds always included
    rows = rows[:max_builds]

    builds = []
    with Pool(workers) as pool:
        for part in pool.imap_unordered(load_rows, list(make_batches(rows))):
            builds += part
            print(f"  loaded {len(builds)}", flush=True)
    for b in builds:
        b["group"] = labels[b["id"]]
    pickle.dump(builds, open(CACHE, "wb"))
    print(f"wrote {len(builds)} labelled builds to {CACHE}: {Counter(b['group'] for b in builds)}")


def grid_of(b, vocab):
    # Cached build -> 32x32x32 grid of block ids
    g = np.zeros((SIDE, SIDE, SIDE), dtype=np.int64)
    if "pal" in b:
        g[tuple(b["xyz"].astype(np.int64).T)] = np.array([vocab.get(n, 1) for n in b["pal"]])[b["ids"]]
    else:
        g[tuple(b["xyz"].astype(np.int64).T)] = [vocab.get(n, 1) for n in b["names"]]
    return g


def hist_of(b, vocab):
    # log(1 + 1000 * share) of each block type in the full-size build
    h = np.zeros(len(vocab), dtype=np.float32)
    counts = b["counts"] if "counts" in b else Counter(b["names"])
    total = sum(counts.values())
    for n, k in counts.items():
        h[vocab.get(n, 1)] += k / total
    return np.log1p(1000 * h)


def cls_batch(builds, idx, vocab, inv, rng, aug=True):
    # Classification batch: grids, size features, labels and block type shares
    grids, sizes, labels, hists = [], [], [], []
    for i in idx:
        hists.append(hist_of(builds[i], vocab))
        g = grid_of(builds[i], vocab)
        if aug:
            g = R.augment(g, vocab, inv, rng)
        grids.append(g)
        sizes.append(list(builds[i]["size"]))
        labels.append(GROUPS.index(builds[i]["group"]))
    return (torch.from_numpy(np.stack(grids)), torch.tensor(sizes, dtype=torch.float32),
            torch.tensor(labels), torch.from_numpy(np.stack(hists)))


###############################################################################
# Evaluation

def macro_f1(y, p):
    # Mean F1 over the classes present in y
    f1s = []
    for c in sorted(set(y)):
        tp = sum(a == c and b == c for a, b in zip(y, p))
        fp = sum(a != c and b == c for a, b in zip(y, p))
        fn = sum(a == c and b != c for a, b in zip(y, p))
        f1s.append(2 * tp / max(2 * tp + fp + fn, 1))
    return float(np.mean(f1s))


def accuracy(y, p):
    return float(np.mean([a == b for a, b in zip(y, p)]))


def train_mode(model):
    # Training mode, but BatchNorm keeps the statistics learned during repair training.
    # Averaging repair crops with downscaled whole builds broke eval-mode predictions
    model.train()
    for m in model.modules():
        if isinstance(m, torch.nn.modules.batchnorm._BatchNorm):
            m.eval()


@torch.no_grad()
def classify(model, builds, idx, vocab, inv, tta=False):
    # Predicted group of each build. tta=True averages over the 4 rotations about the vertical axis
    model.eval()
    preds = []
    for s in range(0, len(idx), 32):
        g, sz, _, h = cls_batch(builds, idx[s:s + 32], vocab, inv, None, aug=False)
        if tta:
            prob = sum(F.softmax(model(torch.rot90(g, k, (1, 3)).contiguous(), sz, h)[1], 1) for k in range(4))
        else:
            prob = model(g, sz, h)[1]
        preds += prob.argmax(1).tolist()
    model.train()
    return preds


def plot_confusion(y, p, run_dir):
    # Confusion matrix of the validation predictions, normalized per true group
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    cm = np.zeros((len(GROUPS), len(GROUPS)), int)
    for a, b in zip(y, p):
        cm[a, b] += 1
    fig, ax = plt.subplots(figsize=(7, 6))
    ax.imshow(cm / np.maximum(cm.sum(1, keepdims=True), 1), cmap="Blues")
    ax.set_xticks(range(len(GROUPS)))
    ax.set_yticks(range(len(GROUPS)))
    ax.set_xticklabels(GROUPS, rotation=70, ha="right", fontsize=7)
    ax.set_yticklabels(GROUPS, fontsize=7)
    ax.set_xlabel("predicted")
    ax.set_ylabel("LLM label")
    ax.set_title(f"Validation confusion ({len(y)} builds)")
    fig.tight_layout()
    fig.savefig(run_dir / "confusion.png", dpi=160)


###############################################################################
# Main

def main():
    global CACHE
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--max-builds", type=int, default=15000)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--init", default=str(HERE.parent / "runs" / "repair_local" / "best.pt"))
    parser.add_argument("--minutes", type=float, default=90)
    parser.add_argument("--batch", type=int, default=24)
    parser.add_argument("--repair-batch", type=int, default=8)
    parser.add_argument("--cls-weight", type=float, default=1.0)
    parser.add_argument("--eval-every", type=int, default=100)
    parser.add_argument("--threads", type=int, default=0)
    parser.add_argument("--run", default="classify_v1")
    parser.add_argument("--final-repair-eval", type=int, default=300)
    parser.add_argument("--hist", type=int, default=0, help="width of the block type share input (0 = off)")
    parser.add_argument("--cache", default=str(CACHE), help="labelled-build cache (classify_builds_all.pkl = all 44k)")
    args = parser.parse_args()
    CACHE = Path(args.cache)
    if args.prepare:
        prepare(args.max_builds, args.workers)
        return
    if args.threads:
        torch.set_num_threads(args.threads)
    run_dir = HERE.parent / "runs" / args.run
    run_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(0)
    torch.manual_seed(0)

    ###########################################################################
    # Start from the trained repair model
    checkpoint = torch.load(args.init, map_location="cpu")
    vocab = checkpoint["vocab"]
    inv = {i: n for n, i in vocab.items()}
    V = len(vocab)
    model = StructureUNet(V, hist=args.hist)
    state = checkpoint["model"]
    if args.hist:  # the class head gets a bigger input, so it starts from scratch
        state = {k: v for k, v in state.items() if not k.startswith("cls.")}
    model.load_state_dict(state, strict=not args.hist)

    ###########################################################################
    # Split: checked builds are the test set, 10% of the rest is validation
    builds = [b for b in pickle.load(open(CACHE, "rb")) if b["group"] in GROUPS]
    checked = {r["id"]: (r["checked_group"] or r["llm_group"])
               for r in csv.DictReader(open(CHECK, encoding="utf-8"))}
    test = [i for i, b in enumerate(builds) if b["id"] in checked]
    for i in test:
        builds[i]["group"] = checked[builds[i]["id"]]
    rest = [i for i, b in enumerate(builds) if b["id"] not in checked]
    rng.shuffle(rest)
    n_val = max(200, len(rest) // 10)
    val, train = rest[:n_val], rest[n_val:]

    # class weights sqrt(N / (15 * n_X)) for the imbalanced groups
    counts = Counter(builds[i]["group"] for i in train)
    class_weights = torch.tensor([(len(train) / (len(GROUPS) * counts[g])) ** 0.5 if counts[g] else 0.0
                                  for g in GROUPS])
    print(f"{len(train)} train / {len(val)} val / {len(test)} test (checked); {dict(counts)}", flush=True)

    # repair batches, with the same split as train_repair.py (seed 0)
    repair_builds = pickle.load(open(R.CACHE, "rb"))
    random.Random(0).shuffle(repair_builds)
    repair_train = [R.to_grid(b, vocab).astype(np.int16)  # int16 to save RAM
                    for b in repair_builds[int(0.15 * len(repair_builds)):]]
    repair_val = [R.to_grid(b, vocab) for b in repair_builds[:300]]
    del repair_builds
    repair_loader = iter(torch.utils.data.DataLoader(
        R.Batches(repair_train, 32, args.repair_batch, vocab, inv, 99), batch_size=None, num_workers=1))
    cases = R.eval_cases(repair_val, vocab, seed=7, limit=40)

    ###########################################################################
    # Train for a fixed time budget, with cosine learning rate decay over that budget
    optimizer = optim.Adam(model.parameters(), lr=3e-4, weight_decay=1e-6)
    log = open(run_dir / "log.csv", "w", newline="")
    writer = csv.writer(log)
    writer.writerow(["step", "minutes", "cls_loss", "repair_loss", "train_acc", "val_acc", "val_macro_f1",
                     "repair_f1", "terrain_recall"])
    start_time = time.time()
    step = 0
    best = -1.0
    history = defaultdict(list)
    while True:
        frac = min(1.0, (time.time() - start_time) / 60 / args.minutes)
        for group in optimizer.param_groups:
            group["lr"] = 3e-4 * (0.05 + 0.95 * 0.5 * (1 + math.cos(math.pi * frac)))
        train_mode(model)

        # classification loss on one batch plus repair loss on another
        g, sz, y, h = cls_batch(builds, rng.sample(train, args.batch), vocab, inv, rng)
        logits = model(g, sz, h)[1]
        cls_loss = F.cross_entropy(logits, y, weight=class_weights, label_smoothing=0.05)
        repair_inp, repair_tgt = next(repair_loader)
        repair_loss = R.step_loss(model, repair_inp.long(), repair_tgt.long(), V)
        loss = args.cls_weight * cls_loss + repair_loss
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
        step += 1
        history["c"].append(cls_loss.item())
        history["r"].append(repair_loss.item())
        history["acc"].append((logits.argmax(1) == y).float().mean().item())
        done = frac >= 1.0

        if step % args.eval_every == 0 or done:
            p = classify(model, builds, val, vocab, inv)
            yv = [GROUPS.index(builds[i]["group"]) for i in val]
            acc, mf1 = accuracy(yv, p), macro_f1(yv, p)
            rm = R.evaluate(model, cases, V, "cpu")
            minutes = (time.time() - start_time) / 60
            writer.writerow([step, round(minutes, 1), round(np.mean(history["c"]), 4),
                             round(np.mean(history["r"]), 4), round(np.mean(history["acc"]), 4),
                             round(acc, 4), round(mf1, 4), round(rm["model_f1"], 4),
                             round(rm["terrain_recall"], 4)])
            log.flush()
            print(f"step {step} ({minutes:.0f} min): cls {np.mean(history['c']):.3f} "
                  f"repair {np.mean(history['r']):.3f} train acc {np.mean(history['acc']):.1%} | "
                  f"val acc {acc:.1%} macro-F1 {mf1:.3f} | "
                  f"repair F1 {rm['model_f1']:.3f} terrain {rm['terrain_recall']:.1%}", flush=True)
            history.clear()
            # keep the checkpoint with the best validation macro-F1
            if mf1 > best:
                best = mf1
                torch.save({"model": model.state_dict(), "vocab": vocab, "step": step, "hist": args.hist},
                           run_dir / "best.pt")
        if done:
            break

    ###########################################################################
    # Final evaluation of the best checkpoint
    model.load_state_dict(torch.load(run_dir / "best.pt")["model"])
    pt = classify(model, builds, test, vocab, inv)
    yt = [GROUPS.index(builds[i]["group"]) for i in test]
    pv = classify(model, builds, val, vocab, inv)
    yv = [GROUPS.index(builds[i]["group"]) for i in val]
    repair_cases = R.eval_cases(repair_val, vocab, seed=7, limit=args.final_repair_eval)
    rm = R.evaluate(model, repair_cases, V, "cpu")
    pt_tta = classify(model, builds, test, vocab, inv, tta=True)
    pv_tta = classify(model, builds, val, vocab, inv, tta=True)
    results = {"tta_test_accuracy": accuracy(yt, pt_tta), "tta_test_macro_f1": macro_f1(yt, pt_tta),
               "tta_val_accuracy": accuracy(yv, pv_tta), "tta_val_macro_f1": macro_f1(yv, pv_tta),
               "test_n": len(test), "test_accuracy": accuracy(yt, pt), "test_macro_f1": macro_f1(yt, pt),
               "val_n": len(val), "val_accuracy": accuracy(yv, pv), "val_macro_f1": macro_f1(yv, pv),
               "train_n": len(train), "steps": step, "minutes": round((time.time() - start_time) / 60, 1),
               "repair_after_joint_training": rm}
    json.dump(results, open(run_dir / "metrics.json", "w"), indent=2)
    with open(run_dir / "test_predictions.csv", "w", newline="", encoding="utf-8") as f:
        csv_writer = csv.writer(f)
        csv_writer.writerow(["id", "true", "pred"])
        for i, a, b in zip(test, yt, pt):
            csv_writer.writerow([builds[i]["id"], GROUPS[a], GROUPS[b]])
    print(json.dumps(results, indent=2), flush=True)

    plot_confusion(yv, pv, run_dir)


if __name__ == "__main__":
    main()
