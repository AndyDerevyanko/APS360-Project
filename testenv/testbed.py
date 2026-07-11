"""Synthetic test environment for buildingCatcher.

Generates tiny .world/.blockIds scenarios (house + path combinations), runs a
buildingCatcher exe on them, decodes the output, and checks that groups of
blocks (house, path, ...) end up in SEPARATE building components, fully marked,
each as ONE component. Prints top-down ASCII maps so failures are visible.

Usage:
    python testenv/testbed.py --exe path/to/buildingCatcher.exe [--workdir DIR] [--only S2]

This is a development harness; it does NOT touch run_tests.py or the real test
worlds.
"""

import argparse
import gzip
import subprocess
import sys
from pathlib import Path

BLOCK_IDS = {
    "grass_block": 1,
    "dirt": 2,
    "stone": 3,
    "oak_planks": 10,
    "cobblestone": 11,
    "stone_bricks": 12,
    "dirt_path": 13,
    "torch": 14,
    "oak_door": 15,
    "glass": 16,
    "oak_stairs": 17,
    "oak_log": 18,
    "wall_torch": 19,
}
NATURAL = {"grass_block", "dirt", "stone"}

ID_BYTES = 2
COORD_BYTES = 2


# ── scenario container ─────────────────────────────────────────────────────────
class Scene:
    def __init__(self, name):
        self.name = name
        self.blocks = {}   # (x,y,z) -> block name
        self.props = {}    # (x,y,z) -> "key=val,..." block-state string
        self.groups = {}   # group name -> set of coords
        self.separate = [] # (groupA, groupB): must not share a component id
        self.max_leaks = 0 # max tolerated non-group blocks marked as building

    def set(self, x, y, z, block, group=None, props=None):
        self.blocks[(x, y, z)] = block
        if group:
            self.groups.setdefault(group, set()).add((x, y, z))
        if props:
            self.props[(x, y, z)] = props


def terrain(S, x0, x1, z0, z1, ys):
    for x in range(x0, x1):
        for z in range(z0, z1):
            S.set(x, ys, z, "grass_block")
            S.set(x, ys - 1, z, "dirt")
            S.set(x, ys - 2, z, "dirt")
            S.set(x, ys - 3, z, "stone")
            S.set(x, ys - 4, z, "stone")


def house(S, x0, z0, sx, sz, ys, wall, floor, group, door="south"):
    """Floor+walls sit on the grass (base level = ys+1), flat roof at ys+5."""
    base, top = ys + 1, ys + 5
    xm, zm = x0 + sx // 2, z0 + sz // 2
    if door == "south":
        door_cells = {(xm, base + 1, z0), (xm, base + 2, z0)}
    else:  # west
        door_cells = {(x0, base + 1, zm), (x0, base + 2, zm)}
    for x in range(x0, x0 + sx):
        for z in range(z0, z0 + sz):
            edge = x in (x0, x0 + sx - 1) or z in (z0, z0 + sz - 1)
            S.set(x, base, z, wall if edge else floor, group)
            S.set(x, top, z, wall, group)
            if edge:
                for y in range(base + 1, top):
                    if (x, y, z) not in door_cells:
                        S.set(x, y, z, wall, group)
    lower = min(door_cells, key=lambda c: c[1])
    S.set(lower[0], lower[1], lower[2], "oak_door", group)


# ── scenarios ──────────────────────────────────────────────────────────────────
def s1():
    S = Scene("S1_carved_dirt_path_plank_house")
    terrain(S, 0, 44, 0, 44, 4)
    house(S, 16, 20, 9, 8, 4, "oak_planks", "oak_planks", "house", door="south")
    for z in range(5, 20):
        for x in (19, 20, 21):
            S.set(x, 4, z, "dirt_path", "path")
    S.set(20, 5, 8, "torch", "path")
    S.set(20, 5, 14, "torch", "path")
    S.separate.append(("house", "path"))
    return S


