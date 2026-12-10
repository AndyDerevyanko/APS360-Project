# APS360 Project - does the CNN's summary of the shape help over the materials?
# The trained repair U-Net is frozen and its whole-structure summary (mean and max of the
# 128 channels) is computed once per build and saved to g.npy. The same MLP as
# classify_baseline.py is then trained on materials only, shape only, and both.
# AI assistance (Claude) was used in writing this file.
#
# Usage: py -3.13 -I classify_fusion.py [--threads 6]

import argparse
import json
import pickle
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import classify_baseline as B
import train_classify as C
from model import StructureUNet


@torch.no_grad()
def summary(model, ids):
    # Mean and max of the U-Net's global features (encoder only, no decoder)
    """
    Args:
        model: trained StructureUNet
        ids: (batch, 32, 32, 32) block ids
    Returns:
        (batch, 256) tensor
    """
    x = model.embed(ids).permute(0, 4, 1, 2, 3)
    e1 = model.enc1(x)
    e2 = model.enc2(F.max_pool3d(e1, 2))
    e3 = model.enc3(F.max_pool3d(e2, 2))
    b = model.bottleneck(F.max_pool3d(e3, 2))
    gfeat = model.global4(F.max_pool3d(b, 2, ceil_mode=True))
    gfeat = model.global5(F.max_pool3d(gfeat, 2, ceil_mode=True))
    return torch.cat([gfeat.mean(dim=(2, 3, 4)), gfeat.amax(dim=(2, 3, 4))], 1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", default=str(C.DATA / "cache" / "classify_builds_all.pkl"))
    parser.add_argument("--cnn", default=str(HERE.parent / "runs" / "repair_local" / "best.pt"))
    parser.add_argument("--threads", type=int, default=0)
    parser.add_argument("--run", default="classify_fusion")
    args = parser.parse_args()
    if args.threads:
        torch.set_num_threads(args.threads)
    run_dir = HERE.parent / "runs" / args.run
    run_dir.mkdir(parents=True, exist_ok=True)

    builds = [b for b in pickle.load(open(args.cache, "rb")) if b["group"] in C.GROUPS]
    train, val, test = B.split(builds)
    parts = (("tr", train), ("va", val), ("te", test))
    checkpoint = torch.load(args.cnn, map_location="cpu")
    vocab = checkpoint["vocab"]

    ###########################################################################
    # CNN summary of every build (computed once, then loaded from g.npy)
    summary_path = run_dir / "g.npy"
    if summary_path.exists():
        G = np.load(summary_path)
    else:
        model = StructureUNet(len(vocab))
        model.load_state_dict(checkpoint["model"])
        model.eval()
        G = np.zeros((len(builds), 256), dtype=np.float32)
        for s in range(0, len(builds), 48):
            ids = torch.from_numpy(np.stack([C.grid_of(b, vocab) for b in builds[s:s + 48]]))
            G[s:s + 48] = summary(model, ids).numpy()
            if s % 4800 == 0:
                print(f"  summaries {s}/{len(builds)}", flush=True)
        np.save(summary_path, G)

    ###########################################################################
    # Features, labels and class weights
    doc_freq = Counter(n for i in train for n in B.counts_of(builds[i]))
    names = sorted(n for n, k in doc_freq.items() if k >= 20)
    H = {k: B.features(builds, idx, names) for k, idx in parts}  # materials + size
    Gs = {k: G[idx] for k, idx in parts}
    y = {k: np.array([C.GROUPS.index(builds[i]["group"]) for i in idx]) for k, idx in parts}
    counts = Counter(y["tr"].tolist())
    class_weights = torch.tensor([(len(train) / (len(C.GROUPS) * counts[g])) ** 0.5 if counts[g] else 0.0
                                  for g in range(len(C.GROUPS))], dtype=torch.float32)

    def standardize(X):
        mu, sd = X["tr"].mean(0), X["tr"].std(0) + 1e-6
        return {k: (v - mu) / sd for k, v in X.items()}

    # H[k][:, -4:] are the 4 size features
    sets = {"materials_only": standardize(H),
            "shape_only": standardize({k: np.concatenate([Gs[k], H[k][:, -4:]], 1) for k in H}),
            "shape_plus_materials": standardize({k: np.concatenate([Gs[k], H[k]], 1) for k in H})}

    ###########################################################################
    # Train the same MLP on each feature set
    out = {"train_n": len(train), "val_n": len(val), "test_n": len(test), "cnn": args.cnn}
    for name, X in sets.items():
        X = {k: v.astype(np.float32) for k, v in X.items()}
        n_features, n_classes = X["tr"].shape[1], len(C.GROUPS)
        model = nn.Sequential(nn.Linear(n_features, 256), nn.ReLU(), nn.Dropout(0.3), nn.Linear(256, n_classes))
        model = B.fit(model, X["tr"], y["tr"], X["va"], y["va"], class_weights)
        out[name] = {"val": B.report(model, X["va"], y["va"])[0],
                     "test": B.report(model, X["te"], y["te"])[0]}
        print(name, json.dumps(out[name]), flush=True)
    json.dump(out, open(run_dir / "metrics.json", "w"), indent=2)


if __name__ == "__main__":
    main()
