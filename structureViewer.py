# Reads a "<base>_trees_buildings.world" file, groups every building_marker
# block by its component (stored in the marker's prop field), recovers each
# block's REAL type + orientation by cross-referencing the pre-buildingCatcher
# "<base>_trees.world" at the same coordinate (buildingCatcher overwrites every
# building block's type/prop, so the original identity only survives there),
# and emits a single self-contained HTML file with a Three.js viewer that lets
# you step through the structures one at a time.

import os
import sys
import gzip
import json
import base64
import struct
import zipfile
import webbrowser

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_PATH = os.path.join(SCRIPT_DIR, "structureViewer_template.html")


# ── real Minecraft block textures, pulled straight from the user's own local
# client jar (no network access, nothing redistributed — this machine's copy
# of assets it's already licensed to use, read once per run) ────────────────

_texture_names = None   # set of valid "assets/minecraft/textures/block/<stem>.png" stems
_texture_zip = None
_texture_cache = {}


def _find_minecraft_jar():
    versions_root = os.path.join(os.environ.get("APPDATA", ""), ".minecraft", "versions")
    if not os.path.isdir(versions_root):
        return None
    best_path, best_mtime = None, -1
    for entry in os.listdir(versions_root):
        jar = os.path.join(versions_root, entry, entry + ".jar")
        if os.path.isfile(jar):
            mtime = os.path.getmtime(jar)
            if mtime > best_mtime:
                best_path, best_mtime = jar, mtime
    return best_path


def _load_jar():
    global _texture_zip, _texture_names
    if _texture_names is not None:
        return
    _texture_names = set()
    jar_path = _find_minecraft_jar()
    if not jar_path:
        return
    try:
        z = zipfile.ZipFile(jar_path)
    except OSError:
        return
    prefix = "assets/minecraft/textures/block/"
    for n in z.namelist():
        if n.startswith(prefix) and n.endswith(".png"):
            _texture_names.add(n[len(prefix):-len(".png")])
    _texture_zip = z


def _is_square_png(data):
    # a .png.mcmeta companion file doesn't reliably mean "animated" (e.g.
    # glass.png ships one just for a mipmap hint) — the real tell is whether
    # the image is a tall multi-frame strip (height a multiple of width,
    # animation frames stacked vertically) instead of a plain square tile.
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    width, height = struct.unpack(">II", data[16:24])
    return width == height


def _texture_b64(stem):
    """Base64 PNG bytes for a real block texture stem, or None if missing/animated."""
    _load_jar()
    if not stem or stem not in _texture_names:
        return None
    if stem in _texture_cache:
        return _texture_cache[stem]
    data = _texture_zip.read(f"assets/minecraft/textures/block/{stem}.png")
    b64 = base64.b64encode(data).decode("ascii") if _is_square_png(data) else None
    _texture_cache[stem] = b64
    return b64


# suffixes checked longest/most-specific first so e.g. "_wall_sign" is stripped
# before the plainer "_sign" it also ends with.
_SHAPE_SUFFIXES = [
    "_wall_sign", "_wall_torch", "_wall_banner", "_fence_gate",
    "_pressure_plate", "_stairs", "_slab", "_trapdoor", "_button",
    "_carpet", "_sign", "_torch", "_banner", "_fence", "_wall", "_pane", "_door",
]


def _wood_species(name):
    for variety in WOOD_COLORS:
        if name.startswith(variety):
            return variety
    return None


def _candidate_stems(name):
    """Texture stems to try, verified against the real jar file list rather
    than assumed — vanilla naming isn't a clean 'strip the suffix' scheme
    (e.g. oak_fence has no texture of its own; it reuses oak_planks)."""
    cands = [name]
    if name.startswith("waxed_"):
        cands.append(name[len("waxed_"):])

    stripped, suffix = name, None
    for suf in _SHAPE_SUFFIXES:
        if name.endswith(suf):
            stripped, suffix = name[: -len(suf)], suf
            break

    if suffix:
        cands.append(stripped)
        cands.append(stripped + "s")          # stone_brick -> stone_bricks
        if stripped.endswith("s"):
            cands.append(stripped[:-1])
        if suffix == "_carpet":
            cands.append(stripped + "_wool")  # carpets reuse the wool texture
        species = _wood_species(stripped)
        if species:
            cands.append(species + "_planks")

    return cands


def resolve_texture_stem(name):
    for cand in _candidate_stems(name):
        if _texture_b64(cand) is not None:
            return cand
    return None


