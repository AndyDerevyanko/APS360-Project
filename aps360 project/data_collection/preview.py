"""Render quick 3D previews of builds from each dataset, to sanity-check data quality by eye.

Usage: py -3.13 preview.py <source> <n> [seed]
  source: grabcraft | hack337 | vanilla | pmc | schem:<path-to-.schem/.schematic/.nbt>
Writes PNGs to ../training data/_previews/<source>_<name>.png
Only parses data files (JSON / NBT); nothing downloaded is ever executed.
"""
import gzip
import io
import json
import random
import re
import struct
import sys
import zlib
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from nbt import nbt

DATA = Path(__file__).resolve().parent.parent / "training data"
OUT = DATA / "_previews"
MAX_DIM = 64

COLOR_WORDS = [
    ("glass", "#bfe3f0"), ("leaves", "#3f8f3a"), ("leaf", "#3f8f3a"), ("grass", "#5fa04e"), ("water", "#3b6fd6"),
    ("lava", "#e2621b"), ("log", "#6b4a2b"), ("wood", "#6b4a2b"), ("plank", "#b08850"), ("oak", "#b08850"),
    ("spruce", "#6e5034"), ("birch", "#d6c98a"), ("dark_oak", "#4a3320"), ("brick", "#9b4a3a"), ("cobble", "#7a7a7a"),
    ("stone", "#8d8d8d"), ("andesite", "#888888"), ("dirt", "#86603c"), ("sand", "#dccf9a"), ("terracotta", "#a0624a"),
    ("concrete", "#c8c8c8"), ("quartz", "#ece6dc"), ("wool", "#e8e8e8"), ("iron", "#d8d8d8"), ("gold", "#e8c84a"),
    ("nether", "#5a2a2a"), ("blackstone", "#2e2a30"), ("deepslate", "#4a4a50"), ("prismarine", "#5aa596"),
    ("snow", "#f4f8fa"), ("ice", "#9cc0f4"), ("copper", "#c0704a"), ("lantern", "#f0c060"), ("torch", "#f0c060"),
]
LEGACY = {1: "stone", 2: "grass", 3: "dirt", 4: "cobblestone", 5: "planks", 7: "bedrock", 8: "water", 9: "water",
          12: "sand", 13: "gravel", 17: "log", 18: "leaves", 20: "glass", 24: "sandstone", 35: "wool", 43: "stone_slab",
          44: "stone_slab", 45: "brick", 53: "oak_stairs", 67: "cobblestone_stairs", 85: "fence", 89: "glowstone",
          98: "stone_bricks", 102: "glass_pane", 109: "stone_brick_stairs", 155: "quartz", 159: "terracotta",
          160: "glass_pane", 162: "log", 251: "concrete"}
AIRISH = re.compile(r"(^|:)(air|cave_air|void_air|structure_void|jigsaw|barrier)$")


def color_for(name):
    n = name.lower()
    for word, col in COLOR_WORDS:
        if word in n:
            return col
    h = abs(hash(n)) % 0xFFFFFF
    return "#%06x" % (0x404040 | h)


