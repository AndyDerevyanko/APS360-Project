#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wsign-compare"
#pragma GCC diagnostic ignored "-Wsign-conversion"
#pragma GCC diagnostic ignored "-Wconversion"

#include <iostream>
#include <vector>
#include <fstream>
#include <string>
#include <cstdint>
#include <climits>
#include <algorithm>
#include <array>
#include <numeric>
#include <functional>
#include <unordered_map>
#include <unordered_set>
#include <zlib.h>

// ── coordinate key for sparse 3D lookups ──────────────────────────────────────
struct Key
{
    int x, y, z;
    bool operator==(const Key &o) const { return x == o.x && y == o.y && z == o.z; }
};

struct KeyHash
{
    size_t operator()(const Key &k) const
    {
        uint64_t h = 1469598103934665603ULL;
        h = (h ^ (uint32_t)k.x) * 1099511628211ULL;
        h = (h ^ (uint32_t)k.y) * 1099511628211ULL;
        h = (h ^ (uint32_t)k.z) * 1099511628211ULL;
        return (size_t)h;
    }
};

// ── binary helpers (identical scheme to treeRemover) ──────────────────────────
uint64_t readLE(const uint8_t *buf, int numBytes)
{
    uint64_t val = 0;
    for (int i = 0; i < numBytes; i++)
        val |= (uint64_t)(unsigned char)buf[i] << (8 * i);
    return val;
}

int decodeCoord(uint64_t raw, int numBytes)
{
    uint64_t signBit = 1ULL << (numBytes * 8 - 1);
    if (raw & signBit)
        return -(int)(raw & ~signBit);
    return (int)raw;
}

static bool endsWith(const std::string &s, const std::string &suffix)
{
    return s.size() >= suffix.size() &&
           s.compare(s.size() - suffix.size(), suffix.size(), suffix) == 0;
}

// Classify a block name as a naturally-occurring world block. Everything that is
// NOT natural is considered player-placed and therefore part of a building.
// Trees were already stripped by treeRemover, so any leftover wood/log/leaf is
// treated as unnatural here (per the building-detection spec).
static bool naturalByName(const std::string &name)
{
    // azalea bushes are natural foliage, not trees, so treeRemover leaves their
    // leaves behind — keep them natural despite the "_leaves" suffix below
    if (name == "azalea_leaves" || name == "flowering_azalea_leaves")
        return true;

    // leftover tree material is unnatural (treeRemover already removed real trees)
    if (endsWith(name, "_log") || endsWith(name, "_wood") || endsWith(name, "_hyphae") ||
        endsWith(name, "_leaves") || name == "crimson_stem" || name == "warped_stem")
        return false;

    // naturally generated ores and saplings
    if (endsWith(name, "_ore") || endsWith(name, "_sapling"))
        return true;

    // NOTE: sandstone and terracotta variants are intentionally UNNATURAL so that
    // builds made of them are detected. They DO occur as natural desert/badlands
    // terrain, but that is filtered later: any component made purely of one kind of
    // sandstone or terracotta is discarded (see discardableByName / the discard pass).
    // Path blocks (dirt_path / grass_path) are player-made and likewise unnatural.

    // coral reefs (live and dead coral blocks / fans)
    if (endsWith(name, "_coral") || endsWith(name, "_coral_block") ||
        endsWith(name, "_coral_fan") || endsWith(name, "_coral_wall_fan"))
        return true;

    static const std::unordered_set<std::string> natural = {
        // air + liquids (usually absent from the export, kept for safety)
        "air", "cave_air", "void_air", "water", "lava", "bubble_column",
        // treeRemover's own markers represent natural tree features
        "tree_marker", "foliage_marker",
        // dirt family (dirt_path / grass_path are deliberately omitted — unnatural)
        "grass_block", "dirt", "coarse_dirt", "podzol", "rooted_dirt", "mycelium",
        "mud", "muddy_mangrove_roots", "farmland",
        "mangrove_roots", "moss_block", "pale_moss_block", "moss_carpet", "pale_moss_carpet",
        // loose terrain
        "sand", "red_sand", "gravel", "clay", "suspicious_sand", "suspicious_gravel",
        // stone family
        "stone", "granite", "diorite", "andesite", "deepslate", "tuff", "calcite",
        "dripstone_block", "pointed_dripstone", "bedrock", "obsidian", "crying_obsidian",
        "smooth_basalt", "magma_block",
        // raw-metal blocks generate inside 1.18+ ore veins
        "raw_iron_block", "raw_copper_block",
        // amethyst geodes
        "amethyst_block", "budding_amethyst", "amethyst_cluster",
        "small_amethyst_bud", "medium_amethyst_bud", "large_amethyst_bud",
        // nether terrain
        "ancient_debris", "netherrack", "soul_sand", "soul_soil", "glowstone", "basalt",
        "blackstone", "gilded_blackstone", "crimson_nylium", "warped_nylium", "shroomlight",
        "nether_wart_block", "warped_wart_block", "bone_block",
        // end terrain
        "end_stone", "chorus_flower", "chorus_plant",
        // ice / snow
        "snow", "snow_block", "powder_snow", "ice", "packed_ice", "blue_ice", "frosted_ice",
        // misc natural
        "cobweb", "turtle_egg", "frogspawn", "sea_pickle", "bee_nest", "pumpkin",
        "sculk", "sculk_vein", "sculk_sensor", "sculk_catalyst", "sculk_shrieker",
        // grasses / small flora
        "short_grass", "grass", "tall_grass", "fern", "large_fern", "dead_bush", "bush",
        "firefly_bush", "leaf_litter", "short_dry_grass", "tall_dry_grass", "wildflowers",
        // vines / climbers
        "vine", "weeping_vines", "weeping_vines_plant", "twisting_vines", "twisting_vines_plant",
        "cave_vines", "cave_vines_plant", "glow_lichen", "hanging_roots", "spore_blossom",
        "big_dripleaf", "big_dripleaf_stem", "small_dripleaf", "pink_petals",
        // water plants
        "kelp", "kelp_plant", "seagrass", "tall_seagrass", "lily_pad",
        // tall plants
        "bamboo", "bamboo_sapling", "sugar_cane", "cactus", "nether_wart", "sweet_berry_bush",
        "azalea", "flowering_azalea",
        // crops (so a tilled field of them is not mistaken for one big building)
        "wheat", "carrots", "potatoes", "beetroots", "pumpkin_stem", "melon_stem",
        "attached_pumpkin_stem", "attached_melon_stem", "torchflower_crop", "cocoa", "fire", "soul_fire",
        // nether/mushroom flora
        "crimson_roots", "warped_roots", "nether_sprouts", "crimson_fungus", "warped_fungus",
        "brown_mushroom", "red_mushroom", "brown_mushroom_block", "red_mushroom_block", "mushroom_stem",
        // flowers
        "dandelion", "poppy", "blue_orchid", "allium", "azure_bluet", "red_tulip", "orange_tulip",
        "white_tulip", "pink_tulip", "oxeye_daisy", "cornflower", "lily_of_the_valley", "wither_rose",
        "torchflower", "sunflower", "lilac", "rose_bush", "peony", "pitcher_plant", "pitcher_crop",
        "closed_eyeblossom", "open_eyeblossom"};

    return natural.count(name) > 0;
}

