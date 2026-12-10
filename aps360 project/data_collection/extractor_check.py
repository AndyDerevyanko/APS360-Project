"""Run buildingCatcher on every downloaded build and record how much of it survives extraction.

Usage: py -3.13 extractor_check.py [source ...] [--limit N] [--max-blocks N (default 100000)]
Resumable: builds already in the output csv are skipped; results are appended after every batch.
Builds checked: manifest rows that parsed and were kept or rejected only for terrain (filter_all.py).
Builds are laid out 64 blocks apart along x in synthetic .world files (~1.5M blocks per batch, no
ground under them) and run through c++/buildingCatcher/buildingCatcher.exe; blocks rewritten as
building_marker count as retained. Writes ../training data/clean/extractor_check.csv:
  source, id, blocks, natural_frac, retained, retained_frac, components
"""
import csv
import gzip
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from multiprocessing import Pool
from pathlib import Path

import numpy as np

from filter_all import low_priority
from natural_blocks import is_natural, norm
from preview import (AIRISH, COMMUNITY, DATA, community_blocks, community_zip, grabcraft_blocks, hack337_blocks,
                     load_nbt_bytes, nbt_blocks)
from nbt import nbt

ROOT = Path(__file__).resolve().parents[2]
EXE = ROOT / "c++" / "buildingCatcher" / "buildingCatcher.exe"
OUT = DATA / "clean" / "extractor_check.csv"
GAP, BASE_Y, BATCH_BLOCKS = 64, 64, 1_500_000
FIELDS = ["source", "id", "blocks", "natural_frac", "retained", "retained_frac", "components"]


def pmc_records(shard, wanted):
    with open(shard, "rb") as f:
        i = 0
        while wanted:
            head = f.read(12)
            if len(head) < 12:
                return
            rec = f.read(struct.unpack("<Q", head[:8])[0])
            f.read(4)
            if i in wanted:
                wanted.discard(i)
                pos = rec.find(b"\x1f\x8b\x08")
                yield i, zlib.decompressobj(31).decompress(rec[pos:])
            i += 1


def load_batch(batch):
    """batch: list of manifest rows from one source (PMC rows from one shard). Yields (row, blocks)."""
    source = batch[0]["source"]
    if source == "pmc":
        by_index = {int(r["id"].split(":")[1]): r for r in batch}
        for i, raw in pmc_records(DATA / "pmc" / batch[0]["path"], set(by_index)):
            yield by_index[i], nbt_blocks(load_nbt_bytes(raw))
        return
    if source in COMMUNITY:
        import zipfile
        z = zipfile.ZipFile(community_zip(source))
        for r in batch:
            yield r, community_blocks(r["path"], z.read(r["path"]))
        return
    for r in batch:
        p = Path(r["path"])
        if source in ("shulkr", "vanilla"):
            yield r, nbt_blocks(nbt.NBTFile(str(p)))
        elif source == "hack337":
            yield r, hack337_blocks(p)
        elif source == "grabcraft":
            yield r, grabcraft_blocks(p)


