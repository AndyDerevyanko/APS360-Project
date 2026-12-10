# AI-written: this scraper/downloader script was generated with an AI coding assistant.
"""Supplement MCBuild's sitemap using its public More button, then collect additions.

Usage: py -3.13 community_catalog.py
"""

from concurrent.futures import ThreadPoolExecutor
import json
import html
import re
import urllib.parse

from community_download import Client, DATA, SITES, record_one
from shulkr_download import write_json


def main():
    output = DATA / "mcbuild"
    original = json.loads((output / "index.json").read_text(encoding="utf-8"))
    identifiers = {re.search(r"/schematics/(\d+):", url)[1] for url in original if "/schematics/" in url}
    cache = output / "cache"
    cache.mkdir(exist_ok=True)
    client = Client(1)

    def listing(number):
        filename = cache / f"listing_{number:04}.html"
        if filename.exists():
            text = filename.read_text(encoding="utf-8")
        else:
            body = urllib.parse.urlencode({"id": "popular", "page": number}).encode()
            text = client.get(SITES["mcbuild"] + "/items/", body).decode("utf-8", "replace")
            filename.write_text(text, encoding="utf-8")
        urls = {identifier: SITES["mcbuild"] + path for path, identifier in re.findall(
            r'href="(/schematics/(\d+):[^"#?]+)"', text)}
        titles = {identifier: html.unescape(title) for identifier, title in re.findall(
            r'data-id="(\d+)"\s+data-title="([^"]*)"', text)}
        return urls, titles

    discovered = {}
    titles = {}
    number = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        while True:
            results = list(pool.map(listing, range(number, number + 6)))
            finished = False
            for items, page_titles in results:
                discovered.update(items)
                titles.update(page_titles)
                if len(items) < 20:
                    finished = True
                    break
            number += 6
            if number % 30 == 0 or finished:
                print(f"MCBuild catalog: {len(discovered)} schematics across {number} requested pages", flush=True)
            if finished:
                break
    additions = [url for identifier, url in discovered.items() if identifier not in identifiers]
    write_json(cache / "catalog_additions.json", additions)
    write_json(cache / "catalog_titles.json", titles)
    write_json(output / "index.json", sorted(set(original) | set(additions)))
    print(f"MCBuild catalog: {len(additions)} additions beyond the sitemap", flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for number, result in enumerate(pool.map(lambda url: record_one("mcbuild", url, client, output), additions), 1):
            print(f'Additional build {number}/{len(additions)}: {result["id"]} {result["status"]}', flush=True)


if __name__ == "__main__":
    main()
