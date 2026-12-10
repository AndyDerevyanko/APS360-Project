"""Python copy of buildingCatcher.cpp's naturalByName / discardableByName, plus name normalisation.

Keep in sync with c++/buildingCatcher/buildingCatcher.cpp. Names are bare ("oak_stairs"), no namespace/state.
"""
import re

NATURAL = {
    "air", "cave_air", "void_air", "water", "lava", "bubble_column",
    "tree_marker", "foliage_marker",
    "grass_block", "dirt", "coarse_dirt", "podzol", "rooted_dirt", "mycelium",
    "mud", "muddy_mangrove_roots", "farmland",
    "mangrove_roots", "moss_block", "pale_moss_block", "moss_carpet", "pale_moss_carpet",
    "sand", "red_sand", "gravel", "clay", "suspicious_sand", "suspicious_gravel",
    "stone", "granite", "diorite", "andesite", "deepslate", "tuff", "calcite",
    "dripstone_block", "pointed_dripstone", "bedrock", "obsidian", "crying_obsidian",
    "smooth_basalt", "magma_block",
    "raw_iron_block", "raw_copper_block",
    "amethyst_block", "budding_amethyst", "amethyst_cluster",
    "small_amethyst_bud", "medium_amethyst_bud", "large_amethyst_bud",
    "ancient_debris", "netherrack", "soul_sand", "soul_soil", "glowstone", "basalt",
    "blackstone", "gilded_blackstone", "crimson_nylium", "warped_nylium", "shroomlight",
    "nether_wart_block", "warped_wart_block", "bone_block",
    "end_stone", "chorus_flower", "chorus_plant",
    "snow", "snow_block", "powder_snow", "ice", "packed_ice", "blue_ice", "frosted_ice",
    "cobweb", "turtle_egg", "frogspawn", "sea_pickle", "bee_nest", "pumpkin",
    "sculk", "sculk_vein", "sculk_sensor", "sculk_catalyst", "sculk_shrieker",
    "short_grass", "grass", "tall_grass", "fern", "large_fern", "dead_bush", "bush",
    "firefly_bush", "leaf_litter", "short_dry_grass", "tall_dry_grass", "wildflowers",
    "vine", "weeping_vines", "weeping_vines_plant", "twisting_vines", "twisting_vines_plant",
    "cave_vines", "cave_vines_plant", "glow_lichen", "hanging_roots", "spore_blossom",
    "big_dripleaf", "big_dripleaf_stem", "small_dripleaf", "pink_petals",
    "kelp", "kelp_plant", "seagrass", "tall_seagrass", "lily_pad",
    "bamboo", "bamboo_sapling", "sugar_cane", "cactus", "nether_wart", "sweet_berry_bush",
    "azalea", "flowering_azalea",
    "wheat", "carrots", "potatoes", "beetroots", "pumpkin_stem", "melon_stem",
    "attached_pumpkin_stem", "attached_melon_stem", "torchflower_crop", "cocoa", "fire", "soul_fire",
    "crimson_roots", "warped_roots", "nether_sprouts", "crimson_fungus", "warped_fungus",
    "brown_mushroom", "red_mushroom", "brown_mushroom_block", "red_mushroom_block", "mushroom_stem",
    "dandelion", "poppy", "blue_orchid", "allium", "azure_bluet", "red_tulip", "orange_tulip",
    "white_tulip", "pink_tulip", "oxeye_daisy", "cornflower", "lily_of_the_valley", "wither_rose",
    "torchflower", "sunflower", "lilac", "rose_bush", "peony", "pitcher_plant", "pitcher_crop",
    "closed_eyeblossom", "open_eyeblossom",
}
SANDSTONE = {"sandstone", "red_sandstone", "smooth_sandstone", "smooth_red_sandstone",
             "cut_sandstone", "cut_red_sandstone", "chiseled_sandstone", "chiseled_red_sandstone"}


def norm(name):
    """'minecraft:oak_stairs[facing=north]' / 'Oak Wood Stairs (North)' -> 'oak_stairs' style bare name."""
    n = name.lower().split("[")[0].split("(")[0].strip()
    n = n.split(":", 1)[1] if ":" in n else n
    return re.sub(r"[\s-]+", "_", n)


def is_natural(n):
    if n in ("azalea_leaves", "flowering_azalea_leaves"):
        return True
    if n.endswith(("_log", "_wood", "_hyphae", "_leaves")) or n in ("crimson_stem", "warped_stem"):
        return False
    if n.endswith(("_ore", "_sapling")):
        return True
    if n.endswith(("_coral", "_coral_block", "_coral_fan", "_coral_wall_fan")):
        return True
    return n in NATURAL


def is_discardable(n):
    return n in SANDSTONE or n == "terracotta" or (n.endswith("_terracotta") and not n.endswith("_glazed_terracotta"))
