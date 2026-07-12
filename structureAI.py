# structureAI.py — AI analysis stage. Runs AFTER buildingCatcher/structureViewer.
#
# For every detected structure it:
#   * computes deterministic metadata (dimensions, palette, road/ramp geometry,
#     top-surface contour) — plain scripting, no AI;
#   * renders isometric views and asks a LOCAL vision model (Ollama) to classify
#     the structure, describe it, flag problems, pick chop candidates, and place
#     3D feature markers (entrances, staircases, shafts, ...);
#   * exposes premade subroutines the model can invoke (missing-block check
#     against the ORIGINAL world, hole detection) — the model never writes code,
#     it only asks for a subroutine to run;
#   * writes a portable per-structure JSON export (the artifact the city
#     generator will consume) plus a combined report.
#
# Usage:
#   python structureAI.py <base>_trees_buildings.world [--model qwen2.5vl:3b]
#                         [--structures 1,4,7] [--no-ai] [--viewer]

import argparse
import base64
import io
import json
import math
import os
import sys
from collections import Counter, deque

import structureViewer as sv


# ── natural/unnatural classification ─────────────────────────────────────────
# Python approximation of buildingCatcher's naturalByName. Used for chop
# candidates and road stats; it doesn't have to match the C++ bit-for-bit
# because the blocks we see here were already claimed as building members.

_NATURAL_EXACT = {
    "dirt", "grass_block", "coarse_dirt", "podzol", "rooted_dirt", "mud",
    "packed_mud", "muddy_mangrove_roots", "mycelium", "farmland", "clay",
    "gravel", "sand", "red_sand", "stone", "granite", "diorite", "andesite",
    "deepslate", "tuff", "calcite", "bedrock", "water", "lava", "ice",
    "packed_ice", "blue_ice", "frosted_ice", "snow", "snow_block",
    "powder_snow", "netherrack", "soul_sand", "soul_soil", "basalt",
    "smooth_basalt", "blackstone", "magma_block", "end_stone", "obsidian",
    "crying_obsidian", "crimson_nylium", "warped_nylium", "moss_block",
    "pale_moss_block", "dripstone_block", "pointed_dripstone",
    "budding_amethyst", "amethyst_block", "raw_iron_block", "raw_copper_block",
    "ancient_debris", "brown_mushroom_block", "red_mushroom_block",
    "mushroom_stem", "tree_marker", "foliage_marker", "azalea_leaves",
    "flowering_azalea_leaves",
}


def is_natural(name):
    if name in _NATURAL_EXACT:
        return True
    if name.endswith("_ore") or name.endswith("_sapling"):
        return True
    if name.startswith("coral") or "_coral" in name:
        return True
    # the plant/vegetation billboards structureViewer already knows about
    if sv.classify_shape(name) == "cross" and not name.endswith("_leaves"):
        return True
    return False


# ── extraction ───────────────────────────────────────────────────────────────
# Like sv.build_structures, but keeps EVERY block as a named record (the
# viewer folds plain cubes into merged meshes, which loses per-block identity
# we need here), and also loads the ORIGINAL pre-treeRemover world so the
# missing-block subroutine can compare against ground truth.

def extract(buildings_world_path):
    paths = sv.derive_paths(buildings_world_path)
    custom = sv.is_custom_world(buildings_world_path)

    buildings_ids = sv.read_block_ids(paths["buildings_ids"])
    marker_id = {v: k for k, v in buildings_ids.items()}.get("building_marker")
    if marker_id is None:
        raise ValueError("buildings.blockIds has no building_marker entry")

    buildings_blocks = sv.read_world(buildings_world_path, custom)
    trees_blocks = sv.read_world(paths["trees_world"], custom)
    trees_ids = sv.read_block_ids(paths["trees_ids"])
    prop_kv = sv.read_block_properties(paths["block_properties"])

    components = {}
    for coord, (btype, bprop) in buildings_blocks.items():
        if btype == marker_id:
            components.setdefault(bprop, []).append(coord)

    structures = []
    for comp_id in sorted(components):
        blocks = []
        for (x, y, z) in components[comp_id]:
            real = trees_blocks.get((x, y, z))
            if real is None:
                continue
            rtype, rprop = real
            name = trees_ids.get(rtype, f"unknown_{rtype}")
            blocks.append({
                "x": x, "y": y, "z": z, "n": name,
                "kv": prop_kv.get(rprop, {}),
            })
        if blocks:
            structures.append({"id": comp_id, "blocks": blocks})

    # the _trees world is "the real world minus trees" — the right ground truth
    # for the missing-block subroutine (the RAW original still contains every
    # tree, which would flood any adjacency check with false missing-log hits).
    ctx = {
        "paths": paths,
        "world_blocks": trees_blocks,
        "world_ids": trees_ids,
        "claimed": {(b["x"], b["y"], b["z"]) for s in structures for b in s["blocks"]},
    }
    return structures, ctx