_TWO_TALL_PLANTS = (
    "tall_grass", "large_fern", "sunflower", "lilac", "rose_bush", "peony",
    "pitcher_plant",
)


def block_face_stems(name, kv):
    """(side, top, bottom) texture stems for a block, or (None, None, None)
    if no real texture could be resolved (caller falls back to a flat/
    procedural material)."""
    if name == "grass_block":
        return "grass_block_side", "grass_block_top", "dirt"
    if name == "mycelium":
        return "mycelium_side", "mycelium_top", "dirt"
    if name == "podzol":
        return "podzol_side", "podzol_top", "dirt"
    if name in ("dirt_path", "grass_path"):
        return "dirt_path_side", "dirt_path_top", "dirt"
    if name == "redstone_wire":
        return "redstone_dust_dot", "redstone_dust_dot", "redstone_dust_dot"
    if "torch" in name:
        # torch textures are a transparent-background sprite (the flame/stick
        # drawn in a narrow strip, rest fully transparent) — mapped across all
        # 6 faces of a box the alphaTest cutout leaves almost nothing visible.
        # Fall back to the procedural stick color (see base_color) instead.
        return None, None, None
    if name == "heavy_weighted_pressure_plate":
        return "iron_block", "iron_block", "iron_block"
    if name == "light_weighted_pressure_plate":
        return "gold_block", "gold_block", "gold_block"
    if name.startswith("potted_") or name == "flower_pot":
        return "flower_pot", "flower_pot", "flower_pot"
    if name in ("quartz_slab", "quartz_stairs", "quartz_wall") or name == "quartz_block":
        return "quartz_block_side", "quartz_block_top", "quartz_block_top"

    if name in _TWO_TALL_PLANTS:
        half_stem = f"{name}_{'top' if kv.get('half') == 'upper' else 'bottom'}"
        if _texture_b64(half_stem) is not None:
            return half_stem, half_stem, half_stem

    if ends_any(name, ("_door",)):
        # doors are two stacked block-halves with their own dedicated texture
        # (never reused from planks) — pick the half this specific block is.
        half_stem = f"{name}_{'top' if kv.get('half') == 'upper' else 'bottom'}"
        if _texture_b64(half_stem) is not None:
            return half_stem, half_stem, half_stem

    if ends_any(name, ("_sign",)):
        # sign textures are a packed post+board atlas sheet with custom UV
        # slices (see the sign models), not a simple per-face tile — mapped
        # straight onto a plain box it shows a garbled crop. Use the plain
        # plank texture instead, same as fences reusing plank textures.
        species = _wood_species(name)
        plank_stem = f"{species}_planks" if species else None
        if plank_stem and _texture_b64(plank_stem) is not None:
            return plank_stem, plank_stem, plank_stem

    stem = resolve_texture_stem(name)
    if stem is None:
        return None, None, None
    top_stem = stem
    if "axis" in kv:
        # only true rotatable pillars (logs, hay bales, quartz/purpur pillars,
        # basalt, deepslate, ...) actually have an axis property — a "_top"
        # file existing for some OTHER reason (anvil_top, furnace_top,
        # crafting_table_top: different textures for unrelated non-cube
        # shapes) must not get smeared across a plain cube's end faces.
        candidate = f"{stem}_top"
        if _texture_b64(candidate) is not None:
            top_stem = candidate
    return stem, top_stem, top_stem


_MUSHROOM_CAP_STEMS = {
    "brown_mushroom_block": "brown_mushroom_block",
    "red_mushroom_block": "red_mushroom_block",
    "mushroom_stem": "mushroom_stem",
}


def mushroom_face_stems(name, kv):
    """Mushroom cap/stem blocks are a multipart of 6 independent faces, each
    either the cap/stem texture (that side's bool prop true) or the shared
    gray pore texture (false) — real per-face data, not a uniform cube."""
    cap = _MUSHROOM_CAP_STEMS.get(name)
    if cap is None:
        return None
    inside = "mushroom_block_inside"
    # a naturally generated mushroom block defaults every face to the cap
    # texture; faces only turn false where it touches another mushroom part.
    # short keys (n/s/e/w/u/d) match the JS side's BoxGeometry face lookup.
    return {
        short: (cap if kv.get(long, "true") == "true" else inside)
        for long, short in (
            ("north", "n"), ("south", "s"), ("east", "e"),
            ("west", "w"), ("up", "u"), ("down", "d"),
        )
    }


