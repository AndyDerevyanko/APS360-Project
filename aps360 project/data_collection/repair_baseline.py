"""Repair baseline: fill each empty position with the most common block type among its 26 neighbours.

Usage: py -3.13 repair_baseline.py [--builds N] [--delete 0.2] [--seed 0]
For a random sample of clean builds (manifest status "kept", <=30k blocks, every side <=128):
  1. damage: delete ~20% of the blocks as random connected shapes (grown through face neighbours)
  2. fill: every air position inside the bounding box (+1 margin) with at least k solid neighbours
     gets the most common neighbouring block type; done for every k = 1..13
  3. score, per k: exact = deleted blocks restored with the exact original type (recall = exact / deleted)
                   any   = deleted blocks given some block
                   wrong = blocks placed where the original had air (false fills)
                   precision = exact / all blocks placed; k is chosen by F1 of precision and recall
Writes ../training data/clean/repair_baseline.csv (per k totals) and prints the table;
renders one example (original / damaged / filled at the best k) into ../training data/_previews.
The baseline is never told which positions were deleted, the same as the model at inference.
"""
import argparse
import csv
import random
from collections import Counter

import numpy as np

from extractor_check import load_batch, make_batches
from preview import AIRISH, DATA, OUT as PREVIEWS, render

KS = range(1, 14)
OFFSETS = [(dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1) if (dx, dy, dz) != (0, 0, 0)]
FACES = [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]


def damage(blocks, rate, rng):
    """Delete ~rate of the blocks as connected shapes of 5-40 blocks grown through face neighbours."""
    pos = {b[:3] for b in blocks}
    target, deleted = int(rate * len(pos)), set()
    remaining = list(pos)
    while len(deleted) < target:
        seed = rng.choice(remaining)
        if seed in deleted:
            continue
        size, shape, frontier = rng.randint(5, 40), {seed}, [seed]
        while frontier and len(shape) < size and len(deleted) + len(shape) < target:
            x, y, z = frontier.pop(rng.randrange(len(frontier)))
            for dx, dy, dz in FACES:
                n = (x + dx, y + dy, z + dz)
                if n in pos and n not in shape and n not in deleted:
                    shape.add(n)
                    frontier.append(n)
        deleted |= shape
    return deleted


def fill(grid, ks):
    """grid: int array, 0 = air. Returns {k: filled grid} for every k (single pass, no iteration)."""
    p = np.pad(grid, 1)
    neigh = np.stack([p[1 + dx:p.shape[0] - 1 + dx, 1 + dy:p.shape[1] - 1 + dy, 1 + dz:p.shape[2] - 1 + dz]
                      for dx, dy, dz in OFFSETS], axis=-1)
    count = (neigh > 0).sum(-1)
    cand = np.argwhere((grid == 0) & (count >= min(ks)))
    modes = np.zeros(len(cand), dtype=grid.dtype)
    for i, (x, y, z) in enumerate(cand):
        vals = neigh[x, y, z]
        vals = vals[vals > 0]
        modes[i] = Counter(vals.tolist()).most_common(1)[0][0]
    out = {}
    cnt = count[tuple(cand.T)] if len(cand) else np.zeros(0)
    for k in ks:
        g = grid.copy()
        sel = cnt >= k
        g[tuple(cand[sel].T)] = modes[sel]
        out[k] = g
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--builds", type=int, default=300)
    ap.add_argument("--delete", type=float, default=0.2)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    rows = [r for r in csv.DictReader(open(DATA / "clean" / "manifest.csv", encoding="utf-8"))
            if r["status"] == "kept" and 100 <= int(r["blocks"]) <= 30_000
            and max(int(r["dx"]), int(r["dy"]), int(r["dz"])) <= 128]
    sample = rng.sample(rows, min(args.builds, len(rows)))
    print(f"{len(sample)} builds sampled from {len(rows)} eligible", flush=True)

    tot = {k: Counter() for k in KS}
    example, n_done = None, 0
    for batch in make_batches(sample):
        for row, blocks in load_batch(batch):
            blocks = [b for b in blocks if not AIRISH.search(b[3].lower())]
            if len(blocks) < 100:
                continue
            xyz = np.array([b[:3] for b in blocks])
            xyz -= xyz.min(0) - 1  # one block of air margin on every side
            names = sorted({b[3].lower().split("[")[0] for b in blocks})
            ids = {n: i + 1 for i, n in enumerate(names)}
            orig = np.zeros(tuple(xyz.max(0) + 2), dtype=np.int32)
            orig[tuple(xyz.T)] = [ids[b[3].lower().split("[")[0]] for b in blocks]

            deleted = damage([tuple(p) for p in xyz.tolist()], args.delete, rng)
            dmg = orig.copy()
            dmg[tuple(np.array(list(deleted)).T)] = 0
            dmask = np.zeros_like(orig, dtype=bool)
            dmask[tuple(np.array(list(deleted)).T)] = True
            air = orig == 0

            filled = fill(dmg, KS)
            for k, g in filled.items():
                tot[k]["deleted"] += int(dmask.sum())
                tot[k]["exact"] += int(((g == orig) & dmask).sum())
                tot[k]["any"] += int(((g > 0) & dmask).sum())
                tot[k]["wrong"] += int(((g > 0) & air).sum())
            if example is None and 2000 <= len(blocks) <= 8000:
                example = (row, orig, dmg, filled, names)
            n_done += 1
        print(f"  {n_done} builds done", flush=True)

    out = DATA / "clean" / "repair_baseline.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["k", "deleted", "exact", "recall_exact_pct", "any_pct", "false_fills", "precision_pct", "f1"])
        print(f"\n{'k':>3} {'recall':>8} {'any':>7} {'false fills':>12} {'precision':>10} {'F1':>6}")
        best = None
        for k in KS:
            t = tot[k]
            rec, an = t["exact"] / t["deleted"], t["any"] / t["deleted"]
            placed = t["any"] + t["wrong"]  # every block the rule put down
            prec = t["exact"] / max(placed, 1)
            f1 = 2 * prec * rec / max(prec + rec, 1e-9)
            w.writerow([k, t["deleted"], t["exact"], round(100 * rec, 2), round(100 * an, 2), t["wrong"],
                        round(100 * prec, 2), round(f1, 4)])
            print(f"{k:>3} {100 * rec:>7.1f}% {100 * an:>6.1f}% {t['wrong']:>12} {100 * prec:>9.1f}% {f1:>6.3f}")
            if best is None or f1 > best[1]:
                best = (k, f1)
    print(f"\nbuilds: {n_done}; best k by F1: {best[0]} (F1 {best[1]:.3f}); wrote {out}")

    if example:
        row, orig, dmg, filled, names = example
        def to_blocks(g):
            return [(int(x), int(y), int(z), names[v - 1]) for (x, y, z), v in zip(np.argwhere(g > 0), g[g > 0])]
        tag = f"{row['source']}_{str(row['id']).replace(':', '_')[:30]}"
        render(to_blocks(orig), f"original: {row['title'][:40]}", PREVIEWS / f"repair_{tag}_1_original.png")
        render(to_blocks(dmg), "damaged (20% deleted)", PREVIEWS / f"repair_{tag}_2_damaged.png")
        render(to_blocks(filled[best[0]]), f"26-neighbour fill, k={best[0]}", PREVIEWS / f"repair_{tag}_3_filled.png")


if __name__ == "__main__":
    main()
