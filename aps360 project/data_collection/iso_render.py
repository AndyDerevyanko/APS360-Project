"""Fast isometric render of a voxel build (painter's algorithm, exposed faces only) for CLIP and label checks.

render_iso(blocks, path=None, size=448, azim=0) -> PIL image; blocks = [(x, y, z, name, optional hex)], y up.
azim 0..3 rotates the build by 90 degrees so different sides face the camera.
"""
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from preview import AIRISH, color_for

JAR_COLOURS = json.load(open(Path(__file__).resolve().parent / "block_colors.json"))

SHADE = {"top": 1.0, "left": 0.78, "right": 0.6}


def _rgb(c):
    if isinstance(c, str):
        c = c.lstrip("#")
        if len(c) >= 6:
            return np.array([int(c[i:i + 2], 16) for i in (0, 2, 4)], float)
        return np.array([160, 160, 160], float)
    c = np.array(c[:3], float)
    return c * 255 if c.max() <= 1 else c


def render_iso(blocks, path=None, size=448, azim=0, bg=(245, 245, 245)):
    blocks = [b for b in blocks if not AIRISH.search(str(b[3]).lower())]
    img = Image.new("RGB", (size, size), bg)
    if not blocks:
        return img
    xyz = np.array([b[:3] for b in blocks], int)
    xyz -= xyz.min(0)
    for _ in range(azim % 4):                       # rotate about the vertical axis
        X = xyz[:, 0].max()
        xyz = np.stack([xyz[:, 2], xyz[:, 1], X - xyz[:, 0]], 1)
    cols = []
    for b in blocks:
        name = str(b[3]).lower().split("[")[0].split(":")[-1]
        hexcol = JAR_COLOURS.get(name) or (b[4] if len(b) > 4 and b[4] else None)
        cols.append(_rgb(hexcol if hexcol else color_for(name)))
    occ = {tuple(p) for p in xyz.tolist()}
    # isometric projection: screen x = (x - z), screen y = (x + z)/2 - y
    sx = (xyz[:, 0] - xyz[:, 2]).astype(float)
    sy = ((xyz[:, 0] + xyz[:, 2]) / 2 - xyz[:, 1]).astype(float)
    span = max(sx.max() - sx.min() + 2, (sy.max() - sy.min() + 2) * 1.0, 1)
    s = (size * 0.92) / span                         # pixels per unit
    ox = size / 2 - (sx.max() + sx.min()) / 2 * s
    oy = size / 2 - (sy.max() + sy.min()) / 2 * s
    order = np.argsort(xyz[:, 0] + xyz[:, 2] + xyz[:, 1], kind="stable")   # far to near
    d = ImageDraw.Draw(img)
    for i in order:
        x, y, z = xyz[i]
        cx, cy = ox + (x - z) * s, oy + ((x + z) / 2 - y) * s
        top = [(cx, cy - s), (cx + s, cy - s / 2), (cx, cy), (cx - s, cy - s / 2)]
        left = [(cx - s, cy - s / 2), (cx, cy), (cx, cy + s), (cx - s, cy + s / 2)]
        right = [(cx, cy), (cx + s, cy - s / 2), (cx + s, cy + s / 2), (cx, cy + s)]
        c = cols[i]
        if (x, y + 1, z) not in occ:
            d.polygon(top, fill=tuple((c * SHADE["top"]).astype(int)))
        if (x, y, z + 1) not in occ:
            d.polygon(left, fill=tuple((c * SHADE["left"]).astype(int)))
        if (x + 1, y, z) not in occ:
            d.polygon(right, fill=tuple((c * SHADE["right"]).astype(int)))
    if path:
        img.save(path)
    return img