_POTTED_TEXTURE_OVERRIDES = {
    "bamboo": "bamboo_stalk",
    "cactus": "cactus_side",
    "azalea_bush": "azalea_leaves",
    "flowering_azalea_bush": "flowering_azalea_leaves",
}


def potted_plant_stem(name):
    """Real texture stem for the plant inside a flower pot (the pot itself
    always uses the flower_pot texture — see block_face_stems)."""
    if not name.startswith("potted_"):
        return None
    inner = name[len("potted_"):]
    override = _POTTED_TEXTURE_OVERRIDES.get(inner)
    if override and _texture_b64(override) is not None:
        return override
    return resolve_texture_stem(inner)


# ── binary world reading (same scheme as renderer.py / the C++ tools) ────────

def decode_coord(raw, nbytes):
    sign_bit = 1 << (nbytes * 8 - 1)
    return -(raw & ~sign_bit) if (raw & sign_bit) else raw


def read_world(path, custom):
    with gzip.open(path, "rb") as f:
        grab = lambda: int(f.readline().decode("ascii").split(":")[1].strip())
        ns_bytes = grab() if custom else 0
        id_bytes = grab()
        x_bytes = grab()
        y_bytes = grab()
        z_bytes = grab()
        block_size = ns_bytes + 2 * id_bytes + x_bytes + y_bytes + z_bytes
        ids_off = ns_bytes
        coords_off = ns_bytes + 2 * id_bytes

        blocks = {}  # (x,y,z) -> (type, prop)
        chunk = block_size * 4096
        while True:
            data = f.read(chunk)
            if not data:
                break
            for bi in range(0, len(data) - block_size + 1, block_size):
                btype = int.from_bytes(data[bi + ids_off: bi + ids_off + id_bytes], "little")
                bprop = int.from_bytes(data[bi + ids_off + id_bytes: bi + ids_off + 2 * id_bytes], "little")
                off = bi + coords_off
                x = decode_coord(int.from_bytes(data[off:off + x_bytes], "little"), x_bytes); off += x_bytes
                y = decode_coord(int.from_bytes(data[off:off + y_bytes], "little"), y_bytes); off += y_bytes
                z = decode_coord(int.from_bytes(data[off:off + z_bytes], "little"), z_bytes)
                blocks[(x, y, z)] = (btype, bprop)
    return blocks


def read_block_ids(path):
    id_to_name = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            pos = line.find("=")
            if pos == -1:
                continue
            id_to_name[int(line[:pos])] = line[pos + 1:]
    return id_to_name


def read_block_properties(path):
    """propID -> dict of key/val pairs, e.g. {'facing':'north','half':'bottom'}."""
    prop_to_kv = {}
    if not os.path.isfile(path):
        return prop_to_kv
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            pos = line.find("=")
            if pos == -1:
                continue
            prop_id = int(line[:pos])
            rest = line[pos + 1:]
            kv = {}
            if rest != "None":
                for pair in rest.split(","):
                    if "=" in pair:
                        k, v = pair.split("=", 1)
                        kv[k] = v
            prop_to_kv[prop_id] = kv
    return prop_to_kv


def is_custom_world(path):
    with gzip.open(path, "rb") as f:
        first = f.readline().decode("ascii", "replace")
    return "namespace" in first


# ── shape classification ──────────────────────────────────────────────────
# Maps a block name to a shapeId the JS geometry generator understands.
# Falls back to a plain cube for anything unrecognised.

def ends_any(name, suffixes):
    return any(name.endswith(s) for s in suffixes)


