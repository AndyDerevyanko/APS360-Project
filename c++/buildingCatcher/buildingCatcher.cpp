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

int main()
{
    std::string worldName, worldBlockIDs, dimension;

    std::cout << "Please enter world file name + extension (ex. myworld_trees.world): ";
    std::cin >> worldName;
    std::cout << "Please enter world block ID list + extension (ex. myworld_trees.blockIds): ";
    std::cin >> worldBlockIDs;
    std::cout << "Please enter dimension (overworld/nether/end): ";
    std::cin >> dimension;

    gzFile gz = gzopen(worldName.c_str(), "rb");
    std::ifstream blockIDs(worldBlockIDs);
    if (!gz || blockIDs.fail())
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
                mountedIDs.insert(numericID);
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
    std::unordered_map<Key, int, KeyHash> idx; // coordinate → block index

    int minY = INT_MAX, maxY = INT_MIN;
    {
        std::vector<uint8_t> buf(BLOCK_SIZE);
        while (gzread(gz, buf.data(), BLOCK_SIZE) == BLOCK_SIZE)
        {
            int type = (int)readLE(buf.data() + typeOff, ID_PROP_BYTES);
            int off = coordsOff;
            int x = decodeCoord(readLE(buf.data() + off, X_BYTES), X_BYTES); off += X_BYTES;
            int y = decodeCoord(readLE(buf.data() + off, Y_BYTES), Y_BYTES); off += Y_BYTES;
            int z = decodeCoord(readLE(buf.data() + off, Z_BYTES), Z_BYTES);

            Key k{x, y, z};
            int index = (int)pos.size();
            pos.push_back(k);
            isNat.push_back(naturalIDs.count(type) ? 1 : 0);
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
    // Cast-out window: on every layer from CASTOUT_RANGE above the committed ground
    // level downward, absorbed naturals that sit outside the building's own walls
    // are consumed terrain and get stripped back out of the component.
    constexpr int    CASTOUT_RANGE = 2;
    // Components this small (a lone torch, a rail) pick a best merge partner even
    // without a shared block type, and skirt clusters this small stay with their
    // parent. Matches the tiny-discard threshold so nothing genuinely attached
    // gets discarded as noise.
    constexpr int    ATTACH_MAX_SIZE = 5;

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
    const int dirs18[18][3] = {
        {1, 0, 0}, {-1, 0, 0}, {0, 1, 0}, {0, -1, 0}, {0, 0, 1}, {0, 0, -1},
        {1, 1, 0}, {1, -1, 0}, {-1, 1, 0}, {-1, -1, 0},
        {1, 0, 1}, {1, 0, -1}, {-1, 0, 1}, {-1, 0, -1},
        {0, 1, 1}, {0, 1, -1}, {0, -1, 1}, {0, -1, -1},
    };

    int groundGated = 0;  // descents the gate forced to straight-down (debug)
    int blipRewinds = 0;  // short gate closures undone by the rewind (debug)
    int castOut = 0;      // absorbed terrain naturals stripped near/below ground (debug)
    int compCount = 0;
    std::vector<int> compGround; // per-component committed ground level (INT_MIN = never grounded)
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

        // zenith gate: a seed sitting in packed terrain starts ground-restricted
        // (no plane BFS), mirroring the per-descent gate below.
        std::unordered_set<Key, KeyHash> seedHypo{pos[start]};
        bool bfsAllowed = regionIsOpen(pos[start].x, pos[start].z, pos[start].y, seedHypo);

        // Gate-closure bookkeeping. The first closed evaluation checkpoints the
        // current layer; a closure that reopens within REWIND_MAX layers is a blip
        // and gets rewound, one that outlasts it commits groundLevel and latches
        // the gate shut for the rest of this building.
        int closedStreak = 0;
        bool committed = false;
        int groundLevel = INT_MIN;
        int forcedOpen = 0; // gate evaluations still forced open after a rewind
        int cpLevel = 0;
        std::vector<Key> cpLayer;
        size_t cpMark = 0;
        bool cpZenith = false;
        if (!bfsAllowed)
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
                if (comp[b] == -1)
                {
                    comp[b] = compId;
                    claimed.push_back(b);
                    layer.push_back(k);
                    if (!isNat[b]) stack.push_back(k); // seed for same-plane growth
                }
                else if (comp[b] == compId)
                {
                    layer.push_back(k);
                }
                // claimed by another building → leave it for the merge step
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
                        if (!isNat[bb] && comp[bb] == -1)
                        {
                            comp[bb] = compId;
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
                    {
                        committed = true;
                        groundLevel = cpZenith ? cpLevel : cpLevel - 1;
                    }
                }
                else if (closedStreak > 0)
                {
                    // blip over: unclaim everything since the checkpoint and redo
                    // those layers with the gate forced open (full spread + BFS)
                    blipRewinds++;
                    for (size_t q = cpMark; q < claimed.size(); q++)
                        comp[claimed[q]] = -1;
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

        // the search ended while inside a short closure — that closure IS the ground
        if (!committed && closedStreak > 0)
            groundLevel = cpZenith ? cpLevel : cpLevel - 1;

        // ── cast-out: strip absorbed terrain near/below ground ────────────────
        // On every layer from CASTOUT_RANGE above ground level downward, a natural
        // block is kept only if it is enclosed by this building's unnatural blocks
        // on all four sides of its own layer (an interior floor) or has a mounted
        // block of the building bound to it (torch, rail, sign, ...). Everything
        // else is terrain the descent consumed — unclaim it.
        if (groundLevel != INT_MIN)
        {
            std::unordered_map<int, std::vector<int>> natsByLevel;
            // per level: unnatural row/column extents for the enclosure ray test
            std::unordered_map<int, std::unordered_map<int, std::pair<int, int>>> rowX; // level → z → min/max x
            std::unordered_map<int, std::unordered_map<int, std::pair<int, int>>> colZ; // level → x → min/max z
            for (int b : claimed)
            {
                int ly = pos[b].y;
                if (ly > groundLevel + CASTOUT_RANGE) continue;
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
                        if (comp[nb] == compId && !isNat[nb] && mountedIDs.count(btype[nb])) { bound = true; break; }
                    }
                    if (!bound)
                    {
                        comp[b] = -1;
                        castOut++;
                    }
                }
            }
        }

        compGround.push_back(groundLevel);
    }

    std::cout << "Search found " << compCount << " raw building components" << std::endl;
    std::cout << "Air-density gate restricted " << groundGated << " descents to straight-down" << std::endl;
    std::cout << "Rewound " << blipRewinds << " gate closures shorter than " << REWIND_MAX + 1 << " layers" << std::endl;
    std::cout << "Cast out " << castOut << " absorbed terrain blocks near/below ground level" << std::endl;

    // ── discard pure sandstone / terracotta terrain ───────────────────────────
    // A component whose unnatural blocks are all a single discardable type (one
    // kind of sandstone or terracotta) is natural desert/badlands terrain, not a
    // build — unclaim it. Absorbed natural blocks don't count toward uniformity.
    {
        std::vector<int> uType(compCount, -2);  // -2 = unseen, -3 = mixed
        std::vector<char> hasUnnat(compCount, 0);
        for (int i = 0; i < n; i++)
        {
            if (comp[i] < 0 || isNat[i]) continue;
            int c = comp[i];
            hasUnnat[c] = 1;
            if (uType[c] == -2) uType[c] = btype[i];
            else if (uType[c] != btype[i]) uType[c] = -3;
        }

        std::vector<char> discardComp(compCount, 0);
        int discarded = 0;
        for (int c = 0; c < compCount; c++)
            if (hasUnnat[c] && uType[c] >= 0 && discardableIDs.count(uType[c]))
            {
                discardComp[c] = 1;
                discarded++;
            }

        if (discarded)
            for (int i = 0; i < n; i++)
                if (comp[i] >= 0 && discardComp[comp[i]])
                    comp[i] = -1;

        std::cout << "Discarded " << discarded << " pure sandstone/terracotta components" << std::endl;
    }

    // ── foundation transfer: bases follow the building standing on them ───────
    // The plane BFS at wall-base level can claim the base ring of a NEIGHBOURING
    // building (reached through a road laid between them). A non-mounted unnatural
    // block directly under a same-component COLUMN of at least two blocks — a wall
    // descending into it — is that component's footing: hand it over. The column
    // requirement matters: a lone fragment resting on top (a detached roof row from
    // a drill-fragmented search) must not peel whole wall columns into itself.
    // Repeats until stable so multi-layer bases propagate downward.
    {
        int transferred = 0;
        bool changed = true;
        while (changed)
        {
            changed = false;
            for (int i = 0; i < n; i++)
            {
                if (comp[i] < 0 || isNat[i] || mountedIDs.count(btype[i])) continue;
                auto it = idx.find(Key{pos[i].x, pos[i].y + 1, pos[i].z});
                if (it == idx.end()) continue;
                int a = it->second;
                if (comp[a] < 0 || isNat[a] || mountedIDs.count(btype[a])) continue;
                if (comp[a] == comp[i]) continue;
                auto up = idx.find(Key{pos[i].x, pos[i].y + 2, pos[i].z});
                if (up == idx.end()) continue;
                int u = up->second;
                if (comp[u] != comp[a] || isNat[u] || mountedIDs.count(btype[u])) continue;
                comp[i] = comp[a];
                transferred++;
                changed = true;
            }
        }
        std::cout << "Foundation transfer moved " << transferred
                  << " base blocks under a neighbouring building" << std::endl;
    }

    // ── skirt split: peel ground-hugging sheets (roads) off buildings ──────────
    // A surface-laid road sits at wall-base level, where the gate is still open,
    // so the plane BFS absorbs it into the house DURING the search — no merge rule
    // can undo that. Fix it geometrically: in the zone y <= ground+1, a non-mounted
    // unnatural block RESTING ON TERRAIN and carrying at most PILLAR_MAX contiguous
    // same-component blocks is sheet material. Ray-cast on its own layer to the
    // nearest load-bearing block in +x/-x/+z/-z (within ENCLOSE_MAX — beyond that a
    // bound is unrelated scenery): enclosed by its own component it is an interior
    // floor and stays; enclosed by another component it is that building's floor
    // (claimed by the wrong search) and transfers over; open on any side it is
    // skirt. Skirt cells flanked by two kept same-component blocks are doorway
    // rows and get rescued. Remaining 18-connected skirt clusters bigger than
    // ATTACH_MAX_SIZE but smaller than the whole component split off as their own
    // component, divorced from the parent so the merge cannot reunite them.
    std::vector<std::pair<int, int>> divorced;
    {
        const int searchComps = compCount;
        constexpr int PILLAR_MAX = 2;  // lamp posts and fences ride along with the sheet
        constexpr int ENCLOSE_MAX = 12; // a bound farther than this is scenery down the
                                        // line (another building), not a wall around this cell

        auto isLoad = [&](int b) { return comp[b] >= 0 && !isNat[b] && !mountedIDs.count(btype[b]); };

        std::vector<char> cand(n, 0);
        std::vector<char> riderFlag(n, 0);
        std::unordered_map<int, std::vector<int>> riderOf;
        std::vector<int> candList;
        for (int i = 0; i < n; i++)
        {
            if (!isLoad(i)) continue;
            int c = comp[i];
            if (compGround[c] == INT_MIN || pos[i].y > compGround[c] + 1) continue;
            auto below = idx.find(Key{pos[i].x, pos[i].y - 1, pos[i].z});
            if (below == idx.end() || !isNat[below->second])
                continue; // sheets rest on terrain — a roof row over air (whose
                          // fragmented search committed a bogus high ground) or an
                          // elevated floor is never skirt, and the bottom cell of a
                          // stacked pillar is the one that drives
            std::vector<int> stack;
            bool tall = false;
            for (int dy = 1;; dy++)
            {
                auto it = idx.find(Key{pos[i].x, pos[i].y + dy, pos[i].z});
                if (it == idx.end()) break;
                int a = it->second;
                if (!isLoad(a) || comp[a] != c) break;
                stack.push_back(a);
                if ((int)stack.size() > PILLAR_MAX) { tall = true; break; }
            }
            if (tall) continue; // a wall column — load-bearing, never sheet
            cand[i] = 1;
            candList.push_back(i);
            if (!stack.empty())
            {
                for (int r : stack) riderFlag[r] = 1;
                riderOf[i] = std::move(stack);
            }
        }

        // per-layer ray maps over load-bearing cells (candidates and riders excluded)
        std::unordered_set<int> candLevels;
        for (int i : candList) candLevels.insert(pos[i].y);
        std::unordered_map<int, std::unordered_map<int, std::vector<std::pair<int, int>>>> rowsAt; // y → z → (x, comp)
        std::unordered_map<int, std::unordered_map<int, std::vector<std::pair<int, int>>>> colsAt; // y → x → (z, comp)
        for (int i = 0; i < n; i++)
        {
            if (!isLoad(i) || cand[i] || riderFlag[i] || !candLevels.count(pos[i].y)) continue;
            rowsAt[pos[i].y][pos[i].z].push_back({pos[i].x, comp[i]});
            colsAt[pos[i].y][pos[i].x].push_back({pos[i].z, comp[i]});
        }
        for (auto &lv : rowsAt)
            for (auto &r : lv.second) std::sort(r.second.begin(), r.second.end());
        for (auto &lv : colsAt)
            for (auto &r : lv.second) std::sort(r.second.begin(), r.second.end());

        // nearest load-bearing block along one ray → (distance, component), or (-1,-1)
        auto nearestBound = [](const std::unordered_map<int, std::vector<std::pair<int, int>>> &lines,
                               int line, int coord, bool below) -> std::pair<int, int>
        {
            auto lit = lines.find(line);
            if (lit == lines.end()) return {-1, -1};
            const auto &v = lit->second;
            if (below)
            {
                auto it = std::lower_bound(v.begin(), v.end(), std::make_pair(coord, INT_MIN));
                if (it == v.begin()) return {-1, -1};
                --it;
                return {coord - it->first, it->second};
            }
            auto it = std::upper_bound(v.begin(), v.end(), std::make_pair(coord, INT_MAX));
            if (it == v.end()) return {-1, -1};
            return {it->first - coord, it->second};
        };

        int keptFloor = 0, transferredFloor = 0;
        std::vector<char> finalSkirt(n, 0);
        std::vector<char> resolvedFloor(n, 0);
        for (int i : candList)
        {
            int x = pos[i].x, y = pos[i].y, z = pos[i].z;
            std::pair<int, int> b[4] = {
                nearestBound(rowsAt[y], z, x, true), nearestBound(rowsAt[y], z, x, false),
                nearestBound(colsAt[y], x, z, true), nearestBound(colsAt[y], x, z, false)};
            bool openSide = false;
            for (auto &bb : b)
                if (bb.first < 0 || bb.first > ENCLOSE_MAX) openSide = true;
            if (openSide)
            {
                finalSkirt[i] = 1; // open on some side — sheet material
                continue;
            }

            // majority component among the four nearest bounds; ties go to the closest
            std::unordered_map<int, int> votes;
            for (auto &bb : b) votes[bb.second]++;
            int win = -1, winV = 0, winD = INT_MAX;
            for (auto &bb : b)
            {
                int v = votes[bb.second];
                if (v > winV || (v == winV && bb.first < winD)) { win = bb.second; winV = v; winD = bb.first; }
            }

            cand[i] = 0;
            resolvedFloor[i] = 1;
            if (win == comp[i]) { keptFloor++; continue; }
            comp[i] = win;
            auto rid = riderOf.find(i);
            if (rid != riderOf.end())
                for (int r : rid->second) comp[r] = win;
            transferredFloor++;
        }

        // a sheet cell flanked on two or more sides by non-sheet load blocks, at
        // least one of them resolved FLOOR, is a doorway row or floor strip inside
        // a wall ring, not road — hand it to a floor flank's component, to a
        // fixpoint. The flanks may belong to DIFFERENT components (a drill-
        // fragmented house scatters them across fragments; a neighbouring search
        // may have claimed this house's floor first): any floor flank's component
        // is a fine home because the merge unites the fragments afterwards. The
        // floor requirement is what keeps this honest — two bare wall faces
        // meeting at an inside corner never swallow the path cell hugging them.
        int rescued = 0;
        const int dirs4[4][2] = {{1, 0}, {-1, 0}, {0, 1}, {0, -1}};
        bool resChanged = true;
        while (resChanged)
        {
            resChanged = false;
            for (int i : candList)
            {
                if (!finalSkirt[i]) continue;
                int flanks = 0;
                std::unordered_map<int, int> floorFlank;
                for (auto &d : dirs4)
                {
                    auto it = idx.find(Key{pos[i].x + d[0], pos[i].y, pos[i].z + d[1]});
                    if (it == idx.end()) continue;
                    int nb = it->second;
                    if (isLoad(nb) && !finalSkirt[nb])
                    {
                        flanks++;
                        if (resolvedFloor[nb]) floorFlank[comp[nb]]++;
                    }
                }
                if (flanks < 2 || floorFlank.empty()) continue;
                int win = -1, winV = 0;
                for (auto &kv : floorFlank)
                    if (kv.second > winV) { win = kv.first; winV = kv.second; }
                finalSkirt[i] = 0;
                resolvedFloor[i] = 1;
                if (comp[i] != win)
                {
                    comp[i] = win;
                    auto rid = riderOf.find(i);
                    if (rid != riderOf.end())
                        for (int r : rid->second) comp[r] = win;
                }
                rescued++;
                resChanged = true;
            }
        }

        std::vector<int> nmCount(searchComps, 0);
        for (int i = 0; i < n; i++)
            if (comp[i] >= 0 && comp[i] < searchComps && !isNat[i] && !mountedIDs.count(btype[i]))
                nmCount[comp[i]]++;

        int splitSheets = 0, splitBlocks = 0;
        std::vector<char> visited(n, 0);
        for (int i : candList)
        {
            if (!finalSkirt[i] || visited[i]) continue;
            int c = comp[i];
            std::vector<int> cluster;
            std::vector<int> stk{i};
            visited[i] = 1;
            while (!stk.empty())
            {
                int b = stk.back();
                stk.pop_back();
                cluster.push_back(b);
                for (auto &d : dirs18)
                {
                    auto it = idx.find(Key{pos[b].x + d[0], pos[b].y + d[1], pos[b].z + d[2]});
                    if (it == idx.end()) continue;
                    int nb = it->second;
                    if (!visited[nb] && finalSkirt[nb] && comp[nb] == c)
                    {
                        visited[nb] = 1;
                        stk.push_back(nb);
                    }
                }
            }
            // a cluster that IS the whole component (a free-standing road) has
            // nothing to split from
            if ((int)cluster.size() >= nmCount[c])
                continue;
            if ((int)cluster.size() <= ATTACH_MAX_SIZE)
            {
                // tiny pads stay with the house — unless a foreign component's load
                // block touches the cluster (a road running past a doorstep stub):
                // then it is road material and must be free to join that road later
                bool foreign = false;
                for (int b : cluster)
                {
                    for (auto &d : dirs18)
                    {
                        auto it = idx.find(Key{pos[b].x + d[0], pos[b].y + d[1], pos[b].z + d[2]});
                        if (it == idx.end()) continue;
                        int nb = it->second;
                        if (isLoad(nb) && comp[nb] != c) { foreign = true; break; }
                    }
                    if (foreign) break;
                }
                if (!foreign) continue;
            }
            int nc = compCount++;
            compGround.push_back(compGround[c]);
            divorced.push_back({c, nc});
            splitSheets++;
            for (int b : cluster)
            {
                comp[b] = nc;
                splitBlocks++;
                auto rid = riderOf.find(b);
                if (rid != riderOf.end())
                    for (int r : rid->second) { comp[r] = nc; splitBlocks++; }
            }
        }

        // torches/rails/signs follow the block they are mounted on when it changed hands
        int remounted = 0;
        for (int i = 0; i < n; i++)
        {
            if (comp[i] < 0 || isNat[i] || !mountedIDs.count(btype[i])) continue;
            auto below = idx.find(Key{pos[i].x, pos[i].y - 1, pos[i].z});
            if (below != idx.end() && !isNat[below->second] && comp[below->second] >= 0 &&
                comp[below->second] != comp[i])
            {
                comp[i] = comp[below->second];
                remounted++;
                continue;
            }
            for (auto &d : dirs6)
            {
                auto it = idx.find(Key{pos[i].x + d[0], pos[i].y + d[1], pos[i].z + d[2]});
                if (it == idx.end()) continue;
                int nb = it->second;
                if (!isNat[nb] && comp[nb] >= searchComps && comp[nb] != comp[i])
                {
                    comp[i] = comp[nb];
                    remounted++;
                    break;
                }
            }
        }

        std::cout << "Skirt: kept " << keptFloor << " enclosed floor cells, transferred " << transferredFloor
                  << " to their enclosing building, rescued " << rescued << " doorway cells" << std::endl;
        std::cout << "Skirt split " << splitSheets << " ground sheets (" << splitBlocks
                  << " blocks) off their parents; remounted " << remounted << " mounted blocks" << std::endl;
    }

    // ── merge v2: geometry-aware union of touching components ─────────────────
    // (face + edge contact, 18 directions, no corner diagonals)
    // Class first: a GROUND SHEET is a component that is FLAT (every column of its
    // non-mounted unnatural blocks is at most 1 thick) AND rests on terrain (at
    // least half of those blocks sit directly on a natural block) — a road, a
    // path, a patio. A big ground sheet and a big non-sheet never merge, even
    // sharing material: that is exactly a cobble road touching a cobble house. A
    // flat component that does NOT rest on terrain (a detached roof sheet over
    // air) is free to rejoin the structure it caps. Additionally, a big component
    // RESTING ON another (two or more blocks directly on top of its blocks) that
    // is not itself terrain-supported merges with it regardless of type — a stair
    // roof shares no block type with the plank walls under it, and neither does a
    // plank upper story with its stone base. Stage 1 (typed): big pairs merge only
    // with a shared unnatural type AND the same ground-sheet class; small
    // components pick ONE best partner per round among type-sharing neighbours —
    // own class first, then highest contact multiplicity — so a path fragment at
    // a doorstep rejoins the path, not the house, and cannot cascade the road
    // into it. Stage 2 (type-free): small leftovers (a lone torch) attach to
    // their best neighbour regardless of type. Divorced pairs (a peeled skirt
    // sheet and its parent) never reunite. A single natural block sandwiched in a
    // straight line between two components that do merge becomes a building
    // block itself.
    std::vector<int> par(compCount);
    std::iota(par.begin(), par.end(), 0);
    std::function<int(int)> find = [&](int a) {
        while (a != par[a]) { par[a] = par[par[a]]; a = par[a]; }
        return a;
    };

    std::vector<std::unordered_set<int>> rootTypes(compCount); // root → unnatural types
    std::vector<long> rootSize(compCount, 0);                  // root → total blocks (incl. naturals)
    std::vector<int> rootThick(compCount, 0);                  // root → max column thickness
    std::vector<long> rootNM(compCount, 0);                    // root → non-mounted unnatural blocks
    std::vector<long> rootTerr(compCount, 0);                  // root → those resting on a natural block
    std::vector<std::unordered_map<uint64_t, int>> rootCols(compCount);
    auto packXZ = [](int x, int z) { return ((uint64_t)(uint32_t)x << 32) | (uint32_t)z; };
    for (int i = 0; i < n; i++)
    {
        if (comp[i] < 0) continue;
        int c = comp[i];
        rootSize[c]++;
        if (isNat[i]) continue;
        rootTypes[c].insert(btype[i]);
        if (mountedIDs.count(btype[i])) continue;
        rootNM[c]++;
        auto bel = idx.find(Key{pos[i].x, pos[i].y - 1, pos[i].z});
        if (bel != idx.end() && isNat[bel->second]) rootTerr[c]++;
        int &t = rootCols[c][packXZ(pos[i].x, pos[i].z)];
        t++;
        if (t > rootThick[c]) rootThick[c] = t;
    }

    auto unite = [&](int a, int b) {
        a = find(a); b = find(b);
        if (a == b) return;
        if (rootCols[a].size() < rootCols[b].size()) std::swap(a, b);
        par[b] = a;
        rootTypes[a].insert(rootTypes[b].begin(), rootTypes[b].end());
        rootTypes[b].clear();
        rootSize[a] += rootSize[b];
        rootNM[a] += rootNM[b];
        rootTerr[a] += rootTerr[b];
        for (auto &kv : rootCols[b])
        {
            int &t = rootCols[a][kv.first];
            t += kv.second;
            if (t > rootThick[a]) rootThick[a] = t;
        }
        rootCols[b].clear();
        if (rootThick[b] > rootThick[a]) rootThick[a] = rootThick[b];
    };
    auto shareType = [&](int a, int b) -> bool {
        a = find(a); b = find(b);
        const auto &sa = rootTypes[a].size() <= rootTypes[b].size() ? rootTypes[a] : rootTypes[b];
        const auto &sb = rootTypes[a].size() <= rootTypes[b].size() ? rootTypes[b] : rootTypes[a];
        for (int t : sa)
            if (sb.count(t)) return true;
        return false;
    };
    auto isFlat = [&](int r) { return rootThick[r] <= 1; };
    auto terrSup = [&](int r) { return rootNM[r] > 0 && 2 * rootTerr[r] >= rootNM[r]; };
    auto groundSheet = [&](int r) { return isFlat(r) && terrSup(r); };
    auto isSmall = [&](int r) { return rootSize[r] <= ATTACH_MAX_SIZE; };
    auto isDivorcedRoot = [&](int ra, int rb) -> bool {
        for (auto &p : divorced)
        {
            int a = find(p.first), b = find(p.second);
            if ((a == ra && b == rb) || (a == rb && b == ra)) return true;
        }
        return false;
    };

    // every contact pair keeps its block-level multiplicity (how many touching
    // block pairs), which ranks candidate partners for small components below;
    // restsOn additionally counts DIRECTIONAL straight-vertical contacts (upper
    // component's block directly on top of the lower's) for the support merge
    std::unordered_map<uint64_t, long> contactCnt;
    std::unordered_map<uint64_t, long> restsOn; // (upper comp << 32 | lower comp)
    std::vector<std::array<int, 3>> sandwiches; // compA, compB, natural block index
    auto packPair = [](int a, int b) {
        if (a > b) std::swap(a, b);
        return ((uint64_t)a << 32) | (uint32_t)b;
    };
    for (int i = 0; i < n; i++)
    {
        if (comp[i] < 0) continue;
        const Key &k = pos[i];
        for (auto &d : dirs18)
        {
            Key n1{k.x + d[0], k.y + d[1], k.z + d[2]};
            auto it1 = idx.find(n1);
            if (it1 == idx.end()) continue;
            int j = it1->second;

            if (comp[j] >= 0)
            {
                if (comp[j] != comp[i])
                {
                    contactCnt[packPair(comp[i], comp[j])]++;
                    if (d[0] == 0 && d[1] == -1 && d[2] == 0)
                        restsOn[((uint64_t)(uint32_t)comp[i] << 32) | (uint32_t)comp[j]]++;
                }
            }
            else if (isNat[j])
            {
                // sandwiched natural block: check one step further in the same line
                Key n2{k.x + 2 * d[0], k.y + 2 * d[1], k.z + 2 * d[2]};
                auto it2 = idx.find(n2);
                if (it2 == idx.end()) continue;
                int m = it2->second;
                if (comp[m] >= 0 && comp[m] != comp[i])
                    sandwiches.push_back({comp[i], comp[m], j});
            }
        }
    }

    long stage1Big = 0, stage1Small = 0, stage2Small = 0, supportBig = 0;
    auto mergeRound = [&](bool typeStage) -> bool {
        bool changed = false;
        std::unordered_map<uint64_t, long> edges; // root pair → contact multiplicity
        for (auto &kv : contactCnt)
        {
            int a = find((int)(kv.first >> 32)), b = find((int)(uint32_t)kv.first);
            if (a != b) edges[packPair(a, b)] += kv.second;
        }
        for (auto &sw : sandwiches)
        {
            int a = find(sw[0]), b = find(sw[1]);
            if (a != b) edges[packPair(a, b)]++;
        }

        // support merge, type-free: a big component resting on another big one and
        // not itself resting on terrain is that building's upper part (a stair
        // roof, a different-material story). A road never qualifies — it rests on
        // terrain even where it crosses a buried footing.
        std::unordered_map<uint64_t, long> vEdges;
        for (auto &kv : restsOn)
        {
            int a = find((int)(kv.first >> 32)), b = find((int)(uint32_t)kv.first);
            if (a != b) vEdges[((uint64_t)(uint32_t)a << 32) | (uint32_t)b] += kv.second;
        }
        for (auto &kv : vEdges)
        {
            int a = find((int)(kv.first >> 32)), b = find((int)(uint32_t)kv.first);
            if (a == b || isSmall(a) || isSmall(b) || isDivorcedRoot(a, b)) continue;
            if (kv.second < 2 || terrSup(a)) continue;
            unite(a, b);
            supportBig++;
            changed = true;
        }

        if (typeStage)
            for (auto &kv : edges)
            {
                int a = find((int)(kv.first >> 32)), b = find((int)(uint32_t)kv.first);
                if (a == b || isSmall(a) || isSmall(b)) continue;
                if (groundSheet(a) != groundSheet(b) || !shareType(a, b) || isDivorcedRoot(a, b)) continue;
                unite(a, b);
                stage1Big++;
                changed = true;
            }

        std::unordered_map<int, std::vector<std::pair<int, long>>> adj;
        for (auto &kv : edges)
        {
            int a = find((int)(kv.first >> 32)), b = find((int)(uint32_t)kv.first);
            if (a == b) continue;
            adj[a].push_back({b, kv.second});
            adj[b].push_back({a, kv.second});
        }
        for (auto &av : adj)
        {
            int r = av.first;
            if (find(r) != r || !isSmall(r)) continue;
            int best = -1;
            bool bestCM = false;
            long bestM = -1;
            for (auto &e : av.second)
            {
                int o = find(e.first);
                if (o == r || isDivorcedRoot(r, o)) continue;
                if (typeStage && !shareType(r, o)) continue;
                // pure-mounted fragments (a lone torch) have no shape of their own —
                // any partner is a class match and multiplicity decides
                bool cm = rootNM[r] == 0 || groundSheet(r) == groundSheet(o);
                if (best < 0 || cm > bestCM || (cm == bestCM && e.second > bestM))
                {
                    best = o;
                    bestCM = cm;
                    bestM = e.second;
                }
            }
            if (best < 0) continue;
            unite(r, best);
            (typeStage ? stage1Small : stage2Small)++;
            changed = true;
        }
        return changed;
    };
    while (mergeRound(true)) {}
    while (mergeRound(false)) {}
    std::cout << "Merge stage 1 united " << stage1Big << " big same-class pairs and attached "
              << stage1Small << " small fragments (typed)" << std::endl;
    std::cout << "Merge stage 2 attached " << stage2Small << " small fragments (type-free)" << std::endl;
    std::cout << "Merge united " << supportBig << " big resting-on pairs regardless of type" << std::endl;

    // naturals sandwiched between two components that DID merge become building blocks
    std::unordered_map<int, int> sandwichAssign; // natural block index → a component it joins
    for (auto &sw : sandwiches)
        if (find(sw[0]) == find(sw[1]))
            sandwichAssign[sw[2]] = sw[0];

    // ── discard tiny single-block-type components (size <= 5) ─────────────────
    // Runs AFTER the merge on purpose: the air-density gate fragments ground-level
    // structures (a path run, or a block touching a house only on a diagonal edge)
    // into size-1 pieces, and the merge above stitches those pieces back together
    // first. Only what is still tiny here is genuine noise. Any *merged* building
    // with 5 or fewer total blocks (natural + unnatural) that are all the exact
    // same type is unclaimed. Naturals count toward both size and uniformity.
    {
        std::unordered_map<int, int> tinySize; // root → block count
        std::unordered_map<int, int> tinyType; // root → type, or -3 = mixed
        auto tally = [&](int root, int type) {
            tinySize[root]++;
            auto it = tinyType.find(root);
            if (it == tinyType.end()) tinyType[root] = type;
            else if (it->second != type) it->second = -3;
        };
        for (int i = 0; i < n; i++)
            if (comp[i] >= 0)
                tally(find(comp[i]), btype[i]);
        for (auto &kv : sandwichAssign)
            tally(find(kv.second), btype[kv.first]);

        std::unordered_set<int> discardRoots;
        for (auto &kv : tinySize)
            if (kv.second <= 5 && tinyType[kv.first] >= 0)
                discardRoots.insert(kv.first);

        if (!discardRoots.empty())
        {
            for (int i = 0; i < n; i++)
                if (comp[i] >= 0 && discardRoots.count(find(comp[i])))
                    comp[i] = -1;
            // drop sandwiched naturals whose merged building was just discarded
            for (auto it = sandwichAssign.begin(); it != sandwichAssign.end();)
                if (discardRoots.count(find(it->second)))
                    it = sandwichAssign.erase(it);
                else
                    ++it;
        }

        std::cout << "Discarded " << discardRoots.size() << " tiny single-block-type components (<=5 blocks)" << std::endl;
    }

    // contiguous labels for the roots that still own blocks (skip discarded/empty)
    std::unordered_map<int, int> label;
    int buildingCount = 0;
    auto labelOf = [&](int root) -> int {
        auto it = label.find(root);
        if (it != label.end()) return it->second;
        return label[root] = buildingCount++;
    };
    for (int i = 0; i < n; i++)
        if (comp[i] >= 0)
            labelOf(find(comp[i]));
    for (auto &kv : sandwichAssign)
        labelOf(find(kv.second));

    std::cout << "After merge: " << buildingCount << " buildings" << std::endl;

    // final per-coordinate marker prop (the building's colour id for the renderer)
    std::unordered_map<Key, int, KeyHash> markerAt;
    for (int i = 0; i < n; i++)
        if (comp[i] >= 0)
            markerAt[pos[i]] = label[find(comp[i])];
    for (auto &kv : sandwichAssign)
        markerAt[pos[kv.first]] = label[find(kv.second)];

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
