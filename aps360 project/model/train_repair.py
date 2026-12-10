# APS360 Project - training the 3D U-Net to repair damaged structures
# (fill in deleted blocks and remove terrain attached to the build)
# AI assistance (Claude) was used in writing this file.
#
# Usage: py -3.13 train_repair.py --prepare        build the data cache first
#        py -3.13 train_repair.py --minutes 60     train (--raw uses the unstripped cache)

import argparse
import csv
import json
import math
import pickle
import random
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
import torch.optim as optim

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "data_collection"))
sys.path.insert(0, str(HERE))  # python -I leaves the script folder off sys.path
from augment_materials import random_material_swap
from model import StructureUNet

DATA = HERE.parent / "training data"
RUNS = HERE.parent / "runs"
RAW_CACHE = DATA / "cache" / "repair_builds.pkl"  # builds as downloaded
CACHE = DATA / "cache" / "repair_builds_stripped.pkl"  # ground removed with buildingCatcher
TERRAIN = ["grass_block", "dirt", "stone"]
MIN_BUILDS = 20  # block types in fewer training builds share the "rare" class
FACES = [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]
OFFSETS = [(dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)
           if (dx, dy, dz) != (0, 0, 0)]


###############################################################################
# Data Loading

def bare(name):
    # Block name without namespace or block states, e.g. 'minecraft:oak_stairs[facing=north]' -> 'oak_stairs'
    return name.lower().split("[")[0].split(":")[-1]