// A "discardable" block is a full-block sandstone or terracotta variant — the
// forms that also occur as natural desert/badlands terrain. A whole building
// component built purely from a single discardable type is assumed to be that
// terrain (not a real build) and is thrown away. Stairs/slabs/walls and glazed
// terracotta are excluded: those are unambiguously crafted, never raw terrain.
static bool discardableByName(const std::string &name)
{
    static const std::unordered_set<std::string> sandstone = {
        "sandstone", "red_sandstone",
        "smooth_sandstone", "smooth_red_sandstone",
        "cut_sandstone", "cut_red_sandstone",
        "chiseled_sandstone", "chiseled_red_sandstone"};
    if (sandstone.count(name))
        return true;

    if (name == "terracotta" ||
        (endsWith(name, "_terracotta") && !endsWith(name, "_glazed_terracotta")))
        return true;

    return false;
}

// A "mounted" block is one that is physically bound to whatever it sits on or
// hangs from (torch, rail, sign, ...). During the cast-out pass, a natural block
// carrying a mounted block of the building stays part of the building — but a
// natural block merely UNDER a wall does not (walls don't need their dirt), which
// is why this is a specific list instead of "any unnatural neighbour".
static bool mountedByName(const std::string &name)
{
    return endsWith(name, "_torch") || name == "torch" ||
           endsWith(name, "_rail") || name == "rail" ||
           endsWith(name, "_button") || endsWith(name, "_pressure_plate") ||
           endsWith(name, "_sign") || endsWith(name, "_banner") ||
           endsWith(name, "_carpet") || endsWith(name, "_candle") || name == "candle" ||
           endsWith(name, "_door") || endsWith(name, "_bed") ||
           name == "ladder" || name == "lever" ||
           name == "tripwire" || name == "tripwire_hook" || name == "string" ||
           name == "redstone_wire" || name == "repeater" || name == "comparator" ||
           name == "flower_pot" || name.rfind("potted_", 0) == 0 ||
           name == "lantern" || name == "soul_lantern" || name == "bell" ||
           name == "chain" || name == "scaffolding";
}

// Parse a blockProperties value string "key1=val1,key2=val2,..." (or "None")
// into a lookup map. Mirrors treeRemover's axis parsing but keeps every key,
// since attachment direction depends on different keys per block category
// (facing, face, attachment, hanging).
static std::unordered_map<std::string, std::string> parsePropString(const std::string &s)
{
    std::unordered_map<std::string, std::string> m;
    if (s == "None") return m;
    size_t i = 0;
    while (i < s.size())
    {
        size_t eq = s.find('=', i);
        if (eq == std::string::npos) break;
        size_t comma = s.find(',', eq);
        std::string key = s.substr(i, eq - i);
        std::string val = s.substr(eq + 1, (comma == std::string::npos ? s.size() : comma) - (eq + 1));
        m[key] = val;
        if (comma == std::string::npos) break;
        i = comma + 1;
    }
    return m;
}

static bool facingToVec(const std::string &facing, int &dx, int &dy, int &dz)
{
    dx = dy = dz = 0;
    if (facing == "north") { dz = -1; return true; } // Minecraft: north = -z
    if (facing == "south") { dz = 1; return true; }
    if (facing == "east")  { dx = 1; return true; }
    if (facing == "west")  { dx = -1; return true; }
    if (facing == "up")    { dy = 1; return true; }
    if (facing == "down")  { dy = -1; return true; }
    return false;
}