def s2():
    S = Scene("S2_carved_cobble_path_cobble_house")
    terrain(S, 0, 44, 0, 44, 4)
    house(S, 16, 20, 9, 8, 4, "cobblestone", "cobblestone", "house", door="south")
    for z in range(5, 20):
        for x in (19, 20, 21):
            S.set(x, 4, z, "cobblestone", "path")
    S.separate.append(("house", "path"))
    return S


def s3():
    S = Scene("S3_surface_laid_cobble_road_plank_house")
    terrain(S, 0, 44, 0, 44, 4)
    house(S, 16, 20, 9, 8, 4, "oak_planks", "oak_planks", "house", door="south")
    # road laid ON TOP of the grass: same level as the wall base, face contact
    for z in range(5, 20):
        for x in (19, 20, 21):
            S.set(x, 5, z, "cobblestone", "path")
    S.set(20, 6, 8, "torch", "path")
    S.set(20, 6, 14, "torch", "path")
    S.separate.append(("house", "path"))
    return S


def s4():
    S = Scene("S4_two_houses_connected_by_surface_road")
    terrain(S, 0, 60, 0, 60, 4)
    house(S, 8, 24, 9, 9, 4, "oak_planks", "oak_planks", "houseA", door="west")
    house(S, 40, 24, 9, 9, 4, "cobblestone", "cobblestone", "houseB", door="west")
    for x in range(17, 40):
        for z in (27, 28, 29):
            S.set(x, 5, z, "cobblestone", "road")
    S.set(24, 6, 28, "torch", "road")
    S.set(32, 6, 28, "torch", "road")
    S.separate.append(("houseA", "road"))
    S.separate.append(("houseB", "road"))
    S.separate.append(("houseA", "houseB"))
    return S


def s5():
    S = Scene("S5_surface_cobble_road_cobble_house")
    terrain(S, 0, 44, 0, 44, 4)
    house(S, 16, 20, 9, 8, 4, "cobblestone", "cobblestone", "house", door="south")
    # both failure vectors at once: absorbed during search AND same material
    for z in range(5, 20):
        for x in (19, 20, 21):
            S.set(x, 5, z, "cobblestone", "path")
    S.set(20, 6, 8, "torch", "path")
    S.separate.append(("house", "path"))
    return S


def s6():
    S = Scene("S6_branching_road_two_cobble_houses")
    terrain(S, 0, 60, 0, 60, 4)
    house(S, 8, 24, 9, 9, 4, "cobblestone", "cobblestone", "houseA", door="west")
    house(S, 40, 24, 9, 9, 4, "cobblestone", "cobblestone", "houseB", door="west")
    for x in range(17, 40):
        for z in (27, 28, 29):
            S.set(x, 5, z, "cobblestone", "road")
    # branch heading south from the middle of the road
    for z in range(8, 27):
        for x in (27, 28, 29):
            S.set(x, 5, z, "cobblestone", "road")
    S.separate.append(("houseA", "road"))
    S.separate.append(("houseB", "road"))
    S.separate.append(("houseA", "houseB"))
    return S


def s7():
    """House sunk in a pit surrounded by high terrain: the air-density gate closes
    right below the roof, the search drill-fragments the house into dozens of
    column components, and the merge must reassemble them into ONE building.
    The stair roof shares no block type with the plank walls (support merge)."""
    S = Scene("S7_sunken_house_stair_roof_fragmentation")
    terrain(S, 0, 44, 0, 44, 4)
    for x in range(0, 44):
        for z in range(0, 44):
            if 15 <= x <= 25 and 19 <= z <= 28:
                continue  # the pit the house sits in (tight: the gate must COMMIT
                          # to drilling, not recover via the blip rewind)
            for y in range(5, 10):
                S.set(x, y, z, "dirt")
            S.set(x, 10, z, "grass_block")
    house(S, 16, 20, 9, 8, 4, "oak_planks", "oak_planks", "house", door="south")
    # stair roof with 1-block overhang, then an inset stair plateau on top
    for x in range(15, 26):
        for z in range(19, 29):
            S.set(x, 10, z, "oak_stairs", "house")
    for x in range(17, 24):
        for z in range(21, 27):
            S.set(x, 11, z, "oak_stairs", "house")
    # road on the hill top, running away from the pit rim
    for z in range(31, 44):
        for x in (19, 20, 21):
            S.set(x, 11, z, "cobblestone", "path")
    S.separate.append(("house", "path"))
    return S


