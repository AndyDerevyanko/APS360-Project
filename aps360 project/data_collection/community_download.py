# AI-written: this scraper/downloader script was generated with an AI coding assistant.
"""Collect public Minecraft build files with per-site inventories and resume support.

Usage: py -3.13 community_download.py phantom schematicraft [--workers 4]
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import html
import http.cookiejar
import json
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from shulkr_download import replace_file, write_json


DATA = Path(__file__).resolve().parent.parent / "training data" / "community"
UA = "Mozilla/5.0 (Minecraft-Tools user-requested public build collection)"
SITES = {"phantom": "https://market.phantom-node.com", "schematicraft": "https://schematicraft.com",
         "mcbuild": "https://mcbuild.org", "mineschematic": "https://mineschematic.com",
         "schemstudio": "https://schemstudio.com", "buildpaste": "https://buildpaste.net",
         "buildguides": "https://buildguides.net", "createmod": "https://createmod.com",
         "seedlander": "https://www.seedlander.com"}


class QuotedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        newurl = urllib.parse.quote(newurl, safe=":/?&=%#@+;,[]!$'()*~")
        return super().redirect_request(request, fp, code, message, headers, newurl)


class Client:
    def __init__(self, delay):
        self.delay = delay
        self.lock = threading.Lock()
        self.next_request = 0
        self.local = threading.local()

    def open(self, url, data=None, referer=None):
        if not hasattr(self.local, "opener"):
            self.local.opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), QuotedRedirect())
        headers = {"User-Agent": UA}
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded" if isinstance(data, bytes) else "application/json"
        if referer:
            headers["Referer"] = urllib.parse.quote(referer, safe=":/?&=%#@+;,[]!$'()*~")
        for attempt in range(4):
            with self.lock:
                pause = self.next_request - time.monotonic()
                if pause > 0:
                    time.sleep(pause)
                self.next_request = time.monotonic() + self.delay
            try:
                return self.local.opener.open(urllib.request.Request(
                    urllib.parse.quote(url, safe=":/?&=%#@+;,[]!$'()*~"),
                    data=data if isinstance(data, bytes) else json.dumps(data).encode() if data is not None else None,
                    headers=headers), timeout=90)
            except urllib.error.HTTPError as exc:
                if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == 3:
                    raise
                retry = exc.headers.get("Retry-After", "0")
                pause = max(float(retry) if retry.isdigit() else 0, 30 if exc.code == 429 else 3 * (attempt + 1))
                if exc.code == 429:
                    with self.lock:
                        self.delay = min(max(self.delay * 1.5, 0.5), 2)
                        self.next_request = max(self.next_request, time.monotonic() + pause)
                    print(f"Rate limited by {urllib.parse.urlparse(url).netloc}; pausing this source for {pause:.0f}s", flush=True)
                else:
                    time.sleep(pause)
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(3 * (attempt + 1))

    def get(self, url, data=None, referer=None):
        with self.open(url, data, referer) as response:
            return response.read()

    def json(self, url, data=None):
        return json.loads(self.get(url, data))

    def sitemap(self, url, match):
        root = ET.fromstring(self.get(url))
        if root.tag.endswith("sitemapindex"):
            result = []
            for location in root.findall("{*}sitemap/{*}loc"):
                result.extend(self.sitemap(location.text, match))
            return result
        return sorted({node.text for node in root.findall("{*}url/{*}loc") if re.fullmatch(match, node.text or "")})


def save_download(client, url, destination, expected_hash=None, referer=None):
    destination.parent.mkdir(exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    digest = hashlib.sha256()
    size = 0
    with client.open(url, referer=referer) as response, temporary.open("wb") as output:
        content_type = response.headers.get("Content-Type", "")
        first = response.read(1 << 16)
        if "text/html" in content_type or first.lstrip().lower().startswith((b"<!doctype", b"<html")):
            raise ValueError("download returned an HTML page instead of a build")
        if not first:
            raise ValueError("empty download")
        output.write(first)
        digest.update(first)
        size += len(first)
        while chunk := response.read(1 << 20):
            output.write(chunk)
            digest.update(chunk)
            size += len(chunk)
        expected_size = response.headers.get("Content-Length")
        if expected_size and size != int(expected_size):
            raise ValueError("incomplete download")
    checksum = digest.hexdigest()
    if expected_hash and expected_hash != checksum:
        raise ValueError("download SHA-256 disagrees with the source")
    replace_file(temporary, destination)
    return {"path": destination.relative_to(DATA).as_posix(), "bytes": size, "sha256": checksum,
            "status": "downloaded"}


def discover(source, client):
    if source == "phantom":
        return client.sitemap(SITES[source] + "/api/sitemap-posts.xml", r"https://market\.phantom-node\.com/post/[^/]+")
    if source == "schematicraft":
        return client.sitemap(SITES[source] + "/sitemaps/schematics-0.xml", r"https://schematicraft\.com/schematic/[^/]+")
    if source == "mcbuild":
        return client.sitemap(SITES[source] + "/sitemap.xml", r"https://mcbuild\.org/(?:schematics/\d+:[^/]+|maps/[^/]+)")
    if source == "mineschematic":
        return client.sitemap(SITES[source] + "/sitemap.xml", r"https://mineschematic\.com/s/[^/]+")
    if source == "schemstudio":
        urls = client.sitemap(SITES[source] + "/sitemap-builds-1.xml", r"https://schemstudio\.com/builds/[^/]+")
        page = client.get(SITES[source] + "/explore").decode("utf-8", "replace")
        return sorted(set(urls) | {SITES[source] + path for path in re.findall(r'href="(/builds/[^"?#]+)"', page)})
    if source == "buildguides":
        query = {"structuredQuery": {"from": [{"collectionId": "builds"}],
                 "where": {"fieldFilter": {"field": {"fieldPath": "isPrivate"}, "op": "EQUAL", "value": {"booleanValue": False}}},
                 "orderBy": [{"field": {"fieldPath": "views"}, "direction": "DESCENDING"}], "limit": 1000}}
        documents = client.json("https://firestore.googleapis.com/v1/projects/buildguides-77573/databases/(default)/documents:runQuery", query)
        catalog = {}
        for item in documents:
            if "document" not in item:
                continue
            document = item["document"]
            identifier = document["name"].rsplit("/", 1)[-1]
            catalog[identifier] = {key: firestore_value(value) for key, value in document["fields"].items()}
        cache = DATA / source / "cache"
        cache.mkdir(exist_ok=True)
        write_json(cache / "catalog.json", catalog)
        return [SITES[source] + "/blueprint/" + identifier for identifier in sorted(catalog)]
    if source == "buildpaste":
        cache = DATA / source / "cache"
        cache.mkdir(exist_ok=True)
        catalog = {}
        cursor = None
        seen_cursors = set()
        number = 0
        while True:
            page_path = cache / f"page_{number:05}.json"
            if page_path.exists():
                result = json.loads(page_path.read_text(encoding="utf-8"))
            else:
                result = client.json("https://us-central1-buildpastemod.cloudfunctions.net/loadCategoryBuilds",
                                     {"data": {"category": "", "filter": "top", **({"cursor": cursor} if cursor else {})}})["result"]
                write_json(page_path, result)
            for item in result.get("builds", []):
                if item.get("published") and not item.get("private"):
                    catalog[item["id"]] = item
            next_cursor = result.get("nextCursor")
            if not result.get("builds") or not next_cursor:
                break
            encoded_cursor = json.dumps(next_cursor, sort_keys=True)
            if encoded_cursor in seen_cursors:
                raise ValueError("BuildPaste returned a repeated pagination cursor")
            seen_cursors.add(encoded_cursor)
            cursor = next_cursor
            number += 1
            if number % 25 == 0:
                print(f"buildpaste: indexed {len(catalog)} public builds", flush=True)
        write_json(cache / "catalog.json", catalog)
        return [SITES[source] + "/build/" + identifier for identifier in sorted(catalog)]
    raise ValueError("source adapter is not configured: " + source)


def firestore_value(value):
    if "mapValue" in value:
        return {key: firestore_value(item) for key, item in value["mapValue"].get("fields", {}).items()}
    if "arrayValue" in value:
        return [firestore_value(item) for item in value["arrayValue"].get("values", [])]
    if "integerValue" in value:
        return int(value["integerValue"])
    return next(iter(value.values()), None)


def buildguides(url, client, output):
    identifier = url.rsplit("/", 1)[-1]
    catalog = load_catalog(str(output / "cache" / "catalog.json"))
    metadata = catalog[identifier]
    result = {"id": identifier, "url": url, "title": metadata.get("title"), "author": metadata.get("creator"),
              "description": metadata.get("description"), "category": metadata.get("category"), "metadata": metadata, "files": []}
    if metadata.get("isPremium"):
        return {**result, "status": "purchase_required"}
    data = client.json("https://us-central1-buildguides-77573.cloudfunctions.net/getBuildData",
                       {"data": {"id": metadata["buildpasteId"]}})["result"]
    if data.get("status") != "success" or not data.get("data", {}).get("blocks"):
        return {**result, "status": "unavailable", "error": str(data)[:300]}
    native = data["data"]
    destination = output / "files" / (identifier + ".json")
    write_json(destination, native)
    result["files"].append({"path": destination.relative_to(DATA).as_posix(), "format": "json", "status": "downloaded",
                            "bytes": destination.stat().st_size, "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
                            "dimensions": native.get("size"), "block_encoding": "BuildGuides material IDs with per-cell states and NBT"})
    result["status"] = "downloaded"
    return result


def buildpaste(url, client, output):
    identifier = url.rsplit("/", 1)[-1]
    catalog = load_catalog(str(output / "cache" / "catalog.json"))
    metadata = catalog[identifier]
    return {"id": identifier, "url": url, "title": metadata.get("name"), "author": metadata.get("creatoruuid"),
            "description": metadata.get("description"), "category": metadata.get("category"),
            "tags": list(metadata.get("tags", {})), "metadata": metadata, "files": [],
            "status": "purchase_required" if metadata.get("premium") else "auth_required",
            "error": "Public catalog entry; pasting requires a linked Minecraft account and the BuildPaste mod/plugin."}


@lru_cache(maxsize=4)
def load_catalog(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def mineschematic(url, client, output):
    slug = url.rsplit("/", 1)[-1]
    return {"id": slug, "url": url, "title": slug, "status": "captcha_required", "files": [],
            "error": "Public download endpoint requires a CAPTCHA token (HTTP 400)."}


def schemstudio(url, client, output):
    slug = url.rsplit("/", 1)[-1]
    return {"id": slug, "url": url, "title": slug, "status": "auth_required", "files": [],
            "error": "Original-file download endpoint requires sign-in (HTTP 401)."}


def phantom(url, client, output):
    slug = url.rsplit("/", 1)[-1]
    metadata = client.json(SITES["phantom"] + "/api/posts/" + slug + "?lang=en")
    result = {"id": slug, "url": url, "title": metadata.get("title"),
              "author": metadata.get("author"), "description": metadata.get("description"),
              "tags": metadata.get("tags"), "metadata": {key: value for key, value in metadata.items()
                  if key not in ("allVersions", "relatedPosts", "userCollections", "userLiked")}, "files": []}
    if not metadata.get("isPublished", True):
        return {**result, "status": "unavailable"}
    if float(metadata.get("price") or 0) > 0:
        return {**result, "status": "purchase_required"}
    for item in metadata.get("files", []):
        checksum = item.get("fileHash")
        extension = re.sub(r"[^a-zA-Z0-9]", "", item.get("fileType") or Path(item["filename"]).suffix.lstrip(".")) or "bin"
        file_url = SITES["phantom"] + f"/api/posts/{slug}/files/{checksum}/download"
        dest = output / "files" / f"{slug[:95]}__{checksum[:12]}.{extension}"
        try:
            file = save_download(client, file_url, dest, checksum)
        except Exception as exc:
            file = {"status": "failed", "error": str(exc)}
        result["files"].append({"name": item.get("filename"), "format": extension, **file})
    result["status"] = "downloaded" if result["files"] and all(x["status"] == "downloaded" for x in result["files"]) else "no_files" if not result["files"] else "incomplete"
    return result


def schematicraft(url, client, output):
    identifier = url.rsplit("/", 1)[-1]
    metadata = client.json("https://api.schematicraft.com/schematics/" + identifier)
    result = {"id": identifier, "url": url, "title": metadata.get("title"), "author": metadata.get("owner"),
              "description": metadata.get("description"), "tags": metadata.get("tags"), "metadata": metadata, "files": []}
    if not metadata.get("isPublished") or metadata.get("deleted_at"):
        return {**result, "status": "unavailable"}
    filename = metadata.get("originalFileName") or "build.bin"
    extension = re.sub(r"[^a-zA-Z0-9]", "", Path(filename).suffix.lstrip(".")) or "bin"
    for attempt in range(2):
        link = client.json("https://api.schematicraft.com/download/original/init", {"schematicId": identifier})
        try:
            file = save_download(client, "https://api.schematicraft.com/download/original/" + link["token"],
                                 output / "files" / (identifier + "." + extension))
            break
        except urllib.error.HTTPError as exc:
            if exc.code != 410 or attempt:
                raise
    result["files"].append({"name": filename, "format": extension, **file})
    result["status"] = "downloaded"
    return result


def page_metadata(page):
    values = []
    for text in re.findall(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page, re.S):
        try:
            values.append(json.loads(text))
        except ValueError:
            pass
    heading = re.search(r"<h1\b[^>]*>(.*?)</h1>", page, re.S)
    title = html.unescape(re.sub(r"<[^>]+>", " ", heading[1])).strip() if heading else None
    return title, values


def mcbuild(url, client, output):
    identifier = re.search(r"/schematics/(\d+):", url)
    title_cache = output / "cache" / "catalog_titles.json"
    if identifier and title_cache.exists():
        title = load_catalog(str(title_cache)).get(identifier[1], url.rsplit(":", 1)[-1])
        metadata = {"catalog": SITES["mcbuild"] + "/schematics/", "title": title}
        if not getattr(client.local, "mcbuild_catalog_session", False):
            client.get(SITES["mcbuild"] + "/schematics/")
            client.local.mcbuild_catalog_session = True
        links = [f"/download/schematic={identifier[1]}?format={extension}" for extension in ("schem", "litematic", "schematic")]
        referer = SITES["mcbuild"] + "/schematics/"
    else:
        page = client.get(url).decode("utf-8", "replace")
        title, metadata = page_metadata(page)
        if not identifier:
            identifier = re.search(r'(?:/download/[^"\s]*[=/?])(\d+)', page)
        links = [html.unescape(link) for link in re.findall(r'href=["\']([^"\']*/download/[^"\']+)["\']', page)]
        priority = {"schem": 0, "litematic": 1, "schematic": 2}
        links.sort(key=lambda link: priority.get(urllib.parse.parse_qs(urllib.parse.urlparse(link).query).get("format", [""])[0], 0))
        referer = url
    result = {"id": identifier[1] if identifier else url.rsplit("/", 1)[-1], "url": url,
              "title": title, "metadata": metadata, "files": []}
    if not links:
        native_links = [urllib.parse.urljoin(url, html.unescape(link)) for link in re.findall(r'href=["\']([^"\']+)["\']', page)
                        if re.search(r"\.(?:schem|schematic|litematic|nbt|mcstructure|mcworld|zip)(?:[?#]|$)", html.unescape(link), re.I)]
        for number, file_url in enumerate(dict.fromkeys(native_links)):
            extension = urllib.parse.urlparse(file_url).path.rsplit(".", 1)[-1].lower()
            suffix = "" if number == 0 else "__" + str(number + 1)
            try:
                file = save_download(client, file_url, output / "files" / (result["id"] + suffix + "." + extension), referer=url)
                result["files"].append({"format": extension, "source_url": file_url, **file})
            except Exception as exc:
                result["files"].append({"format": extension, "source_url": file_url, "status": "failed", "error": str(exc)})
        if result["files"]:
            result["status"] = "downloaded" if all(file["status"] == "downloaded" for file in result["files"]) else "incomplete"
            return result
        return {**result, "status": "no_files"}
    errors = []
    for link in dict.fromkeys(links):
        start_url = urllib.parse.urljoin(url, link)
        start = client.get(start_url, referer=referer)
        if start[:2] in (b"PK", b"\x1f\x8b"):
            extension = urllib.parse.parse_qs(urllib.parse.urlparse(start_url).query).get("format", ["zip"])[0]
            extension = re.sub(r"[^a-zA-Z0-9]", "", extension) or "zip"
            destination = output / "files" / (result["id"] + "." + extension)
            temporary = destination.with_suffix(destination.suffix + ".part")
            temporary.write_bytes(start)
            replace_file(temporary, destination)
            result["files"].append({"format": extension, "path": destination.relative_to(DATA).as_posix(),
                                    "status": "downloaded", "bytes": len(start), "sha256": hashlib.sha256(start).hexdigest()})
            return {**result, "status": "downloaded"}
        start_page = start.decode("utf-8", "replace")
        destination = re.search(r"var file\s*=\s*['\"]([^'\"]+)['\"]", start_page)
        if not destination:
            errors.append(re.sub(r"<[^>]+>", " ", start_page)[:300])
            continue
        countdown = re.search(r"var t\s*=\s*(\d+)", start_page)
        if countdown:
            time.sleep(min(int(countdown[1]), 60))
        file_url = urllib.parse.urljoin(start_url, destination[1])
        extension = urllib.parse.parse_qs(urllib.parse.urlparse(file_url).query).get("format", ["zip" if "/maps/" in url else "schematic"])[0]
        extension = re.sub(r"[^a-zA-Z0-9]", "", extension)
        try:
            file = save_download(client, file_url, output / "files" / (result["id"] + "." + extension), referer=start_url)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        result["files"].append({"format": extension, **file})
        return {**result, "status": "downloaded"}
    return {**result, "status": "unavailable", "error": "; ".join(errors)}


def record_one(source, url, client, output, refresh=False):
    identifier = re.sub(r"[^a-zA-Z0-9_.-]", "_", url.rsplit("/", 1)[-1])
    cache = output / "records" / (identifier[:180] + ".json")
    previous = {}
    previous_valid = False
    if cache.exists():
        previous = json.loads(cache.read_text(encoding="utf-8"))
        if previous.get("status") in ("downloaded", "purchase_required", "auth_required", "captcha_required"):
            previous_valid = previous["status"] == "downloaded" and all((DATA / file["path"]).is_file() and (DATA / file["path"]).stat().st_size == file["bytes"] for file in previous["files"])
            upgrade = source == "mcbuild" and "/schematics/" in url and previous_valid and not previous.get("modern_format_unavailable") and not any(
                file.get("format") in ("schem", "litematic") for file in previous["files"])
            if not refresh and (previous["status"] != "downloaded" or (previous_valid and not upgrade)):
                return previous
    try:
        result = globals()[source](url, client, output)
    except urllib.error.HTTPError as exc:
        detail = exc.read(2000).decode("utf-8", "replace")
        result = {"id": identifier, "url": url, "status": "auth_required" if exc.code == 401 else "failed",
                  "http_status": exc.code, "error": detail, "files": []}
    except Exception as exc:
        result = {"id": identifier, "url": url, "status": "failed", "error": str(exc), "files": []}
    if source == "mcbuild" and "/schematics/" in url:
        if result["status"] == "downloaded":
            fresh_files = result["files"]
            merged = {file["path"]: file for file in fresh_files}
            for file in previous.get("files", []):
                if file.get("status") == "downloaded" and file["path"] not in merged and (DATA / file["path"]).is_file() and (DATA / file["path"]).stat().st_size == file["bytes"]:
                    merged[file["path"]] = file
            result["files"] = list(merged.values())
            result["preferred_format"] = fresh_files[0]["format"]
            result["preferred_path"] = fresh_files[0]["path"]
            result["modern_format_unavailable"] = not any(file.get("format") in ("schem", "litematic") for file in fresh_files)
            if previous.get("metadata"):
                result["metadata"] = previous["metadata"]
        elif previous_valid:
            result = {**previous, "modern_format_unavailable": True, "modern_format_error": result.get("error", result["status"])}
    result["source"] = source
    write_json(cache, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", choices=list(SITES))
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    if args.workers < 1 or args.delay < 0 or args.limit < 0:
        parser.error("invalid worker, delay or limit")
    for source in args.sources:
        client = Client(args.delay)
        output = DATA / source
        for folder in (output, output / "files", output / "records"):
            folder.mkdir(parents=True, exist_ok=True)
        index = output / "index.json"
        if index.exists() and not args.refresh:
            urls = json.loads(index.read_text(encoding="utf-8"))
        else:
            urls = discover(source, client)
            write_json(index, urls)
        selected = urls[:args.limit] if args.limit else urls
        print(f"{source}: {len(urls)} builds discovered; processing {len(selected)}", flush=True)
        results = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            tasks = [pool.submit(record_one, source, url, client, output, args.refresh) for url in selected]
            for number, task in enumerate(as_completed(tasks), 1):
                result = task.result()
                results.append(result)
                if number % 25 == 0 or number == len(selected):
                    statuses = {key: sum(row["status"] == key for row in results) for key in sorted({row["status"] for row in results})}
                    progress = {"source": source, "discovered": len(urls), "processed": number, "statuses": statuses}
                    write_json(output / "progress.json", progress)
                    print(json.dumps(progress), flush=True)
        results.sort(key=lambda result: result["id"])
        with (output / "meta.jsonl").open("w", encoding="utf-8") as report:
            for result in results:
                report.write(json.dumps({key: value for key, value in result.items() if key != "metadata"}, ensure_ascii=False) + "\n")
        files = [file for result in results for file in result["files"] if file["status"] == "downloaded"]
        summary = {"source": source, "url": SITES[source], "downloaded_at_utc": datetime.now(timezone.utc).isoformat(),
                   "discovered_builds": len(urls), "processed_builds": len(results),
                   "downloaded_builds": sum(row["status"] == "downloaded" for row in results),
                   "downloaded_files": len(files), "bytes": sum(file["bytes"] for file in files),
                   "statuses": {key: sum(row["status"] == key for row in results) for key in sorted({row["status"] for row in results})}}
        write_json(output / "summary.json", summary)
        print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