// The offset from a mounted block to the block it is physically attached to
// / supported by, read from its actual block state instead of assumed. Default
// is straight down (torches on the ground, carpet, pressure plates, rails,
// doors, beds, candles, repeaters/comparators — "facing" on the last two is
// signal-flow direction, not attachment). Categories with a real wall-mount
// state read it precisely:
//  - ladder, and torch/sign/banner where "facing" is present (the wall variant
//    — the standing variant has no facing and falls through to below): the
//    surface is OPPOSITE the direction the block points, i.e. position minus
//    the facing vector.
//  - lever/button: "face" is floor/wall/ceiling; wall additionally reads
//    "facing" the same way.
//  - bell: "attachment" is floor/ceiling/single_wall/double_wall; the wall
//    cases read "facing" the same way.
//  - lantern/soul_lantern: "hanging" true means attached above (chained to a
//    ceiling block), otherwise below.
static Key attachOffset(const std::string &name, const std::unordered_map<std::string, std::string> &props)
{
    auto wallVec = [&](int &dx, int &dy, int &dz) -> bool {
        auto it = props.find("facing");
        return it != props.end() && facingToVec(it->second, dx, dy, dz);
    };

    if (name == "ladder" || endsWith(name, "_sign") || endsWith(name, "_banner") ||
        endsWith(name, "_torch") || name == "torch")
    {
        int dx, dy, dz;
        if (wallVec(dx, dy, dz))
            return Key{-dx, -dy, -dz};
        return Key{0, -1, 0};
    }

    if (name == "lever" || endsWith(name, "_button"))
    {
        auto it = props.find("face");
        if (it != props.end())
        {
            if (it->second == "ceiling") return Key{0, 1, 0};
            if (it->second == "wall")
            {
                int dx, dy, dz;
                if (wallVec(dx, dy, dz)) return Key{-dx, -dy, -dz};
            }
        }
        return Key{0, -1, 0};
    }

    if (name == "bell")
    {
        auto it = props.find("attachment");
        if (it != props.end())
        {
            if (it->second == "ceiling") return Key{0, 1, 0};
            if (it->second == "single_wall" || it->second == "double_wall")
            {
                int dx, dy, dz;
                if (wallVec(dx, dy, dz)) return Key{-dx, -dy, -dz};
            }
        }
        return Key{0, -1, 0};
    }

    if (name == "lantern" || name == "soul_lantern")
    {
        auto it = props.find("hanging");
        if (it != props.end() && it->second == "true") return Key{0, 1, 0};
        return Key{0, -1, 0};
    }

    return Key{0, -1, 0};
}

