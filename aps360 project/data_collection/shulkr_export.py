# AI-written: this scraper/downloader script was generated with an AI coding assistant.
"""Export archived Shulkr builds with the site's public format converter.

Usage: py -3.13 shulkr_export.py [--follow]
Requires Node.js 22+. Java builds become .schem; Bedrock builds .mcstructure.
The downloaded converter assets stay in the ignored dataset runtime directory.
"""

import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

from shulkr_download import DATA, SITE, get, replace_file, write_json


HERE = Path(__file__).resolve().parent


def prepare_runtime():
    runtime = DATA / "runtime"
    runtime.mkdir(exist_ok=True)
    config = runtime / "converter.json"
    if config.exists():
        return runtime, json.loads(config.read_text(encoding="utf-8"))
    page = get(SITE + "/en", 0.2).decode("utf-8")
    entry = re.search(r'<script[^>]+src="(/assets/index-[^"]+\.js)"', page)
    if not entry:
        raise ValueError("cannot locate Shulkr's application bundle")
    bundle = get(SITE + entry[1], 0.2).decode("utf-8")
    worker_name = re.search(r'assets/(convert\.worker-[A-Za-z0-9_-]+\.js)', bundle)[1]
    worker = get(SITE + "/assets/" + worker_name, 0.2).decode("utf-8")
    names = {name: re.search(r'\./(' + name + r'-[A-Za-z0-9_-]+\.js)', worker)[1]
             for name in ("schem", "mcstructure")}
    pending = [worker_name, *names.values()]
    assets = {}
    while pending:
        name = pending.pop()
        if name in assets:
            continue
        content = worker if name == worker_name else get(SITE + "/assets/" + name, 0.2).decode("utf-8")
        (runtime / name).write_text(content, encoding="utf-8")
        assets[name] = hashlib.sha256(content.encode("utf-8")).hexdigest()
        pending.extend(re.findall(r'from\s*["`]\./([A-Za-z0-9_.-]+\.js)["`]', content))
    nbt = re.search(r'from"\./(nbt-[A-Za-z0-9_-]+\.js)"', worker)[1]
    write_json(runtime / "package.json", {"type": "module", "private": True})
    settings = {"worker": worker_name, "nbt": nbt, "assets_sha256": assets,
                "source": SITE + "/assets/"}
    write_json(config, settings)
    return runtime, settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--follow", action="store_true", help="export while the downloader is still running")
    args = parser.parse_args()
    runtime, settings = prepare_runtime()
    output = DATA / "schematics"
    output.mkdir(exist_ok=True)
    report_path = DATA / "exports.jsonl"
    records = {}
    if report_path.exists():
        for line in report_path.read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            records[item["file_id"]] = item
    attempted = set()
    while True:
        for record_path in sorted((DATA / "records").glob("*.json")):
            build = json.loads(record_path.read_text(encoding="utf-8"))
            for item in build.get("files", []):
                fid = item["id"]
                if item.get("status") != "downloaded" or fid in attempted:
                    continue
                attempted.add(fid)
                previous = records.get(fid, {})
                dest = DATA / previous.get("path", "missing")
                if previous.get("status") == "exported" and previous.get("source_sha256") == item["sha256"] and dest.is_file() and hashlib.sha256(
                        dest.read_bytes()).hexdigest() == previous.get("sha256"):
                    continue
                edition = (item.get("sourceVersion") or {}).get("edition")
                extension = "mcstructure" if edition == "bedrock" or item.get("sourceFormat") == "mcstructure" else "schem"
                dest = output / f'{build["id"]}__{fid}.{extension}'
                result = {"build_id": build["id"], "file_id": fid, "title": build["title"],
                          "format": extension, "path": dest.relative_to(DATA).as_posix(),
                          "source_sha256": item["sha256"]}
                job = runtime / (fid + ".job.json")
                write_json(job, {"input": str(DATA / item["path"]), "output": str(dest),
                                 "format": extension, "runtime": str(runtime), **settings,
                                 "expectedDimensions": item.get("dimensions"),
                                 "expectedBlocks": item.get("blockCount"),
                                 "meta": {"name": build["title"], "author": (build.get("owner") or {}).get("name"),
                                          "summary": build.get("summary"), "url": build["url"]}})
                try:
                    process = subprocess.run(["node", "--max-old-space-size=3072", str(HERE / "shulkr_export.mjs"), str(job)],
                                             capture_output=True, text=True, encoding="utf-8", timeout=240)
                    if process.returncode:
                        raise RuntimeError((process.stderr or process.stdout)[-1500:])
                    details = json.loads(process.stdout)
                    result.update(status="exported", **details)
                except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
                    result.update(status="failed", error=str(exc))
                records[fid] = result
                report_temp = report_path.with_suffix(".jsonl.part")
                with report_temp.open("w", encoding="utf-8") as report:
                    for key in sorted(records):
                        report.write(json.dumps(records[key], ensure_ascii=False) + "\n")
                replace_file(report_temp, report_path)
                if len(records) % 20 == 0 or result["status"] != "exported":
                    print(f'{len(records)} exports processed; {sum(r["status"] == "exported" for r in records.values())} complete; latest {fid} {result["status"]}', flush=True)
        pending = any(item.get("status") == "downloaded" and item["id"] not in attempted
                      for record_path in (DATA / "records").glob("*.json")
                      for item in json.loads(record_path.read_text(encoding="utf-8")).get("files", []))
        if not args.follow or ((DATA / "summary.json").exists() and not pending):
            break
        time.sleep(5)
    summary = {"exported_files": sum(r["status"] == "exported" for r in records.values()),
               "formats": dict(Counter(r["format"] for r in records.values() if r["status"] == "exported")),
               "bytes": sum(r.get("bytes", 0) for r in records.values()),
               "failed_files": [r for r in records.values() if r["status"] != "exported"],
               "converter": settings}
    columns = ["build_id", "file_id", "title", "author", "category", "subtype", "style", "tags",
               "variant", "blocks", "width", "height", "length", "source_format", "export_format",
               "native_path", "schematic_path", "status", "url"]
    with (DATA / "catalog.csv").open("w", encoding="utf-8-sig", newline="") as catalog:
        writer = csv.DictWriter(catalog, fieldnames=columns)
        writer.writeheader()
        for record_path in sorted((DATA / "records").glob("*.json")):
            build = json.loads(record_path.read_text(encoding="utf-8"))
            for item in build.get("files", []):
                export = records.get(item["id"], {})
                dims = item.get("dimensions") or {}
                writer.writerow({"build_id": build["id"], "file_id": item["id"], "title": build.get("title"),
                                 "author": (build.get("owner") or {}).get("name"), "category": build.get("category"),
                                 "subtype": build.get("subtype"), "style": build.get("style"),
                                 "tags": ";".join(build.get("tags") or []), "variant": item.get("name"),
                                 "blocks": item.get("blockCount"), "width": dims.get("x"), "height": dims.get("y"),
                                 "length": dims.get("z"), "source_format": item.get("sourceFormat"),
                                 "export_format": export.get("format"), "native_path": item.get("path"),
                                 "schematic_path": export.get("path"), "status": export.get("status", item.get("status")),
                                 "url": build["url"]})
    write_json(DATA / "export_summary.json", summary)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
