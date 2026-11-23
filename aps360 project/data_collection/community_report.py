"""Build inventories and optional ZIPs from completed public build downloads.

Usage: py -3.13 community_report.py [--package] [--sources phantom schematicraft]
"""

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import json
import re
import zipfile

from community_download import DATA, SITES
from shulkr_download import replace_file, write_json


NOTES = {
    "mineschematic": {"status": "captcha_required", "evidence": "https://mineschematic.com/s/gothic-cathedral-darl1ing-f21740b6/download?format=schem",
                      "detail": "The public download API returned HTTP 400 requiring a CAPTCHA. No CAPTCHA was bypassed."},
    "schemstudio": {"status": "auth_required", "evidence": "https://schemstudio.com/builds/black-winged-statue-35745eb3",
                   "detail": "The original-file download link returned HTTP 401. Public catalog URLs are inventoried."},
    "createmod": {"status": "bulk_restricted", "evidence": "https://createmod.com/api",
                  "detail": "The API requires an account API key, and its published usage policy prohibits bulk schematic downloading and content databases. No bulk collection was performed."},
    "seedlander": {"status": "verification_required", "evidence": "https://www.seedlander.com/",
                   "detail": "The homepage and sitemap returned a Bot Verification CAPTCHA page. No downloadable build catalog was accessible."},
    "buildpaste": {"status": "auth_required", "evidence": "https://buildpaste.net/get-started",
                   "detail": "Public catalog metadata was collected. Build pasting requires an account linked to Minecraft and the BuildPaste mod/plugin; no standalone public file-download link was exposed."},
    "buildguides": {"status": "partial_access", "evidence": "https://buildguides.net/explore",
                    "detail": "Only public, non-premium blueprint block data was requested. Native JSON, per-cell states and SNBT are preserved; block_ids.json and encoding.json document the material IDs and coordinates."},
}


def author_text(author):
    if isinstance(author, dict):
        return author.get("username") or author.get("name") or author.get("id") or ""
    return str(author or "")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", action="store_true")
    parser.add_argument("--sources", nargs="*", choices=list(SITES))
    args = parser.parse_args()
    summaries = []
    catalog_rows = []
    for source in args.sources or SITES:
        output = DATA / source
        output.mkdir(parents=True, exist_ok=True)
        index_path = output / "index.json"
        index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else []
        indexed = set(index)
        portable = output / "meta.jsonl"
        portable_time = portable.stat().st_mtime if portable.exists() else 0
        by_url = {}
        if portable.exists():
            with portable.open(encoding="utf-8") as existing:
                for line in existing:
                    record = json.loads(line)
                    if record["url"] in indexed:
                        by_url[record["url"]] = record
        for url in index:
            identifier = re.sub(r"[^a-zA-Z0-9_.-]", "_", url.rsplit("/", 1)[-1])
            cache = output / "records" / (identifier[:180] + ".json")
            terminal = by_url.get(url, {}).get("status") in ("downloaded", "auth_required", "captcha_required", "purchase_required")
            if cache.exists() and (url not in by_url or not terminal or cache.stat().st_mtime > portable_time):
                by_url[url] = json.loads(cache.read_text(encoding="utf-8"))
        records = [by_url[url] for url in sorted(by_url)]
        statuses = dict(Counter(record["status"] for record in records))
        attachments = [file for record in records for file in record.get("files", []) if file["status"] == "downloaded"]
        files = list({file["path"]: file for file in attachments}.values())
        summary = {"source": source, "url": SITES[source], "discovered_builds": len(index) if index_path.exists() else None, "processed_builds": len(records),
                   "downloaded_builds": sum(any(f["status"] == "downloaded" for f in r.get("files", [])) for r in records),
                   "complete_builds": statuses.get("downloaded", 0), "downloaded_files": len(files),
                   "downloaded_attachments": len(attachments),
                   "bytes": sum(file["bytes"] for file in files), "statuses": statuses,
                   "collection_finished": index_path.exists() and len(records) == len(index)}
        if source in NOTES:
            summary["access_note"] = NOTES[source]
        if source == "mcbuild":
            summary["modern_schematic_builds"] = sum(any(file.get("format") in ("schem", "litematic") and file.get("status") == "downloaded"
                                                         for file in record.get("files", [])) for record in records if "/schematics/" in record["url"])
            summary["legacy_only_builds"] = sum(record["status"] == "downloaded" and not any(file.get("format") in ("schem", "litematic")
                                                   for file in record.get("files", [])) for record in records if "/schematics/" in record["url"])
        with (output / "meta.jsonl").open("w", encoding="utf-8") as report:
            for record in records:
                report.write(json.dumps({key: value for key, value in record.items() if key != "metadata"}, ensure_ascii=False) + "\n")
        for record in records:
            for file in record.get("files") or [{}]:
                catalog_rows.append({"source": source, "id": record["id"], "title": record.get("title", ""),
                                     "author": author_text(record.get("author")), "url": record["url"],
                                     "status": file.get("status", record["status"]), "format": file.get("format", ""),
                                     "path": file.get("path", ""), "bytes": file.get("bytes", ""),
                                     "sha256": file.get("sha256", ""), "error": file.get("error", record.get("error", ""))})
        if args.package and files:
            if not summary["collection_finished"]:
                raise ValueError(f"{source} is still being collected; wait before packaging")
            archive_path = output / (source + "-builds.zip")
            temporary = archive_path.with_suffix(".zip.part")
            unique_paths = {file["path"]: file for file in files}
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for relative, file in sorted(unique_paths.items()):
                    native = DATA / relative
                    if sha256(native) != file["sha256"]:
                        raise ValueError("checksum mismatch: " + relative)
                    with native.open("rb") as probe:
                        magic = probe.read(2)
                    compression = zipfile.ZIP_STORED if magic in (b"PK", b"\x1f\x8b") else zipfile.ZIP_DEFLATED
                    archive.write(native, relative, compress_type=compression)
                archive.write(output / "meta.jsonl", source + "/meta.jsonl")
                archive.write(index_path, source + "/index.json")
                for filename in ("block_ids.json", "encoding.json"):
                    if (output / filename).exists():
                        archive.write(output / filename, source + "/" + filename)
            replace_file(temporary, archive_path)
            summary["archive"] = {"path": archive_path.relative_to(DATA).as_posix(), "bytes": archive_path.stat().st_size,
                                  "sha256": sha256(archive_path), "files": len(unique_paths)}
        write_json(output / "collection_summary.json", summary)
        original_summary = output / "summary.json"
        previous_summary = json.loads(original_summary.read_text(encoding="utf-8")) if original_summary.exists() else {}
        write_json(original_summary, {**previous_summary, **summary})
        summaries.append(summary)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
    with (DATA / "catalog.csv").open("w", encoding="utf-8-sig", newline="") as output:
        columns = ["source", "id", "title", "author", "url", "status", "format", "path", "bytes", "sha256", "error"]
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        writer.writerows(catalog_rows)
    write_json(DATA / "collection_report.json", {"generated_at_utc": datetime.now(timezone.utc).isoformat(), "sources": summaries,
               "downloaded_builds": sum(s["downloaded_builds"] for s in summaries), "downloaded_files": sum(s["downloaded_files"] for s in summaries),
               "bytes": sum(s["bytes"] for s in summaries), "unique_file_hashes": len({row["sha256"] for row in catalog_rows if row["sha256"]})})


if __name__ == "__main__":
    main()