# ── deterministic metadata ───────────────────────────────────────────────────

def _principal_axis(cells):
    """Dominant horizontal direction of a set of (x, z) cells as a unit
    vector, via the 2x2 covariance eigenvector."""
    n = len(cells)
    mx = sum(c[0] for c in cells) / n
    mz = sum(c[1] for c in cells) / n
    cxx = sum((c[0] - mx) ** 2 for c in cells) / n
    czz = sum((c[1] - mz) ** 2 for c in cells) / n
    cxz = sum((c[0] - mx) * (c[1] - mz) for c in cells) / n
    theta = 0.5 * math.atan2(2 * cxz, cxx - czz)
    return (math.cos(theta), math.sin(theta)), (mx, mz)


def _linear_fit(pairs):
    """Least-squares slope of y over t, or 0.0 for a degenerate spread."""
    n = len(pairs)
    mt = sum(p[0] for p in pairs) / n
    my = sum(p[1] for p in pairs) / n
    var = sum((p[0] - mt) ** 2 for p in pairs)
    if var < 1e-9:
        return 0.0
    return sum((p[0] - mt) * (p[1] - my) for p in pairs) / var


def _connected_components(coords, connectivity=26):
    coord_set = set(coords)
    if connectivity == 26:
        offs = [(dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                for dz in (-1, 0, 1) if (dx, dy, dz) != (0, 0, 0)]
    else:
        offs = [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]
    seen, comps = set(), []
    for start in coord_set:
        if start in seen:
            continue
        comp, dq = [], deque([start])
        seen.add(start)
        while dq:
            c = dq.popleft()
            comp.append(c)
            for dx, dy, dz in offs:
                nb = (c[0] + dx, c[1] + dy, c[2] + dz)
                if nb in coord_set and nb not in seen:
                    seen.add(nb)
                    dq.append(nb)
        comps.append(comp)
    return comps


_RAMP_SHAPES = {"stair", "slab"}
_ROAD_SURFACES = (
    "dirt_path", "grass_path", "gravel", "cobblestone", "stone_bricks",
    "smooth_stone", "concrete", "planks", "bricks", "andesite", "deepslate_tile",
    "mud_brick", "packed_mud", "sandstone", "terracotta",
)


def _is_road_surface(name):
    return any(s in name for s in _ROAD_SURFACES) or name.endswith("_slab")


def compute_metadata(struct):
    blocks = struct["blocks"]
    xs = [b["x"] for b in blocks]
    ys = [b["y"] for b in blocks]
    zs = [b["z"] for b in blocks]
    bbox = [min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)]
    size_x, size_y, size_z = (bbox[3] - bbox[0] + 1, bbox[4] - bbox[1] + 1,
                              bbox[5] - bbox[2] + 1)

    palette = Counter(b["n"] for b in blocks)
    natural_count = sum(c for n, c in palette.items() if is_natural(n))

    # top-surface contour: highest block per footprint column
    heightmap = {}
    for b in blocks:
        key = (b["x"], b["z"])
        if key not in heightmap or b["y"] > heightmap[key]:
            heightmap[key] = b["y"]
    footprint = list(heightmap.keys())

    (ax, az), (mx, mz) = _principal_axis(footprint)

    # project footprint onto the axis (t) and its perpendicular (u)
    slices = {}
    t_y_pairs = []
    for (x, z) in footprint:
        t = (x - mx) * ax + (z - mz) * az
        u = -(x - mx) * az + (z - mz) * ax
        slices.setdefault(round(t), []).append(u)
        t_y_pairs.append((t, heightmap[(x, z)]))

    widths = [max(us) - min(us) + 1 for us in slices.values()]
    widths.sort()
    width_mean = sum(widths) / len(widths)
    length = max(s for s in slices) - min(s for s in slices) + 1

    surface_slope = _linear_fit(t_y_pairs)

    # endpoints: centroid of the extreme slices along the principal axis
    def _slice_centroid(t_key):
        cells = [(x, z) for (x, z) in footprint
                 if round((x - mx) * ax + (z - mz) * az) == t_key]
        cx = round(sum(c[0] for c in cells) / len(cells))
        cz = round(sum(c[1] for c in cells) / len(cells))
        return [cx, heightmap.get((cx, cz), bbox[1]), cz]

    t_min, t_max = min(slices), max(slices)
    endpoints = [_slice_centroid(t_min), _slice_centroid(t_max)]

    # ramp/stair runs: connected clusters of stairs+slabs with real rise
    ramp_coords = [(b["x"], b["y"], b["z"]) for b in blocks
                   if sv.classify_shape(b["n"]) in _RAMP_SHAPES]
    ramps = []
    for comp in _connected_components(ramp_coords):
        if len(comp) < 3:
            continue
        rise = max(c[1] for c in comp) - min(c[1] for c in comp)
        if rise < 1:
            continue
        flat = [(c[0], c[2]) for c in comp]
        (rax, raz), (rmx, rmz) = _principal_axis(flat)
        ts = [(c[0] - rmx) * rax + (c[2] - rmz) * raz for c in comp]
        run = max(ts) - min(ts)
        angle = math.degrees(math.atan2(rise, run)) if run > 0 else 90.0
        lowest = min(comp, key=lambda c: c[1])
        highest = max(comp, key=lambda c: c[1])
        ramps.append({
            "blocks": len(comp), "rise": rise, "run": round(run, 2),
            "slope": round(rise / run, 3) if run > 0 else None,
            "angle_deg": round(angle, 1),
            "bottom": list(lowest), "top": list(highest),
        })

    # road heuristic: low, long, flat-ish, dominated by road surface material
    unnatural = [(n, c) for n, c in palette.items() if not is_natural(n)]
    main_material = max(unnatural, key=lambda p: p[1])[0] if unnatural else \
        palette.most_common(1)[0][0]
    road_surface_share = sum(c for n, c in palette.items()
                             if _is_road_surface(n)) / len(blocks)
    aspect = length / max(width_mean, 1.0)
    road_like = (size_y <= 4 and aspect >= 3.0 and road_surface_share >= 0.5)

    meta = {
        "bbox": bbox,
        "size": [size_x, size_y, size_z],
        "block_count": len(blocks),
        "natural_blocks": natural_count,
        "palette_top": palette.most_common(12),
        "main_material": main_material,
        "footprint_cells": len(footprint),
        "density": round(len(blocks) / (size_x * size_y * size_z), 3),
        "principal_axis": [round(ax, 3), round(az, 3)],
        "length_along_axis": length,
        "width": {"mean": round(width_mean, 2), "min": widths[0],
                  "max": widths[-1],
                  "median": widths[len(widths) // 2]},
        "lanes_estimate": max(1, round(width_mean / 4)),
        "endpoints": endpoints,
        "surface_slope": round(surface_slope, 4),
        "surface_angle_deg": round(math.degrees(math.atan(surface_slope)), 1),
        "height_range_top_surface": [min(heightmap.values()), max(heightmap.values())],
        "ramps": ramps,
        "road_like": road_like,
        "road_surface_share": round(road_surface_share, 3),
    }
    return meta


# ── isometric renders for the vision model ───────────────────────────────────
# Painter's-algorithm 2:1 dimetric projection. The model only needs the overall
# form, so every block is drawn as a flat-shaded cube in its structureViewer
# palette color; textures/shapes would just be noise at this scale.

IMG_SIZE = 640


def _hex_rgb(hx):
    return tuple(int(hx[i:i + 2], 16) for i in (1, 3, 5))


def _shade(rgb, f):
    return tuple(min(255, int(c * f)) for c in rgb)


def _rotate_cells(blocks, rot, bbox):
    sx = bbox[3] - bbox[0]
    sz = bbox[5] - bbox[2]
    out = []
    for b in blocks:
        x, z = b["x"] - bbox[0], b["z"] - bbox[2]
        if rot == 1:
            x, z = z, sx - x
        elif rot == 2:
            x, z = sx - x, sz - z
        elif rot == 3:
            x, z = sz - z, x
        out.append((x, b["y"] - bbox[1], z, b["n"]))
    return out


def render_iso(struct, bbox, rot):
    from PIL import Image, ImageDraw

    cells = _rotate_cells(struct["blocks"], rot, bbox)
    size_x = max(c[0] for c in cells) + 1
    size_y = max(c[1] for c in cells) + 1
    size_z = max(c[2] for c in cells) + 1

    pad = 20
    width_units = size_x + size_z
    height_units = (size_x + size_z) / 2 + size_y
    s = min((IMG_SIZE - 2 * pad) / width_units,
            (IMG_SIZE - 2 * pad) / height_units)
    s = max(3.0, min(24.0, s))

    def proj(x, y, z):
        return ((x - z) * s, (x + z) * s * 0.5 - y * s)

    px_all = [proj(x + dx, y + dy, z + dz)
              for (x, y, z, _) in cells for dx in (0, 1) for dy in (0, 1) for dz in (0, 1)]
    min_px = min(p[0] for p in px_all)
    min_py = min(p[1] for p in px_all)
    w = int(max(p[0] for p in px_all) - min_px) + 2 * pad
    h = int(max(p[1] for p in px_all) - min_py) + 2 * pad

    img = Image.new("RGB", (w, h), (24, 24, 30))
    draw = ImageDraw.Draw(img)

    def pt(x, y, z):
        px, py = proj(x, y, z)
        return (px - min_px + pad, py - min_py + pad)

    outline_ok = s >= 6
    for (x, y, z, name) in sorted(cells, key=lambda c: (c[0] + c[2], c[1])):
        rgb = _hex_rgb(sv.base_color(name)[0])
        faces = (
            (_shade(rgb, 1.25), [pt(x, y + 1, z), pt(x + 1, y + 1, z),
                                 pt(x + 1, y + 1, z + 1), pt(x, y + 1, z + 1)]),
            (_shade(rgb, 0.85), [pt(x + 1, y, z), pt(x + 1, y + 1, z),
                                 pt(x + 1, y + 1, z + 1), pt(x + 1, y, z + 1)]),
            (_shade(rgb, 0.65), [pt(x, y, z + 1), pt(x, y + 1, z + 1),
                                 pt(x + 1, y + 1, z + 1), pt(x + 1, y, z + 1)]),
        )
        for color, poly in faces:
            draw.polygon(poly, fill=color,
                         outline=_shade(rgb, 0.45) if outline_ok else None)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_top(struct, bbox):
    from PIL import Image, ImageDraw

    heightmap = {}
    top_name = {}
    for b in struct["blocks"]:
        key = (b["x"] - bbox[0], b["z"] - bbox[2])
        if key not in heightmap or b["y"] > heightmap[key]:
            heightmap[key] = b["y"]
            top_name[key] = b["n"]

    size_x = bbox[3] - bbox[0] + 1
    size_z = bbox[5] - bbox[2] + 1
    cell = max(2, min(24, (IMG_SIZE - 40) // max(size_x, size_z)))
    y_lo, y_hi = min(heightmap.values()), max(heightmap.values())
    span = max(1, y_hi - y_lo)

    img = Image.new("RGB", (size_x * cell + 40, size_z * cell + 40), (24, 24, 30))
    draw = ImageDraw.Draw(img)
    for (cx, cz), y in heightmap.items():
        rgb = _hex_rgb(sv.base_color(top_name[(cx, cz)])[0])
        f = 0.55 + 0.45 * (y - y_lo) / span
        x0, z0 = 20 + cx * cell, 20 + cz * cell
        draw.rectangle([x0, z0, x0 + cell - 1, z0 + cell - 1], fill=_shade(rgb, f))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_views(struct, meta):
    """(label, png_bytes) views handed to the model: two opposite isometric
    corners plus a straight-down footprint."""
    bbox = meta["bbox"]
    return [
        ("isometric view A", render_iso(struct, bbox, 0)),
        ("isometric view B (opposite corner)", render_iso(struct, bbox, 2)),
        ("top-down footprint (brighter = higher)", render_top(struct, bbox)),
    ]


# ── premade subroutines (the AI can request these; it never writes code) ─────

_ORTHO = [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]


def check_missing_blocks(struct, ctx):
    """Blocks that exist in the real world, touch this structure, look
    player-made, but were NOT claimed for it — i.e. pieces buildingCatcher
    missed. Grows through the unclaimed region so a whole cut-off wing is
    reported, not just its contact face."""
    world = ctx["world_blocks"]
    ids = ctx["world_ids"]
    struct_cells = {(b["x"], b["y"], b["z"]) for b in struct["blocks"]}

    def unclaimed_unnatural(c):
        rec = world.get(c)
        if rec is None or c in struct_cells:
            return None
        name = ids.get(rec[0], "")
        return name if name and not is_natural(name) else None

    cap = max(200, len(struct_cells))
    found, dq = {}, deque()
    for c in struct_cells:
        for dx, dy, dz in _ORTHO:
            nb = (c[0] + dx, c[1] + dy, c[2] + dz)
            if nb not in found:
                name = unclaimed_unnatural(nb)
                if name:
                    found[nb] = name
                    dq.append(nb)
    truncated = False
    while dq:
        c = dq.popleft()
        if len(found) >= cap:
            truncated = True
            break
        for dx, dy, dz in _ORTHO:
            nb = (c[0] + dx, c[1] + dy, c[2] + dz)
            if nb not in found:
                name = unclaimed_unnatural(nb)
                if name:
                    found[nb] = name
                    dq.append(nb)

    names = Counter(found.values())
    sample = [list(c) + [n] for c, n in sorted(found.items())[:20]]
    return {
        "missing_count": len(found),
        "truncated": truncated,
        "by_type": names.most_common(10),
        "sample_positions": sample,
    }


def find_holes(struct, ctx):
    """Single-cell gaps in the structure's shell: air in the REAL world too
    (so genuinely absent, not just unclaimed). A punched-out membrane cell is
    flanked on OPPOSITE sides along at least two axes — an interior corner
    (floor + ceiling + two adjacent walls) only manages one opposite pair, so
    it doesn't false-positive."""
    world = ctx["world_blocks"]
    struct_cells = {(b["x"], b["y"], b["z"]) for b in struct["blocks"]}
    candidates = set()
    for c in struct_cells:
        for dx, dy, dz in _ORTHO:
            nb = (c[0] + dx, c[1] + dy, c[2] + dz)
            if nb not in struct_cells and nb not in world:
                candidates.add(nb)
    holes = []
    for (x, y, z) in candidates:
        pairs = sum(
            (x + dx, y + dy, z + dz) in struct_cells
            and (x - dx, y - dy, z - dz) in struct_cells
            for dx, dy, dz in ((1, 0, 0), (0, 1, 0), (0, 0, 1))
        )
        if pairs >= 2:
            holes.append({"pos": [x, y, z], "opposite_pairs": pairs})
    holes.sort(key=lambda h: -h["opposite_pairs"])
    return {"hole_count": len(holes), "holes": holes[:20]}


SUBROUTINES = {
    "check_missing_blocks": check_missing_blocks,
    "find_holes": find_holes,
}


# ── feature candidates (precomputed hints the AI turns into markers) ─────────

def find_feature_candidates(struct, meta):
    blocks = struct["blocks"]
    cells = {(b["x"], b["y"], b["z"]) for b in blocks}
    cands = []

    for b in blocks:
        if b["n"].endswith("_door") and b["kv"].get("half") != "upper":
            cands.append({"kind": "entrance", "pos": [b["x"], b["y"], b["z"]],
                          "detail": f"{b['n']} facing {b['kv'].get('facing', '?')}"})
        elif b["n"].endswith("_fence_gate"):
            cands.append({"kind": "gate", "pos": [b["x"], b["y"], b["z"]],
                          "detail": b["n"]})

    for r in meta["ramps"]:
        cands.append({"kind": "staircase_or_ramp", "pos": r["bottom"],
                      "detail": f"rise {r['rise']}, angle {r['angle_deg']} deg, "
                                f"top at {r['top']}"})

    ladder_cols = [(b["x"], b["y"], b["z"]) for b in blocks if b["n"] == "ladder"]
    for comp in _connected_components(ladder_cols, connectivity=6):
        if len(comp) >= 2:
            bottom = min(comp, key=lambda c: c[1])
            cands.append({"kind": "ladder_column", "pos": list(bottom),
                          "detail": f"height {len(comp)} (fire-escape/shaft candidate)"})

    # enclosed vertical air shafts: air columns >=3 tall walled on all 4 sides
    bbox = meta["bbox"]
    shaft_cells = []
    for x in range(bbox[0], bbox[3] + 1):
        for z in range(bbox[2], bbox[5] + 1):
            for y in range(bbox[1], bbox[4] + 1):
                c = (x, y, z)
                if c in cells:
                    continue
                walls = sum((x + dx, y, z + dz) in cells
                            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)))
                if walls == 4:
                    shaft_cells.append(c)
    for comp in _connected_components(shaft_cells, connectivity=6):
        height = max(c[1] for c in comp) - min(c[1] for c in comp) + 1
        if height >= 3:
            bottom = min(comp, key=lambda c: c[1])
            cands.append({"kind": "vertical_shaft", "pos": list(bottom),
                          "detail": f"enclosed air column, height {height} "
                                    f"(elevator-shaft candidate)"})

    rails = [(b["x"], b["y"], b["z"]) for b in blocks if b["n"].endswith("rail")]
    if rails:
        lo = min(rails)
        hi = max(rails)
        cands.append({"kind": "rail_line", "pos": list(lo),
                      "detail": f"{len(rails)} rail blocks, runs to {list(hi)}"})

    if meta["road_like"]:
        cands.append({"kind": "road_start", "pos": meta["endpoints"][0],
                      "detail": f"width ~{meta['width']['mean']}, "
                                f"{meta['lanes_estimate']} lane(s), "
                                f"main material {meta['main_material']}"})
        cands.append({"kind": "road_end", "pos": meta["endpoints"][1],
                      "detail": "other end of the road/walkway"})

    return cands


# ── chop candidates (the AI picks; the script executes) ─────────────────────

def find_chop_candidates(struct):
    blocks = struct["blocks"]
    by_coord = {(b["x"], b["y"], b["z"]): b for b in blocks}

    cands = []

    natural_cells = [c for c, b in by_coord.items() if is_natural(b["n"])]
    for comp in _connected_components(natural_cells):
        names = Counter(by_coord[c]["n"] for c in comp)
        cands.append({
            "cells": comp,
            "reason": f"absorbed natural terrain ({len(comp)} blocks: "
                      f"{', '.join(f'{n} x{k}' for n, k in names.most_common(3))})",
        })

    # dangling islands: unnatural parts only connected through natural blocks
    unnatural_cells = [c for c, b in by_coord.items() if not is_natural(b["n"])]
    comps = _connected_components(unnatural_cells)
    if len(comps) > 1:
        comps.sort(key=len, reverse=True)
        for comp in comps[1:]:
            names = Counter(by_coord[c]["n"] for c in comp)
            cands.append({
                "cells": comp,
                "reason": f"disconnected island ({len(comp)} blocks: "
                          f"{', '.join(f'{n} x{k}' for n, k in names.most_common(3))})",
            })

    cands.sort(key=lambda c: -len(c["cells"]))
    cands = cands[:12]
    for i, c in enumerate(cands):
        c["id"] = f"c{i}"
        c["size"] = len(c["cells"])
        c["centroid"] = [round(sum(p[j] for p in c["cells"]) / len(c["cells"]))
                         for j in range(3)]
    return cands


# ── local AI via Ollama ──────────────────────────────────────────────────────

OLLAMA_URL = "http://localhost:11434"
DEFAULT_MODEL = "qwen2.5vl:3b"


def _ollama_exe():
    import shutil
    exe = shutil.which("ollama")
    if exe:
        return exe
    local = os.path.join(os.environ.get("LOCALAPPDATA", ""),
                         "Programs", "Ollama", "ollama.exe")
    return local if os.path.isfile(local) else None


def ensure_ollama():
    import time
    import subprocess
    import requests
    try:
        requests.get(OLLAMA_URL + "/api/tags", timeout=3)
        return True
    except requests.RequestException:
        pass
    exe = _ollama_exe()
    if not exe:
        return False
    subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for _ in range(30):
        time.sleep(1)
        try:
            requests.get(OLLAMA_URL + "/api/tags", timeout=3)
            return True
        except requests.RequestException:
            continue
    return False


def _ollama_chat(model, messages):
    import requests
    r = requests.post(
        OLLAMA_URL + "/api/chat",
        json={
            "model": model,
            "messages": messages,
            "stream": False,
            # small local model on CPU: keep it deterministic-ish and give it
            # enough context for the images + stats + a tool round-trip
            "options": {"temperature": 0.2, "num_ctx": 8192},
        },
        timeout=900,
    )
    r.raise_for_status()
    return r.json()["message"]["content"]


def _extract_json(text):
    """First balanced {...} object in the reply (models love to wrap JSON in
    prose or code fences no matter how firmly you ask them not to)."""
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None


_SYSTEM_PROMPT = """You analyze a single Minecraft structure that was auto-extracted from a world. \
The goal: reusable building pieces for randomly generated cities.

You may FIRST run premade subroutines (you never write code). To run one, reply with ONLY:
{"call": "check_missing_blocks"}   - lists real-world blocks this structure should include but doesn't
{"call": "find_holes"}             - lists punched-out gaps in walls/floors

When ready, reply with ONLY this JSON (no prose, no code fences):
{
 "type": "<short label, e.g. house / road / bridge / tower / farm / wall / dock / noise>",
 "description": "<2-3 plain sentences describing the structure>",
 "problems": ["<each real defect: holes, missing sections, cut in half, ...>"],
 "chop": ["<ids of chop candidates that are NOT part of the actual build and should be removed>"],
 "markers": [{"x":0,"y":0,"z":0,"label":"<entrance/staircase/elevator_shaft/fire_escape/road_start/...>"}]
}
Markers must sit at genuinely useful features for city placement (entrances, stair bottoms, shafts, road ends). \
Use the provided candidates' exact positions when they look right; add your own only if clearly visible. \
Keep 1x1 windows out of problems unless the pattern clearly indicates damage."""


def analyze_structure(struct, ctx, meta, feats, chops, model):
    views = render_views(struct, meta)

    brief = {
        "size_xyz": meta["size"],
        "block_count": meta["block_count"],
        "main_material": meta["main_material"],
        "palette": [n for n, _ in meta["palette_top"][:8]],
        "bbox_world": meta["bbox"],
        "road_like": meta["road_like"],
        "ramps": [{"angle_deg": r["angle_deg"], "bottom": r["bottom"]}
                  for r in meta["ramps"]],
        "feature_candidates": feats,
        "chop_candidates": [{"id": c["id"], "size": c["size"],
                             "reason": c["reason"], "at": c["centroid"]}
                            for c in chops],
    }
    if meta["road_like"]:
        brief["road_stats"] = {"width": meta["width"], "lanes": meta["lanes_estimate"],
                               "endpoints": meta["endpoints"],
                               "surface_angle_deg": meta["surface_angle_deg"]}

    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "user",
            "content": "Images: " + ", ".join(lbl for lbl, _ in views)
                       + "\nStructure data:\n" + json.dumps(brief)
                       + "\nAnalyze this structure.",
            "images": [base64.b64encode(png).decode("ascii") for _, png in views],
        },
    ]

    calls_made = []
    answer = None
    for _ in range(4):
        reply = _ollama_chat(model, messages)
        parsed = _extract_json(reply)
        if parsed is None:
            messages.append({"role": "assistant", "content": reply})
            messages.append({"role": "user",
                             "content": "Reply with ONLY the JSON object described."})
            continue
        call = parsed.get("call")
        if call in SUBROUTINES and call not in calls_made:
            calls_made.append(call)
            result = SUBROUTINES[call](struct, ctx)
            messages.append({"role": "assistant", "content": reply})
            messages.append({"role": "user",
                             "content": f"Subroutine {call} result:\n"
                                        + json.dumps(result)})
            continue
        answer = parsed
        break

    if answer is None:
        answer = {"type": "unknown", "description": "model produced no valid answer",
                  "problems": [], "chop": [], "markers": []}

    # ground the AI's output: valid chop ids only, markers clamped near the bbox
    chop_ids = {c["id"] for c in chops}
    answer["chop"] = [c for c in (answer.get("chop") or []) if c in chop_ids]
    bbox = meta["bbox"]
    markers = []
    for m in (answer.get("markers") or []):
        try:
            x, y, z = int(m["x"]), int(m["y"]), int(m["z"])
            label = str(m.get("label", "feature"))[:40]
        except (KeyError, TypeError, ValueError):
            continue
        if (bbox[0] - 2 <= x <= bbox[3] + 2 and bbox[1] - 2 <= y <= bbox[4] + 2
                and bbox[2] - 2 <= z <= bbox[5] + 2):
            markers.append({"x": x, "y": y, "z": z, "label": label})
    answer["markers"] = markers
    answer["subroutines_run"] = calls_made
    return answer


