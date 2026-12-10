"""Material-swap augmentation: re-skin a build by swapping block materials for equivalent ones.

Rules
- Each training use of a build draws ONE fresh random re-skin; combinations are never enumerated or stored.
- Every material in a build is swapped independently (oak and spruce each get their own target), and
  never merged: two different materials always map to two different targets (the swap is one-to-one).
- A material is swapped as a unit across all its shapes (oak_planks, oak_stairs, oak_door -> all spruce),
  and only to a target that exists in every shape the build uses.
- Each family present in a build is re-skinned with probability SWAP_PROBABILITY.

Families (all names are checked against vanilla_blocks.txt, the block list of the 26.3 jar):
  masonry   every material with a *_stairs block (stone, bricks, deepslate, sandstone, quartz, ...),
            with its full block, stairs, slab, wall and fence
  wood      oak, spruce, ..., bamboo, crimson, warped: planks, stairs, slabs, fences, doors, logs, signs, ...
  ground    dirt, grass, sand, red sand, gravel, clay, snow, mud, moss (loose/falling ground blocks)
  leaves, glass, wool, concrete, terracotta, glazed terracotta, beds, banners, candles, shulker boxes,
  light blocks, torches, lanterns, small flowers, tall flowers, mineral blocks, copper ageing

Usage:
    from augment_materials import random_material_swap
    mapping = random_material_swap(block_names, random.Random(seed))   # {old_name: new_name}
Run directly to list every family with its members.
"""
import random
from pathlib import Path

SWAP_PROBABILITY = 0.5
VANILLA = set((Path(__file__).with_name("vanilla_blocks.txt")).read_text().split())

WOODS = sorted(b[:-len("_planks")] for b in VANILLA if b.endswith("_planks"))  # 26.3 adds poplar
LEAVES = sorted(b for b in VANILLA if b.endswith("_leaves"))
COLOURS = ["white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray", "cyan",
           "purple", "blue", "brown", "green", "red", "black"]
GROUND = ["dirt", "grass_block", "coarse_dirt", "podzol", "mycelium", "rooted_dirt", "mud", "packed_mud", "moss_block",
          "pale_moss_block", "sand", "red_sand", "gravel", "clay", "snow_block"]
LIGHT_BLOCKS = ["glowstone", "sea_lantern", "shroomlight", "ochre_froglight", "verdant_froglight",
                "pearlescent_froglight", "redstone_lamp"]
SMALL_FLOWERS = ["dandelion", "poppy", "blue_orchid", "allium", "azure_bluet", "red_tulip", "orange_tulip",
                 "white_tulip", "pink_tulip", "oxeye_daisy", "cornflower", "lily_of_the_valley", "torchflower",
                 "closed_eyeblossom", "open_eyeblossom"]
TALL_FLOWERS = ["sunflower", "lilac", "rose_bush", "peony"]
MINERAL_BLOCKS = ["iron_block", "gold_block", "diamond_block", "emerald_block", "lapis_block", "netherite_block",
                  "coal_block", "redstone_block", "raw_iron_block", "raw_gold_block", "raw_copper_block"]
COPPER_AGES = ["", "exposed_", "weathered_", "oxidized_"]


def _family(members):
    """members: {member: {shape: block_name}} -> same, keeping only blocks that exist in the game."""
    out = {}
    for m, shapes in members.items():
        real = {s: b for s, b in shapes.items() if b in VANILLA}
        if real:
            out[m] = real
    return out


def _first(*names):
    return next((n for n in names if n in VANILLA), names[0])


def _masonry():
    # stairs that belong to other families: wood, copper, and 26.x's dyed wool/concrete stairs
    not_masonry = (set(WOODS) | {"bamboo_mosaic"} | {f"{a}cut_copper" for a in COPPER_AGES}
                   | {f"waxed_{a}cut_copper" for a in COPPER_AGES}
                   | {f"{c}_{k}" for c in COLOURS for k in ("wool", "concrete", "terracotta")})
    stems = sorted(b[:-len("_stairs")] for b in VANILLA if b.endswith("_stairs"))
    members = {}
    for s in stems:
        if s in not_masonry:
            continue
        members[s] = {"full": _first(f"{s}s", s, f"{s}_block"), "stairs": f"{s}_stairs", "slab": f"{s}_slab",
                      "wall": f"{s}_wall", "fence": f"{s}_fence"}
    return _family(members)


def _wood():
    members = {}
    for w in WOODS:
        members[w] = {
            "planks": f"{w}_planks", "stairs": f"{w}_stairs", "slab": f"{w}_slab", "fence": f"{w}_fence",
            "fence_gate": f"{w}_fence_gate", "door": f"{w}_door", "trapdoor": f"{w}_trapdoor",
            "button": f"{w}_button", "pressure_plate": f"{w}_pressure_plate", "shelf": f"{w}_shelf",
            "sign": f"{w}_sign",
            "wall_sign": f"{w}_wall_sign", "hanging_sign": f"{w}_hanging_sign",
            "wall_hanging_sign": f"{w}_wall_hanging_sign",
            "log": _first(f"{w}_log", f"{w}_stem", f"{w}_block"),
            "wood": _first(f"{w}_wood", f"{w}_hyphae"),
            "stripped_log": _first(f"stripped_{w}_log", f"stripped_{w}_stem", f"stripped_{w}_block"),
            "stripped_wood": _first(f"stripped_{w}_wood", f"stripped_{w}_hyphae"),
        }
    return _family(members)


