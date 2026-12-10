# AI-written: this scraper/downloader script was generated with an AI coding assistant.
"""Build the GrabCraft index (slug, category, url) from the public sitemap.

Usage: py -3.13 grabcraft_index.py
Writes: ../training data/grabcraft/index.csv and category_counts.csv
"""
import csv
import re
import urllib.request
from collections import Counter
from pathlib import Path

SITEMAP = "https://www.grabcraft.com/sitemap.xml"
OUT = Path(__file__).resolve().parent.parent / "training data" / "grabcraft"
UA = "Mozilla/5.0 (APS360 student research crawler; contact via course)"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(SITEMAP, headers={"User-Agent": UA})
    xml = urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "replace")

    rows = []
    for url in re.findall(r"<loc>(https://www\.grabcraft\.com/minecraft/[^<]+)</loc>", xml):
        parts = url.rstrip("/").split("/")
        # build pages are /minecraft/<slug>/<category>; category listing pages have fewer parts
        if len(parts) != 6:
            continue
        rows.append({"slug": parts[4], "category": parts[5], "url": url})

    with open(OUT / "index.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["slug", "category", "url"])
        w.writeheader()
        w.writerows(rows)

    counts = Counter(r["category"] for r in rows)
    with open(OUT / "category_counts.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["category", "count"])
        w.writerows(counts.most_common())

    print(f"{len(rows)} builds in {len(counts)} categories -> {OUT}")


if __name__ == "__main__":
    main()