def render(blocks, title, path):
    """blocks: list of (x, y, z, name, optional hex colour). y is up."""
    blocks = [b for b in blocks if not AIRISH.search(b[3].lower())]
    if not blocks:
        print(f"  {title}: no solid blocks, skipped")
        return
    xs, ys, zs = (np.array([b[i] for b in blocks]) for i in range(3))
    xs, ys, zs = xs - xs.min(), ys - ys.min(), zs - zs.min()
    step = max(1, int(np.ceil(max(xs.max(), ys.max(), zs.max()) / MAX_DIM)))
    shape = (xs.max() // step + 1, zs.max() // step + 1, ys.max() // step + 1)
    filled = np.zeros(shape, bool)
    colors = np.empty(shape, object)
    for (x, y, z, name, *hexcol), xi, yi, zi in zip(blocks, xs, ys, zs):
        idx = (xi // step, zi // step, yi // step)
        filled[idx] = True
        colors[idx] = hexcol[0] if hexcol and hexcol[0] else color_for(name)
    fig = plt.figure(figsize=(7, 7))
    ax = fig.add_subplot(projection="3d")
    ax.voxels(filled, facecolors=colors, edgecolor=(0, 0, 0, 0.15), linewidth=0.2)
    ax.set_box_aspect(shape)
    ax.view_init(elev=28, azim=-55)
    ax.set_axis_off()
    ax.set_title(f"{title}\n{len(blocks)} blocks, {xs.max()+1}x{ys.max()+1}x{zs.max()+1}"
                 + (f" (shown at 1/{step})" if step > 1 else ""), fontsize=9)
    OUT.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=90, bbox_inches="tight")
    plt.close(fig)
    print(f"  wrote {path.name}")


def grabcraft_blocks(fp):
    ro = json.loads(fp.read_text(encoding="utf-8"))
    return [(int(b["x"]), int(b["y"]), int(b["z"]), b.get("name", "?"), b.get("hex"))
            for level in ro.values() for col in level.values() for b in col.values()]


def hack337_blocks(fp):
    d = json.loads(fp.read_text(encoding="utf-8"))
    pal = d["palette"]
    out = []
    for y, layer in enumerate(d["layers"]):
        for z, row in enumerate(layer):
            for x, ch in enumerate(row):
                name = pal.get(ch)
                if name:
                    out.append((x, y, z, name))
    return out


def nbt_blocks(f):
    """Vanilla structure NBT, Sponge .schem v1-3, or legacy MCEdit .schematic."""
    if "blocks" in f and "palette" in f or "palettes" in f:
        pal = f["palette"] if "palette" in f else f["palettes"][0]
        # 26.x jars key palette entries by "id"; older versions and most .nbt files use "Name"
        names = [(p["Name"] if "Name" in p else p["id"]).value for p in pal]
        return [(b["pos"][0].value, b["pos"][1].value, b["pos"][2].value, names[b["state"].value]) for b in f["blocks"]]
    root = f["Schematic"] if "Schematic" in f else f
    w, h, l = root["Width"].value, root["Height"].value, root["Length"].value
    if "Blocks" in root and isinstance(root["Blocks"], nbt.TAG_Compound) and "Palette" in root["Blocks"]:
        pal_tag, data = root["Blocks"]["Palette"], root["Blocks"]["Data"].value
    elif "Palette" in root:
        pal_tag, data = root["Palette"], root["BlockData"].value
    else:
        from legacy_ids import legacy_name
        ids = root["Blocks"].value
        data = root["Data"].value if "Data" in root else bytes(len(ids))
        return [(i % w, i // (w * l), (i // w) % l, legacy_name(ids[i] & 0xFF, data[i] & 0xF))
                for i in range(len(ids)) if ids[i] & 0xFF]
    names = {t.value: k for k, t in pal_tag.items()}
    out, i, idx = [], 0, 0
    raw = bytes(b & 0xFF for b in data)
    while i < len(raw):
        v, shift = 0, 0
        while True:
            byte = raw[i]; i += 1
            v |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                break
        out.append((idx % w, idx // (w * l), (idx // w) % l, names.get(v, "?")))
        idx += 1
    return out


def litematic_blocks(f):
    """Litematica .litematic: one or more regions, each a tightly bit-packed palette index array."""
    out = []
    for reg in f["Regions"].tags:
        pos = [reg["Position"][k].value for k in "xyz"]
        size = [reg["Size"][k].value for k in "xyz"]
        # a negative size means the region extends from Position towards smaller coordinates
        origin = [p + s + 1 if s < 0 else p for p, s in zip(pos, size)]
        sx, sy, sz = (abs(s) for s in size)
        pal = [p["Name"].value for p in reg["BlockStatePalette"]]
        bits = max(2, (len(pal) - 1).bit_length())
        n = sx * sy * sz
        longs = np.array(reg["BlockStates"].value, dtype=np.int64).view(np.uint64)
        start = np.arange(n, dtype=np.uint64) * np.uint64(bits)
        word, off = (start >> np.uint64(6)).astype(np.int64), start & np.uint64(63)
        lo = longs[word] >> off
        nxt = np.minimum(word + 1, len(longs) - 1)
        # entries may straddle two longs; shifting by 64 is undefined, so mask the high part out instead
        hi = np.where(off + np.uint64(bits) > np.uint64(64),
                      longs[nxt] << ((np.uint64(64) - off) % np.uint64(64)), np.uint64(0))
        idx = ((lo | hi) & np.uint64((1 << bits) - 1)).astype(np.int64)
        solid = np.nonzero(idx)[0] if pal[0].endswith("air") else np.arange(n)
        x, z, y = solid % sx, (solid // sx) % sz, solid // (sx * sz)
        out += [(int(a) + origin[0], int(b) + origin[1], int(c) + origin[2], pal[i])
                for a, b, c, i in zip(x, y, z, idx[solid])]
    return out


_BG_IDS = None


def buildguides_blocks(raw):
    """BuildGuides blueprint JSON: material ids, flat index x * sy * sz + y * sz + z."""
    global _BG_IDS
    if _BG_IDS is None:
        _BG_IDS = json.loads((DATA / "community" / "buildguides" / "block_ids.json").read_text(encoding="utf-8"))
    d = json.loads(raw)
    sx, sy, sz = d["size"]
    out = []
    for i, m in enumerate(d["blocks"]):
        if m and m < len(_BG_IDS):
            out.append((i // (sy * sz), (i // sz) % sy, i % sz, _BG_IDS[m]))
    return out


COMMUNITY = ("mcbuild", "phantom", "schematicraft", "buildguides")
COMMUNITY_FORMATS = ("schem", "litematic", "schematic", "nbt", "json")


def community_zip(source):
    return DATA / "community" / source / f"{source}-builds.zip"


def community_blocks(member, raw):
    fmt = member.rsplit(".", 1)[-1].lower()
    if fmt == "litematic":
        return litematic_blocks(load_nbt_bytes(raw))
    if fmt == "json":
        return buildguides_blocks(raw)
    return nbt_blocks(load_nbt_bytes(raw))


def load_nbt_bytes(raw):
    try:
        raw = gzip.decompress(raw)
    except OSError:
        pass
    return nbt.NBTFile(buffer=io.BytesIO(raw))


def tfrecord_payloads(fp, wanted):
    """Yield the gzipped schematic inside each tf.train.Example record (located by its gzip magic)."""
    with open(fp, "rb") as f:
        i = 0
        while True:
            head = f.read(12)
            if len(head) < 12:
                return
            n = struct.unpack("<Q", head[:8])[0]
            rec = f.read(n)
            f.read(4)
            if i in wanted:
                pos = rec.find(b"\x1f\x8b\x08")
                if pos >= 0:
                    title = re.findall(rb"https://www\.planetminecraft\.com/project/([\w-]+)/", rec)
                    d = zlib.decompressobj(31)
                    yield (title[0].decode() if title else f"record{i}"), d.decompress(rec[pos:])
            i += 1


def main():
    source, n = sys.argv[1], int(sys.argv[2])
    rnd = random.Random(int(sys.argv[3]) if len(sys.argv) > 3 else 0)
    if source == "grabcraft":
        meta = {json.loads(l)["id"]: json.loads(l) for l in (DATA / "grabcraft" / "meta.jsonl").open(encoding="utf-8")}
        for bid in rnd.sample(sorted(meta), n):
            m = meta[bid]
            render(grabcraft_blocks(DATA / "grabcraft" / "models" / f"{bid}.json"),
                   f"grabcraft: {m['title']} [{m['category']}]", OUT / f"grabcraft_{bid}.png")
    elif source == "hack337":
        files = sorted((DATA / "hack337" / "blueprints").glob("*.json"))
        for fp in rnd.sample(files, n):
            render(hack337_blocks(fp), f"hack337: {fp.stem}", OUT / f"hack337_{fp.stem[:40]}.png")
    elif source == "vanilla":
        files = [p for p in sorted((DATA / "vanilla" / "structure").rglob("*.nbt"))
                 if not any(s in p.parts for s in ("villagers", "animals", "zombie"))]
        for fp in rnd.sample(files, n):
            rel = fp.relative_to(DATA / "vanilla" / "structure").with_suffix("")
            render(nbt_blocks(nbt.NBTFile(str(fp))), f"vanilla: {rel.as_posix()}",
                   OUT / f"vanilla_{rel.as_posix().replace('/', '_')}.png")
    elif source == "pmc":
        shard = DATA / "pmc" / "schematics_1000.tfrecords"
        for title, raw in tfrecord_payloads(shard, set(rnd.sample(range(1000), n))):
            try:
                render(nbt_blocks(load_nbt_bytes(raw)), f"pmc: {title}", OUT / f"pmc_{title[:40]}.png")
            except Exception as e:
                print(f"  {title}: could not parse ({e})")
    elif source.startswith("schem:"):
        fp = Path(source[6:])
        render(nbt_blocks(load_nbt_bytes(fp.read_bytes())), f"file: {fp.name}", OUT / f"file_{fp.stem}.png")


if __name__ == "__main__":
    main()
