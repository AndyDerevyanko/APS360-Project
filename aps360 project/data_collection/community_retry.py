# AI-written: this scraper/downloader script was generated with an AI coding assistant.
"""Retry unavailable public build files after the main collection pass.

Usage: py -3.13 community_retry.py --after-main
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
import time
import urllib.error
import urllib.parse

from community_download import Client, DATA, SITES, record_one, save_download
from shulkr_download import write_json


SOURCES = ["mcbuild", "phantom", "schematicraft", "buildguides"]


def recover_phantom_formats(record, client, output):
    failed_names = {file.get("name") for file in record.get("files", []) if "404" in file.get("error", "")}
    resolved = set()
    seen = set()
    for original in record.get("metadata", {}).get("files", []):
        checksum = original["fileHash"]
        if original.get("filename") not in failed_names or checksum in seen:
            continue
        seen.add(checksum)
        base = SITES["phantom"] + f'/api/posts/{record["id"]}/files/{checksum}/download'
        for extension in ("schem", "litematic", "nbt", "mcstructure", "java_world"):
            if extension == original.get("fileType"):
                continue
            try:
                availability = client.json(base + "?" + urllib.parse.urlencode({"format": extension, "mode": "check"}))
                ready = availability.get("data", availability).get("ready")
                if ready is not True:
                    continue
                suffix = "zip" if extension == "java_world" else extension
                destination = output / "files" / f'{record["id"][:95]}__{checksum[:12]}.{suffix}'
                file = save_download(client, base + "?" + urllib.parse.urlencode({"format": extension}), destination)
                record["files"].append({"name": original["filename"], "format": extension, "converted": True,
                                        "source_file_hash": checksum, "original_file_missing": True, **file})
                resolved.add(original["filename"])
                break
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    return record
            except (OSError, ValueError):
                pass
    if resolved:
        record["files"] = [file for file in record["files"] if file.get("status") == "downloaded" or file.get("name") not in resolved]
        record["status"] = "downloaded" if all(file["status"] == "downloaded" for file in record["files"]) else "incomplete"
        identifier = re.sub(r"[^a-zA-Z0-9_.-]", "_", record["url"].rsplit("/", 1)[-1])
        write_json(output / "records" / (identifier[:180] + ".json"), record)
    return record


def wait_for_main(output):
    while True:
        summary_path, progress_path = output / "summary.json", output / "progress.json"
        if summary_path.exists() and progress_path.exists() and summary_path.stat().st_mtime >= progress_path.stat().st_mtime:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            progress = json.loads(progress_path.read_text(encoding="utf-8"))
            if progress.get("processed") == summary.get("discovered_builds"):
                return
        time.sleep(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", nargs="*", choices=SOURCES)
    parser.add_argument("--after-main", action="store_true")
    args = parser.parse_args()
    for source in args.sources or SOURCES:
        output = DATA / source
        if args.after_main:
            print(f"Waiting for {source}'s main collection pass", flush=True)
            wait_for_main(output)
        portable = output / "meta.jsonl"
        rows = [json.loads(line) for line in portable.read_text(encoding="utf-8").splitlines()]
        targets = [row for row in rows if row["status"] in ("failed", "incomplete", "unavailable", "no_files")
                   or (source == "mcbuild" and row.get("modern_format_unavailable"))]
        print(f"{source}: retrying {len(targets)} entries", flush=True)
        if source == "phantom" and targets:
            time.sleep(45)
        client = Client(1.5 if source == "phantom" else 1 if source in ("schematicraft", "buildguides") else 0.4)

        def retry(row):
            result = record_one(source, row["url"], client, output, refresh=bool(row.get("modern_format_unavailable")))
            if source == "phantom" and result["status"] == "incomplete":
                result = recover_phantom_formats(result, client, output)
            return {"url": row["url"], "before": row["status"], "after": result["status"], "files": result.get("files", [])}

        results = []
        with ThreadPoolExecutor(max_workers=4 if source == "mcbuild" else 1) as pool:
            for task in as_completed([pool.submit(retry, row) for row in targets]):
                result = task.result()
                results.append(result)
                print(json.dumps({key: value for key, value in result.items() if key != "files"}), flush=True)
        write_json(output / "retry_summary.json", results)


if __name__ == "__main__":
    main()
