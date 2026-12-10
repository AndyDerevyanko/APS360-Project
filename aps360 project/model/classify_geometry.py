# APS360 Project - hand-made shape features + block type shares -> MLP
# With --seeds 5 this also trains the final classifier: 5 MLPs on materials + size + shape
# + the CNN summary, with their predicted probabilities averaged.
# AI assistance (Claude) was used in writing this file.
#
# Usage: py -3.13 -I classify_geometry.py [--seeds 5]

import argparse
import json
import pickle
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import classify_baseline as B
import train_classify as C


###############################################################################
# Shape Features

def geometry(b):
    # 27 shape features of a build, from its 32^3 downscaled blocks
    """
    Returns:
        8 height bands (share of blocks), 8 height bands (footprint width), fill of the
        bounding box, fill of the footprint, mirror symmetry in x and z, hollowness
        along x and z, centre of mass height, top band share and 3 aspect ratios
    """
    xyz = b["xyz"].astype(np.int64)
    d = xyz.max(0) + 1
    occ = np.zeros(d, dtype=bool)
    occ[tuple(xyz.T)] = True
    n = occ.sum()

    # profiles over 8 bands of the build's own height
    ybins = np.minimum((np.arange(d[1]) * 8) // d[1], 7)
    per_y = occ.sum((0, 2))
    height_share = np.bincount(ybins, weights=per_y, minlength=8) / n
    width = np.array([occ[:, y, :].sum() for y in range(d[1])]) / max(d[0] * d[2], 1)
    width_prof = np.bincount(ybins, weights=width, minlength=8) / np.maximum(np.bincount(ybins, minlength=8), 1)

    footprint = occ.any(1)
    # symmetry = overlap (IoU) of the build with its mirror image
    sym_x = (occ & occ[::-1]).sum() / max((occ | occ[::-1]).sum(), 1)
    sym_z = (occ & occ[:, :, ::-1]).sum() / max((occ | occ[:, :, ::-1]).sum(), 1)

    def enclosed(axis):
        # Number of empty cells with a block on both sides along the axis
        before = np.cumsum(occ, axis) > 0
        after = np.flip(np.cumsum(np.flip(occ, axis), axis), axis) > 0
        return (~occ & before & after).sum()

    empty = max(occ.size - n, 1)
    com = (xyz[:, 1].mean() + 0.5) / d[1]
    others = [n / occ.size, footprint.sum() / footprint.size, sym_x, sym_z,
              enclosed(0) / empty, enclosed(2) / empty, com, height_share[-1],
              np.log(d[1] / d[0]), np.log(d[1] / d[2]), np.log(max(d[0], d[2]) / min(d[0], d[2]))]
    return np.concatenate([height_share, width_prof, others]).astype(np.float32)


def standardize(X):
    # Standardize every split with the training mean and std
    mu, sd = X["tr"].mean(0), X["tr"].std(0) + 1e-6
    return {k: ((v - mu) / sd).astype(np.float32) for k, v in X.items()}


def make_mlp(n_features, n_classes):
    return nn.Sequential(nn.Linear(n_features, 256), nn.ReLU(), nn.Dropout(0.3), nn.Linear(256, n_classes))


###############################################################################
# Main

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seeds", type=int, default=0, help="also train this many seeds of the best set and average them")
    args = parser.parse_args()

    builds = [b for b in pickle.load(open(C.DATA / "cache" / "classify_builds_all.pkl", "rb"))
              if b["group"] in C.GROUPS]
    train, val, test = B.split(builds)
    parts = (("tr", train), ("va", val), ("te", test))
    geo_all = np.stack([geometry(b) for b in builds])

    # the CNN summaries saved by classify_fusion.py, if available
    summary_path = HERE.parent / "runs" / "classify_fusion" / "g.npy"
    S = np.load(summary_path) if summary_path.exists() else None

    doc_freq = Counter(n for i in train for n in B.counts_of(builds[i]))
    names = sorted(n for n, k in doc_freq.items() if k >= 20)
    H = {k: B.features(builds, idx, names) for k, idx in parts}  # materials + size
    Geo = {k: geo_all[idx] for k, idx in parts}
    y = {k: np.array([C.GROUPS.index(builds[i]["group"]) for i in idx]) for k, idx in parts}
    counts = Counter(y["tr"].tolist())
    class_weights = torch.tensor([(len(train) / (len(C.GROUPS) * counts[g])) ** 0.5 if counts[g] else 0.0
                                  for g in range(len(C.GROUPS))], dtype=torch.float32)

    # H[k][:, -4:] are the 4 size features
    sets = {"geometry_only": standardize({k: np.concatenate([Geo[k], H[k][:, -4:]], 1) for k in H}),
            "materials_plus_geometry": standardize({k: np.concatenate([H[k], Geo[k]], 1) for k in H})}
    if S is not None:
        sets["materials_geometry_cnn"] = standardize(
            {k: np.concatenate([H[k], Geo[k], S[idx]], 1) for k, idx in parts})

    out = {"train_n": len(train), "val_n": len(val), "test_n": len(test), "geometry_features": geo_all.shape[1]}
    for name, X in sets.items():
        model = make_mlp(X["tr"].shape[1], len(C.GROUPS))
        model = B.fit(model, X["tr"], y["tr"], X["va"], y["va"], class_weights)
        val_result, val_pred = B.report(model, X["va"], y["va"])
        out[name] = {"val": val_result, "test": B.report(model, X["te"], y["te"])[0]}
        per_class = {}
        for c in range(len(C.GROUPS)):
            tp = int(((val_pred == c) & (y["va"] == c)).sum())
            per_class[C.GROUPS[c]] = round(2 * tp / max(int((val_pred == c).sum() + (y["va"] == c).sum()), 1), 3)
        out[name]["val_per_class_f1"] = per_class
        print(name, json.dumps(out[name]), flush=True)

    ###########################################################################
    # Final model: the best feature set trained with several seeds, probabilities averaged
    if args.seeds:
        X = sets["materials_geometry_cnn" if S is not None else "materials_plus_geometry"]
        probs = {"va": 0, "te": 0}
        single = []
        for seed in range(args.seeds):
            model = make_mlp(X["tr"].shape[1], len(C.GROUPS))
            model = B.fit(model, X["tr"], y["tr"], X["va"], y["va"], class_weights, seed=seed)
            single.append({k: B.report(model, X[k], y[k])[0] for k in ("va", "te")})
            with torch.no_grad():
                for k in probs:
                    probs[k] = probs[k] + torch.softmax(model(torch.from_numpy(X[k])), 1).numpy()
        ensemble = {k: {"accuracy": float((probs[k].argmax(1) == y[k]).mean()),
                        "macro_f1": C.macro_f1(y[k].tolist(), probs[k].argmax(1).tolist())} for k in probs}
        # mean and std of the single models
        spread = {}
        for k in ("va", "te"):
            for metric in ("accuracy", "macro_f1"):
                values = [s[k][metric] for s in single]
                spread[f"{k}_{metric}"] = [float(np.mean(values)), float(np.std(values))]
        out["seeds"] = {"n": args.seeds, "single_mean_std": spread, "ensemble": ensemble}
        print("seeds", json.dumps(out["seeds"]), flush=True)

    run_dir = HERE.parent / "runs" / "classify_geometry"
    run_dir.mkdir(parents=True, exist_ok=True)
    json.dump(out, open(run_dir / "metrics.json", "w"), indent=2)


if __name__ == "__main__":
    main()
