"""Average colour of every vanilla block from the local Minecraft jar's textures -> block_colors.json.

Usage: py -3.13 block_colors.py [path/to/version.jar]   (default: newest jar, as extract_vanilla.py)
Shapes (stairs/slab/wall/fence/...) take their base material's texture; biome-tinted textures (grass, leaves,
vines) are greyscale in the jar, so they get a fixed plains tint.
"""
import io
import json
import sys
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image

from extract_vanilla import newest_jar

HERE = Path(__file__).resolve().parent
TINT = {"grass": (124, 189, 107), "leaves": (89, 174, 48), "vine": (89, 174, 48), "fern": (124, 189, 107),
        "lily_pad": (32, 128, 48), "sugar_cane": (145, 189, 89)}
SHAPES = ["_stairs", "_slab", "_wall", "_fence_gate", "_fence", "_pressure_plate", "_button", "_door", "_trapdoor",
          "_sign", "_hanging_sign", "_wall_sign", "_wall_hanging_sign", "_banner", "_wall_banner", "_carpet",
          "_pane", "_bed", "_candle", "_shelf"]
WOODS = ["oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "mangrove", "cherry", "pale_oak", "bamboo",
         "crimson", "warped", "poplar"]


def candidates(name):
    n = name
    yield n
    for suf in ("", "_top", "_side", "_front", "_0", "_stage0"):
        yield n + suf
    base = n
    for s in SHAPES:
        if base.endswith(s):
            base = base[: -len(s)]
            break
    if base.startswith("waxed_"):
        base = base[6:]
    for c in (base, base + "s", base + "_block", base + "_planks", base.replace("_brick", "_bricks"),
              base + "_wool", base + "_top", base + "_side", base.replace("smooth_", "") + "_top",
              base.replace("_wall", "")):
        yield c
    if base in WOODS:
        yield base + "_planks"
    if base.endswith("_wood") or base.endswith("_hyphae"):
        yield base.rsplit("_", 1)[0] + ("_log" if base.endswith("_wood") else "_stem")
    if n.startswith("potted_"):
        yield n[7:]
    if n.startswith("wall_") or "_wall_" in n:
        yield n.replace("wall_", "")


def mean_colour(png):
    a = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"), float)
    a = a[: a.shape[1]]                                 # animated textures: first frame
    m = a[..., 3] > 128
    if not m.any():
        return None
    return a[m][:, :3].mean(0)


def main():
    jar = Path(sys.argv[1]) if len(sys.argv) > 1 else newest_jar()
    names = [l.strip() for l in open(HERE / "vanilla_blocks.txt", encoding="utf-8") if l.strip()]
    out, missing = {}, []
    with zipfile.ZipFile(jar) as z:
        tex = {Path(f).stem: f for f in z.namelist() if f.startswith("assets/minecraft/textures/block/")
               and f.endswith(".png")}
        for n in names:
            tint = next((v for k, v in TINT.items() if k in n and "dead" not in n), None)
            for c in candidates(n):
                if c in tex:
                    col = mean_colour(z.read(tex[c]))
                    if col is not None:
                        if tint and np.ptp(col) < 25:     # greyscale = biome-tinted texture
                            col = col / 255 * np.array(tint) * 1.6
                        out[n] = "#%02x%02x%02x" % tuple(int(min(255, v)) for v in col)
                        break
            else:
                missing.append(n)
    json.dump(out, open(HERE / "block_colors.json", "w"), indent=0)
    print(f"{len(out)} colours from {jar.name}; {len(missing)} without a texture, e.g. {missing[:25]}")


if __name__ == "__main__":
    main()