def classify_shape(name):
    if name in ("building_marker", "tree_marker", "foliage_marker"):
        return "cube"

    if ends_any(name, ("_slab",)):
        return "slab"
    if ends_any(name, ("_stairs",)):
        return "stair"
    if ends_any(name, ("_fence",)) and not ends_any(name, ("_fence_gate",)):
        return "fence"
    if ends_any(name, ("_fence_gate",)):
        return "fence_gate"
    if ends_any(name, ("_wall",)) and "torch" not in name:
        return "wall"
    if name in ("glass_pane",) or ends_any(name, ("_glass_pane",)):
        return "pane"
    if name == "iron_bars":
        return "pane"
    if ends_any(name, ("_door",)):
        return "door"
    if ends_any(name, ("_trapdoor",)):
        return "trapdoor"
    # the plain (non-redstone/soul) torch variants have no variety prefix, so
    # they need an exact match — "wall_torch"/"torch" don't end in "_wall_torch"/
    # "_torch" (no leading underscore), and fell through to the "cube" default,
    # rendering as a full solid block with the torch texture stretched over it.
    if name in ("wall_torch",) or ends_any(name, ("_wall_torch",)):
        return "wall_torch"
    if name in ("torch",) or ends_any(name, ("_torch",)):
        return "torch"
    if name in ("brown_mushroom_block", "red_mushroom_block", "mushroom_stem"):
        return "mushroom_block"
    if ends_any(name, ("_carpet",)):
        return "carpet"
    if ends_any(name, ("_pressure_plate",)):
        return "pressure_plate"
    if ends_any(name, ("_button",)):
        return "button"
    if name == "ladder":
        return "ladder"
    if ends_any(name, ("_bed",)):
        return "bed"
    if ends_any(name, ("_wall_sign",)):
        return "wall_sign"
    if ends_any(name, ("_sign",)):
        return "sign"
    if name in ("rail", "powered_rail", "detector_rail", "activator_rail"):
        return "rail"
    if name in ("snow", "lily_pad") or name.startswith("snow") and name != "snow_block":
        return "layer"
    if name == "cactus":
        return "inset_cube"
    if name in ("chain",):
        return "chain"
    if name in ("cobweb",):
        return "cross"
    if name == "lever":
        return "lever"
    if name == "redstone_wire":
        return "redstone"
    if name in ("lantern", "soul_lantern"):
        return "lantern"
    if name == "candle" or ends_any(name, ("_candle",)):
        return "candle"
    if name == "flower_pot" or name.startswith("potted_"):
        return "flower_pot"
    if (
        ends_any(name, ("_sapling",))  # leaves are real full-cube blocks, NOT billboards
        or name
        in (
            "short_grass", "grass", "tall_grass", "fern", "large_fern", "dead_bush",
            "dandelion", "poppy", "blue_orchid", "allium", "azure_bluet", "red_tulip",
            "orange_tulip", "white_tulip", "pink_tulip", "oxeye_daisy", "cornflower",
            "lily_of_the_valley", "wither_rose", "torchflower", "sunflower", "lilac",
            "rose_bush", "peony", "pitcher_plant", "sweet_berry_bush", "nether_wart",
            "crimson_roots", "warped_roots", "nether_sprouts", "twisting_vines",
            "twisting_vines_plant", "weeping_vines", "weeping_vines_plant",
            "cave_vines", "cave_vines_plant", "vine", "glow_lichen", "hanging_roots",
            "spore_blossom", "big_dripleaf", "small_dripleaf", "pink_petals",
            "kelp", "kelp_plant", "seagrass", "tall_seagrass", "wheat", "carrots",
            "potatoes", "beetroots", "bamboo", "sugar_cane", "azalea",
            "flowering_azalea", "bush", "firefly_bush", "leaf_litter",
            "red_mushroom", "brown_mushroom",
        )
    ):
        return "cross"
    return "cube"


# ── color palette ─────────────────────────────────────────────────────────
# Single flat RGB color per block "family". Returns (color, topColor|None) —
# topColor is set only for blocks whose top face is a different color in real
# Minecraft (grass_block, mycelium, podzol) so the cube still reads correctly
# even though everything is flat-shaded.

DYE_COLORS = {
    "white": "#e9ecec", "orange": "#f07613", "magenta": "#bf4ba7", "light_blue": "#3cabd6",
    "yellow": "#f6c01b", "lime": "#70b819", "pink": "#ed8dac", "gray": "#3e4447",
    "light_gray": "#8e8e86", "cyan": "#158992", "purple": "#792aac", "blue": "#35399c",
    "brown": "#664c33", "green": "#546c1d", "red": "#a02722", "black": "#191616",
}

WOOD_COLORS = {
    "oak": "#9c7a4a", "spruce": "#5b3a23", "birch": "#d8c98f", "jungle": "#9c6b4a",
    "acacia": "#bb5b32", "dark_oak": "#412c1d", "mangrove": "#6f3326", "cherry": "#e3b7c0",
    "pale_oak": "#cfc6a8", "bamboo": "#b9b94a", "crimson": "#7c324a", "warped": "#287f78",
}