int main()
{
    std::string worldName, worldBlockIDs, worldBlockProperties, dimension;

    std::cout << "Please enter world file name + extension (ex. myworld_trees.world): ";
    std::cin >> worldName;
    std::cout << "Please enter world block ID list + extension (ex. myworld_trees.blockIds): ";
    std::cin >> worldBlockIDs;
    std::cout << "Please enter world block Properties list + extension (ex. myworld.blockProperties): ";
    std::cin >> worldBlockProperties;
    std::cout << "Please enter dimension (overworld/nether/end): ";
    std::cin >> dimension;

    gzFile gz = gzopen(worldName.c_str(), "rb");
    std::ifstream blockIDs(worldBlockIDs);
    std::ifstream blockProperties(worldBlockProperties);
    if (!gz || blockIDs.fail() || blockProperties.fail())
    {
        std::cerr << "Failed to open one or more files.\n";
        if (gz) gzclose(gz);
        return 1;
    }

    auto gzGetLine = [](gzFile f) -> std::string {
        std::string s;
        int c;
        while ((c = gzgetc(f)) != -1 && c != '\n')
            s += (char)c;
        return s;
    };

    // ── block IDs → natural / unnatural classification ────────────────────────
    std::unordered_set<int> naturalIDs;
    std::unordered_set<int> discardableIDs; // sandstone/terracotta terrain forms
    std::unordered_set<int> mountedIDs;     // torch/rail/sign/... for the cast-out pass
    std::unordered_map<int, std::string> idToName; // for mounted-block attachment lookup
    int maxBlockID = 0;
    {
        std::string line;
        while (std::getline(blockIDs, line))
        {
            size_t pos = line.find('=');
            if (pos == std::string::npos) { std::cerr << "error in blockID file" << std::endl; continue; }

            int numericID = 0;
            for (size_t k = 0; k < pos; k++)
                numericID = numericID * 10 + (line[k] - '0');
            if (numericID > maxBlockID) maxBlockID = numericID;

            std::string blockName = line.substr(pos + 1);
            if (naturalByName(blockName))
                naturalIDs.insert(numericID);
            if (discardableByName(blockName))
                discardableIDs.insert(numericID);
            if (mountedByName(blockName))
            {
                mountedIDs.insert(numericID);
                idToName[numericID] = blockName;
            }
        }
    }

    // ── block properties → propID's raw "key=val,..." string ──────────────────
    // Same format/parsing convention as treeRemover's propAxis (blockProperties
    // format: "{propID}={key=val,...}"), kept as raw strings here since
    // attachOffset needs different keys per mounted-block category.
    std::unordered_map<int, std::string> propStrings;
    {
        std::string line;
        while (std::getline(blockProperties, line))
        {
            size_t pos = line.find('=');
            if (pos == std::string::npos) continue;
            int propID = 0;
            for (size_t k = 0; k < pos; k++)
                propID = propID * 10 + (line[k] - '0');
            propStrings[propID] = line.substr(pos + 1);
        }
    }

    // ── world header (text lines inside the gzip stream) ──────────────────────
    auto parseHeaderLine = [](const std::string &hLine) -> int {
        size_t pos = hLine.rfind(' ');
        int val = 0;
        for (size_t k = (pos == std::string::npos ? 0 : pos + 1); k < hLine.size(); k++)
            if (hLine[k] >= '0' && hLine[k] <= '9')
                val = val * 10 + (hLine[k] - '0');
        return val;
    };

    std::string hLine = gzGetLine(gz);
    bool customWorld = (hLine.find("namespace") != std::string::npos);

    int NS_BYTES = 0, ID_PROP_BYTES, X_BYTES, Y_BYTES, Z_BYTES;
    if (customWorld)
    {
        NS_BYTES = parseHeaderLine(hLine);
        hLine = gzGetLine(gz);
        ID_PROP_BYTES = parseHeaderLine(hLine);
    }
    else
    {
        ID_PROP_BYTES = parseHeaderLine(hLine);
    }
    { std::string tmp = gzGetLine(gz); X_BYTES = parseHeaderLine(tmp); }
    { std::string tmp = gzGetLine(gz); Y_BYTES = parseHeaderLine(tmp); }
    { std::string tmp = gzGetLine(gz); Z_BYTES = parseHeaderLine(tmp); }

    z_off_t binaryStart = gztell(gz);
    int typeOff = customWorld ? NS_BYTES : 0;
    int coordsOff = typeOff + 2 * ID_PROP_BYTES;
    int BLOCK_SIZE = coordsOff + X_BYTES + Y_BYTES + Z_BYTES;

    // ── load every block (natural + unnatural) into a sparse grid ─────────────
    std::vector<Key> pos;        // coordinates per block
    std::vector<char> isNat;     // natural flag per block
    std::vector<int> btype;      // block type id per block (for the discard pass)
    std::vector<int> comp;       // building component per block (-1 = none yet)
    std::vector<Key> attachTo;   // mounted blocks: offset to their support block
    std::unordered_map<Key, int, KeyHash> idx; // coordinate → block index

    int minY = INT_MAX, maxY = INT_MIN;
    {
        std::vector<uint8_t> buf(BLOCK_SIZE);
        static const std::unordered_map<std::string, std::string> noProps;
        while (gzread(gz, buf.data(), BLOCK_SIZE) == BLOCK_SIZE)
        {
            int type = (int)readLE(buf.data() + typeOff, ID_PROP_BYTES);
            int propID = (int)readLE(buf.data() + typeOff + ID_PROP_BYTES, ID_PROP_BYTES);
            int off = coordsOff;
            int x = decodeCoord(readLE(buf.data() + off, X_BYTES), X_BYTES); off += X_BYTES;
            int y = decodeCoord(readLE(buf.data() + off, Y_BYTES), Y_BYTES); off += Y_BYTES;
            int z = decodeCoord(readLE(buf.data() + off, Z_BYTES), Z_BYTES);

            Key k{x, y, z};
            int index = (int)pos.size();
            pos.push_back(k);
            isNat.push_back(naturalIDs.count(type) ? 1 : 0);
            if (mountedIDs.count(type))
            {
                auto pit = propStrings.find(propID);
                attachTo.push_back(attachOffset(idToName[type],
                    pit != propStrings.end() ? parsePropString(pit->second) : noProps));
            }
            else
                attachTo.push_back(Key{0, -1, 0}); // unused for non-mounted blocks
            btype.push_back(type);
            comp.push_back(-1);
            idx[k] = index;

            if (y < minY) minY = y;
            if (y > maxY) maxY = y;
        }
    }
    int n = (int)pos.size();

    std::cout << "Loaded " << n << " blocks  (dimension: " << dimension << ")" << std::endl;
    // An empty world (e.g. a tiny test) is not an error — fall through and emit a
    // valid header-only output world so the pipeline keeps going.

    // ── top-down building search ──────────────────────────────────────────────
    // Process blocks topmost-first so each connected structure is claimed in full
    // by the search that starts at its highest unnatural block.
    std::vector<int> order(n);
    std::iota(order.begin(), order.end(), 0);
    std::sort(order.begin(), order.end(), [&](int a, int b) { return pos[a].y > pos[b].y; });

    const int dirs8[8][2] = {{-1, -1}, {0, -1}, {1, -1}, {-1, 0}, {1, 0}, {-1, 1}, {0, 1}, {1, 1}};

    // Air-density gate tuning. SIG_THRES is the minimum fraction of *air* in the
    // sampled region (footprint excluded) for the search to keep spreading freely;
    // below it we treat the layer as ground-level and only drill straight down with
    // no BFS, so the search stops eating the surrounding terrain. REGION_RADIUS is
    // the half-width of a FIXED square sample window — (2R+1)×(2R+1) cells centred
    // on the footprint — independent of the structure's own size, per spec.
    constexpr double SIG_THRES     = 0.5;
    constexpr int    REGION_RADIUS = 7;
    // A gate closure lasting REWIND_MAX layers or fewer before reopening is a blip
    // (a cluttered spot next to a tall build), not ground: those layers are rewound
    // and redone as if the gate had stayed open. A closure that outlasts REWIND_MAX
    // is committed as real ground and the gate latches shut for the rest of that
    // building (so a basement drilling past a cave can't reopen and eat the cave).
    constexpr int    REWIND_MAX    = 2;

    // Sample the air density of the fixed window around (cx,cz) on plane py,
    // excluding the cells the 3x3 descent would itself claim (hypo). Returns true
    // (region "open", keep full 3x3 + BFS spread) when air fraction >= SIG_THRES,
    // false (at/near ground, restrict to a straight-down drill) otherwise. Any
    // present block — natural or unnatural — counts as non-air in both the numerator
    // exclusion and the denominator, so surrounding terrain pulls the ratio down.
    auto regionIsOpen = [&](int cx, int cz, int py,
                            const std::unordered_set<Key, KeyHash> &hypo) -> bool
    {
        int regCount = 0, airCount = 0;
        for (int dx = -REGION_RADIUS; dx <= REGION_RADIUS; dx++)
            for (int dz = -REGION_RADIUS; dz <= REGION_RADIUS; dz++)
            {
                Key c{cx + dx, py, cz + dz};
                if (hypo.find(c) != hypo.end()) continue; // excluded from the ratio
                regCount++;
                if (idx.find(c) == idx.end()) airCount++; // empty cell = air
            }
        if (regCount == 0) return true; // window fully covered by footprint → open
        return (double)airCount / (double)regCount >= SIG_THRES;
    };

    const int dirs6[6][3] = {{1, 0, 0}, {-1, 0, 0}, {0, 1, 0}, {0, -1, 0}, {0, 0, 1}, {0, 0, -1}};

    int groundGated = 0;  // descents the gate forced to straight-down (debug)
    int blipRewinds = 0;  // short gate closures undone by the rewind (debug)
    int castOut = 0;      // absorbed terrain naturals stripped back out (debug)
    int compCount = 0;
    // Claimed blocks are removed from the SEED pool but stay traversable by later
    // searches, so structures can share blocks (resolved by the overlap merge).
    // comp[] holds a block's FIRST claimer (its "space" owner); stamp[] marks
    // membership in the search currently running; structBlocks keeps every
    // structure's full member list.
    std::vector<int> stamp(n, -1);
    std::vector<std::vector<int>> structBlocks;
    for (int oi = 0; oi < n; oi++)
    {
        int start = order[oi];
        if (isNat[start] || comp[start] != -1)
            continue;

        int compId = compCount++;
        int level = pos[start].y;

        std::vector<int> claimed; // this building's blocks in claim order — lets a
                                  // blip rewind unclaim back to a checkpoint, and
                                  // feeds the cast-out pass afterwards

        // candidate cells on the current layer — initially just the starting block,
        // thereafter the footprint collected from the layer above
        std::vector<Key> active;
        active.push_back(pos[start]);
        bool layerHadAir = false; // air seen in the footprint that produced `active`

        // zenith check: packed terrain around the seed means we start at/near
        // ground level, so the gate opens closed and the DESCENT drills. The
        // seed's own layer still BFS-spreads: a ground-level structure (a carved
        // path, an interior floor) must be walkable in full from its first free
        // seed, re-traversing blocks other structures already claimed.
        std::unordered_set<Key, KeyHash> seedHypo{pos[start]};
        bool zenithOpen = regionIsOpen(pos[start].x, pos[start].z, pos[start].y, seedHypo);
        bool bfsAllowed = true;

        // Gate-closure bookkeeping. The first closed evaluation checkpoints the
        // current layer; a closure that reopens within REWIND_MAX layers is a blip
        // and gets rewound, one that outlasts it commits groundLevel and latches
        // the gate shut for the rest of this building.
        int closedStreak = 0;
        bool committed = false;
        int forcedOpen = 0; // gate evaluations still forced open after a rewind
        int cpLevel = 0;
        std::vector<Key> cpLayer;
        size_t cpMark = 0;
        bool cpZenith = false;
        if (!zenithOpen)
        {
            closedStreak = 1;
            cpLevel = level;
            cpZenith = true;
        }

        while (!active.empty())
        {
            // The structure only ends on a layer that is fully natural AND airless.
            // All-natural WITH air while ground-restricted means a hollow below the
            // floor (a cellar) — keep drilling through instead of stopping.
            bool hasUnnatural = false;
            for (const Key &k : active)
            {
                auto it = idx.find(k);
                if (it != idx.end() && !isNat[it->second]) { hasUnnatural = true; break; }
            }
            if (!hasUnnatural && (bfsAllowed || !layerHadAir))
                break;

            // Pull the whole descended layer (natural AND unnatural) into the
            // building, then grow it across this plane through unnatural blocks
            // only (8-connected). Naturals are absorbed but never propagate the BFS.
            std::vector<Key> layer;
            std::vector<Key> stack;
            for (const Key &k : active)
            {
                auto it = idx.find(k);
                if (it == idx.end()) continue;
                int b = it->second;
                if (stamp[b] != compId)
                {
                    stamp[b] = compId;
                    if (comp[b] == -1) comp[b] = compId; // first claimer owns the space
                    claimed.push_back(b);
                    layer.push_back(k);
                    if (!isNat[b]) stack.push_back(k); // seed for same-plane growth
                }
                else
                {
                    layer.push_back(k);
                }
            }

            // Plane BFS only when the gate says this layer is "open" air. When the
            // gate has flagged ground level it is suppressed so we do not absorb the
            // surrounding terrain sideways.
            if (bfsAllowed)
                while (!stack.empty())
                {
                    Key c = stack.back();
                    stack.pop_back();
                    for (auto &d : dirs8)
                    {
                        Key nb{c.x + d[0], level, c.z + d[1]};
                        auto i2 = idx.find(nb);
                        if (i2 == idx.end()) continue;
                        int bb = i2->second;
                        if (!isNat[bb] && stamp[bb] != compId)
                        {
                            stamp[bb] = compId;
                            if (comp[bb] == -1) comp[bb] = compId;
                            claimed.push_back(bb);
                            layer.push_back(nb);
                            stack.push_back(nb);
                        }
                    }
                }

            if (layer.empty())
                break;

            // descend: choose the candidate set for the next layer down. Build the
            // hypothetical 3x3 footprint the existing logic would claim, sample the
            // air density of the fixed window around it (footprint excluded), and let
            // the gate pick the full 3x3 spread (open air) or a straight-down drill
            // (ground). Dedup via a set so each cell below is examined once.
            std::unordered_set<Key, KeyHash> hypo;
            bool hypoAir = false;
            for (const Key &k : layer)
                for (int dx = -1; dx <= 1; dx++)
                    for (int dz = -1; dz <= 1; dz++)
                    {
                        Key bk{k.x + dx, level - 1, k.z + dz};
                        if (idx.find(bk) != idx.end())
                            hypo.insert(bk);
                        else
                            hypoAir = true;
                    }

            long sumX = 0, sumZ = 0;
            for (const Key &k : layer) { sumX += k.x; sumZ += k.z; }
            int cx = (int)(sumX / (long)layer.size());
            int cz = (int)(sumZ / (long)layer.size());

            bool open;
            if (forcedOpen > 0) { open = true; forcedOpen--; }
            else if (committed) open = false; // ground committed — gate stays shut
            else open = regionIsOpen(cx, cz, level - 1, hypo);

            if (!committed)
            {
                if (!open)
                {
                    if (closedStreak == 0)
                    {
                        cpLevel = level;
                        cpLayer = layer;
                        cpMark = claimed.size();
                        cpZenith = false;
                    }
                    closedStreak++;
                    if (closedStreak > REWIND_MAX)
                        committed = true;
                }
                else if (closedStreak > 0)
                {
                    // blip over: unclaim everything since the checkpoint and redo
                    // those layers with the gate forced open (full spread + BFS)
                    blipRewinds++;
                    for (size_t q = cpMark; q < claimed.size(); q++)
                    {
                        stamp[claimed[q]] = -1;
                        if (comp[claimed[q]] == compId) comp[claimed[q]] = -1;
                    }
                    claimed.resize(cpMark);
                    forcedOpen = closedStreak - 1;
                    closedStreak = 0;
                    bfsAllowed = true;
                    if (cpZenith)
                    {
                        active.assign(1, pos[start]);
                        level = cpLevel;
                        layerHadAir = false;
                    }
                    else
                    {
                        std::unordered_set<Key, KeyHash> re;
                        bool reAir = false;
                        for (const Key &k : cpLayer)
                            for (int dx = -1; dx <= 1; dx++)
                                for (int dz = -1; dz <= 1; dz++)
                                {
                                    Key bk{k.x + dx, cpLevel - 1, k.z + dz};
                                    if (idx.find(bk) != idx.end())
                                        re.insert(bk);
                                    else
                                        reAir = true;
                                }
                        active.assign(re.begin(), re.end());
                        level = cpLevel - 1;
                        layerHadAir = reAir;
                    }
                    continue;
                }
            }

            bfsAllowed = open;

            std::unordered_set<Key, KeyHash> nextSet;
            bool nextAir;
            if (open)
            {
                nextAir = hypoAir;
                nextSet = std::move(hypo); // full 3x3 footprint
            }
            else
            {
                groundGated++;
                nextAir = false;
                // straight-down drill: only the block directly under each layer block
                for (const Key &k : layer)
                {
                    Key bk{k.x, level - 1, k.z};
                    if (idx.find(bk) != idx.end())
                        nextSet.insert(bk);
                    else
                        nextAir = true;
                }
            }

            active.assign(nextSet.begin(), nextSet.end());
            layerHadAir = nextAir;
            level--;
        }

        // ── cast-out: strip absorbed terrain ───────────────────────────────────
        // On every layer, a natural block is kept only if it is enclosed by this
        // building's unnatural blocks on all four sides of its own layer (an
        // interior floor) or has a mounted block of the building bound to it
        // (torch, rail, sign, ...). Everything else is terrain the descent
        // consumed — unclaim it. Unconditional on purpose: a hillside search can
        // absorb terrain at ANY height and may never commit a ground level at all
        // (it can end on an open-gate all-natural layer), so no zone is safe.
        {
            std::unordered_map<int, std::vector<int>> natsByLevel;
            // per level: unnatural row/column extents for the enclosure ray test
            std::unordered_map<int, std::unordered_map<int, std::pair<int, int>>> rowX; // level → z → min/max x
            std::unordered_map<int, std::unordered_map<int, std::pair<int, int>>> colZ; // level → x → min/max z
            for (int b : claimed)
            {
                int ly = pos[b].y;
                if (isNat[b])
                {
                    natsByLevel[ly].push_back(b);
                    continue;
                }
                auto rIns = rowX[ly].emplace(pos[b].z, std::make_pair(pos[b].x, pos[b].x));
                if (!rIns.second)
                {
                    rIns.first->second.first = std::min(rIns.first->second.first, pos[b].x);
                    rIns.first->second.second = std::max(rIns.first->second.second, pos[b].x);
                }
                auto cIns = colZ[ly].emplace(pos[b].x, std::make_pair(pos[b].z, pos[b].z));
                if (!cIns.second)
                {
                    cIns.first->second.first = std::min(cIns.first->second.first, pos[b].z);
                    cIns.first->second.second = std::max(cIns.first->second.second, pos[b].z);
                }
            }

            for (auto &lv : natsByLevel)
            {
                auto &rows = rowX[lv.first];
                auto &cols = colZ[lv.first];
                for (int b : lv.second)
                {
                    int x = pos[b].x, z = pos[b].z;
                    auto rit = rows.find(z);
                    auto cit = cols.find(x);
                    bool enclosed = rit != rows.end() && rit->second.first < x && rit->second.second > x &&
                                    cit != cols.end() && cit->second.first < z && cit->second.second > z;
                    if (enclosed) continue;

                    bool bound = false;
                    for (auto &d : dirs6)
                    {
                        auto it = idx.find(Key{x + d[0], lv.first + d[1], z + d[2]});
                        if (it == idx.end()) continue;
                        int nb = it->second;
                        if (stamp[nb] != compId || isNat[nb] || !mountedIDs.count(btype[nb])) continue;
                        // only counts if THIS mounted block's actual attachment
                        // (read from its facing/face/attachment state) points back
                        // at this natural cell — not just any adjacent mounted block
                        if (attachTo[nb].x == -d[0] && attachTo[nb].y == -d[1] && attachTo[nb].z == -d[2])
                        {
                            bound = true;
                            break;
                        }
                    }
                    if (!bound)
                    {
                        stamp[b] = -1;
                        if (comp[b] == compId) comp[b] = -1;
                        castOut++;
                    }
                }
            }
        }

        claimed.erase(std::remove_if(claimed.begin(), claimed.end(),
                                     [&](int b) { return stamp[b] != compId; }),
                      claimed.end());
        structBlocks.push_back(std::move(claimed));
    }

    std::cout << "Search found " << compCount << " raw building components" << std::endl;
    std::cout << "Air-density gate restricted " << groundGated << " descents to straight-down" << std::endl;
    std::cout << "Rewound " << blipRewinds << " gate closures shorter than " << REWIND_MAX + 1 << " layers" << std::endl;
    std::cout << "Cast out " << castOut << " absorbed terrain blocks" << std::endl;

    // ── discard pure sandstone / terracotta terrain ───────────────────────────
    // A structure whose unnatural blocks are all a single discardable type (one
    // kind of sandstone or terracotta) is natural desert/badlands terrain, not a
    // build — drop it. Absorbed natural blocks don't count toward uniformity.
    {
        int discarded = 0;
        for (int c = 0; c < compCount; c++)
        {
            int uType = -2; // -2 = unseen, -3 = mixed
            for (int b : structBlocks[c])
            {
                if (isNat[b]) continue;
                if (uType == -2) uType = btype[b];
                else if (uType != btype[b]) { uType = -3; break; }
            }
            if (uType >= 0 && discardableIDs.count(uType))
            {
                structBlocks[c].clear();
                discarded++;
            }
        }
        std::cout << "Discarded " << discarded << " pure sandstone/terracotta components" << std::endl;
    }

    // ── overlap merge ──────────────────────────────────────────────────────────
    // Claimed blocks stay traversable by later searches, so two structures CAN
    // own the same block. Per spec: for every pair of structures sharing blocks,
    // the one that took the most blocks from the other's space (a block's space
    // owner is its FIRST claimer) takes the shared blocks and the whole other
    // structure. Absorption chains, so the final buildings are the connected
    // groups of the overlap graph.
    std::vector<int> par(compCount);
    std::iota(par.begin(), par.end(), 0);
    std::function<int(int)> find = [&](int a) {
        while (a != par[a]) { par[a] = par[par[a]]; a = par[a]; }
        return a;
    };
    {
        std::vector<int> firstIn(n, -1);
        std::unordered_map<int, std::vector<int>> alsoIn; // shared block → later owners
        for (int c = 0; c < compCount; c++)
            for (int b : structBlocks[c])
            {
                if (firstIn[b] == -1) firstIn[b] = c;
                else alsoIn[b].push_back(c);
            }

        // per overlapping pair (lo, hi): how many shared blocks each side took
        // out of the other's space
        struct Taken { long lo = 0, hi = 0; int sampleBlock = -1; };
        std::unordered_map<uint64_t, Taken> pairTaken;
        auto packPair = [](int a, int b) {
            if (a > b) std::swap(a, b);
            return ((uint64_t)a << 32) | (uint32_t)b;
        };
        for (auto &kv : alsoIn)
        {
            int b = kv.first;
            std::vector<int> own = kv.second;
            own.push_back(firstIn[b]);
            for (size_t i = 0; i < own.size(); i++)
                for (size_t j = i + 1; j < own.size(); j++)
                {
                    Taken &t = pairTaken[packPair(own[i], own[j])];
                    int lo = std::min(own[i], own[j]), hi = std::max(own[i], own[j]);
                    if (comp[b] == lo) t.hi++;      // hi reached into lo's space
                    else if (comp[b] == hi) t.lo++; // lo reached into hi's space
                    t.sampleBlock = b;
                }
        }

        int unions = 0;
        for (auto &kv : pairTaken)
        {
            int lo = (int)(kv.first >> 32), hi = (int)(uint32_t)kv.first;
            int winner;
            if (kv.second.lo != kv.second.hi)
                winner = kv.second.lo > kv.second.hi ? lo : hi;
            else // tie (or the shares live in a third structure's space): bigger wins
                winner = structBlocks[lo].size() >= structBlocks[hi].size() ? lo : hi;
            int loser = winner == lo ? hi : lo;
            int rw = find(winner), rl = find(loser);
            if (rw != rl)
            {
                par[rl] = rw;
                unions++;
                Key p = pos[kv.second.sampleBlock];
                std::cout << "  merge pair (comp " << lo << " + comp " << hi
                           << "): " << (kv.second.lo + kv.second.hi) << " shared, e.g. block at ("
                           << p.x << ", " << p.y << ", " << p.z << ")" << std::endl;
            }
        }
        std::cout << "Overlap merge: " << alsoIn.size() << " shared blocks united "
                  << unions << " structure pairs" << std::endl;
    }

    // block → final building root (every structure owning a block shares a root)
    std::unordered_map<int, int> rootOf;
    for (int c = 0; c < compCount; c++)
    {
        int r = find(c);
        for (int b : structBlocks[c])
            rootOf[b] = r;
    }

    // ── connectivity split ─────────────────────────────────────────────────────
    // Cast-out strips the terrain a wandering hillside search used as its bridge,
    // so a merged building can end up as several disconnected islands (two houses
    // fused through since-removed ground, rendered with pure air between them).
    // Re-split every building into its real 26-connected components so only
    // blocks that actually touch share a colour. 26 rather than 6 so stair steps
    // and diagonal roof lines don't over-split.
    {
        std::unordered_map<int, int> splitId;
        int nextId = 0, splitBuildings = 0;
        std::unordered_map<int, std::vector<int>> byRoot;
        for (auto &kv : rootOf)
            byRoot[kv.second].push_back(kv.first);
        std::vector<int> stack;
        for (auto &rk : byRoot)
        {
            int islands = 0;
            for (int b0 : rk.second)
            {
                if (splitId.count(b0)) continue;
                islands++;
                splitId[b0] = nextId;
                stack.assign(1, b0);
                while (!stack.empty())
                {
                    int b = stack.back();
                    stack.pop_back();
                    for (int dx = -1; dx <= 1; dx++)
                        for (int dy = -1; dy <= 1; dy++)
                            for (int dz = -1; dz <= 1; dz++)
                            {
                                if (!dx && !dy && !dz) continue;
                                auto it = idx.find(Key{pos[b].x + dx, pos[b].y + dy, pos[b].z + dz});
                                if (it == idx.end()) continue;
                                int nb = it->second;
                                auto rit = rootOf.find(nb);
                                if (rit == rootOf.end() || rit->second != rk.first) continue;
                                if (splitId.count(nb)) continue;
                                splitId[nb] = nextId;
                                stack.push_back(nb);
                            }
                }
                nextId++;
            }
            if (islands > 1) splitBuildings++;
        }
        for (auto &kv : rootOf)
            kv.second = splitId[kv.first];
        std::cout << "Connectivity split: " << splitBuildings
                  << " buildings were disconnected islands, split into "
                  << nextId << " total buildings" << std::endl;
    }

    // ── discard tiny single-block-type buildings (size <= 5) ──────────────────
    // Runs AFTER the overlap merge so a stray block that shares into a real build
    // has already joined it; whatever is still tiny AND uniform here is noise
    // (a lone unclaimed block is the most common case), not a real build.
    {
        std::unordered_map<int, int> tinySize; // root → block count
        std::unordered_map<int, int> tinyType; // root → type, or -3 = mixed
        for (auto &kv : rootOf)
        {
            tinySize[kv.second]++;
            auto it = tinyType.find(kv.second);
            if (it == tinyType.end()) tinyType[kv.second] = btype[kv.first];
            else if (it->second != btype[kv.first]) it->second = -3;
        }

        std::unordered_set<int> discardRoots;
        for (auto &kv : tinySize)
            if (kv.second <= 5 && tinyType[kv.first] >= 0)
                discardRoots.insert(kv.first);

        if (!discardRoots.empty())
        {
            for (auto it = rootOf.begin(); it != rootOf.end();)
            {
                if (discardRoots.count(it->second))
                    it = rootOf.erase(it);
                else
                    ++it;
            }
        }

        std::cout << "Discarded " << discardRoots.size() << " tiny single-block-type components (<=5 blocks)" << std::endl;
    }

    // contiguous labels for the roots that still own blocks (skip discarded/empty)
    std::unordered_map<int, int> label;
    int buildingCount = 0;
    for (auto &kv : rootOf)
        if (label.emplace(kv.second, buildingCount).second)
            buildingCount++;

    std::cout << "After merge: " << buildingCount << " buildings" << std::endl;

    // final per-coordinate marker prop (the building's colour id for the renderer)
    std::unordered_map<Key, int, KeyHash> markerAt;
    for (auto &kv : rootOf)
        markerAt[pos[kv.first]] = label[kv.second];

    std::cout << "Marking " << markerAt.size() << " building blocks" << std::endl;

    // ── derive output names + marker id ───────────────────────────────────────
    std::string outStem = worldName;
    if (endsWith(outStem, ".world"))
        outStem = outStem.substr(0, outStem.size() - 6);

    int buildingMarkerID = maxBlockID + 1;

    // widen the id/prop field if either the new marker id OR the largest building
    // colour id (stored in prop) no longer fits the original width
    int outIDBytes = ID_PROP_BYTES;
    auto fits = [](int v, int bytes) -> bool {
        if (bytes >= 8) return true;
        return (uint64_t)v < (1ULL << (bytes * 8));
    };
    while (!fits(buildingMarkerID, outIDBytes) || !fits(buildingCount, outIDBytes))
        outIDBytes++;

    // ── write the buildings world (markers substituted in place) ──────────────
    {
        auto wLE = [](gzFile f, uint64_t val, int nb) {
            uint8_t buf[8];
            for (int i = 0; i < nb; i++) buf[i] = (uint8_t)((val >> (8 * i)) & 0xFF);
            gzwrite(f, buf, (unsigned)nb);
        };
        auto enc = [](int val, int nb) -> uint64_t {
            return val < 0 ? ((uint64_t)(-val) | (1ULL << (nb * 8 - 1))) : (uint64_t)val;
        };

        gzFile outGz = gzopen((outStem + "_buildings.world").c_str(), "wb");
        if (customWorld) gzputs(outGz, ("namespace bytes: " + std::to_string(NS_BYTES) + "\n").c_str());
        gzputs(outGz, ("id/prop bytes: " + std::to_string(outIDBytes) + "\n").c_str());
        gzputs(outGz, ("x coord bytes: " + std::to_string(X_BYTES) + "\n").c_str());
        gzputs(outGz, ("y coord bytes: " + std::to_string(Y_BYTES) + "\n").c_str());
        gzputs(outGz, ("z coord bytes: " + std::to_string(Z_BYTES) + "\n").c_str());

        gzseek(gz, binaryStart, SEEK_SET);
        std::vector<uint8_t> buf(BLOCK_SIZE);
        while (gzread(gz, buf.data(), BLOCK_SIZE) == BLOCK_SIZE)
        {
            int off = coordsOff;
            int bx = decodeCoord(readLE(buf.data() + off, X_BYTES), X_BYTES); off += X_BYTES;
            int by = decodeCoord(readLE(buf.data() + off, Y_BYTES), Y_BYTES); off += Y_BYTES;
            int bz = decodeCoord(readLE(buf.data() + off, Z_BYTES), Z_BYTES);

            int outType, outProp;
            auto mit = markerAt.find(Key{bx, by, bz});
            if (mit != markerAt.end())
            {
                outType = buildingMarkerID;
                outProp = mit->second; // renderer reads the building colour id from prop
            }
            else
            {
                outType = (int)readLE(buf.data() + typeOff, ID_PROP_BYTES);
                outProp = (int)readLE(buf.data() + typeOff + ID_PROP_BYTES, ID_PROP_BYTES);
            }

            if (customWorld) wLE(outGz, readLE(buf.data(), NS_BYTES), NS_BYTES);
            wLE(outGz, (uint64_t)outType, outIDBytes);
            wLE(outGz, (uint64_t)outProp, outIDBytes);
            wLE(outGz, enc(bx, X_BYTES), X_BYTES);
            wLE(outGz, enc(by, Y_BYTES), Y_BYTES);
            wLE(outGz, enc(bz, Z_BYTES), Z_BYTES);
        }
        gzclose(outGz);
    }

    // ── write blockIds with the building_marker entry appended ────────────────
    {
        blockIDs.clear();
        blockIDs.seekg(0);
        std::ofstream dst(outStem + "_buildings.blockIds");
        dst << blockIDs.rdbuf();
        dst << buildingMarkerID << "=building_marker\n";
    }

    std::cout << "Building data written to " << outStem << "_buildings.world" << std::endl;

    gzclose(gz);
    blockIDs.close();
    return 0;
}
