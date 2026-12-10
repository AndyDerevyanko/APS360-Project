"""Apply the cleaning filters to every build of every source and write a manifest.

Usage: py -3.13 filter_all.py [source ...]     (default: pmc shulkr hack337 vanilla grabcraft)
       community sources (read straight from their zips): mcbuild phantom schematicraft buildguides
Rejects a build if it cannot be parsed, is empty, has >50% natural-terrain blocks, any side >256,
or <20 blocks; later exact copies (same blocks, any source) are marked duplicate.
Writes: ../training data/clean/manifest.csv   one row per build
        ../training data/clean/summary.json   kept / rejected counts per source and reason
Re-running replaces the rows of the sources given and keeps the others.
"""
import csv
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from multiprocessing import Pool
from pathlib import Path

from nbt import nbt

from preview import (AIRISH, COMMUNITY, COMMUNITY_FORMATS, DATA, community_blocks, community_zip,
                     grabcraft_blocks, hack337_blocks, litematic_blocks, load_nbt_bytes, nbt_blocks)

OUT = DATA / "clean"
MAX_SIDE, MIN_BLOCKS, MAX_TERRAIN = 256, 20, 0.5
TERRAIN = {"stone", "grass", "grass_block", "dirt", "coarse_dirt", "podzol", "water", "lava", "sand", "gravel",
           "bedrock", "snow", "snow_block", "ice", "netherrack", "end_stone", "deepslate", "tuff", "andesite",
           "diorite", "granite", "clay"}
FIELDS = ["source", "id", "path", "title", "blocks", "dx", "dy", "dz", "terrain", "status", "reason", "hash"]


def declared_dims(f):
    """Size stored in the NBT header, so oversized files are rejected without decoding millions of blocks."""
    if "Regions" in f:
        return tuple(abs(f["Metadata"]["EnclosingSize"][k].value) for k in "xyz")
    root = f["Schematic"] if "Schematic" in f else f
    if "Width" in root:
        return root["Width"].value, root["Height"].value, root["Length"].value
    if "size" in f:
        return tuple(t.value for t in f["size"])
    return None


def evaluate(source, bid, path, title, loader):
    row = {"source": source, "id": bid, "path": path, "title": title}
    try:
        blocks = loader()
    except Exception as e:
        return {**row, "status": "rejected", "reason": f"unparseable: {type(e).__name__}"}
    if isinstance(blocks, str):
        return {**row, "status": "rejected", "reason": blocks}
    blocks = [b for b in blocks if not AIRISH.search(b[3].lower())]
    if not blocks:
        return {**row, "status": "rejected", "reason": "empty"}
    mins = [min(b[i] for b in blocks) for i in range(3)]
    dims = [max(b[i] for b in blocks) - mins[i] + 1 for i in range(3)]
    terrain = sum(b[3].lower().split(":")[-1].split("[")[0] in TERRAIN for b in blocks) / len(blocks)
    canon = sorted((b[0] - mins[0], b[1] - mins[1], b[2] - mins[2], b[3].lower().split("[")[0]) for b in blocks)
    row.update(blocks=len(blocks), dx=dims[0], dy=dims[1], dz=dims[2], terrain=round(terrain, 3),
               hash=hashlib.sha1(repr(canon).encode()).hexdigest()[:16])
    if max(dims) > MAX_SIDE:
        reason = "oversized"
    elif len(blocks) < MIN_BLOCKS:
        reason = "tiny"
    elif terrain > MAX_TERRAIN:
        reason = "terrain"
    else:
        return {**row, "status": "kept", "reason": ""}
    return {**row, "status": "rejected", "reason": reason}


def nbt_loader(raw_or_path):
    def load():
        f = nbt.NBTFile(str(raw_or_path)) if isinstance(raw_or_path, Path) else load_nbt_bytes(raw_or_path)
        dims = declared_dims(f)
        if dims and max(dims) > MAX_SIDE:
            return "oversized"
        return litematic_blocks(f) if "Regions" in f else nbt_blocks(f)
    return load


def pmc_shard(shard):
    import struct
    import zlib
    rows = []
    with open(shard, "rb") as f:
        i = 0
        while True:
            head = f.read(12)
            if len(head) < 12:
                break
            rec = f.read(struct.unpack("<Q", head[:8])[0])
            f.read(4)
            m = re.findall(rb"https://www\.planetminecraft\.com/project/([\w-]+)/", rec)
            title = m[0].decode() if m else ""
            pos = rec.find(b"\x1f\x8b\x08")
            try:
                raw = zlib.decompressobj(31).decompress(rec[pos:]) if pos >= 0 else b""
                loader = nbt_loader(raw) if raw else (lambda: "unparseable: no schematic in record")
            except zlib.error:
                loader = lambda: "unparseable: corrupt gzip"
            rows.append(evaluate("pmc", f"{shard.stem}:{i}", shard.name, title, loader))
            i += 1
    return rows