STONE_COLORS = {
    "stone": "#8c8c8c", "cobblestone": "#7a7a7a", "mossy_cobblestone": "#74815f",
    "stone_bricks": "#888888", "mossy_stone_bricks": "#7e8a6e", "cracked_stone_bricks": "#7f7f7f",
    "granite": "#946a5a", "diorite": "#bdbdbd", "andesite": "#888a8c",
    "deepslate": "#454649", "deepslate_bricks": "#3f4043", "tuff": "#6b6c5f",
    "calcite": "#dde0d8", "blackstone": "#2b2429", "basalt": "#54514f",
    "smooth_basalt": "#535355", "bricks": "#9a5236", "obsidian": "#15101c",
    "crying_obsidian": "#2a0e3c", "bedrock": "#5a5a5a", "gravel": "#8b8378",
    "quartz_block": "#ece6da", "purpur_block": "#a276a8", "end_stone": "#dcdca7",
    "netherrack": "#6b3a3a", "nether_bricks": "#2c1818", "soul_sand": "#52402f",
    "soul_soil": "#4a382a", "crimson_nylium": "#7a1f1f", "warped_nylium": "#147c6f",
    "prismarine": "#5fa399", "prismarine_bricks": "#63ada0", "dark_prismarine": "#345e4e",
}

ORE_TINTS = {
    "coal_ore": "#363636", "iron_ore": "#af9a86", "copper_ore": "#9a5a3c",
    "gold_ore": "#dec33d", "redstone_ore": "#8c2020", "lapis_ore": "#2742a8",
    "diamond_ore": "#79e6e0", "emerald_ore": "#1fae5c",
    "deepslate_coal_ore": "#39393b", "deepslate_iron_ore": "#9a8978",
    "deepslate_copper_ore": "#8a5640", "deepslate_gold_ore": "#c2ab40",
    "deepslate_redstone_ore": "#7e2626", "deepslate_lapis_ore": "#33458e",
    "deepslate_diamond_ore": "#6bbdb8", "deepslate_emerald_ore": "#2c8f57",
    "nether_gold_ore": "#c98a3e", "nether_quartz_ore": "#a6776a",
    "ancient_debris": "#5a4438", "raw_iron_block": "#c2a384", "raw_copper_block": "#a8643f",
    "raw_gold_block": "#dcb73a",
}

LIQUID_COLORS = {"water": "#2a5fb0", "lava": "#d8540f"}
ICE_COLORS = {"ice": "#7fb6e8", "packed_ice": "#9bc8ee", "blue_ice": "#74c3e6", "frosted_ice": "#a9d4ee"}


def hex_for_wood(name):
    for variety, color in WOOD_COLORS.items():
        if name.startswith(variety):
            return color
    return None


def hex_for_dye(name):
    for dye, color in DYE_COLORS.items():
        if name.startswith(dye + "_") or name == dye:
            return color
    return None


