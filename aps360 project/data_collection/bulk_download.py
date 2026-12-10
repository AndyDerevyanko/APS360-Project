# AI-written: this scraper/downloader script was generated with an AI coding assistant.
"""Download the bulk structure datasets (resumable; complete files are skipped).

Usage: py -3.13 bulk_download.py pmc      Planet Minecraft mirror (rom1504), ~37k schematics, ~9 GB
       py -3.13 bulk_download.py craft3d  3D-Craft / CraftAssist houses, ~2.5k houses, 563 MB
       py -3.13 bulk_download.py hack337  Hugging Face Hack337/Minecraft-Schematics, 669 builds
Writes into ../training data/<source>/
"""
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "training data"
UA = "Mozilla/5.0 (APS360 student research)"
PMC = "https://gitlab.com/rom1504/minecraft-schematics-dataset/-/raw/master/"

SOURCES = {
    "pmc": [PMC + "schematicsWithFinalUrl.json", PMC + "schematics/schematics_0.tfrecords"]
           + [PMC + f"schematics/schematics_{i}000.tfrecords" for i in range(1, 37)],
    "craft3d": ["https://craftassist.s3-us-west-2.amazonaws.com/pubr/house_data.tar.gz"],
}
HF_DATASETS = {"hack337": "Hack337/Minecraft-Schematics"}


def hf_urls(repo):
    import json
    req = urllib.request.Request(f"https://huggingface.co/api/datasets/{repo}", headers={"User-Agent": UA})
    files = [s["rfilename"] for s in json.loads(urllib.request.urlopen(req, timeout=60).read())["siblings"]]
    # rfilename is the literal repo path (it can itself contain "%20"), so it must be quoted for the URL
    return [(f"https://huggingface.co/datasets/{repo}/resolve/main/{urllib.parse.quote(f)}", f)
            for f in files if f != ".gitattributes"]


def safe_path(rel):
    return "/".join(re.sub(r'[<>:"\\|?*]', "_", part) for part in rel.split("/"))


def remote_size(url):
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
    return int(urllib.request.urlopen(req, timeout=60).headers.get("Content-Length", -1))


def fetch(url, dest):
    size = remote_size(url)
    if dest.exists() and dest.stat().st_size == size:
        print(f"skip {dest.name} (complete)", flush=True)
        return
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    tmp.replace(dest)
    print(f"got {dest.name} ({size / 1e6:.0f} MB)", flush=True)


def main():
    source = sys.argv[1]
    out = DATA / source
    out.mkdir(parents=True, exist_ok=True)
    if source in HF_DATASETS:
        pairs = hf_urls(HF_DATASETS[source])
    else:
        pairs = [(u, u.rsplit("/", 1)[1]) for u in SOURCES[source]]
    for url, rel in pairs:
        dest = out / safe_path(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(3):
            try:
                fetch(url, dest)
                break
            except Exception as e:
                print(f"retry {url}: {e}", flush=True)
                time.sleep(30)
        time.sleep(0.5 if source in HF_DATASETS else 2)
    print("done", flush=True)


if __name__ == "__main__":
    main()
