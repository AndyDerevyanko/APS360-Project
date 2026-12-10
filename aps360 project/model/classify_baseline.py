# APS360 Project - materials + size classifier (no shape information)
# Inputs are log(1 + 1000 * share) of each block type used in >= 20 training builds,
# plus 4 size features. Trains a softmax regression and an MLP.
# AI assistance (Claude) was used in writing this file.
#
# Usage: py -3.13 -I classify_baseline.py [--cache ../training data/cache/classify_builds_all.pkl]

import argparse
import csv
import json
import pickle
import random
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.optim as optim

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import train_classify as C


###############################################################################
# Data Loading

def split(builds):
    # Same split as train_classify.py: the checked builds (with their corrected group) are the
    # test set, and 10% of the rest is validation
    """
    Returns:
        train, val, test: lists of indices into builds
    """
    checked = {r["id"]: (r["checked_group"] or r["llm_group"])
               for r in csv.DictReader(open(C.CHECK, encoding="utf-8"))}
    test = [i for i, b in enumerate(builds) if b["id"] in checked]
    for i in test:
        builds[i]["group"] = checked[builds[i]["id"]]
    rest = [i for i, b in enumerate(builds) if b["id"] not in checked]
    random.Random(0).shuffle(rest)
    n_val = max(200, len(rest) // 10)
    return rest[n_val:], rest[:n_val], test


def counts_of(b):
    # Number of blocks of each type in a build
    if "counts" in b:
        return b["counts"]
    return Counter(b["names"])  # older cache: downscaled cells only


def features(builds, idx, names):
    # One row per build: the block type shares for `names`, then the 4 size features
    col = {n: i for i, n in enumerate(names)}
    X = np.zeros((len(idx), len(names) + 4), dtype=np.float32)
    for row, i in enumerate(idx):
        counts = counts_of(builds[i])
        total = sum(counts.values())
        for n, k in counts.items():
            j = col.get(n)
            if j is not None:
                X[row, j] = np.log1p(1000 * k / total)
        X[row, -4:] = builds[i]["size"]
    return X


###############################################################################
# Training

def fit(model, X_train, y_train, X_val, y_val, class_weights, epochs=60, lr=2e-3, wd=1e-4, seed=0):
    # Train with AdamW (batch size 256) and keep the epoch with the best validation macro-F1
    """
    Args:
        model: PyTorch neural network object
        X_train, y_train: training features and labels (numpy arrays)
        X_val, y_val: validation features and labels (numpy arrays)
        class_weights: loss weight of each class
    Returns:
        model: the trained model, in eval mode
    """
    torch.manual_seed(seed)
    criterion = nn.CrossEntropyLoss(weight=class_weights, label_smoothing=0.05)
    optimizer = optim.AdamW(model.parameters(), lr=lr, weight_decay=wd)
    X_train, y_train, X_val = torch.from_numpy(X_train), torch.from_numpy(y_train), torch.from_numpy(X_val)
    best_f1, best_state = -1, None
    for epoch in range(epochs):
        model.train()
        perm = torch.randperm(len(X_train))
        for s in range(0, len(perm), 256):
            batch = perm[s:s + 256]
            loss = criterion(model(X_train[batch]), y_train[batch])
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
        model.eval()
        with torch.no_grad():
            pred = model(X_val).argmax(1).numpy()
        f1 = C.macro_f1(y_val.tolist(), pred.tolist())
        if f1 > best_f1:
            best_f1 = f1
            best_state = {k: v.clone() for k, v in model.state_dict().items()}
    model.load_state_dict(best_state)
    return model.eval()


def report(model, X, y):
    # Accuracy and macro-F1 of the model, plus its predictions
    with torch.no_grad():
        pred = model(torch.from_numpy(X)).argmax(1).numpy()
    return {"accuracy": float((pred == y).mean()), "macro_f1": C.macro_f1(y.tolist(), pred.tolist())}, pred


###############################################################################
# Main

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", default=str(C.DATA / "cache" / "classify_builds_all.pkl"))
    parser.add_argument("--run", default="classify_baseline")
    parser.add_argument("--min-builds", type=int, default=20)
    args = parser.parse_args()

    builds = [b for b in pickle.load(open(args.cache, "rb")) if b["group"] in C.GROUPS]
    train, val, test = split(builds)
    parts = (("tr", train), ("va", val), ("te", test))

    # block types used in at least --min-builds training builds
    doc_freq = Counter(n for i in train for n in counts_of(builds[i]))
    names = sorted(n for n, k in doc_freq.items() if k >= args.min_builds)

    # features standardized with the training mean and std
    X = {k: features(builds, idx, names) for k, idx in parts}
    mu, sd = X["tr"].mean(0), X["tr"].std(0) + 1e-6
    X = {k: (v - mu) / sd for k, v in X.items()}
    y = {k: np.array([C.GROUPS.index(builds[i]["group"]) for i in idx]) for k, idx in parts}

    # class weights sqrt(N / (15 * n_X))
    counts = Counter(y["tr"].tolist())
    class_weights = torch.tensor([(len(train) / (len(C.GROUPS) * counts[g])) ** 0.5 if counts[g] else 0.0
                                  for g in range(len(C.GROUPS))], dtype=torch.float32)
    print(f"{len(train)} train / {len(val)} val / {len(test)} test; {len(names)} block types", flush=True)

    n_features, n_classes = X["tr"].shape[1], len(C.GROUPS)
    out = {"train_n": len(train), "val_n": len(val), "test_n": len(test), "features": n_features}
    models = {"softmax_regression": nn.Linear(n_features, n_classes),
              "mlp": nn.Sequential(nn.Linear(n_features, 256), nn.ReLU(), nn.Dropout(0.3),
                                   nn.Linear(256, n_classes))}
    for name, model in models.items():
        model = fit(model, X["tr"], y["tr"], X["va"], y["va"], class_weights)
        out[name] = {"val": report(model, X["va"], y["va"])[0], "test": report(model, X["te"], y["te"])[0]}
        print(name, json.dumps(out[name]), flush=True)

    run_dir = C.HERE.parent / "runs" / args.run
    run_dir.mkdir(parents=True, exist_ok=True)
    json.dump(out, open(run_dir / "metrics.json", "w"), indent=2)
    torch.save({"model": models["mlp"].state_dict(), "names": names, "mu": mu, "sd": sd}, run_dir / "mlp.pt")


if __name__ == "__main__":
    main()