def base_color(name):
    """Returns (color_hex, top_color_hex_or_None)."""

    if name in ("tree_marker",):
        return "#7f00cc", None
    if name in ("foliage_marker",):
        return "#ff0000", None
    if name == "building_marker":
        return "#3399ff", None

    if name == "grass_block":
        return "#7a6243", "#5d8a3c"
    if name == "mycelium":
        return "#6b5b6e", "#8a7a8e"
    if name == "podzol":
        return "#5a4226", "#5d4a2e"
    if name in ("dirt_path", "grass_path"):
        return "#9c8158", "#c8a95c"

    if "torch" in name:
        return ("#4a3c2c" if name.startswith("soul_") else "#6b4423"), None
    if name == "lever":
        return "#8a8a8a", None
    if name == "redstone_wire":
        return "#a01414", None
    if name in ("lantern", "soul_lantern"):
        return ("#2a6b66" if name == "soul_lantern" else "#3a3a3a"), None
    if name == "candle":
        return "#d9cfa0", None
    if name == "flower_pot" or name.startswith("potted_"):
        return "#8a4a34", None

    # dyed categories
    if (
        ends_any(name, ("_wool", "_carpet", "_concrete", "_concrete_powder",
                         "_stained_glass", "_stained_glass_pane", "_terracotta",
                         "_glazed_terracotta", "_candle", "_bed", "_banner",
                         "_shulker_box"))
    ):
        c = hex_for_dye(name)
        if c:
            return c, None

    if name == "terracotta":
        return "#985f49", None

    wood = hex_for_wood(name)
    if wood:
        return wood, None

    if name in STONE_COLORS:
        return STONE_COLORS[name], None
    # stairs/slabs/walls/fences of a stone family inherit that family's color
    for stem, color in STONE_COLORS.items():
        if name.startswith(stem):
            return color, None

    if name in ORE_TINTS:
        return ORE_TINTS[name], None

    if name in LIQUID_COLORS:
        return LIQUID_COLORS[name], None
    if name in ICE_COLORS:
        return ICE_COLORS[name], None

    if ends_any(name, ("_leaves",)):
        if name.startswith("azalea") or name.startswith("flowering_azalea"):
            return "#4f7a2c", None
        return "#3f7d33", None
    if name in ("short_grass", "grass", "tall_grass", "fern", "large_fern"):
        return "#5d9c3a", None
    if name in ("dead_bush",):
        return "#7a5a32", None
    if name in ("sand", "sandstone") or name.startswith("sandstone") or name.startswith("smooth_sandstone") \
            or name.startswith("cut_sandstone") or name.startswith("chiseled_sandstone"):
        return "#dccd8c", None
    if name in ("red_sand",) or name.startswith("red_sandstone") or name.startswith("smooth_red_sandstone") \
            or name.startswith("cut_red_sandstone") or name.startswith("chiseled_red_sandstone"):
        return "#a85a2e", None
    if name in ("dirt", "coarse_dirt", "rooted_dirt", "farmland", "mud", "packed_mud", "muddy_mangrove_roots"):
        return "#6e4a2c", None
    if name == "clay":
        return "#9aa1ad", None
    if name in ("snow", "snow_block", "powder_snow"):
        return "#f3f6f8", None
    if name.startswith("amethyst") or name.endswith("amethyst_bud") or name.endswith("amethyst_cluster"):
        return "#9a6fd6", None
    if name.startswith("glass") or name == "glass_pane":
        return "#bfe6f0", None
    if name.startswith("quartz"):
        return "#ece6da", None

    # unrecognised block — flat mid-grey fallback
    return "#a8a8a8", None


# ── relevant property keys passed through to the JS geometry generators ────
RELEVANT_PROP_KEYS = {
    "facing", "half", "type", "shape", "hinge", "open", "axis",
    "north", "south", "east", "west", "up", "down", "rotation", "part", "powered",
    "face", "hanging",
}


def filtered_props(kv):
    return {k: v for k, v in kv.items() if k in RELEVANT_PROP_KEYS}


# ── main extraction ─────────────────────────────────────────────────────────

def derive_paths(buildings_world_path):
    p = buildings_world_path
    suffix = "_trees_buildings.world"
    if not p.endswith(suffix):
        raise ValueError(f"expected a path ending in {suffix!r} (got {p!r})")
    base = p[: -len(suffix)]
    return {
        "base": base,
        "trees_world": base + "_trees.world",
        "trees_ids": base + "_trees.blockIds",
        "buildings_ids": base + "_trees_buildings.blockIds",
        "block_properties": base + ".blockProperties",
    }


def build_structures(buildings_world_path):
    paths = derive_paths(buildings_world_path)
    for key in ("trees_world", "trees_ids", "buildings_ids"):
        if not os.path.isfile(paths[key]):
            raise FileNotFoundError(f"missing required file: {paths[key]}")

    custom = is_custom_world(buildings_world_path)

    buildings_ids = read_block_ids(paths["buildings_ids"])
    name_to_id = {v: k for k, v in buildings_ids.items()}
    marker_id = name_to_id.get("building_marker")
    if marker_id is None:
        raise ValueError("buildings.blockIds has no building_marker entry")

    buildings_blocks = read_world(buildings_world_path, custom)
    trees_blocks = read_world(paths["trees_world"], custom)
    trees_ids = read_block_ids(paths["trees_ids"])
    prop_kv = read_block_properties(paths["block_properties"])

    # group coordinates by component id (the marker's prop field)
    components = {}
    for coord, (btype, bprop) in buildings_blocks.items():
        if btype != marker_id:
            continue
        components.setdefault(bprop, []).append(coord)

    structures = []
    for comp_id in sorted(components):
        coords = components[comp_id]
        blocks = []
        for (x, y, z) in coords:
            real = trees_blocks.get((x, y, z))
            if real is None:
                continue  # shouldn't happen, but don't crash on it
            rtype, rprop = real
            name = trees_ids.get(rtype, f"unknown_{rtype}")
            shape = classify_shape(name)
            color, top_color = base_color(name)
            raw_kv = prop_kv.get(rprop, {})
            kv = filtered_props(raw_kv)
            block = {"x": x, "y": y, "z": z, "n": name, "s": shape, "c": color}
            if top_color:
                block["t"] = top_color
            if kv:
                block["p"] = kv
            side, top, bottom = block_face_stems(name, raw_kv)
            if side:
                tex = {"s": side}
                if top != side:
                    tex["t"] = top
                if bottom != top:
                    tex["b"] = bottom
                block["tex"] = tex
            mushroom_faces = mushroom_face_stems(name, raw_kv)
            if mushroom_faces:
                block["tex6"] = mushroom_faces
            plant_stem = potted_plant_stem(name)
            if plant_stem:
                block["plantTex"] = plant_stem
            blocks.append(block)
        if blocks:
            structures.append(make_structure(comp_id, blocks))

    return structures