def _coloured(shape_patterns, plain=None):
    """shape_patterns: {shape: '{c}_suffix'}; plain: {shape: uncoloured block name} added as one more member."""
    members = {c: {s: p.format(c=c) for s, p in shape_patterns.items()} for c in COLOURS}
    if plain:
        members["plain"] = plain
    return _family(members)


def _copper():
    members = {}
    for age in COPPER_AGES:
        shapes = {"block": "copper_block" if not age else f"{age}copper"}
        for s in ["cut_copper", "cut_copper_stairs", "cut_copper_slab", "chiseled_copper", "copper_grate",
                  "copper_door", "copper_trapdoor", "copper_bulb", "copper_lantern", "copper_chain", "copper_bars"]:
            shapes[s] = f"{age}{s}"
        shapes.update({f"waxed_{k}": f"waxed_{v}" for k, v in list(shapes.items())})
        members[age or "fresh"] = shapes
    return _family(members)


def _singles(names):
    return _family({n: {"block": n} for n in names})


FAMILIES = {
    "masonry": _masonry(),
    "wood": _wood(),
    "ground": _singles(GROUND),
    "leaves": _family({leaf[:-len("_leaves")]: {"leaves": leaf} for leaf in LEAVES}),
    "glass": _coloured({"block": "{c}_stained_glass", "pane": "{c}_stained_glass_pane"},
                       {"block": "glass", "pane": "glass_pane"}),
    "wool": _coloured({"block": "{c}_wool", "carpet": "{c}_carpet", "stairs": "{c}_wool_stairs",
                       "slab": "{c}_wool_slab"}),
    "concrete": _coloured({"block": "{c}_concrete", "powder": "{c}_concrete_powder",
                           "stairs": "{c}_concrete_stairs", "slab": "{c}_concrete_slab"}),
    "terracotta": _coloured({"block": "{c}_terracotta"}, {"block": "terracotta"}),
    "glazed_terracotta": _coloured({"block": "{c}_glazed_terracotta"}),
    "bed": _coloured({"block": "{c}_bed"}),
    "banner": _coloured({"block": "{c}_banner", "wall": "{c}_wall_banner"}),
    "candle": _coloured({"block": "{c}_candle"}, {"block": "candle"}),
    "shulker_box": _coloured({"block": "{c}_shulker_box"}, {"block": "shulker_box"}),
    "light_blocks": _singles(LIGHT_BLOCKS),
    "torches": _family({p or "plain": {"torch": f"{p}torch", "wall": f"{p}wall_torch"}
                        for p in ["", "soul_", "copper_"]}),
    "lanterns": _family({p or "plain": {"lantern": f"{p}lantern"} for p in ["", "soul_"]}),
    "small_flowers": _family({f: {"flower": f, "potted": f"potted_{f}"} for f in SMALL_FLOWERS}),
    "tall_flowers": _singles(TALL_FLOWERS),
    "minerals": _singles(MINERAL_BLOCKS),
    "copper": _copper(),
}

# block name -> (family, member, shape); a block belongs to the first family that claims it
INDEX = {}
for _fam, _members in FAMILIES.items():
    for _m, _shapes in _members.items():
        for _s, _b in _shapes.items():
            INDEX.setdefault(_b, (_fam, _m, _s))


def _assign(used, members, rng):
    """One-to-one map of each used member to a member that has every shape it needs (None if impossible)."""
    for _ in range(20):
        taken, out = set(), {}
        for m in rng.sample(sorted(used), len(used)):
            options = [t for t in members if t not in taken and used[m] <= members[t].keys()]
            if not options:
                break
            others = [t for t in options if t != m]
            out[m] = rng.choice(others) if others else m
            taken.add(out[m])
        else:
            return out
    return None


def random_material_swap(block_names, rng=random):
    """Return {old_name: new_name} for one random re-skin of a build (bare block names, no namespace)."""
    used = {}  # family -> member -> set of shapes present
    for n in set(block_names):
        if n in INDEX:
            fam, m, s = INDEX[n]
            used.setdefault(fam, {}).setdefault(m, set()).add(s)
    mapping = {}
    for fam, members_used in used.items():
        if rng.random() >= SWAP_PROBABILITY:
            continue
        members = FAMILIES[fam]
        assignment = _assign(members_used, members, rng)
        if not assignment:
            continue
        for m, t in assignment.items():
            for s in members_used[m]:
                if members[m][s] != members[t][s]:
                    mapping[members[m][s]] = members[t][s]
    return mapping


if __name__ == "__main__":
    for fam, members in FAMILIES.items():
        print(f"{fam} ({len(members)} members): {', '.join(sorted(members))}")
    example = ["oak_planks", "oak_stairs", "stripped_oak_log", "spruce_planks", "oak_leaves", "glass_pane",
               "white_stained_glass", "red_wool", "stone_bricks", "stone_brick_stairs", "cobblestone_wall",
               "dirt", "sand", "lantern", "poppy", "exposed_cut_copper"]
    print("\nexample build:", example)
    for seed in (1, 2):
        print(f"re-skin {seed}:", random_material_swap(example, random.Random(seed)))
