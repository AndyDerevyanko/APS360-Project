# AI-written: this scraper/downloader script was generated with an AI coding assistant.
"""Package exported Shulkr schematics and their inventories into one ZIP.

Usage: py -3.13 shulkr_package.py
"""

import hashlib
import json
import zipfile

from shulkr_download import DATA, replace_file, write_json


def main():
    summary = json.loads((DATA / "summary.json").read_text(encoding="utf-8"))
    records = [json.loads(line) for line in (DATA / "exports.jsonl").read_text(encoding="utf-8").splitlines()]
    if summary["failed_builds"] or len(records) != summary["downloaded_files"] or any(
            record["status"] != "exported" for record in records):
        raise ValueError("finish downloading and exporting all variants before packaging")
    manifest = [json.loads(line) for line in (DATA / "meta.jsonl").read_text(encoding="utf-8").splitlines()]
    expected = {item["id"] for build in manifest for item in build["files"]}
    if {record["file_id"] for record in records} != expected:
        raise ValueError("export inventory disagrees with the downloaded file IDs")
    name = "shulkr-schematics.zip"
    temp = DATA / (name + ".part")
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for record in sorted(records, key=lambda item: item["path"]):
            source = DATA / record["path"]
            if hashlib.sha256(source.read_bytes()).hexdigest() != record["sha256"]:
                raise ValueError("export checksum mismatch: " + record["path"])
            archive.write(source, "shulkr/" + record["path"])
        for filename in ("README.md", "catalog.csv", "index.csv", "meta.jsonl", "exports.jsonl",
                         "summary.json", "export_summary.json"):
            archive.write(DATA / filename, "shulkr/" + filename)
    replace_file(temp, DATA / name)
    result = {"path": name, "builds": summary["complete_builds"], "files": len(records),
              "bytes": (DATA / name).stat().st_size,
              "sha256": hashlib.sha256((DATA / name).read_bytes()).hexdigest()}
    write_json(DATA / "archive.json", result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
