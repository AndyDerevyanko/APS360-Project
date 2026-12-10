"""Extract the vanilla structure templates (.nbt) from the local Minecraft client jar.

Usage: py -3.13 extract_vanilla.py [path/to/version.jar]
       (default: newest jar in %APPDATA%/.minecraft/versions)
Writes: ../training data/vanilla/structure/...   the .nbt templates, same folder layout as the jar
        ../training data/vanilla/index.csv        path, structure, biome_or_part, piece_type, name
The folder path is the label, e.g. village/plains/houses/plains_small_house_1 or village/desert/streets/...
Game assets: use for training only, never redistribute.
"""
import csv
import os
import sys
import zipfile
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "training data" / "vanilla"
PREFIX = "data/minecraft/structure/"


def newest_jar():
    versions = Path(os.environ["APPDATA"]) / ".minecraft" / "versions"
    jars = [j for d in versions.iterdir() for j in d.glob("*.jar")]
    return max(jars, key=lambda j: j.stat().st_mtime)


def main():
    jar = Path(sys.argv[1]) if len(sys.argv) > 1 else newest_jar()
    rows = []
    with zipfile.ZipFile(jar) as z:
        for name in z.namelist():
            if not (name.startswith(PREFIX) and name.endswith(".nbt")):
                continue
            rel = name[len(PREFIX):]
            dest = OUT / "structure" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(name))
            parts = rel[:-4].split("/")
            rows.append({
                "path": rel,
                "structure": parts[0],
                "biome_or_part": parts[1] if len(parts) > 2 else "",
                "piece_type": parts[2] if len(parts) > 3 else "",
                "name": parts[-1],
            })

    with open(OUT / "index.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["path", "structure", "biome_or_part", "piece_type", "name"])
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} templates from {jar.name} -> {OUT}")


if __name__ == "__main__":
    main()
