# APS360 Project - repair model tested on new data
# The repair model was trained only on PMC, GrabCraft, vanilla, Shulkr and Hack337 builds.
# This scores it on builds from the 4 websites added afterwards, with the same filters,
# damage and metrics as the validation evaluation in train_repair.py.
# AI assistance (Claude) was used in writing this file.
#
# Usage: py -3.13 -I eval_newsources.py [--n 300] [--threads 6]

import argparse
import csv
import json
import pickle
import random
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import torch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "data_collection"))
sys.path.insert(0, str(HERE))
import train_repair as R
from model import StructureUNet

NEW_SOURCES = {"mcbuild", "phantom", "schematicraft", "buildguides"}


def load_builds(n, seed):
    # Load n builds from the new websites that are not in the repair training cache
    """
    Returns:
        builds: list of builds in the same format as train_repair.py
        n_eligible: number of builds that passed the filters
    """
    from extractor_check import load_batch, make_batches
    from preview import AIRISH
    rows = []
    for r in csv.DictReader(open(R.DATA / "clean" / "manifest.csv", encoding="utf-8")):
        if r["source"] not in NEW_SOURCES or r["status"] != "kept" or not 200 <= int(r["blocks"]) <= 20_000:
            continue
        if max(int(r["dx"]), int(r["dy"]), int(r["dz"])) <= 64:
            rows.append(r)
    seen = {b["id"] for b in pickle.load(open(R.RAW_CACHE, "rb"))}
    rows = [r for r in rows if f"{r['source']}:{r['id']}" not in seen]

    rng = random.Random(seed)
    sample = rng.sample(rows, min(len(rows), int(n * 1.2)))  # extra, since some builds get dropped
    builds = []
    for batch in make_batches(sample):
        for row, blocks in load_batch(batch):
            blocks = [b for b in blocks if not AIRISH.search(b[3].lower())]
            if len(blocks) < 200:
                continue
            xyz = np.array([b[:3] for b in blocks], dtype=np.int32)
            xyz -= xyz.min(0)
            builds.append({"id": f"{row['source']}:{row['id']}", "xyz": xyz.astype(np.int16),
                           "names": [R.bare(b[3]) for b in blocks]})
    rng.shuffle(builds)
    return builds[:n], len(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=300)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--threads", type=int, default=0)
    parser.add_argument("--run", default="repair_local")
    args = parser.parse_args()
    if args.threads:
        torch.set_num_threads(args.threads)
    start_time = time.time()

    # load the trained repair model
    checkpoint = torch.load(R.RUNS / args.run / "best.pt", map_location="cpu")
    vocab = checkpoint["vocab"]
    V = len(vocab)
    model = StructureUNet(V)
    model.load_state_dict(checkpoint["model"])
    model.eval()

    builds, n_eligible = load_builds(args.n, args.seed)
    sources = Counter(b["id"].split(":")[0] for b in builds)
    print(f"{len(builds)} new-source builds (from {n_eligible} eligible); {sources}", flush=True)

    # same damaged cases and metrics as the validation set, for the model and the baseline
    grids = [R.to_grid(b, vocab) for b in builds]
    cases = R.eval_cases(grids, vocab, seed=7, limit=len(grids))
    with torch.no_grad():
        metrics = R.evaluate(model, cases, V, "cpu")
    base = R.score_fill(cases, [R.neighbour_fill(dmg) for _, dmg, _ in cases])
    metrics.update({"baseline_restored": base[0], "baseline_precision": base[1], "baseline_f1": base[2],
                    "builds": len(builds), "eligible": n_eligible, "sources": dict(sources),
                    "minutes": round((time.time() - start_time) / 60, 1)})

    out_dir = R.RUNS / "repair_newsources"
    out_dir.mkdir(parents=True, exist_ok=True)
    json.dump(metrics, open(out_dir / "metrics.json", "w"), indent=2)
    print(json.dumps(metrics, indent=2), flush=True)


if __name__ == "__main__":
    main()