def catch(batch):
    """Run buildingCatcher on a batch of builds. Returns one dict per build: row, blocks (air removed),
    kept (bool mask over blocks: True = buildingCatcher kept it as part of a building), components."""
    work = Path(tempfile.mkdtemp(prefix="bc_"))  # temp path has no spaces: buildingCatcher reads paths with cin >>
    try:
        names, records, builds = {}, [], []
        x_cursor = 0
        for row, blocks in load_batch(batch):
            blocks = [b for b in blocks if not AIRISH.search(b[3].lower())]
            if not blocks:
                continue
            arr = np.array([b[:3] for b in blocks], dtype=np.int64)
            arr -= arr.min(axis=0)
            ids = np.array([names.setdefault(norm(b[3]), len(names)) for b in blocks], dtype=np.int64)
            nat = sum(is_natural(norm(b[3])) for b in blocks) / len(blocks)
            arr[:, 0] += x_cursor
            arr[:, 1] += BASE_Y
            builds.append({"row": row, "x0": x_cursor, "x1": x_cursor + int(arr[:, 0].max() - x_cursor),
                           "blocks": len(blocks), "natural_frac": nat, "list": blocks, "pos": arr})
            records.append(np.column_stack([ids, np.zeros_like(ids), arr]))
            x_cursor = int(arr[:, 0].max()) + GAP
        if not builds:
            return []

        rec = np.concatenate(records)
        dt = np.dtype([("t", "<u2"), ("p", "<u2"), ("x", "u1", 4), ("y", "<u2"), ("z", "<u2")])
        packed = np.zeros(len(rec), dtype=dt)
        packed["t"], packed["p"], packed["y"], packed["z"] = rec[:, 0], rec[:, 1], rec[:, 3], rec[:, 4]
        packed["x"] = rec[:, 2].astype("<u4").view(np.uint8).reshape(-1, 4)
        x3 = np.ascontiguousarray(packed["x"][:, :3])
        body = np.zeros(len(rec), dtype=[("t", "<u2"), ("p", "<u2"), ("x", "u1", 3), ("y", "<u2"), ("z", "<u2")])
        body["t"], body["p"], body["x"], body["y"], body["z"] = packed["t"], packed["p"], x3, packed["y"], packed["z"]
        with gzip.open(work / "w.world", "wb", compresslevel=1) as f:
            f.write(b"id/prop bytes: 2\nx coord bytes: 3\ny coord bytes: 2\nz coord bytes: 2\n")
            f.write(body.tobytes())
        (work / "w.blockIds").write_text("".join(f"{i}={n}\n" for n, i in names.items()), encoding="utf-8")
        (work / "w.blockProperties").write_text("0=\n", encoding="utf-8")

        subprocess.run([str(EXE)], input="w.world\nw.blockIds\nw.blockProperties\noverworld\n", text=True,
                       cwd=work, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3600, check=True)

        marker = int((work / "w_buildings.blockIds").read_text().strip().splitlines()[-1].split("=")[0])
        raw = gzip.open(work / "w_buildings.world").read()
        lines, off = [], 0
        for _ in range(4):
            end = raw.index(b"\n", off)
            lines.append(raw[off:end].decode())
            off = end + 1
        idb = int(lines[0].split()[-1])
        out = np.frombuffer(raw[off:], dtype=np.uint8).reshape(-1, 2 * idb + 7)
        t = sum(out[:, k].astype(np.int64) << (8 * k) for k in range(idb))
        p = sum(out[:, idb + k].astype(np.int64) << (8 * k) for k in range(idb))
        x = sum(out[:, 2 * idb + k].astype(np.int64) << (8 * k) for k in range(3))
        y = out[:, 2 * idb + 3].astype(np.int64) | (out[:, 2 * idb + 4].astype(np.int64) << 8)
        z = out[:, 2 * idb + 5].astype(np.int64) | (out[:, 2 * idb + 6].astype(np.int64) << 8)
        sel = t == marker
        mx, mp = x[sel], p[sel]
        marker_keys = (mx << 32) | (y[sel] << 16) | z[sel]

        starts = np.array([b["x0"] for b in builds])
        owner = np.searchsorted(starts, mx, side="right") - 1
        results = []
        for k, b in enumerate(builds):
            mine = owner == k
            pos = b["pos"]
            kept = np.isin((pos[:, 0] << 32) | (pos[:, 1] << 16) | pos[:, 2], marker_keys[mine])
            results.append({"row": b["row"], "blocks": b["list"], "kept": kept,
                            "natural_frac": b["natural_frac"], "components": int(len(np.unique(mp[mine])))})
        return results
    except Exception as e:
        print(f"batch of {len(batch)} {batch[0]['source']} builds failed: {e}", flush=True)
        return []
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_batch(batch):
    results = []
    for r in catch(batch):
        kept = int(r["kept"].sum())
        results.append({"source": r["row"]["source"], "id": r["row"]["id"], "blocks": len(r["blocks"]),
                        "natural_frac": round(r["natural_frac"], 3), "retained": kept,
                        "retained_frac": round(kept / len(r["blocks"]), 3), "components": r["components"]})
    return results


def strip_batch(batch):
    """The ground stripper: each build reduced to the blocks buildingCatcher keeps (attached terrain removed)."""
    return [(r["row"], [b for b, k in zip(r["blocks"], r["kept"]) if k]) for r in catch(batch)]


def make_batches(rows):
    groups = {}
    for r in rows:
        key = (r["source"], r["path"] if r["source"] == "pmc" else "")
        groups.setdefault(key, []).append(r)
    batches = []
    for group in groups.values():
        cur, size = [], 0
        for r in group:
            if cur and size + int(r["blocks"]) > BATCH_BLOCKS:
                batches.append(cur)
                cur, size = [], 0
            cur.append(r)
            size += int(r["blocks"])
        if cur:
            batches.append(cur)
    return batches


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 0
    # >100k-block builds are 11% of builds but 81% of all blocks (mostly saved terrain / whole maps)
    max_blocks = int(sys.argv[sys.argv.index("--max-blocks") + 1]) if "--max-blocks" in sys.argv else 100_000
    sources = [a for a in args if not a.isdigit()] or ["pmc", "shulkr", "hack337", "vanilla", "grabcraft"]

    done = set()
    if OUT.exists():
        done = {(r["source"], r["id"]) for r in csv.DictReader(open(OUT, encoding="utf-8"))}
    rows = [r for r in csv.DictReader(open(DATA / "clean" / "manifest.csv", encoding="utf-8"))
            if r["source"] in sources and (r["status"] == "kept" or r["reason"] == "terrain")
            and int(r["blocks"]) <= max_blocks and (r["source"], r["id"]) not in done]
    if limit:
        rows = rows[:limit]
    batches = make_batches(rows)
    print(f"{len(done)} already checked; {len(rows)} builds in {len(batches)} batches", flush=True)

    new_file = not OUT.exists()
    with Pool(initializer=low_priority) as pool, open(OUT, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new_file:
            w.writeheader()
        checked = 0
        for n, res in enumerate(pool.imap_unordered(run_batch, batches), 1):
            w.writerows(res)
            f.flush()
            checked += len(res)
            if n % 10 == 0 or n == len(batches):
                print(f"{n}/{len(batches)} batches, {checked} builds", flush=True)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
