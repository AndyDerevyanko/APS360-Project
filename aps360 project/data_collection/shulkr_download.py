# AI-written: this scraper/downloader script was generated with an AI coding assistant.
"""Archive all public Shulkr schematics and their file variants (resumable).

Usage: py -3.13 shulkr_download.py [--workers 2] [--delay 0.15]
Writes into ../training data/shulkr/. Does not run the world pipeline.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import csv
import hashlib
import json
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET


SITE = "https://www.shulkr.com"
API = "https://api.shulkr.com"
DATA = Path(__file__).resolve().parent.parent / "training data" / "shulkr"
HEADERS = {"User-Agent": "Minecraft-Tools build archiver (user-requested download)",
           "Origin": SITE}
BUILD_URL = re.compile(r"https://www\.shulkr\.com/en/schematics/([A-Za-z0-9]{12})/([^/]+)$")
GATE = threading.Lock()
NEXT_REQUEST = 0.0


def get(url, delay):
    global NEXT_REQUEST
    for attempt in range(4):
        with GATE:
            pause = NEXT_REQUEST - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            NEXT_REQUEST = time.monotonic() + delay
        try:
            request = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(request, timeout=120) as response:
                content = response.read()
                expected = response.headers.get("Content-Length")
                if expected and len(content) != int(expected):
                    raise ValueError("incomplete HTTP response")
                return content
        except urllib.error.HTTPError as exc:
            if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == 3:
                raise
            time.sleep(max(float(exc.headers.get("Retry-After", 0)), 3 * (attempt + 1)))
        except (OSError, ValueError):
            if attempt == 3:
                raise
            time.sleep(3 * (attempt + 1))


def write_json(path, value):
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    replace_file(temp, path)


def replace_file(source, target):
    for attempt in range(6):
        try:
            source.replace(target)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.1 * 2 ** attempt)


def discover(delay):
    index = ET.fromstring(get(SITE + "/sitemap-index", delay))
    builds = {}
    for entry in index.findall("{*}sitemap/{*}loc"):
        sitemap = ET.fromstring(get(entry.text, delay))
        for location in sitemap.findall("{*}url/{*}loc"):
            match = BUILD_URL.fullmatch(location.text or "")
            if match:
                builds[match[1]] = {"id": match[1], "slug": match[2], "url": location.text}
    if not builds:
        raise ValueError("no build URLs found in the sitemap")
    return list(builds.values())


def archive(build, args):
    result_path = DATA / "records" / (build["id"] + ".json")
    previous = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}
    metadata_path = DATA / "metadata" / (build["id"] + ".json")
    try:
        if metadata_path.exists() and not args.refresh:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        else:
            metadata = json.loads(get(API + "/schematics/" + build["id"], args.delay))
            write_json(metadata_path, metadata)
        result = {**build, "title": metadata["title"], "owner": metadata.get("owner"),
                  "category": metadata.get("category"), "subtype": metadata.get("subtype"),
                  "style": metadata.get("style"), "tags": metadata.get("tags"),
                  "summary": metadata.get("summary"), "description": metadata.get("description"),
                  "metadata_path": metadata_path.relative_to(DATA).as_posix(), "files": []}
        old_files = {item["id"]: item for item in previous.get("files", [])}
        for source in metadata["files"]:
            record = {key: value for key, value in source.items() if key != "images"}
            relative = "builds/" + build["id"] + "__" + source["id"] + ".shulkr"
            dest = DATA / relative
            try:
                old = old_files.get(source["id"], {})
                payload = dest.read_bytes() if dest.exists() else b""
                digest = hashlib.sha256(payload).hexdigest()
                if not payload or digest != old.get("sha256"):
                    url_path = f'/schematics/{build["id"]}/files/{source["id"]}/build-url'
                    link = json.loads(get(API + url_path, args.delay))
                    payload = get(link["url"], args.delay)
                    if payload[:4] != b"SBLD":
                        raise ValueError("download is not a Shulkr build")
                    part = dest.with_suffix(".shulkr.part")
                    part.write_bytes(payload)
                    replace_file(part, dest)
                    digest = hashlib.sha256(payload).hexdigest()
                record.update(path=relative, bytes=len(payload), sha256=digest, status="downloaded")
            except Exception as exc:
                record.update(status="failed", error=str(exc))
            result["files"].append(record)
        result["status"] = "downloaded" if result["files"] and all(
            item["status"] == "downloaded" for item in result["files"]) else "incomplete"
    except Exception as exc:
        result = {**build, "status": "failed", "error": str(exc), "files": previous.get("files", [])}
    write_json(result_path, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--delay", type=float, default=0.15)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    if args.workers < 1 or args.delay < 0 or args.limit < 0:
        parser.error("workers must be positive; delay and limit must be nonnegative")
    for directory in ("builds", "metadata", "records"):
        (DATA / directory).mkdir(parents=True, exist_ok=True)
    builds = discover(args.delay)
    with (DATA / "index.csv").open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=["id", "slug", "url"])
        writer.writeheader()
        writer.writerows(builds)
    selected = builds[:args.limit] if args.limit else builds
    print(f"Discovered {len(builds)} builds; archiving {len(selected)}", flush=True)
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        tasks = [pool.submit(archive, build, args) for build in selected]
        for number, task in enumerate(as_completed(tasks), 1):
            result = task.result()
            results.append(result)
            if number % 20 == 0 or result["status"] != "downloaded" or number == len(tasks):
                count = sum(item["status"] == "downloaded" for item in results)
                print(f'{number}/{len(tasks)} processed; {count} complete; latest {result["id"]} {result["status"]}', flush=True)
    results.sort(key=lambda item: item["id"])
    with (DATA / "meta.jsonl").open("w", encoding="utf-8") as output:
        for result in results:
            output.write(json.dumps(result, ensure_ascii=False) + "\n")
    files = [item for result in results for item in result["files"]]
    summary = {
        "source": SITE + "/en", "downloaded_at_utc": datetime.now(timezone.utc).isoformat(),
        "discovered_builds": len(builds), "processed_builds": len(results),
        "complete_builds": sum(result["status"] == "downloaded" for result in results),
        "downloaded_files": sum(item["status"] == "downloaded" for item in files),
        "bytes": sum(item.get("bytes", 0) for item in files if item["status"] == "downloaded"),
        "failed_builds": [item["id"] for item in results if item["status"] != "downloaded"],
    }
    write_json(DATA / "summary.json", summary)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