def prepare(n_builds, seed, strip=True, path=None):
    # Load a sample of clean builds (200-20,000 blocks, every side <= 64) into one cache file
    """
    Args:
        n_builds: number of builds to sample (half from Planet Minecraft, half from the other sites)
        seed: random seed for the sample
        strip: run each build through buildingCatcher first to remove attached ground
        path: output file (default CACHE, or RAW_CACHE when strip is False)
    """
    from multiprocessing import Pool
    from extractor_check import load_batch, make_batches, strip_batch
    from filter_all import low_priority
    from preview import AIRISH
    if path is None:
        path = CACHE if strip else RAW_CACHE

    rows = []
    for r in csv.DictReader(open(DATA / "clean" / "manifest.csv", encoding="utf-8")):
        if r["status"] != "kept" or not 200 <= int(r["blocks"]) <= 20_000:
            continue
        if max(int(r["dx"]), int(r["dy"]), int(r["dz"])) <= 64:
            rows.append(r)
    rng = random.Random(seed)
    pmc = [r for r in rows if r["source"] == "pmc"]
    other = [r for r in rows if r["source"] != "pmc"]
    sample = rng.sample(other, min(len(other), n_builds // 2))
    sample += rng.sample(pmc, min(len(pmc), n_builds - len(sample)))

    if strip:
        pool = Pool(processes=4, initializer=low_priority)  # 4 workers fit in 16 GB of RAM
        loaded = pool.imap_unordered(strip_batch, make_batches(sample))
    else:
        loaded = (load_batch(b) for b in make_batches(sample))

    builds = []
    for batch in loaded:
        for row, blocks in batch:
            blocks = [b for b in blocks if not AIRISH.search(b[3].lower())]
            if len(blocks) < 200:
                continue
            xyz = np.array([b[:3] for b in blocks], dtype=np.int32)
            xyz -= xyz.min(0)
            builds.append({"id": f"{row['source']}:{row['id']}", "title": row["title"],
                           "xyz": xyz.astype(np.int16), "names": [bare(b[3]) for b in blocks]})
        print(f"  loaded {len(builds)} builds", flush=True)
    if strip:
        pool.close()

    path.parent.mkdir(parents=True, exist_ok=True)
    pickle.dump(builds, open(path, "wb"))
    print(f"wrote {len(builds)} builds to {path} ({path.stat().st_size / 1e6:.0f} MB)")


def make_vocab(train):
    # Map block names to ids: 0 = air, 1 = rare, then every type used in >= MIN_BUILDS training builds
    counts = Counter(n for b in train for n in set(b["names"]))
    common = {n for n, c in counts.items() if c >= MIN_BUILDS}
    names = ["air", "rare"] + sorted(common | set(TERRAIN))
    return {n: i for i, n in enumerate(names)}


def to_grid(b, vocab, mult=8, min_side=32):
    # Build -> 3D grid of block ids. Each side is rounded up to a multiple of 8 (at least 32)
    dims = b["xyz"].max(0) + 1
    shape = [max(min_side, int(math.ceil(d / mult) * mult)) for d in dims]
    grid = np.zeros(shape, dtype=np.int64)
    grid[tuple(b["xyz"].T)] = [vocab.get(n, 1) for n in b["names"]]
    return grid


###############################################################################
# Data Augmentation and Damage

def crop(grid, size, rng):
    # Random size^3 crop of the grid (sides shorter than size are padded with air)
    out = np.zeros((size, size, size), dtype=grid.dtype)
    src, dst = [], []
    for d in grid.shape:
        if d <= size:
            src.append(slice(0, d))
            dst.append(slice(0, d))
        else:
            o = rng.randint(0, d - size)
            src.append(slice(o, o + size))
            dst.append(slice(0, size))
    out[tuple(dst)] = grid[tuple(src)]
    return out


def augment(grid, vocab, inv, rng):
    # Random rotation about the vertical axis, random mirror, and a random material swap
    grid = np.rot90(grid, rng.randrange(4), axes=(0, 2))
    if rng.random() < 0.5:
        grid = np.flip(grid, 0)
    grid = np.ascontiguousarray(grid)

    present = [inv[i] for i in np.unique(grid) if i > 1]
    mapping = random_material_swap(present, rng)
    if mapping:
        lookup = np.arange(len(inv))
        for a, b in mapping.items():
            if b in vocab:
                lookup[vocab[a]] = vocab[b]
        grid = lookup[grid]
    return grid


def damage(pos, rate, rng):
    # Pick about rate * len(pos) positions to delete, as connected shapes of 5-40 blocks
    """
    Args:
        pos: list of (x, y, z) positions of the blocks in the build
        rate: fraction of blocks to delete
        rng: random.Random object
    Returns:
        deleted: set of (x, y, z) positions to delete
    """
    posset = set(pos)
    target = int(rate * len(pos))
    deleted = set()
    while len(deleted) < target:
        seed = rng.choice(pos)
        if seed in deleted:
            continue
        # grow one shape outward from the seed through face neighbours
        size = rng.randint(5, 40)
        shape = {seed}
        frontier = [seed]
        while frontier and len(shape) < size and len(deleted) + len(shape) < target:
            x, y, z = frontier.pop(rng.randrange(len(frontier)))
            for dx, dy, dz in FACES:
                n = (x + dx, y + dy, z + dz)
                if n in posset and n not in shape and n not in deleted:
                    shape.add(n)
                    frontier.append(n)
        deleted |= shape
    return deleted


def add_terrain(grid, vocab, rng, n_mounds):
    # Attach mounds of terrain (grass on 3 dirt on stone) beside the bottom layer. Only air is filled
    out = grid.copy()
    solid = grid > 0
    ys = np.nonzero(solid.any(axis=(0, 2)))[0]
    if not len(ys):
        return out
    base_y = int(ys.min())
    cells = np.argwhere(solid[:, base_y, :])
    X, Y, Z = grid.shape
    xs, zs = np.meshgrid(np.arange(X), np.arange(Z), indexing="ij")
    for _ in range(n_mounds):
        # mound centre: a random distance and direction away from a block of the bottom layer
        cx, cz = cells[rng.randrange(len(cells))]
        angle = rng.random() * 2 * math.pi
        r = rng.randint(3, 8)
        h = rng.randint(2, 6)
        mx = cx + math.cos(angle) * r
        mz = cz + math.sin(angle) * r
        dist = np.hypot(xs - mx, zs - mz)
        top = np.where(dist <= r, base_y + np.round(h * (1 - dist / r)).astype(int), -1)
        for y in range(base_y, min(Y, base_y + h + 1)):
            layer = out[:, y, :]
            depth = top - y
            fill = (depth >= 0) & (layer == 0)
            layer[fill & (depth == 0)] = vocab["grass_block"]
            layer[fill & (depth >= 1) & (depth <= 3)] = vocab["dirt"]
            layer[fill & (depth > 3)] = vocab["stone"]
    return out


def corrupt(target, vocab, rng, delete=(0.1, 0.3), terrain_p=0.7):
    # Damaged copy of a grid: delete 10-30% of the blocks, then (with probability 0.7) add 1-3 mounds
    pos = [tuple(p) for p in np.argwhere(target > 0).tolist()]
    if delete and pos:
        deleted = damage(pos, rng.uniform(*delete), rng)
    else:
        deleted = set()
    inp = target.copy()
    if deleted:
        inp[tuple(np.array(list(deleted)).T)] = 0
    if rng.random() < terrain_p:
        inp = add_terrain(inp, vocab, rng, rng.randint(1, 3))
    return inp


###############################################################################
# Baseline

def neighbour_fill(grid, k=1):
    # 26-neighbour baseline: every air cell with at least k solid neighbours
    # takes the most common block type among its neighbours
    p = np.pad(grid, 1)
    neigh = np.stack([p[1 + dx:p.shape[0] - 1 + dx, 1 + dy:p.shape[1] - 1 + dy, 1 + dz:p.shape[2] - 1 + dz]
                      for dx, dy, dz in OFFSETS], axis=-1)
    cand = (grid == 0) & ((neigh > 0).sum(-1) >= k)
    vals = neigh[cand]  # (N, 26) neighbour types of each candidate
    modes = np.zeros(len(vals), dtype=grid.dtype)
    nv = int(grid.max()) + 1
    for s in range(0, len(vals), 4096):  # in chunks to limit memory
        v = vals[s:s + 4096]
        counts = np.zeros((len(v), nv), dtype=np.int32)
        np.add.at(counts, (np.repeat(np.arange(len(v)), v.shape[1]), v.ravel()), 1)
        counts[:, 0] = 0  # air never wins
        modes[s:s + 4096] = counts.argmax(1)
    out = grid.copy()
    out[cand] = modes
    return out


###############################################################################
# Training

class Batches(torch.utils.data.IterableDataset):
    # Endless stream of (damaged, original) training batches
    def __init__(self, grids, size, n, vocab, inv, seed):
        self.grids = grids
        self.size = size
        self.n = n
        self.vocab = vocab
        self.inv = inv
        self.seed = seed

    def __iter__(self):
        info = torch.utils.data.get_worker_info()
        rng = random.Random(self.seed + (info.id if info else 0))
        while True:
            yield make_batch(self.grids, self.size, self.n, self.vocab, self.inv, rng)


def make_batch(grids, size, n, vocab, inv, rng):
    targets, inputs = [], []
    for _ in range(n):
        t = augment(crop(grids[rng.randrange(len(grids))], size, rng), vocab, inv, rng)
        targets.append(t)
        inputs.append(corrupt(t, vocab, rng))
    return torch.from_numpy(np.stack(inputs)), torch.from_numpy(np.stack(targets))


def candidates(inp_t):
    # Positions the model predicts at: the input blocks plus air within 2 blocks of them
    return F.max_pool3d((inp_t > 0).float()[:, None], 5, stride=1, padding=2)[:, 0] > 0


def palette_mask(inp_t, V):
    # Block types each input contains (plus air). The model can only output these
    mask = torch.zeros(inp_t.shape[0], V, dtype=torch.bool, device=inp_t.device)
    for b in range(inp_t.shape[0]):
        mask[b, torch.unique(inp_t[b])] = True
    mask[:, 0] = True
    return mask


def step_loss(model, inp_t, tgt_t, V):
    # Cross-entropy at the candidate positions; positions that changed are weighted 5x
    feats, _ = model(inp_t)
    idx = candidates(inp_t).nonzero()
    logits = model.repair_logits(feats, idx, inp_t)
    pal = palette_mask(inp_t, V)[idx[:, 0]]
    target = tgt_t[idx[:, 0], idx[:, 1], idx[:, 2], idx[:, 3]]
    ok = pal.gather(1, target[:, None])[:, 0]  # skip targets whose type is not in the input
    logits = logits.masked_fill(~pal, -1e4)
    src = inp_t[idx[:, 0], idx[:, 1], idx[:, 2], idx[:, 3]]
    weight = torch.where(src != target, 5.0, 1.0)  # deleted blocks and added terrain
    loss = F.cross_entropy(logits[ok], target[ok], reduction="none")
    return (loss * weight[ok]).sum() / weight[ok].sum()


###############################################################################
# Evaluation

@torch.no_grad()
def predict(model, inp, V, device):
    # Repaired grid for one damaged grid
    inp_t = torch.from_numpy(inp[None]).to(device)
    feats, _ = model(inp_t)
    idx = candidates(inp_t).nonzero()
    logits = model.repair_logits(feats, idx, inp_t)
    logits = logits.masked_fill(~palette_mask(inp_t, V)[idx[:, 0]], -1e4)
    out = np.zeros_like(inp)
    out[tuple(idx[:, 1:].cpu().numpy().T)] = logits.argmax(1).cpu().numpy()
    return out


def eval_cases(val_grids, vocab, seed, limit):
    # Fixed damaged validation cases, the same every evaluation
    """
    Returns:
        list of (original, 20% deleted, terrain added) grids
    """
    rng = random.Random(seed)
    cases = []
    for g in val_grids[:limit]:
        dmg = corrupt(g, vocab, rng, delete=(0.2, 0.2), terrain_p=0.0)
        ter = corrupt(g, vocab, rng, delete=None, terrain_p=1.0)
        cases.append((g, dmg, ter))
    return cases


def score_fill(cases, preds, kept=False):
    # Recall (deleted blocks restored), precision (added blocks that are correct) and F1.
    # With kept=True, also the share of surviving blocks left unchanged
    exact = placed = deleted = same = present = 0
    for (g, dmg, _), pred in zip(cases, preds):
        dmask = (g > 0) & (dmg == 0)
        exact += int(((pred == g) & dmask).sum())
        placed += int(((dmg == 0) & (pred > 0)).sum())
        deleted += int(dmask.sum())
        same += int(((pred == dmg) & (dmg > 0)).sum())
        present += int((dmg > 0).sum())
    rec = exact / max(deleted, 1)
    prec = exact / max(placed, 1)
    out = (rec, prec, 2 * rec * prec / max(rec + prec, 1e-9))
    if kept:
        return out + (same / max(present, 1),)
    return out


def evaluate(model, cases, V, device):
    # Repair metrics of the model on fixed validation cases
    model.eval()
    preds = [predict(model, dmg, V, device) for _, dmg, _ in cases]
    rec, prec, f1, kept = score_fill(cases, preds, kept=True)
    total = Counter()
    for g, _, ter in cases:
        tmask = (ter > 0) & (g == 0)  # the added terrain
        removed = (ter > 0) & (predict(model, ter, V, device) == 0)
        total["terrain"] += int(tmask.sum())
        total["hit"] += int((removed & tmask).sum())
        total["removed"] += int(removed.sum())
    model.train()
    return {"model_restored": rec, "model_precision": prec, "model_f1": f1, "kept_unchanged": kept,
            "terrain_recall": total["hit"] / max(total["terrain"], 1),
            "terrain_precision": total["hit"] / max(total["removed"], 1)}


###############################################################################
# Training Curve and Examples

def plot_training_curve(run_dir):
    # Plots loss and validation repair F1 from the log written during training
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rows = list(csv.DictReader(open(run_dir / "log.csv")))
    steps = [int(r["step"]) for r in rows]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 3.6))

    ax1.set_title("Loss")
    ax1.plot(steps, [float(r["train_loss"]) for r in rows], label="train")
    ax1.plot(steps, [float(r["val_loss"]) for r in rows], label="validation")
    ax1.set_xlabel("step")
    ax1.set_ylabel("weighted cross-entropy")
    ax1.legend()

    ax2.set_title("Validation (40 builds)")
    ax2.plot(steps, [100 * float(r["model_f1"]) for r in rows], label="model: repair F1")
    ax2.plot(steps, [100 * float(r["baseline_f1"]) for r in rows], "--", label="26-neighbour baseline F1")
    ax2.plot(steps, [100 * float(r["terrain_recall"]) for r in rows], label="model: terrain removed")
    ax2.set_xlabel("step")
    ax2.set_ylabel("%")
    ax2.legend(fontsize=8)

    fig.tight_layout()
    fig.savefig(run_dir / "learning_curve.png", dpi=160)