def other_items(source):
    if source == "shulkr":
        for r in csv.DictReader(open(DATA / "shulkr" / "catalog.csv", encoding="utf-8-sig")):
            if r["export_format"] == "schem" and r["schematic_path"]:
                p = DATA / "shulkr" / r["schematic_path"]
                yield source, f"{r['build_id']}__{r['file_id']}", str(p), r["title"], nbt_loader(p)
    elif source == "hack337":
        for p in sorted((DATA / "hack337" / "blueprints").glob("*.json")):
            yield source, p.stem, str(p), p.stem.split("_", 1)[-1], (lambda p=p: hack337_blocks(p))
    elif source == "vanilla":
        root = DATA / "vanilla" / "structure"
        for p in sorted(root.rglob("*.nbt")):
            rel = p.relative_to(root).with_suffix("").as_posix()
            if not any(s in p.parts for s in ("villagers", "animals", "zombie")):
                yield source, rel, str(p), rel, nbt_loader(p)
    elif source == "grabcraft":
        meta = {}
        for line in (DATA / "grabcraft" / "meta.jsonl").open(encoding="utf-8"):
            try:
                m = json.loads(line)
                meta[m["id"]] = m
            except json.JSONDecodeError:
                pass
        for bid, m in meta.items():
            p = DATA / "grabcraft" / "models" / f"{bid}.json"
            yield source, bid, str(p), m["title"], (lambda p=p: grabcraft_blocks(p))


def community_items(source):
    """(id, zip member, title) per downloaded build: one file each (the preferred one, else the first parseable)."""
    rank = {f: i for i, f in enumerate(COMMUNITY_FORMATS)}
    for line in open(DATA / "community" / source / "meta.jsonl", encoding="utf-8"):
        m = json.loads(line)
        files = [f for f in m.get("files", []) if f.get("status") == "downloaded" and f.get("path")]
        if m.get("status") != "downloaded" or not files:
            continue
        files.sort(key=lambda f: (f["path"] != m.get("preferred_path"),
                                  rank.get(f["path"].rsplit(".", 1)[-1].lower(), 99)))
        yield m["id"], files[0]["path"], m.get("title") or ""


def community_chunk(args):
    """Evaluate a chunk of builds from one community zip; the zip is opened once per chunk."""
    import zipfile
    source, items = args
    z = zipfile.ZipFile(community_zip(source))
    rows = []
    for bid, member, title in items:
        fmt = member.rsplit(".", 1)[-1].lower()
        if fmt not in COMMUNITY_FORMATS:
            loader = lambda fmt=fmt: f"unsupported format: {fmt}"
        elif fmt == "json":
            loader = lambda member=member: community_blocks(member, z.read(member))
        else:
            loader = nbt_loader(z.read(member))
        rows.append(evaluate(source, bid, member, title, loader))
    return rows


def run_item(item):
    return evaluate(*item)


def low_priority():
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL


def main():
    sources = sys.argv[1:] or ["pmc", "shulkr", "hack337", "vanilla", "grabcraft"]
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = OUT / "manifest.csv"
    rows = []
    if manifest.exists():
        rows = [r for r in csv.DictReader(open(manifest, encoding="utf-8")) if r["source"] not in sources]

    # low priority keeps the desktop responsive while every core is busy
    with Pool(initializer=low_priority) as pool:
        if "pmc" in sources:
            shards = sorted((DATA / "pmc").glob("*.tfrecords"))
            for n, shard_rows in enumerate(pool.imap_unordered(pmc_shard, shards), 1):
                rows += shard_rows
                print(f"pmc: {n}/{len(shards)} shards", flush=True)
        for source in [s for s in sources if s in COMMUNITY]:
            items = list(community_items(source))
            chunks = [(source, items[i:i + 100]) for i in range(0, len(items), 100)]
            for n, part in enumerate(pool.imap_unordered(community_chunk, chunks), 1):
                rows += part
                if n % 10 == 0 or n == len(chunks):
                    print(f"{source}: {n}/{len(chunks)} chunks", flush=True)
        for source in [s for s in sources if s != "pmc" and s not in COMMUNITY]:
            items = list(other_items(source))
            # lambdas don't pickle, so non-PMC sources are evaluated in this process
            rows += [run_item(it) for it in items]
            print(f"{source}: {len(items)} builds", flush=True)

    seen = {}
    order = {"vanilla": 0, "grabcraft": 1, "shulkr": 2, "hack337": 3, "pmc": 4,
             "schematicraft": 5, "buildguides": 6, "phantom": 7, "mcbuild": 8}
    for r in sorted(rows, key=lambda r: order.get(r["source"], 9)):
        if r.get("status") == "kept" and r.get("hash"):
            if r["hash"] in seen:
                r["status"], r["reason"] = "rejected", f"duplicate of {seen[r['hash']]}"
            else:
                seen[r["hash"]] = f"{r['source']}:{r['id']}"

    with open(manifest, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    summary = defaultdict(Counter)
    for r in rows:
        reason = r["reason"].split(":")[0].split(" of ")[0] if r["status"] == "rejected" else "kept"
        summary[r["source"]][reason] += 1
        summary[r["source"]]["total"] += 1
    json.dump(summary, open(OUT / "summary.json", "w"), indent=2)
    for s, c in summary.items():
        print(f"{s:10s} total {c['total']:6d}  kept {c['kept']:6d}  " +
              "  ".join(f"{k} {v}" for k, v in c.items() if k not in ("total", "kept")))


if __name__ == "__main__":
    main()