# ── face culling for plain cubes ─────────────────────────────────────────────
# Plain full-cube blocks are the overwhelming majority of any structure, and a
# separate Mesh per block (one draw call each) is what made the viewer slow.
# Cull the faces shared between two adjacent cubes the same way renderer.py
# does for the whole-world .obj, and merge every remaining exposed quad of a
# given color into one triangle-soup mesh. Non-cube shapes (stairs, fences,
# etc.) are comparatively rare and keep their existing individual-mesh path.

_CUBE_FACES = [
    ((0, 0, -1), [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]),
    ((0, 0, 1), [(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]),
    ((0, -1, 0), [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)]),
    ((0, 1, 0), [(0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)]),
    ((-1, 0, 0), [(0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1)]),
    ((1, 0, 0), [(1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)]),
]


def _is_texturable_wood(name):
    """Full wood blocks (logs, planks) need per-block textures to tell them
    apart, so they can't go through the flat-colored merged-cube fast path."""
    return hex_for_wood(name) is not None


def _face_key(b, nx, ny, nz):
    """Which material a given world-facing quad of a cube block should use,
    encoded as a tagged string so the JS side knows whether it's a real
    texture stem or a flat/procedural color fallback."""
    tex = b.get("tex")
    if tex:
        axis = (b.get("p") or {}).get("axis", "y")
        on_cap_axis = (nx != 0) if axis == "x" else (nz != 0) if axis == "z" else (ny != 0)
        if on_cap_axis:
            positive = nx > 0 or ny > 0 or nz > 0
            stem = tex.get("t", tex["s"]) if positive else tex.get("b", tex.get("t", tex["s"]))
            return f"tex:{stem}"
        return f"tex:{tex['s']}"
    if b.get("t") and (nx, ny, nz) == (0, 1, 0):
        return f"col:{b['t']}"
    return f"col:{b['c']}"


_CONNECT_DIRS = (("north", 0, -1), ("south", 0, 1), ("west", -1, 0), ("east", 1, 0))