def s8():
    """Alley road squeezed between two houses, with more houses crossing the road
    line at both far ends: every enclosure ray finds SOME bound, so without the
    ray distance cap the road cells look 'enclosed' and get eaten by a house."""
    S = Scene("S8_alley_road_distant_bounds")
    terrain(S, 0, 60, 0, 60, 4)
    house(S, 16, 20, 9, 8, 4, "oak_planks", "oak_planks", "houseA", door="west")
    house(S, 4, 20, 9, 8, 4, "cobblestone", "cobblestone", "houseB", door="south")
    house(S, 10, 42, 9, 8, 4, "stone_bricks", "stone_bricks", "houseC", door="south")
    house(S, 10, 0, 9, 8, 4, "stone_bricks", "stone_bricks", "houseD", door="west")
    for z in range(10, 40):
        for x in (13, 14, 15):
            S.set(x, 5, z, "cobblestone", "road")
    S.separate.append(("houseA", "road"))
    S.separate.append(("houseB", "road"))
    S.separate.append(("houseC", "road"))
    S.separate.append(("houseD", "road"))
    S.separate.append(("houseA", "houseB"))
    return S


def s9():
    """A 4-block path stub links the road to the house door. The house's search
    absorbs the stub; being tiny it used to stay with the house — it must split
    and rejoin the road instead."""
    S = Scene("S9_doorstep_stub_joins_road")
    terrain(S, 0, 44, 0, 44, 4)
    house(S, 16, 20, 9, 8, 4, "oak_planks", "oak_planks", "house", door="south")
    for x in range(5, 40):
        for z in (15, 16):
            S.set(x, 5, z, "cobblestone", "path")
    for z in (17, 18, 19):
        S.set(20, 5, z, "cobblestone", "path")
    S.separate.append(("house", "path"))
    return S


def s10():
    """L-shaped house with a path hugging the inside corner: the corner path cell
    sees two wall faces of the same component — the doorway rescue must not
    mistake it for a doorway row and swallow it."""
    S = Scene("S10_path_hugging_L_corner")
    terrain(S, 0, 44, 0, 44, 4)
    house(S, 16, 20, 9, 8, 4, "oak_planks", "oak_planks", "house", door="south")
    house(S, 25, 20, 6, 14, 4, "oak_planks", "oak_planks", "house", door="west")
    # path along the north face of house 1 and the west face of house 2's wing
    for x in range(5, 25):
        S.set(x, 5, 28, "cobblestone", "path")
    for z in range(28, 40):
        S.set(24, 5, z, "cobblestone", "path")
    S.separate.append(("house", "path"))
    return S


def vhouse(S, x0, z0, sx, sz, ys, wall, floor, group, door):
    """Village-style house: log corner posts, 4-tall walls, plank floor, and an
    overhanging two-tier stair roof. door is 'south' or 'north'."""
    base, wtop = ys + 1, ys + 4
    xm = x0 + sx // 2
    dz = z0 if door == "south" else z0 + sz - 1
    door_cells = {(xm, base + 1, dz), (xm, base + 2, dz)}
    corners = {(x0, z0), (x0 + sx - 1, z0), (x0, z0 + sz - 1), (x0 + sx - 1, z0 + sz - 1)}
    for x in range(x0, x0 + sx):
        for z in range(z0, z0 + sz):
            edge = x in (x0, x0 + sx - 1) or z in (z0, z0 + sz - 1)
            if not edge:
                S.set(x, base, z, floor, group)
                continue
            mat = "oak_log" if (x, z) in corners else wall
            for y in range(base, wtop + 1):
                if (x, y, z) not in door_cells:
                    S.set(x, y, z, mat, group)
    for x in range(x0 - 1, x0 + sx + 1):
        for z in range(z0 - 1, z0 + sz + 1):
            S.set(x, wtop + 1, z, "oak_stairs", group)
    for x in range(x0 + 1, x0 + sx - 1):
        for z in range(z0 + 1, z0 + sz - 1):
            S.set(x, wtop + 2, z, "oak_stairs", group)
    S.set(xm, base + 1, dz, "oak_door", group)