def save_examples(model, val_grids, vocab, inv, V, device, run_dir):
    # Renders one validation build: original, damaged, model repair and baseline
    from preview import render
    rng = random.Random(11)
    # largest of the first 80 validation builds with under 6000 blocks
    g = max(val_grids[:80], key=lambda x: (x > 0).sum() if (x > 0).sum() < 6000 else 0)
    dmg = add_terrain(corrupt(g, vocab, rng, delete=(0.2, 0.2), terrain_p=0.0), vocab, rng, 2)

    def blocks(a):
        return [(int(x), int(y), int(z), inv[int(v)]) for (x, y, z), v in zip(np.argwhere(a > 0), a[a > 0])]

    model.eval()
    render(blocks(g), "original", run_dir / "example_1_original.png")
    render(blocks(dmg), "input: 20% deleted + terrain added", run_dir / "example_2_damaged.png")
    render(blocks(predict(model, dmg, V, device)), "model repair", run_dir / "example_3_model.png")
    render(blocks(neighbour_fill(dmg)), "26-neighbour baseline (k=1)", run_dir / "example_4_baseline.png")


###############################################################################
# Main

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--builds", type=int, default=4000)
    parser.add_argument("--minutes", type=float, default=60)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--crop", type=int, default=32)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--eval-every", type=int, default=250)
    parser.add_argument("--final-eval", type=int, default=300, help="validation builds in the final evaluation")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--run", default="repair_v1")
    parser.add_argument("--threads", type=int, default=0)
    parser.add_argument("--resume", action="store_true", help="continue from <run>/last.pt")
    parser.add_argument("--raw", action="store_true", help="builds as downloaded, without stripping attached ground")
    args = parser.parse_args()
    if args.prepare:
        prepare(args.builds, args.seed, strip=not args.raw)
        return

    run_dir = RUNS / args.run
    if args.threads:
        torch.set_num_threads(args.threads)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)
    run_dir.mkdir(parents=True, exist_ok=True)

    ###########################################################################
    # Split the builds 85/15 into training and validation
    builds = pickle.load(open(RAW_CACHE if args.raw else CACHE, "rb"))
    rng.shuffle(builds)
    n_val = int(0.15 * len(builds))
    val, train = builds[:n_val], builds[n_val:]
    vocab = make_vocab(train)
    inv = {i: n for n, i in vocab.items()}
    V = len(vocab)
    train_grids = [to_grid(b, vocab) for b in train]
    val_grids = [to_grid(b, vocab) for b in val]

    model = StructureUNet(V).to(device)
    n_params = sum(p.numel() for p in model.parameters())
    print(f"device {device}; {len(train)} train / {len(val)} val builds; vocab {V}; {n_params:,} parameters",
          flush=True)

    ###########################################################################
    # Optimizer, data loader and fixed validation data
    optimizer = optim.Adam(model.parameters(), lr=1e-3, weight_decay=1e-6)
    loader = torch.utils.data.DataLoader(Batches(train_grids, args.crop, args.batch, vocab, inv, args.seed),
                                         batch_size=None, num_workers=args.workers)
    val_rng = random.Random(123)
    val_batches = [make_batch(val_grids, args.crop, args.batch, vocab, inv, val_rng) for _ in range(6)]
    cases = eval_cases(val_grids, vocab, seed=7, limit=40)
    base = score_fill(cases, [neighbour_fill(dmg) for _, dmg, _ in cases])
    print(f"baseline on the 40 eval builds: restored {base[0]:.1%} precision {base[1]:.1%} F1 {base[2]:.3f}",
          flush=True)

    start_time = time.time()
    step = 0
    best = float("inf")
    train_losses = []
    if args.resume and (run_dir / "last.pt").exists():
        checkpoint = torch.load(run_dir / "last.pt", map_location=device)
        model.load_state_dict(checkpoint["model"])
        optimizer.load_state_dict(checkpoint["opt"])
        step = checkpoint["step"]
        best = checkpoint["best"]
        start_time = time.time() - 60 * checkpoint["minutes"]
        print(f"resumed at step {step} ({checkpoint['minutes']:.0f} min)", flush=True)
        loader = torch.utils.data.DataLoader(
            Batches(train_grids, args.crop, args.batch, vocab, inv, args.seed + step),
            batch_size=None, num_workers=args.workers)
    resumed = step > 0
    log = open(run_dir / "log.csv", "a" if resumed else "w", newline="")
    writer = csv.writer(log)
    if not resumed:
        writer.writerow(["step", "minutes", "train_loss", "val_loss", "model_restored", "model_precision",
                         "model_f1", "baseline_restored", "baseline_precision", "baseline_f1", "terrain_recall",
                         "terrain_precision", "kept_unchanged"])

    ###########################################################################
    # Train for a fixed time budget, with cosine learning rate decay over that budget
    for inp, tgt in loader:
        frac = min(1.0, (time.time() - start_time) / 60 / args.minutes)
        for group in optimizer.param_groups:
            group["lr"] = 1e-3 * (0.05 + 0.95 * 0.5 * (1 + math.cos(math.pi * frac)))
        loss = step_loss(model, inp.to(device), tgt.to(device), V)
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
        train_losses.append(loss.item())
        step += 1
        done = (time.time() - start_time) / 60 >= args.minutes

        if step % args.eval_every == 0 or done:
            model.eval()
            with torch.no_grad():
                val_loss = float(np.mean([step_loss(model, i.to(device), t.to(device), V).item()
                                          for i, t in val_batches]))
            m = evaluate(model, cases, V, device)
            minutes = (time.time() - start_time) / 60
            writer.writerow([step, round(minutes, 1), round(float(np.mean(train_losses)), 4), round(val_loss, 4),
                             round(m["model_restored"], 4), round(m["model_precision"], 4), round(m["model_f1"], 4),
                             round(base[0], 4), round(base[1], 4), round(base[2], 4),
                             round(m["terrain_recall"], 4), round(m["terrain_precision"], 4),
                             round(m["kept_unchanged"], 4)])
            log.flush()
            print(f"step {step} ({minutes:.0f} min): train {np.mean(train_losses):.3f} val {val_loss:.3f} | "
                  f"restored {m['model_restored']:.1%} precision {m['model_precision']:.1%} "
                  f"F1 {m['model_f1']:.3f} | terrain recall {m['terrain_recall']:.1%} "
                  f"precision {m['terrain_precision']:.1%} | kept unchanged {m['kept_unchanged']:.1%}", flush=True)
            train_losses = []
            # keep the checkpoint with the lowest validation loss
            if val_loss < best:
                best = val_loss
                torch.save({"model": model.state_dict(), "vocab": vocab, "step": step}, run_dir / "best.pt")
            torch.save({"model": model.state_dict(), "opt": optimizer.state_dict(), "step": step, "best": best,
                        "minutes": minutes, "vocab": vocab}, run_dir / "last.pt")
            model.train()
        if done:
            break

    ###########################################################################
    # Final evaluation of the best checkpoint on more validation builds
    model.load_state_dict(torch.load(run_dir / "best.pt", map_location=device)["model"])
    full = eval_cases(val_grids, vocab, seed=7, limit=args.final_eval)
    final = evaluate(model, full, V, device)
    fb = score_fill(full, [neighbour_fill(dmg) for _, dmg, _ in full])
    final.update({"baseline_restored": fb[0], "baseline_precision": fb[1], "baseline_f1": fb[2],
                  "steps": step, "minutes": round((time.time() - start_time) / 60, 1), "parameters": n_params,
                  "vocab": V, "train_builds": len(train), "val_builds": len(val), "best_val_loss": best,
                  "device": device})
    json.dump(final, open(run_dir / "metrics.json", "w"), indent=2)
    print(json.dumps(final, indent=2), flush=True)

    plot_training_curve(run_dir)
    save_examples(model, val_grids, vocab, inv, V, device, run_dir)


if __name__ == "__main__":
    main()