def make_structure(comp_id, blocks):
    min_x = min(b["x"] for b in blocks); max_x = max(b["x"] for b in blocks)
    min_y = min(b["y"] for b in blocks); max_y = max(b["y"] for b in blocks)
    min_z = min(b["z"] for b in blocks); max_z = max(b["z"] for b in blocks)

    # fence/wall/pane blockstates carry the REAL vanilla connection flags (true
    # even toward a neighbor that isn't part of this extracted structure, e.g.
    # absorbed into a different building or dropped as natural terrain) — a
    # rail/arm rendered purely off that flag reaches toward geometry that was
    # never drawn, reading as a stub branching into empty air. Gate the flag
    # with whether this structure actually has a block at that position.
    full_positions = {(b["x"], b["y"], b["z"]) for b in blocks}
    for b in blocks:
        if b["s"] in ("fence", "wall", "pane"):
            x, y, z = b["x"], b["y"], b["z"]
            b["nb"] = {d: (x + dx, y, z + dz) in full_positions for d, dx, dz in _CONNECT_DIRS}

    cube_blocks = [b for b in blocks if b["s"] == "cube" and not _is_texturable_wood(b["n"])]
    other_blocks = [b for b in blocks if b["s"] != "cube" or _is_texturable_wood(b["n"])]
    occupied = {(b["x"], b["y"], b["z"]) for b in cube_blocks}

    # face key ("tex:<stem>" or "col:<hex>") -> (positions, normals, uvs)
    buckets = {}

    def bucket(key):
        if key not in buckets:
            buckets[key] = ([], [], [], [])
        return buckets[key]

    for b in cube_blocks:
        x, y, z = b["x"], b["y"], b["z"]
        for (nx, ny, nz), corners in _CUBE_FACES:
            if (x + nx, y + ny, z + nz) in occupied:
                continue  # face touches another cube in this structure — hidden
            key = _face_key(b, nx, ny, nz)
            pos, nrm, uv, names = bucket(key)
            verts = [(x + cx, y + cy, z + cz) for cx, cy, cz in corners]
            # two triangles per quad (0,1,2) and (0,2,3); normal is identical per vertex.
            # UV uses the two world-space axes the face doesn't point along, so a
            # repeating texture tiles seamlessly across a merged wall of same-color
            # blocks instead of resetting per block.
            for tri in ((verts[0], verts[1], verts[2]), (verts[0], verts[2], verts[3])):
                for vx, vy, vz in tri:
                    pos.extend((vx, vy, vz))
                    nrm.extend((nx, ny, nz))
                    if nx != 0:
                        uv.extend((vz, vy))
                    elif ny != 0:
                        uv.extend((vx, vz))
                    else:
                        uv.extend((vx, vy))
                # cube blocks are merged into one shared BufferGeometry per material
                # bucket for render performance, so unlike other_blocks they can't be
                # tagged as individual THREE objects — instead each triangle records
                # its source block name, keyed by raycast faceIndex (= triangle index
                # for non-indexed geometry) so click-to-inspect still works on them.
                names.append(b["n"])

    cube_meshes = [
        {"key": key, "pos": pos, "nrm": nrm, "uv": uv, "names": names}
        for key, (pos, nrm, uv, names) in buckets.items()
    ]

    return {
        "id": comp_id,
        "blocks": other_blocks,
        "cubeMeshes": cube_meshes,
        "bbox": [min_x, min_y, min_z, max_x, max_y, max_z],
        "count": len(blocks),
    }


def _collect_texture_atlas(structures):
    """Every distinct real-texture stem referenced anywhere in `structures`,
    base64-encoded once and shared across however many blocks/structures use
    it — the JSON payload only pays for each PNG a single time."""
    stems = set()
    for s in structures:
        for b in s["blocks"]:
            tex = b.get("tex")
            if tex:
                stems.update(tex.values())
            tex6 = b.get("tex6")
            if tex6:
                stems.update(tex6.values())
            plant_tex = b.get("plantTex")
            if plant_tex:
                stems.add(plant_tex)
        for cm in s["cubeMeshes"]:
            if cm["key"].startswith("tex:"):
                stems.add(cm["key"][len("tex:"):])
    atlas = {}
    for stem in stems:
        b64 = _texture_b64(stem)
        if b64:
            atlas[stem] = b64
    return atlas


def write_viewer(structures, world_base, out_path):
    with open(TEMPLATE_PATH, encoding="utf-8") as f:
        template = f.read()
    atlas = _collect_texture_atlas(structures)
    data_json = json.dumps(structures, separators=(",", ":"))
    atlas_json = json.dumps(atlas, separators=(",", ":"))
    html = (
        template.replace("__STRUCTURES_JSON__", data_json)
        .replace("__TEXTURE_ATLAS_JSON__", atlas_json)
        .replace("__WORLD_NAME__", world_base)
    )
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


def main():
    if len(sys.argv) > 1:
        path = sys.argv[1].strip().strip('"').strip("'")
    else:
        path = input("Enter path to a *_trees_buildings.world file: ").strip().strip('"').strip("'")

    if not os.path.isfile(path):
        print(f"ERROR: file not found: {path}")
        sys.exit(1)

    _load_jar()
    if _texture_zip is None:
        print("  (no local Minecraft install found under %APPDATA%\\.minecraft\\versions — "
              "falling back to procedural textures)")

    structures = build_structures(path)
    if not structures:
        print("No building components found in this world.")
        sys.exit(0)

    base = derive_paths(path)["base"]
    world_name = os.path.basename(base)
    out_path = base + "_structures.html"
    write_viewer(structures, world_name, out_path)

    total_blocks = sum(s["count"] for s in structures)
    print(f"Wrote {len(structures)} structure(s), {total_blocks} blocks total -> {out_path}")
    webbrowser.open("file://" + os.path.abspath(out_path))


if __name__ == "__main__":
    main()