def s11():
    """Hillside village: a dirt path climbs from the valley (y4) up a steep knoll
    to a house perched on a small terrace pad (y11). The perched house's descent
    keeps an OPEN air-density gate down the hillside (drop-offs fill the sample
    window with air) and absorbs the path at MANY Y levels; its ground commits in
    the valley, so a skirt zone tied to compGround misses every uphill segment —
    the real-world 'one structure grabbing half the village path' failure."""
    S = Scene("S11_hillside_village_multiY_path")
    S.max_leaks = 3  # a couple of ambiguous doorstep-adjacent path cells near the pit edges
    houses = [
        (6, 25, 9, 8, 4, "oak_planks", "oak_planks", "houseA", "south"),
        (20, 10, 8, 8, 4, "cobblestone", "oak_planks", "houseB", "north"),
        (48, 24, 8, 8, 11, "stone_bricks", "oak_planks", "houseE", "south"),
    ]

    def cone(x, z):
        r = ((x - 52) ** 2 + (z - 28) ** 2) ** 0.5
        return 4 + max(0, 7 - int(r / 1.5))

    def path_y(x):
        return min(11, 4 + max(0, (x - 28 + 2) // 3))

    path_cols = {(x, z) for x in range(2, 56) for z in (21, 22)}
    for x in range(0, 70):
        for z in range(0, 44):
            ys = cone(x, z)
            for (px, pz, sx, sz, pys, *_) in houses:
                if px - 1 <= x <= px + sx and pz - 1 <= z <= pz + sz:
                    ys = pys
            if (x, z) in path_cols:
                ys = path_y(x)
                S.set(x, ys, z, "dirt_path", "path")
            else:
                S.set(x, ys, z, "grass_block")
            S.set(x, ys - 1, z, "dirt")
            S.set(x, ys - 2, z, "dirt")
            S.set(x, ys - 3, z, "stone")
            S.set(x, ys - 4, z, "stone")
    for hx in houses:
        vhouse(S, *hx[:5], hx[5], hx[6], hx[7], door=hx[8])
    # door spurs: the cell RIGHT under a roof eave is left ungrouped (either a
    # doorstep of the house or path is defensible there), the rest are path
    S.set(10, 4, 23, "dirt_path", "path")
    S.set(10, 4, 24, "dirt_path")
    S.set(24, 4, 18, "dirt_path")
    for z in (19, 20):
        S.set(24, 4, z, "dirt_path", "path")
    S.set(52, 11, 23, "dirt_path")
    S.separate.append(("houseA", "path"))
    S.separate.append(("houseB", "path"))
    S.separate.append(("houseE", "path"))
    S.separate.append(("houseA", "houseB"))
    S.separate.append(("houseE", "houseA"))
    return S


def s12():
    """Mixed-material house (stone walls, plank floor, log corners, stair roof —
    no shared block type between its parts) sunk in a tight pit so the gate
    commits to drilling and shatters it into per-column fragments. The merge must
    reassemble ONE house even though the fragments share no material."""
    S = Scene("S12_mixed_material_fragmented_house")
    terrain(S, 0, 44, 0, 44, 4)
    for x in range(0, 44):
        for z in range(0, 44):
            if 14 <= x <= 26 and 18 <= z <= 29:
                continue
            for y in range(5, 10):
                S.set(x, y, z, "dirt")
            S.set(x, 10, z, "grass_block")
    vhouse(S, 16, 20, 9, 8, 4, "stone_bricks", "oak_planks", "house", door="south")
    for z in range(31, 44):
        for x in (19, 20, 21):
            S.set(x, 11, z, "dirt_path", "path")
    S.separate.append(("house", "path"))
    return S


def s13():
    """Two physically SEPARATE houses standing close together (3-block gap,
    1-block short of the overhangs touching), with NO path at all — isolates
    whether proximity alone (no bridging material) is enough to fuse them."""
    S = Scene("S13_close_neighbors_no_path")
    terrain(S, 0, 60, 0, 60, 4)
    vhouse(S, 10, 20, 7, 7, 4, "oak_planks", "oak_planks", "houseA", door="south")
    vhouse(S, 20, 20, 7, 7, 4, "cobblestone", "cobblestone", "houseB", door="south")
    S.separate.append(("houseA", "houseB"))
    return S


def s14():
    """Same two houses, plus a path that runs near both but never touches
    either wall or door (a real gap kept on both ends) — matches the
    screenshot, where the path renders as a visibly different color from
    both houses, meaning it is NOT the bridge between them."""
    S = Scene("S14_close_neighbors_detached_path")
    terrain(S, 0, 60, 0, 60, 4)
    vhouse(S, 10, 20, 7, 7, 4, "oak_planks", "oak_planks", "houseA", door="south")
    vhouse(S, 20, 20, 7, 7, 4, "cobblestone", "cobblestone", "houseB", door="south")
    # path stays 2 blocks clear of both doors/walls (z=17, doors face z=20)
    for x in range(9, 28):
        S.set(x, 5, 16, "dirt_path", "path")
    S.separate.append(("houseA", "houseB"))
    S.separate.append(("houseA", "path"))
    S.separate.append(("houseB", "path"))
    return S


def s15():
    """Parameterized gap sweep: same two houses as S13, gap shrunk to the
    minimum before overhangs actually touch (1-block real gap becomes 0).
    Informational only (no S.separate): once the overhangs physically touch
    they ARE one connected unnatural structure by ordinary BFS adjacency --
    correctly one building, not a bug to assert against."""
    S = Scene("S15_close_neighbors_1block_gap")
    terrain(S, 0, 60, 0, 60, 4)
    vhouse(S, 10, 20, 7, 7, 4, "oak_planks", "oak_planks", "houseA", door="south")
    vhouse(S, 18, 20, 7, 7, 4, "cobblestone", "cobblestone", "houseB", door="south")
    return S


def s16():
    """Two-story houses (more descent layers = more compounding opportunity
    for the open-gate 3x3 dilation) at the same 3-block gap as S13."""
    S = Scene("S16_tall_close_neighbors")
    terrain(S, 0, 60, 0, 60, 4)

    def tall_vhouse(x0, z0, sx, sz, ys, wall, floor, group, door):
        base, wtop = ys + 1, ys + 8  # two stories tall
        xm = x0 + sx // 2
        dz = z0
        door_cells = {(xm, base + 1, dz), (xm, base + 2, dz)}
        corners = {(x0, z0), (x0 + sx - 1, z0), (x0, z0 + sz - 1), (x0 + sx - 1, z0 + sz - 1)}
        for x in range(x0, x0 + sx):
            for z in range(z0, z0 + sz):
                edge = x in (x0, x0 + sx - 1) or z in (z0, z0 + sz - 1)
                if not edge:
                    S.set(x, base, z, floor, group)
                    S.set(x, base + 4, z, floor, group)
                    continue
                mat = "oak_log" if (x, z) in corners else wall
                for y in range(base, wtop + 1):
                    if (x, y, z) not in door_cells:
                        S.set(x, y, z, mat, group)
        for x in range(x0 - 1, x0 + sx + 1):
            for z in range(z0 - 1, z0 + sz + 1):
                S.set(x, wtop + 1, z, "oak_stairs", group)
        for x in range(x0 + 1, x0 + sx - 1):
            for z in range(z0 + 1, z0 + sz - 1):
                S.set(x, wtop + 2, z, "oak_stairs", group)
        S.set(xm, base + 1, dz, "oak_door", group)

    tall_vhouse(10, 20, 7, 7, 4, "oak_planks", "oak_planks", "houseA", door="south")
    tall_vhouse(20, 20, 7, 7, 4, "cobblestone", "cobblestone", "houseB", door="south")
    S.separate.append(("houseA", "houseB"))
    return S


def s17():
    """A path on gently BUMPY terrain (alternating +-1 Y every few tiles,
    not a monotonic slope) -- same-Y BFS can't bridge a path segment to its
    neighbor across a bump, so each little plateau seeds its OWN component;
    tests whether the overlap merge reliably reunites them into one path or
    leaves it fragmented into many separately-colored pieces (the 'path looks
    speckled/like grass' symptom)."""
    S = Scene("S17_bumpy_path_fragmentation")
    terrain(S, 0, 44, 0, 44, 4)

    def bump_y(x):
        return 4 + [0, 0, 1, 1, 0, 0, 1, 1, 1, 0][x % 10]

    for x in range(4, 40):
        y = bump_y(x)
        S.set(x, y, 20, "dirt_path", "path")
        S.set(x, y, 21, "dirt_path", "path")
    return S


def s19():
    """Same two houses as S13 (1-block real gap between overhangs, no
    connecting material), but the ground DIPS into a shallow depression right
    in that gap -- extending how many layers the open-gate descent keeps
    dilating before it hits a stop condition. Tests whether an uneven-terrain
    gap (vs. S13's flat one) gives the per-layer 3x3 dilation enough extra
    compounding room to actually bridge a 1-block real gap."""
    S = Scene("S19_close_neighbors_terrain_dip")
    for x in range(0, 60):
        for z in range(0, 60):
            ys = 4
            if 17 <= x <= 19:
                ys = 1  # a 3-block-deep dip spanning ONLY the gap between the
                        # houses (x=17..19 sits strictly between the wall
                        # footprints at x=10..16 and x=20..26, so neither
                        # house's own foundation is undercut)
            S.set(x, ys, z, "grass_block")
            S.set(x, ys - 1, z, "dirt")
            S.set(x, ys - 2, z, "dirt")
            S.set(x, ys - 3, z, "stone")
            S.set(x, ys - 4, z, "stone")
    vhouse(S, 10, 20, 7, 7, 4, "oak_planks", "oak_planks", "houseA", door="south")
    vhouse(S, 20, 20, 7, 7, 4, "cobblestone", "cobblestone", "houseB", door="south")
    S.separate.append(("houseA", "houseB"))
    return S


def s18():
    """A wall-mounted torch (facing=east, so its support is the wall to its
    WEST) sits beside a natural decoy block that is face-adjacent to the torch
    on the SOUTH side, not the west -- a real attachment. The old 'any of the
    6 neighbours is mounted' cast-out rule kept any adjacent natural block
    regardless of which side the torch actually attaches to; reading the
    facing state should now reject the south decoy (cast out, not part of the
    building) while a torch standing directly on a decoy (no facing -> default
    'below') still correctly keeps the block underneath it."""
    S = Scene("S18_facing_aware_attachment")
    terrain(S, 0, 44, 0, 44, 4)
    house(S, 16, 20, 9, 8, 4, "oak_planks", "oak_planks", "house", door="south")
    # wall torch on the east exterior face (wall at x=24), support is west
    S.set(25, 6, 22, "wall_torch", "house", props="facing=east")
    # decoy: south-adjacent to the torch, NOT the attachment side -- must be
    # rejected (cast out), so it must NOT be tagged with the "house" group
    S.set(25, 6, 23, "dirt")
    # standing torch on top of a lone decoy block near the wall -- default
    # attachment (below) must still keep the block directly underneath
    S.set(26, 5, 22, "dirt", "keptdecoy")
    S.set(26, 6, 22, "torch", "keptdecoy")
    return S


def s20():
    """Two houses with a clean 2-air-column gap on an airy ridge (void all
    around keeps the density gate open the whole way down). A descending
    diagonal 'bridge' sits in the gap: one unnatural block off house A's roof
    edge and one NATURAL dirt block a step below it. The open-gate 3x3 dilation
    walks the chain (BFS grabs the cobble, dilation absorbs the dirt, dilation
    off the dirt lands on house B's wall), fusing both houses into one raw
    structure. Cast-out then strips the natural dirt link -- so the merged
    building is two disconnected islands separated by pure air, exactly the
    real-world 'two houses, one color, nothing between them' render. The
    post-merge connectivity split must re-separate them."""
    S = Scene("S20_castout_bridge_islands")
    S.max_leaks = 1  # the unnatural bridge block itself stays with house A
    for x in range(6, 31):
        for z in range(18, 29):
            S.set(x, 8, z, "grass_block")
            S.set(x, 7, z, "dirt")
            S.set(x, 6, z, "dirt")
            S.set(x, 5, z, "stone")
            S.set(x, 4, z, "stone")
    house(S, 10, 20, 7, 7, 8, "oak_planks", "oak_planks", "houseA", door="south")
    house(S, 19, 20, 7, 7, 8, "cobblestone", "cobblestone", "houseB", door="south")
    S.set(17, 13, 23, "cobblestone")
    S.set(18, 12, 23, "dirt")
    S.separate.append(("houseA", "houseB"))
    return S


SCENARIOS = [s1, s2, s3, s4, s5, s6, s7, s8, s9, s10, s11, s12, s13, s14, s15, s16, s17, s18, s19, s20]


# ── world file IO ──────────────────────────────────────────────────────────────
def enc_coord(v):
    if v < 0:
        return (-v) | (1 << (COORD_BYTES * 8 - 1))
    return v


def dec_coord(raw):
    sign = 1 << (COORD_BYTES * 8 - 1)
    if raw & sign:
        return -(raw & ~sign)
    return raw


def write_world(S, workdir: Path):
    stem = workdir / S.name
    prop_ids = {}  # "key=val,..." string -> propID (0 reserved for none)
    with gzip.open(f"{stem}.world", "wb") as f:
        f.write(f"id/prop bytes: {ID_BYTES}\n".encode())
        f.write(f"x coord bytes: {COORD_BYTES}\n".encode())
        f.write(f"y coord bytes: {COORD_BYTES}\n".encode())
        f.write(f"z coord bytes: {COORD_BYTES}\n".encode())
        for (x, y, z), name in S.blocks.items():
            props = S.props.get((x, y, z))
            if props is None:
                propID = 0
            else:
                propID = prop_ids.setdefault(props, len(prop_ids) + 1)
            f.write(BLOCK_IDS[name].to_bytes(ID_BYTES, "little"))
            f.write(propID.to_bytes(ID_BYTES, "little"))
            f.write(enc_coord(x).to_bytes(COORD_BYTES, "little"))
            f.write(enc_coord(y).to_bytes(COORD_BYTES, "little"))
            f.write(enc_coord(z).to_bytes(COORD_BYTES, "little"))
    with open(f"{stem}.blockIds", "w") as f:
        for name, bid in BLOCK_IDS.items():
            f.write(f"{bid}={name}\n")
    with open(f"{stem}.blockProperties", "w") as f:
        for props, propID in prop_ids.items():
            f.write(f"{propID}={props}\n")
    return f"{stem}.world", f"{stem}.blockIds", f"{stem}.blockProperties"


def read_markers(world_path, ids_path):
    marker_id = None
    with open(ids_path) as f:
        for line in f:
            bid, _, name = line.strip().partition("=")
            if name == "building_marker":
                marker_id = int(bid)
    if marker_id is None:
        raise RuntimeError(f"no building_marker in {ids_path}")

    markers = {}
    with gzip.open(world_path, "rb") as f:
        header = {}
        for _ in range(4):
            line = b""
            while (c := f.read(1)) != b"\n":
                line += c
            key, _, val = line.decode().partition(":")
            header[key.strip()] = int(val)
        idb = header["id/prop bytes"]
        xb, yb, zb = header["x coord bytes"], header["y coord bytes"], header["z coord bytes"]
        rec = 2 * idb + xb + yb + zb
        while chunk := f.read(rec):
            if len(chunk) < rec:
                break
            t = int.from_bytes(chunk[0:idb], "little")
            p = int.from_bytes(chunk[idb:2 * idb], "little")
            o = 2 * idb
            x = dec_coord(int.from_bytes(chunk[o:o + xb], "little")); o += xb
            y = dec_coord(int.from_bytes(chunk[o:o + yb], "little")); o += yb
            z = dec_coord(int.from_bytes(chunk[o:o + zb], "little"))
            if t == marker_id:
                markers[(x, y, z)] = p
    return markers


# ── evaluation ─────────────────────────────────────────────────────────────────
def ascii_map(S, markers):
    xs = sorted({c[0] for c in S.blocks})
    zs = sorted({c[2] for c in S.blocks})
    ys = sorted({c[1] for c in S.blocks})
    letters = {}
    for p in sorted(set(markers.values())):
        letters[p] = chr(ord("A") + len(letters) % 26)

    unnat = {c for c, name in S.blocks.items() if name not in NATURAL}
    rows = []
    for z in range(zs[-1], zs[0] - 1, -1):
        row = []
        for x in range(xs[0], xs[-1] + 1):
            cell = "."
            for y in range(ys[-1], ys[0] - 1, -1):
                if (x, y, z) in markers:
                    cell = letters[markers[(x, y, z)]]
                    break
                if (x, y, z) in unnat:
                    cell = "!"  # unnatural block that was NOT marked
                    break
            row.append(cell)
        rows.append("".join(row))
    return rows, letters


def evaluate(S, markers):
    ok = True
    lines = []
    props_by_group = {}
    for g in sorted(S.groups):
        coords = S.groups[g]
        props = {}
        unmarked = 0
        for c in coords:
            p = markers.get(c)
            if p is None:
                unmarked += 1
            else:
                props[p] = props.get(p, 0) + 1
        props_by_group[g] = set(props)
        cov = 100.0 * (len(coords) - unmarked) / len(coords)
        line = f"  group {g:8s}: {len(coords)} blocks, coverage {cov:5.1f}%, components {sorted(props)}"
        if unmarked:
            ok = False
            line += f"  [FAIL: {unmarked} unmarked]"
        if len(props) > 1:
            ok = False
            line += "  [FAIL: split across components]"
        lines.append(line)

    for a, b in S.separate:
        shared = props_by_group[a] & props_by_group[b]
        if shared:
            ok = False
            lines.append(f"  SEPARATION {a} vs {b}: SHARED components {sorted(shared)}  [FAIL]")
        else:
            lines.append(f"  separation {a} vs {b}: ok")

    grouped = set().union(*S.groups.values()) if S.groups else set()
    leaks = {c: p for c, p in markers.items() if c not in grouped}
    leakline = f"  absorbed non-group blocks marked as building: {len(leaks)}"
    if len(leaks) > S.max_leaks:
        ok = False
        leakline += f"  [FAIL: > {S.max_leaks} tolerated]"
    lines.append(leakline)
    return ok, lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", required=True)
    ap.add_argument("--workdir", default=str(Path(__file__).parent / "out"))
    ap.add_argument("--only", default=None)
    ap.add_argument("--map", action="store_true", help="always print ascii maps")
    args = ap.parse_args()

    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    exe = str(Path(args.exe).resolve())

    all_ok = True
    for make in SCENARIOS:
        S = make()
        if args.only and args.only.lower() not in S.name.lower():
            continue
        world, ids, props = write_world(S, workdir)
        r = subprocess.run([exe], input=f"{world}\n{ids}\n{props}\noverworld\n",
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(f"== {S.name}: exe FAILED (exit {r.returncode})\n{r.stdout}\n{r.stderr}")
            all_ok = False
            continue

        stem = world[:-6]  # strip .world
        markers = read_markers(f"{stem}_buildings.world", f"{stem}_buildings.blockIds")
        ok, lines = evaluate(S, markers)
        all_ok &= ok
        print(f"== {S.name}: {'PASS' if ok else 'FAIL'}")
        for ln in lines:
            print(ln)
        if not ok or args.map:
            rows, letters = ascii_map(S, markers)
            print("  top-down map ('.'=unmarked terrain, '!'=unmarked build block):")
            for row in rows:
                print("    " + row)
        if not ok:
            print("  --- exe debug output ---")
            for ln in r.stdout.splitlines():
                print("    " + ln)
        print()

    print("OVERALL:", "PASS" if all_ok else "FAIL")
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