# ── orchestration + export ───────────────────────────────────────────────────

def export_structure(struct, meta, analysis, chops, out_dir):
    """Portable per-structure JSON: relative-coord blocks (chopped parts
    removed), markers, metadata — the artifact the city generator consumes."""
    chop_cells = set()
    for c in chops:
        if c["id"] in analysis.get("chop", []):
            chop_cells.update(tuple(p) for p in c["cells"])

    ox, oy, oz = meta["bbox"][0], meta["bbox"][1], meta["bbox"][2]
    blocks = []
    for b in struct["blocks"]:
        if (b["x"], b["y"], b["z"]) in chop_cells:
            continue
        rec = {"x": b["x"] - ox, "y": b["y"] - oy, "z": b["z"] - oz, "n": b["n"]}
        if b["kv"]:
            rec["p"] = b["kv"]
        blocks.append(rec)

    data = {
        "id": struct["id"],
        "type": analysis.get("type"),
        "description": analysis.get("description"),
        "problems": analysis.get("problems", []),
        "origin_world": [ox, oy, oz],
        "markers": [{"x": m["x"] - ox, "y": m["y"] - oy, "z": m["z"] - oz,
                     "label": m["label"], "world": [m["x"], m["y"], m["z"]]}
                    for m in analysis.get("markers", [])],
        "chopped": [{"id": c["id"], "size": c["size"], "reason": c["reason"]}
                    for c in chops if c["id"] in analysis.get("chop", [])],
        "metadata": meta,
        "blocks": blocks,
    }
    path = os.path.join(out_dir, f"structure_{struct['id']}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("world", help="<base>_trees_buildings.world")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--structures", help="comma-separated structure ids to analyze")
    ap.add_argument("--min-blocks", type=int, default=6,
                    help="skip noise structures below this size (default 6)")
    ap.add_argument("--no-ai", action="store_true",
                    help="deterministic analysis only (no Ollama)")
    ap.add_argument("--viewer", action="store_true",
                    help="regenerate the structure viewer HTML with AI markers")
    args = ap.parse_args()

    structures, ctx = extract(args.world)
    base = ctx["paths"]["base"]
    out_dir = base + "_ai"
    os.makedirs(out_dir, exist_ok=True)
    views_dir = os.path.join(out_dir, "views")
    os.makedirs(views_dir, exist_ok=True)

    wanted = None
    if args.structures:
        wanted = {int(s) for s in args.structures.split(",")}

    use_ai = not args.no_ai
    if use_ai and not ensure_ollama():
        print("WARNING: Ollama not reachable and could not be started — "
              "falling back to --no-ai")
        use_ai = False

    report = []
    all_markers = {}
    for s in structures:
        if wanted and s["id"] not in wanted:
            continue
        if len(s["blocks"]) < args.min_blocks and not wanted:
            continue
        meta = compute_metadata(s)
        feats = find_feature_candidates(s, meta)
        chops = find_chop_candidates(s)
        missing = check_missing_blocks(s, ctx)
        holes = find_holes(s, ctx)

        for i, (lbl, png) in enumerate(render_views(s, meta)):
            with open(os.path.join(views_dir, f"s{s['id']}_{i}.png"), "wb") as f:
                f.write(png)

        if use_ai:
            print(f"structure {s['id']}: asking {args.model} "
                  f"({meta['block_count']} blocks)...", flush=True)
            analysis = analyze_structure(s, ctx, meta, feats, chops, args.model)
        else:
            analysis = {"type": None, "description": None, "problems": [],
                        "chop": [], "markers": [], "subroutines_run": []}

        # deterministic findings ride along regardless of what the AI said
        analysis["detected"] = {
            "missing_blocks": missing,
            "holes": holes,
            "feature_candidates": feats,
        }
        data = export_structure(s, meta, analysis, chops, out_dir)
        all_markers[s["id"]] = analysis.get("markers", [])
        report.append({
            "id": s["id"], "type": data["type"], "blocks": len(data["blocks"]),
            "size": meta["size"], "main_material": meta["main_material"],
            "road_like": meta["road_like"],
            "problems": data["problems"],
            "missing_count": missing["missing_count"],
            "hole_count": holes["hole_count"],
            "markers": len(data["markers"]),
            "chopped": len(data["chopped"]),
            "description": data["description"],
        })
        print(f"structure {s['id']}: type={data['type']}, "
              f"markers={len(data['markers'])}, chopped={len(data['chopped'])}, "
              f"problems={len(data['problems'])}")

    report_path = os.path.join(out_dir, "report.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    print(f"\nwrote {len(report)} structure exports + report to {out_dir}")

    if args.viewer:
        viewer_structures = sv.build_structures(args.world)
        for vs in viewer_structures:
            if all_markers.get(vs["id"]):
                vs["markers"] = all_markers[vs["id"]]
        out_html = base + "_structures.html"
        sv.write_viewer(viewer_structures, os.path.basename(base), out_html)
        print(f"viewer regenerated with markers: {out_html}")


if __name__ == "__main__":
    main()
