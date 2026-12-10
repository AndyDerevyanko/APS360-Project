"""Collect title/category/tags/description of every kept build into one file for llm_label.py.

Usage: py -3.13 make_label_input.py
Writes ../training data/clean/label_input.jsonl  (id = "<source>:<build id>", same as the repair cache).
Order: builds in the repair cache first, then GrabCraft, Shulkr, Hack337, vanilla, the rest of PMC, then the
community sites (Schematicraft, BuildGuides, Phantom, MCBuild), so a partial labelling run still covers the
builds we train on. llm_label.py skips ids it has already labelled.
"""
import csv
import json
import pickle
import re
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "training data"


def pmc_meta():
    out = {}
    for m in json.load(open(DATA / "pmc" / "schematicsWithFinalUrl.json", encoding="utf-8")):
        slug = m.get("url", "").rstrip("/").split("/")[-1]
        out[slug] = {"category": m.get("subtitle", ""), "tags": m.get("tags", []),
                     "description": m.get("description", "")}
    return out


def main():
    rows = [r for r in csv.DictReader(open(DATA / "clean" / "manifest.csv", encoding="utf-8")) if r["status"] == "kept"]
    pmc = pmc_meta()
    grab = {}
    for line in open(DATA / "grabcraft" / "meta.jsonl", encoding="utf-8"):
        try:
            m = json.loads(line)
        except json.JSONDecodeError:
            continue
        grab[str(m["id"])] = {"category": m.get("category", ""), "tags": m.get("tags", []),
                              "description": m.get("description", "")}
    shul = {f"{r['build_id']}__{r['file_id']}": {"category": f"{r['category']}/{r['subtype']}",
                                                  "tags": r["tags"].split(";"), "description": ""}
            for r in csv.DictReader(open(DATA / "shulkr" / "catalog.csv", encoding="utf-8-sig"))}
    hack = {m["file"][:12]: {"category": "", "tags": [], "description": m.get("description", "")}
            for m in json.load(open(DATA / "hack337" / "schematics_mapping.json", encoding="utf-8"))}

    community = {}
    for s in ("mcbuild", "phantom", "schematicraft", "buildguides"):
        for line in open(DATA / "community" / s / "meta.jsonl", encoding="utf-8"):
            m = json.loads(line)
            tags = m.get("tags") or []
            # phantom tags are objects (name + site category); schematicraft tags are "kind:value" strings
            tags = [f"{t.get('category', '')}/{t.get('name', '')}" if isinstance(t, dict) else str(t) for t in tags]
            community[f"{s}:{m['id']}"] = {"category": m.get("category") or "", "tags": tags,
                                           "description": m.get("description") or ""}

    def info(r):
        s, i = r["source"], r["id"]
        if f"{s}:{i}" in community:
            m = community[f"{s}:{i}"]
        elif s == "pmc":
            m = pmc.get(r["title"], {})
        elif s == "grabcraft":
            m = grab.get(i, {})
        elif s == "shulkr":
            m = shul.get(i, {})
        elif s == "hack337":
            m = hack.get(i[:12], {})
        else:
            m = {"category": "vanilla Minecraft generated structure: " + i.split("/")[0]}
        title = r["title"].replace("-", " ") if s == "pmc" else r["title"]
        desc = re.sub(r"\s+", " ", m.get("description", "") or "")
        return {"id": f"{s}:{i}", "title": title, "category": m.get("category", ""),
                "tags": m.get("tags", [])[:8], "description": desc[:500]}

    cached = {b["id"] for b in pickle.load(open(DATA / "cache" / "repair_builds.pkl", "rb"))}
    order = {"grabcraft": 1, "shulkr": 2, "hack337": 3, "vanilla": 4, "pmc": 5,
             "schematicraft": 6, "buildguides": 7, "phantom": 8, "mcbuild": 9}
    rows.sort(key=lambda r: (f"{r['source']}:{r['id']}" not in cached, order[r["source"]]))
    out = DATA / "clean" / "label_input.jsonl"
    with open(out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(info(r)) + "\n")
    print(f"wrote {len(rows)} builds ({len(cached)} cached first) to {out}")


if __name__ == "__main__":
    main()
