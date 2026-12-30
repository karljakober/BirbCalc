# How BirbCalc works

Detailed notes on every part of the app: which game systems it models, the formulas (ported from the game code where possible), how suggestions are ranked, and the known approximations. For setup see the [README](../README.md).

## Reading the save
The game writes every save twice, about once a minute: to IndexedDB and to Local Storage, each with a revision number. If the IndexedDB connection breaks mid-session, the game carries on with Local Storage only and says nothing. `birb_save.py` reads both and uses the higher revision, the same rule the game uses when it starts. The Local Storage copy reaches the disk in batches, so in that state the app can be a few minutes behind. When the main save is over 5 minutes behind the copy, the page says so and asks you to restart Birb. Files are opened so that the game can still delete or replace them during a read.

## After a game update
```
python tools/extract_assets.py "C:/Program Files (x86)/Steam/steamapps/common/Birb/birb.exe" game_assets
node tools/extract_game_data.js game_assets/assets data/game_data.json
```
Then cross-check the costs against the bundle. These read the bundle with their own regexes, separate from the extractor, and print only mismatches:
```
python -I tools/check_talent_costs.py game_assets/assets/game-*.js data/game_data.json
python -I tools/check_echo_costs.py data/game_data.json game_assets/assets/game-*.js game_assets/assets/maps-*.js game_assets/assets/main-*.js
python -I tools/check_mine_costs.py game_assets/assets/main-*.js data/game_data.json
```
`check_talent_costs` lists computed-cost talents as NOT_LITERAL (the Spirit chain, Mine-currency, Echo and Archivist's Branch); `check_echo_costs` covers the Echo ones.
The Portal block is content-anchored: the `{stability:{cost:15,requires:[]},…}` node table, the `=["feather_echo",…]` and `=["twin_grain",…]` lists, the `{harvest:{cost,growth,max},…}` shop, and English names from the `$2` switch tables or `key:["Name","Desc"]` entries. It warns if a name stays unresolved.
Finally run `python -X utf8 tools/audit_goals.py`. The `unlock-step` lines are normal; anything else needs a fix.

**Adding a new upgrade, talent or shop.** Every step listed as "buy now" has to be affordable together with all the others:
- A goal says what it costs in `extra`: `currency` + `cost`, or `spend` (`{currency: amount}`) when it takes several currencies. Several levels: also `level_costs` + `lvl_from` (and `level_spend` for several currencies), so it can be cut to fewer levels. Something that only has to be held gets `not_spent`.
- `apply_final_budget` then goes through all buy-now goals in ranking order and cuts or postpones ("Next after …") what no longer fits. It runs before the `group_*` functions, which may only combine goals that are still buy-now. Never name a "(later)" item in a buy-now step.
- `audit_goals.py` checks this on the save and on 24 random mixes of balances. It reports `OVER BUDGET`, purchases without a known cost, and titles naming a level the step doesn't cover.

The extractor relies on markers in the minified code (for example `,fw=[`, `const SB=[`, `,kB=[`, `,JB=[`). A big update may rename these, and the markers will need updating.

## Nest suggestions
`nest_model.py` ports the game's twig estimator: twigs/s = min(chop damage/s, tree regrowth/s) × twigs per hit.
The app spends your current twigs greedily on whichever Nest purchase adds the most twig income per twig: Twig Value, Peck Rate, Peck Power, or the tree box line (normal, then specialized, then quadruple, then expansion). It lists those as "Do now".
It also shows the next unaffordable purchase, the Nature upgrades (Living Hedges, Stone Paths, Golden Glade) and progress toward the next Nest tier.
The plan assumes you're on other maps, where the Red Panda chops at 0.55× speed (game `applyBackgroundCompanionWork`; needs its Assist mode and Nest II). So Peck upgrades, which only speed up your own chopping in the Nest, aren't suggested, and more trees only count while the Red Panda is short of trees. Until the Red Panda works without you, the plan counts your own chopping instead.
Twigs per hit include Forest Management, quest twig bonuses and active Nest fish buffs. Only the community goal's twig bonus is missing (it isn't in the save).

**Riverside, Sawmill and Carpenter's Clearing** (`carpentry_model.py`, from the game's z4/u4 builders and maps constants).
- **Gates:** all three need Nest IV and Evolution VI. While an area is gated it shows as one "Unlock …" roadmap goal that lists every item, its effect and its cost. Once it opens, every item gets its own goal with a per-item lock ("Unlock X (after Y)").
- **Riverside:** Wood Workshop, Pollinator Garden, Compost Bin, Riverside Grove ×4, Hatchery Nursery, Reinforced Beds/Rows ×3 (planks, need the Sawmill and a Workbench) and Covered Storage ×3 (wood + planks). Steps are named after the tab the game lists them in: "Nest projects" for what's paid in planks (Reinforced Beds/Rows, Covered Storage, Carpenter's Clearing buildings), "Nest shop" for the rest.
- **Sawmill:**
  - Forest Management (×1.08 twigs per level), Timber Recovery and Precision Cutting, using the game's softcap cost series.
  - The plank workshop (600 wood, once Forestry and Timber are both 5).
  - Workbench II/III (Sawmill skill 20/40) and 15 tool tiers.
  - Advanced Sawmill (needs skill 50, Workbench III and all tools; it opens the Carpenter's Clearing). Sawmill Efficiency was removed on Dec 25.
- **Clearing:** needs Workbench III, Tools 15/15 and Advanced Sawmill.
  - Seven buildings, paid in planks over 3 stages (30/70/100%), each with the buildings it needs first.
  - Seven companion homes with permanent bonuses, which count only once all 3 stages are built (`cpm.home_done`): gull fishing speed +25/25/50% and the Nest River route for that gull, Parrot/Crow XP +10%, Dave speed +5%, and a mitosis cap of 32 sparrows (no Sparrow XP).
  - Planks per wood include the Woodpecker's sawing level (√level), its Rebirbs, Legacy projects and Sawmill skill 100+ (`cpm.planks_bonus`), for your own sawing too. The dock's hybrid slots come from the save (`dockSlotsUnlocked`).
  - **Seagulls at the Nest River:** the seagull plan offers the route to each gull whose home is finished. It has only river and freshwater fish plus Willow Carp and Heartwood Sturgeon, and only takes River and freshwater bait. The Specialist's daily legendary counts towards missing legendaries. When only new species are left and a day of hunting new shinies would add more Aquarium points, the plan hunts shinies (no bait, on every open route).
- **Grain Silo:** twig buys here go through the Silo check. Pollinator Garden's permanent +25% seeds and popcorn is weighed against the temporary Silo dip.
- **Not valued:** decorations and Legacy (after the Pavilion) aren't valued yet.

**Nature, Cooperation and Interior.**
- **How Nature is valued:** by the Red Panda's income while you're away, so Stone Paths (+50% Red Panda speed) counts in full.
- **Prerequisites:** a parent says what it's needed before and the combined gain (Stone Paths → Golden Glade). A locked child shows as "Unlock X (after Y)".
- **Broken chains:** Sunflower and Desert parents only count if their own chain reaches the root (game `isChainConnected`). Permanent nodes like Scout Gull or Collared Dove survive an Evolution, but the nodes above them don't. Their children stay locked until the missing ancestors are re-bought, and the app plans that path.
- **Flowering Shore** shows once fish breeding is unlocked.
- **Grain Silo:** twigs paid for Nature items and Cooperation still count for it.
- **Cooperation** (game `d_desert_cooperation_*`) needs Evolution 5, Nest III, Parrot Rebirb II and Dave. Training also needs Field Notes. In order: Golden Fertilizer (×1.25 → ×2.5 twigs, Golden Popcorn), Collection Post (+pickups per Dave peck, twigs), Companion Nutrition (×Dave & Seagull XP, seeds), then Training Grounds (Parrot SP +10% per level, seeds, up to 999 levels). Banquet isn't buyable in this build.
- **Interior** items are one purchase each:
  - Flock Table (100T seeds): +5% Parrot damage at each Dave Seed Training milestone 50/65/80/95/110.
  - Provisions Pantry (750M Golden Popcorn, after Training Grounds): +50% Training SP bonus.
  - Project Bookcase (1K wood, needs the Carpentry Workshop at Evolution VI).
- **Seed costs** for Cooperation and Interior are only checked, never spent.

## Dec 25 2026 patch coverage

- **Archivist tree**: once Archivist's Branch is owned, its free root Echo Field is main goal step 1. The other 41 talents and the 7 Echo shop levels are one roadmap goal that names the next ones to open and every later one with its cost and lock. Free upgrades (cost 0) used to be dropped; now they show as "Buy X (free)" and skip the Rebirb hold. About 52 other `d_archivist_*` ids in the bundle belong to the retired Echo Grove (tree version 1): the game refunds them on load (`hT` migration), so they're not listed.
- **Nest River fishing**: Willow Carp and Heartwood Sturgeon (`exclusiveLocation: "nest-river"`) only bite when Birb fishes in the Nest, from the river bank or bridge (game `ty`/`getCurrentFishingLocation`). The Nest River pool is only river and freshwater fish plus those two, so it's also a smaller, faster pool for river fish. The fishing model plans both locations (`fm.locations`, `catch_table(..., loc)`), and goals and gear lines say "at the Nest River" when that's where to fish. Before this, the two fish were wrongly put in the Bridge pool.
- **Woodpecker road**: the Sawmill, AUTO included, only saws while you're in the Carpentry workshop room (game `OE`: workshop map only, 1 board per second). The Woodpecker saws or chops while you're away, offline too. It starts working at Workbench II + Sawmill skill 20 (game `QL`: `workbenchLevel >= 2` and XP ≥ `Fb(20)`, or Carpenter's House I complete). Workbench II itself needs skill 20, so in practice it arrives with Workbench II. `cpm.woodpecker_road` simulates the road: saw boards to skill 20, buying tool tiers that open on the way, then saw the planks for Workbench II and buy it. The goal shows the total wood, boards, twigs and time in the workshop.
- **Locked talents**: any locked talent that no planner mentions gets an "Unlock X (after Y)" roadmap goal with its cost, e.g. Lunar Compass → Legend Beacon → Seagull Rebirb Amplifier.
- **Portal tree**: `data/game_data.json` → `portal` holds the 18 Portal I nodes and 8 Portal II nodes, all paid in Corrupted Feathers. The locked Portal goal lists the whole tree. Only nodes on the board with all parents owned can be suggested (game `Be`/`Ki` visibility). The `shop` block (Corrupted harvest, Persistent fissures, Reality anchor) is dead data: the game keeps those levels but no run reads them and nothing sells them, so they aren't suggested. The permanent feather upgrades that do work are Popcorn Mult (3.5^(level−1) feathers, ×2 each), Stability Mult (4^(level−1), +50% each) and Last Reflection (500). Retired nodes (`memory`, `roots`, `depths`, `heart`) and the retired Interior Armory aren't listed.
- **Nest twig plan**: the greedy Nest plan ranks twig buys by the Red Panda's income while you're away (`Nest.income_rate`), with no guess about time spent in the Nest. Stone Paths competes with Twig Value. Nature items whose parent is in the plan say "right after X", the "have" text shows your full balance and what the plan spends first, and Cooperation twig levels say when they share the same twigs.
- **Woodpecker Rebirbs** (game `Zh`/`_h`/`ed`): Rebirb n → n+1 costs 500 + 50·n Woodpecker XP (5 per tree chopped, 1 per log sawn; leftover XP carries over), keeps both levels and adds +0.25% wood and planks. It needs a working Woodpecker, not Carpenter's House I. Until Rebirb 5 the app says when to press REBIRB (or how long until the next one, from measured XP). Rebirb 5 opens AUTO, so then one goal says to turn it on, and after that nothing is shown.
- **Nest projects main goal** (`_projects_goal`): from a working Woodpecker on (with Nest IV and Evolution VI), one Main goal covers the Carpenter's Clearing until everything in it is built. First it names the next step that opens it (Workbench III, tools 15/15, Advanced Sawmill). Then it lists every stage you can start with your planks, cheapest project first, since projects build side by side. A stage under construction (`colony.constructions`; its planks are already spent) isn't suggested again: the goal shows the time left. With too few planks it says how many to saw. The tooltip has every remaining project and the wood that takes. The buildings no longer get their own steps in the list.
- **Woodpecker main goal**: the road to a working Woodpecker (Workbench II + skill 20) is a Main goal until it's unlocked. Its title is the next concrete step (buy a tool tier / Workbench II, or saw N boards in the workshop for it, with minutes of AUTO). The tooltip has the whole road: boards, wood, AUTO time and twigs. The twig estimate falls back to the Red Panda's rate until twig income is measured.
- **Riverside gates**: the Compost Bin needs one plot with Quad Planting (4 trees), on any plot (game `treeBoxes.some(isQuad)`). Riverside Grove needs Quad Planting on all 16 main plots. The Compost Bin's lock lists the steps (Unlock Quad Planting, then one Quad Planting). Unlock Double/Quad Planting gets its own goal, valued by the first planting it opens, since it adds no twig income by itself.
- **Echo Seeds main goal**: the Echo Flowerbed (above the Sunflower tree, Archivist view) pays 1 Echo Seed per tick (2 with Fertile Flowerbed) and spends 1T Sunflower Seeds per tick (game `rIe`, `Lo` = 1e12; Nature's Subsidy doesn't cover it). It runs while you stand in it, or anywhere once Echo Gardener is owned and its auto toggle (`echoGardenerAuto`) is on. Echo Sunflowers give 1 Echo Seed each per 5 s on any map at no Seed cost (game `oIe`; Bee Visit +25%). Because every flowerbed tick costs 1T Sunflower Seeds, the goal buys in a fixed value order and saves up for each step: Echo Sunflowers lvl 1 → Fertile Flowerbed → more Echo Sunflower levels while each pays back within 1 h (`SF_PAYBACK_H`) → Twin Roots → Echo Gardener. While it runs, other Echo Seed buys wait for it (`apply_seed_order`), and the shared budget leaves them alone. The Echo Popcorn goal's buy-now list doesn't spend Echo Seeds. It says the flowerbed is limited by Sunflower Seed income and ends when Echo Gardener is bought. The auto toggle is a separate Echo Field suggestion (`apply_gardener_toggle`), shown only when your setting is the wrong one. Running, the Gardener spends 1T Seeds every second you have them, so it eats all your Seed income. It should be OFF while any Sunflower Seed goal is still saving up (Nature's Subsidy needs you to hold the price, e.g. 100T for Living Roots), or while draining to ~1T would cut held-Seed bonuses (Seed Synergy, Dune Bloom) by 5% or more and the flowerbed would add under 25% to your Echo Seed income. It's ON only when nothing needs the Seeds and Echo Seed buys remain.
- **Multi-level buys**: talents with several levels (e.g. Seagull Rebirb Amplifier), the Mine tree's Abyssal Forge and Abyssal Treasure, Cooperation levels, Riverside Grove, Covered Storage, Reinforced Beds/Rows, Lens Polish, the Portal's Popcorn/Stability Mult and shop levels say what level to buy up to, not one level at a time. Every step with levels ends the same way: "→ lvl 10/10 (+9 levels)", also "(+1 level)" (`mark_levels`). The goal counts as done at that level. When several buys share a currency, the shared budget trims each plan to what fits together and rewrites the cost text. The final budget then checks every currency of every step together (see "After a game update"); endless Twig Value levels that take over 2 h to pay back come after the one-time buys. Riverside Grove counts all your twigs and says so when it can't be bought in full together with that plan. Plank items stop at your Workbench level.
- **Hand-collecting Echo Popcorn**: in game `z3`, purple popcorn spawns and is collected only while you're in the Echo Field, until Persistent Echo (the retired v1 mushroom nodes no longer count). So once Echo Field is owned, one to-do (main goal step 1 before the Portal) says to collect there by hand. It lists what's affordable now, the full road to Persistent Echo with costs (Echo Flowerbed is added for the Echo Seeds; the game's extra requirements such as Golden Ascension, Golden Plume and Longer Echoes are included), side speed-ups and the Echo shop levels, including the Golden Feather Echo Popcorn Mult/Chance. "Buy now" spends the Echo Popcorn and Echo Seeds on hand, cheapest purchase first, across the shop levels, the next road talent and the side speed-ups. It names the level to buy up to (e.g. Echo Value → lvl 7), not one level at a time. Golden Feather levels stay in the shared Feather budget. It goes away when Persistent Echo is bought. `_path` now follows `treeRules.extraRequires` for every tree.
- **Echo Field**: a roadmap goal lists the buys to Archivist's Branch (it needs Golden Reserve, Evolution VI and the Archivist's Book from Floor 9). Once it's open, the 42 Echo upgrades are listed like other tree upgrades, including the extra-requirement nodes.
- **Portal**: it opens only after you feed the Passage Refuge monster 100B Echo Popcorn once (`expedition.hasFedRefugeMonster`, which needs the Echo Field). Then come the first run, the next survival milestone (2, 3, 5, 10, 15 and 20 min in Portal I), the buffs for a run and what to spend Corrupted Feathers on.
- **Parrot after the Portal** (`parrot_done`): from the first Portal run on, goals that only make the Parrot stronger are dropped: Forge, Parrot SP training and spending, Expedition hybrids, moving the Totem deeper, and the artifact section. Contracts with a Parrot buff only show when you already have the fish, for the reputation. Floors, bosses, sacrifices, Parrot Rebirbs and the Mine stay, because they open other things.
- **Portal runs** (`portal_model.py`): only popcorn, move speed and pickup range buffs from active fish and the active Nest hybrid work inside, each at half its bonus (game `RF`/`IF`: 1 + (mult − 1)/2). Aquarium, talents, gear, Golden Popcorn and Echo Popcorn don't count. The model steps a Portal I run every half second with the game's drain, recovery, spawn, run-shop and reward formulas. How fast Auto picks popcorn up is a fit to a 2D run of the game's steering on the island (about ±10%). It tries every set of owned non-shiny fish with every owned hybrid, and ranks feather buys by the gain in feathers per hour and survival time per feather spent. Shard Stride, Echo Arc and Reflective Reserve aren't simulated there. Once Portal II is open the buffs are picked for Portal II instead, with `run2()`: a fit of run time and feathers to `tools/portal2_sim.py`, a 2D run with golden popcorn, embers, heat and the whole tree owned (one fit per milestone reached, since each one moves heat; typically 1–3% off the simulator). Two real runs: 9:17 and 197k feathers against 9:54 and 206k simulated, then 13:45 and 336k against 13:26 and 304k. A third lasted 20:10 for 519k against about 18:00 and 381k, so long runs come out too short in the simulator; the cause isn't known yet. Before the tree is finished the Portal II numbers only rank the buffs.
- **Sparrow**: Rebirbs go to 100. Feed XP is ×(1+1.9·√Rebirbs), so ×20 at 100. After Rebirb 36 (when the spawn bonus is maxed), a Rebirb only makes feeding cheaper.
- **Target levels**: Training Grounds (Seeds menu) shows "→ lvl N (+k levels), aim for lvl T": N is as far as your balance goes, T is the last level that costs at most 2 h of seed income.
- **Popcorn tab steps** are merged per popcorn type (Popcorn, Golden Popcorn, Echo Popcorn).
- **Sawmill final levels** (`cpm.sawmill_plan`): Forest Management, Timber Recovery, Precision Cutting and the tools each show one goal that names only the levels you can buy now (the next one when you can't afford any), like every other upgrade, and is done at that level. The details give the final level worth buying at today's income and what the rest costs. At the final level the goal stays hidden until higher income raises it.
  - Forest Management / Timber Recovery: T is the last level that costs at most 2 h of wood income.
  - Precision Cutting: the same 2 h limit on both wood and twig income, scaled down once a level adds less than 8% planks (each level adds a flat +10% of the base).
  - Tools: T is the highest tier today's Sawmill skill and Workbench allow (15 at most; all 15 are needed for the Advanced Sawmill).
  - All of them share one pool of wood, twigs and planks. An open Workbench claims first, then tools, then the cheapest wood level. Before the Sawmill workshop, Forest Management and Timber Recovery go to 5 first and 600 wood is held back for the workshop. After it, the wood for the planks of the next Reinforced Rows and Beds level is held back, since those multiply popcorn and seeds. That wood also gets first claim in the shared wood budget, ahead of buys like Project Bookcase.
- **Sawmill**: the plank workshop goal ranks high and lists what it opens, each with its own remaining requirement. While Sawmill skill is below 5 there's a hand-sawing to-do: the number of boards and strokes to reach skill 5 (770 XP, 2 strokes per 1-wood board, 10 XP per plank), plus what speeds it up. Before skill 5 that's only the Project Bookcase (+25% XP) and a production-bonus fish, because tools and Workbench II open at skill 10/20. After skill 5, AUTO saws 1 wood/s, but only while you're in the Carpentry workshop room. Reinforced Rows/Beds goals say how many planks to saw and how much wood that takes (1 wood → min(3, Workbench) × (1 + 0.1·Precision Cutting) × 2.5^(tools/5) planks, game `wb`). Sawmill Efficiency is gone. Advanced Sawmill (skill 50, Workbench III, 15 tools) opens the Carpenter's Clearing. Skill goes past 99, building costs are the new ones, and each building stage shows its build time.
- **Parrot**: the SP goal says which skill to set Auto-upgrade to.
- **Shiny Hooks**: once Echo Field is owned, the Fish Market's Abyssal Workshop gets goals in order: Abyssal Workshop, Hook Memory, Prismatic Lens, then 5 Lens Polish levels. Crafting each species' Shiny Hook isn't valued yet.
- **Echo shop levels**: Echo Value, Resonant Field, Echo Popcorn Mult and Chance (after Echo Field); Clone Duration and Capacity (after Echo Birb); Echo Sunflowers (after Echo Seed Generator).
- **Shiny hunting**: a Fish Market contract that wants shiny bridge fish gets a Birb setup, a time estimate and a bait amount. The chance per catch is the game's own Fishdex shiny formula: base 2e-5 (1e-5 for legendary/mythic) × Aquarium shiny multiplier × pity × Prismatic Badge × Lake Guardian × shiny bait × Legend Lure, soft-capped above 10%, then × the contract shiny buff. Pity, 1 + (catches since your last shiny ÷ 2000)², is integrated over the hunt and resets after ANY shiny, so a target that is 4% of your catches needs about 25 shinies per copy. Each setup is tried with the matching shiny bait (it filters the pool exactly like the type bait, multiplies shiny chance and uses 1 bait per catch) and without. The goal shows the faster one, the bait to buy (sized to the hunt), and the time with the normal bait. If you can't afford the shiny bait for the whole hunt, it suggests the normal bait. Left out: Moonlit Waters, which resets with every shiny, and Shiny Hooks. Expedition-floor shinies are Seagull-only, so bait doesn't apply.
- **Auric Bargain**: when you own it, every Golden Popcorn talent and shop level costs max(1, floor(75%)), as in the game's `getDiscountedUpgradeCost`. Cooperation nodes don't get the discount.
- **Not modelled yet**: Nest River fishing, Mythic Chests, the Fish Market redesign.

## Expedition suggestions
`expedition_model.py` holds the game's progression rules. The app suggests:
- **The next boss to beat.** The Floor 2 Witch drops the Legendary Key, which unlocks the Desert Tree.
- **Reaching the next floor.** Its portal only stays open while that floor's boss is dead.
- **Parrot Rebirbs.** I needs Floor 3 and Evo IV+, II needs Floor 6, III needs the Archivist. Each also shows the cost of the SP-sacrifice reset.
- **The castle monster.** It can only be rescued after the Archivist (Floor 9) is beaten, and it unlocks Evolution VI.

The **⚔️ Expedition bosses** panel shows live respawn countdowns for each boss and elite group from your save. Bosses respawn after 8 min and elites after 5, halved with Parrot Rebirb II. Floor 10 has three bosses, one per area, and the game counts their kills apart from Floors 1–9 (`nightQuestStats`).

## Sparrow and Seagull suggestions
`companions_model.py` ports the Sparrow and Seagull rules.

**Sparrow feeding.** XP per second = feed% × min(seed income × XP per seed, ¼ of the XP for the current level). The feed % directly sets how fast the flock levels. The app suggests 100% whenever that costs at most half your seed income.

**Resonance.** Draining sparrow XP adds Resonance, which multiplies popcorn and seeds. It's logarithmic and resets on Evolution.

**Rebirb planning.** When the flock is at max size, the app compares two plans:
- Rebirb now: drain the surplus XP first, because rebirbing wipes it.
- Keep feeding the max-size flock for a while, then drain down to the rebirb level and rebirb.

It keeps banking only while the Resonance gain per hour beats what a rebirb cycle gives per hour. It also suggests turning Auto-Rebirb on or off to match (unlocked at 5 rebirbs, and pointless past 36). It suggests Auto-Mitosis whenever that's unlocked.

**Seagull.** Rebirb as soon as you meet the requirement (the save calls it `migrationCount`). Levels up to the requirement are cheap and the bonuses are permanent. It shows the next Rebirb milestone, an ETA from your measured Seagull XP, and Auto-Rebirb at 50 Rebirbs.

## Going for: Popcorn, Expedition, Portal or Fishing
The header's selector says what you're pushing (`focus_model.py`; stored in `data/app_state.json`, put in the save copy as `GOAL_KEY`). "Everything" is the balanced list.
- **One number per goal** (`Roles.value`) ranks fish and hybrids:
  - Popcorn: popcorn, Golden Popcorn, feather and seed buffs multiplied together with fixed weights (an assumption).
  - Expedition: the strongest boss the Parrot model beats.
  - Fishing: real fish per hour, including the game's 0.2 s minimum reel time, plus a little for XP/Moneta.
  - Portal: Corrupted Feathers per hour from the run simulator. Once every Portal II milestone and upgrade is done (`ptm.record_mode`), only survival time is left, so it uses move speed × pickup range, which ranks sets the way `tools/portal2_sim.py` does.
- **Set up for ...**: the best fish you own (copies kept for crafting excluded) plus the best hybrid you own. Shinies are only suggested for Portal record attempts.
- **Catch ... for a better set**: fish you don't own that improve the set by at least 5% and take at most 100 h.
- **Ranking**: steps in the goal's categories get +25, its own set and hybrid +40.
- **Contracts**: a contract's value is scaled by how well it fits the goal. Speed contracts are valued by the fish per hour they really add on top of your reel fish and running contracts. Below 12% nothing hunts fish for them, seagulls included.
- **Expedition** brings the Parrot upgrades back after the Portal (they're dropped otherwise).
- **Portal shinies**: in record mode the last shiny copy of each fish in the Portal set isn't suggested for donating, and contracts that would take it say so. This applies whatever goal is selected.

## Fish breeding suggestions
`breeding_model.py` ports the Nest's Lineage Lake.

**Unlock.** It needs Evolution 5, 600 Aquarium points and 1M twigs. While you're saving for it, the Nest plan holds those twigs back, because no twig-income upgrade is worth more.

**Hybrids.** Breeding two owned fish consumes both and costs Moneta. The hybrid is a **permanent** version of a buff that stacks with your normal fish buffs. Only the active hybrid counts.
- Since the Dec 25 patch the two parents **must have different effect types** (a fish's breeding effect can differ from its catch buff). The hybrid gives both: the dominant parent's buff in full, and the other's at the rarity share (20% common up to 100% legendary).
- Mythic breeding: with a mythic parent, a mythic or legendary partner gives a 5% or 2% chance of a mythic hybrid.
- Shiny hybrids get ×1.25.
- The dominant parent is a coin flip, so the app suggests two of the same species.
- Rarity odds depend on the parents' rarities, plus a bonus if they share a biome.

**Lineage.** Breeding the same pair again and choosing FUSE adds lineage points (10 for common up to 100 for legendary). At 100 points the hybrid goes up one rarity, up to legendary.

**Legacy hybrids.** Since the Dec 25 update, two fish with the same buff can't be bred (`bm.can_pair`), but existing same-buff hybrids (e.g. Midas Fish + Midas Fish) keep working (`bm.is_legacy`). A legacy main hybrid is never suggested for replacing: no new main pair is suggested, and a new hybrid that would need its slot gets "Press Discard". A legacy Expedition hybrid can still be replaced by a much stronger one, with a warning that it's permanent.

**What the app suggests.** It picks the pair with the best expected boost, weighted towards popcorn, then seeds, then feathers. It never uses fish you still need for an uncrafted rod, hook or lure. It then tracks forming, hatching and fusing.

**Hatch time.** It ranges from 5 min (common) to 6 h (legendary). Each Birb catch takes off 1s, 2s for the same biome and 5s for the same species. A shiny catch takes off 40%.

**Expedition.** Parrot damage, HP, skill-point and other Parrot buffs come only from fish caught by fishing on Expedition floors. Once you own some, they show up as breeding options.

**Fishing for better parents first.** Before suggesting a new pair, the app checks fish you have no spare copy of (copies kept for crafting don't count as spare). If catching one or both parents takes at most 100 h of your own fishing in total (90% odds, the app's "long shot" limit) and makes the hybrid at least 5% better, the goal becomes "catch X first, then breed X + Y". It takes the quickest pair within 5% of the strongest one, and still names the pair you could breed now. Fish on floors you can't reach, or only worth farming once Hook Memory is unlocked, don't count. Re-breeding a pair to FUSE is unaffected.

**When a breed is suggested.** A breed is only suggested when it improves a hybrid you'd actually use:
- **Main hybrid:** a new pair has to beat your active main hybrid's weighted value. Re-breeding the active pair to FUSE is suggested only while that pair is still breedable, since same-effect pairs are blocked since Dec 25.
- **Expedition hybrid:** if re-breeding its own pair can FUSE it to more than the best new pair gives on average, the app suggests the FUSE, or catching the parents first. A different pair would only replace it.
- **New Expedition pair:** suggested only if it's at least 50% likely to roll better than the one you keep.
- **All Floor 1–9 bosses beaten:** the Expedition hybrid is marked optional, because while it's active your main hybrid's buff is off.

**Hybrid slots.** You start with 1 slot. A 2nd (the reserve slot) opens at 1,000 Aquarium resonance, which is your Aquarium points, and Construction Dock stages 1 and 3 in the Carpenter's Clearing add one each (5 slots in total). Only the active hybrid's buff counts. When a hatched hybrid would overflow your slots, the game asks you to Discard it or Replace one you have, and the hatch goal says which button to press:
- **Replace** when the new hybrid beats the old one on the same buff. Keeping the old one gains nothing.
- **Discard** when the new one is weaker on the same buff, or worth less overall.
- **Don't claim yet** when the two buff different things, both are worth keeping, and you're within 100 points of 1,000 resonance. The hybrid can wait in the incubator, though that blocks the next breeding.

A separate goal tracks progress to 1,000 resonance while you have a hybrid.

**One hybrid per goal (3+ slots, or a goal is selected).** With all 5 slots you can keep one each for Popcorn, Portal, Fishing, Expedition and the Mine, and switch for free. The selected goal comes first, then the main hybrid, then the rest. A goal counts as covered when its hybrid gives at least 60% of what the best pair you could breed gives at legendary. When a hatched hybrid doesn't fit, the one that isn't the best for any goal is replaced; legacy hybrids are never offered.

**Expedition hybrid (2nd slot).** With 2+ slots and your main hybrid as good as it gets, the app suggests breeding an Expedition hybrid for the spare slot. Switch to it before a boss push and back afterwards; switching is free.
- Pairs are ranked by the Parrot model: the expected gain in the strongest boss you can beat, over the rarity roll and the dominant-parent coin flip. Damage and attack speed both scale DPS; HP and regen scale their own stat.
- Mixed pairs, for example a damage fish + an HP fish, usually win because the hybrid gives both buffs.
- When slots are full, a new Expedition hybrid is only compared with your Expedition one, and a new economy hybrid only with your economy ones. While the Expedition hybrid is active, the main-hybrid plan still uses your economy hybrid.

## Desert and Golden Popcorn suggestions
`desert_model.py` ports the Desert popcorn and Golden Popcorn rules.

**Spawning vs collecting.** Desert popcorn spawns at your normal field speed: Faster Popcorns, Respawn Mult and Quantum Corn, with Dave's rebirbs standing in for Sparrow prestige. Once your spawn upgrades are maxed, it refills faster than you can collect it. So spawn-rate upgrades such as Bloom Netting add almost nothing, while chance and per-drop multipliers scale your income directly. Desert popcorn spawns only while you're in the Desert, unless Dave collects it for you.

**Golden chance.** 5%, plus 2.5% for each chance upgrade.

**Golden popcorn per drop.** Start with the Golden Popcorn Value level × Rebirb-shop Golden Popcorn Mult × fish buff. Then multiply, rounding down after each step:
- ×2 Treasured Harvest
- ×1.5 Gold Rush
- ×1.5 Signal Smoke
- ×(1 + L/3) Gilded Margins
- × Dune Bloom (based on your seeds)
- ×1.35 Bloom Reservoir
- × Dave
- ×3 Bountiful Harvest
- × Feathered Harvest (based on your feathers)
- ×2 at Evolution 6

**Other golden boosts.**
- Sandstorm: 30s long, with an 840s cooldown, then a 0.01%-per-second chance while you're in the Desert. During a storm every popcorn is golden.
- Gourmet: 25% of golden popcorn count double.

**Desert upgrade ranking.** For every reachable Desert or Spirit upgrade, the app works out the cheapest path of missing prerequisites. It then scores the path as weighted gain divided by the hours of your measured income needed to afford it.
- Gain is ln(multiplier) per stream. Weights: popcorn 1, Golden Popcorn 0.9, seeds 0.8, feathers 0.7. Parrot damage and HP get 0.6 and 0.5 while bosses remain, and less after that.
- Each upgrade you can buy now gets a goal, credited with the best path it leads to.

**Manual farming (until Dave).** No companion collects Desert popcorn until you buy Dave (DAVE, 15M Golden Popcorn). Until then Golden Popcorn only comes in while you're in the Desert yourself. So:
- The app measures your Golden Popcorn per hour **of Desert play**, not per hour of real time. It only counts save-to-save steps (at most 10 minutes apart) where your Golden Popcorn went up, across all saved history.
- Every Golden Popcorn time estimate (Desert goals, paths, paybacks) is hours of active Desert farming. If the app hasn't seen you farm the Desert yet, there's no estimate, and the top Desert goal tells you to farm a few minutes with the app open.
- Dave is valued as making Golden Popcorn come in while you're away (weight 1.5), not as a flat multiplier.
- **🧭 What to play** now weighs the Desert against fishing and the Expedition. It picks the Desert when your best-ranked Golden Popcorn buy is closer than the next fishing or Expedition milestone, since that time pauses the other two.
- Once Dave is owned, Golden Popcorn goes back to the normal real-time rate.

**Automate the Desert (road to Dave).** Dave is the only thing that collects Desert popcorn for you. The game only runs the Desert popcorn spawner in the background once you own Dave, and offline Desert collection also needs Desert Core. The app plans the fastest route to Dave, in hours of manual Desert farming, and puts it near the top of the list:
- Before each step on Dave's prerequisite path, it checks every Golden Popcorn booster. That includes Golden Popcorn Value levels, Treasured Harvest, and boosters behind a short chain of Golden Popcorn prerequisites, such as Signal Smoke. It buys a booster first if that shortens the whole remaining trip.
- The prerequisite path is re-picked after every buy, because Dave can be reached through either Tackle Crate or Signal Smoke.
- The goal shows the next buy, the first 10 steps with the time each is reached, and the total compared with buying only the path. With your save it's about 124 h, against 570 h buying only the path.
- **🧭 What to play** puts this first. Only dailies you can still finish before the reset come ahead of it, and it mentions a fishing quick win under 20 minutes.
- **Golden Popcorn Mult (Rebirb shop, opened by Gilded Catalyst).** ×2^(level − 1) Golden Popcorn, so level 1 is only an unlock step at ×1. It's paid in Golden Feathers (100Q, 100Q, 252Q, 635Q, 1.6Qi … ×2.52 per level, max 7). Because feathers come in passively, the road buys each level the moment your feathers allow, even partway through saving for a Golden Popcorn step. It has its own goal too, which goes straight to level 2 when you're at 0. Feathers also pay for the other Rebirb-shop upgrades, so those compete with it.
- **Short Golden Popcorn gaps (before Dave).** A Golden Popcorn buy that's under 10 min of Desert farming away becomes an action: "farm ~N min of Golden Popcorn, then buy X". With manual income, the popcorn never arrives unless you're in the Desert.
- **Golden Popcorn is earmarked for the road.** Any other Golden Popcorn buy (Spirit Shell/Scouting, Nest Shore/Glade, …) drops to the bottom with "Wait until after Dave" and how long it would delay Dave (cost ÷ your current Desert rate, since spending now pushes the whole road back). Upgrades on the road say which step they are, and the road's next buy isn't listed twice.
- The Desert rate is stored as Desert collections per hour (Golden Popcorn ÷ modelled Golden Popcorn per collect at that moment). That keeps it accurate right after you buy a booster.

**Golden Popcorn: where to spend.** One goal compares every Golden Popcorn purchase you can make now. That covers Desert upgrades, Spirit levels, Golden Popcorn Value, Auric Silo and the Nest's Shore and Glade. For anything that raises Golden Popcorn income it shows payback time = cost ÷ (golden popcorn per hour × (multiplier − 1)).

## Quest Merchant suggestions
`quest_model.py` ports the Quest Merchant. Nothing appears until you've bought the Desert upgrade *Quest Merchant* and the merchant has started tracking.

**Daily quests.** You get three a day, and they reset at UTC midnight. Progress counts from the moment of the reset. Each completion adds its reward **permanently** and stacks every time (for example +1% popcorn per Garden Cleanup). Unfinished dailies are lost at the reset.

That makes dailies the top priority. Each one shows:
- your progress and how long until the reset;
- a time estimate, from your measured kills/min per floor (and that enemy's share of the floor's kills) or from the boss respawn timer;
- a warning if it can't be finished before the reset.

Dailies rank higher the closer the reset gets. Each one also says when it counts toward a main quest.

**Main quests.** These are one-time permanent Expedition bonuses, some of them multiplicative. They count your lifetime kills and boss clears. All 19 come from the game data.
- **Every open main quest is a goal.** Each is ranked by how much its reward raises the stat. Additive rewards share a pool with your earlier quest bonuses, so +175% SP on top of +525% is worth +28%.
- **Boss-kill quests** (Chieftain's Fall: 5 Frogfolk Chieftain kills → +175% SP; End the Feast; Horror Encore …) become "Kill the X now" when that boss is up and you've beaten it before. Otherwise they show the respawn-timer time estimate, plus grinding time if the boss isn't beaten yet.
- **Quests on floors you haven't reached** are listed as one locked goal per floor. The "Reach Floor N" goal says which quests it opens, and "Beat the Floor N boss" says which quest it counts toward.

Quests complete automatically in game, and the checklist ticks them off from the save.

## Parrot strength and "What to play"
`parrot_model.py` estimates what your Parrot can handle, and how long grinding takes to get there.

**Stats (from the game code).**
- Max HP = (100 + HP skill) × multipliers.
- Damage = (100 + Damage skill) × multipliers.
- Regen = Regen skill × multipliers, halved while in combat.
- Forge gear multiplies directly: Beak → damage, Armor → max HP, Aura → regen. A common level 1 Beak is ×0.1 damage, so early gear levels matter a lot.
- Equipped artifacts add % stats: +12% of the artifact's stats per infusion level, at most 2 copies of one artifact.
- 1 SP = 1 skill point. Parrot level gives no stats.
- A Parrot Rebirb resets level, XP and skills. It doubles SP gain (×4 and ×8 after later rebirbs).

**Enemies (from the game code).**
- Health = depth band (5 bands per floor) × floor multiplier (F2 ×1,200, F3 ×250K, and so on).
- Bosses get ×8.8 × 2.76^(floor − 1).
- Attack ≈ health ÷ 25.

**Assumption (not in the code).** Both sides hit about once a second. The Parrot wins against health H if (H ÷ 25 − in-combat regen) × H ÷ damage ≤ max HP. A fight must also end within 30 s (normal) or 120 s (boss) of damage, so endless regen-tanking doesn't count. New SP goes to the HP / Damage / Regen split (in 10% steps) that beats the toughest enemy.

**How long grinding takes.** SP income assumes you always farm the deepest band you can survive. It's calibrated to the SP/min the game measured for you, and grows as the Parrot gets stronger. Whenever a boss's clear count goes up, the app records the boss health your Parrot could beat at that moment in `data/parrot_calib.json`. From then on it uses that as the real requirement for that boss.

**New sections in the app.**
- **🧭 What to play:** Expedition or fishing. Expedition comes first if grinding can get today's dailies done before the reset. Otherwise the app picks whichever side's next milestone is closer: a boss or floor on one side, a rod or new species on the other.
- **📅 Daily quests:** dailies now have their own section. Each one says whether the Parrot is strong enough, how much SP and grinding it needs if not, and warns you to skip one that can't be finished before the reset.
- **Expedition goals:** a goal to spend unspent SP (in the best HP / Damage / Regen split). The sacrifice goals now show the grinding time they cost while the Parrot is weak.

## Rebirb and Golden Cascade
`rebirb_model.py` ports the popcorn Rebirb payout and Golden Cascade from the game code.
- **Payout** = popcorn held ÷ 1000 × multipliers. That's linear in the popcorn you're holding when you Rebirb, so saving popcorn raises it directly. The multipliers:
  - (playtime mult, max 10) + (More Feathers − 1)
  - ×3 Golden Harvest, ×2 Rebirb Manipulation, × quest feather bonus
  - × feather multiplier (fish buffs, active hybrid, aquarium bonus, equipped tackle) × Evolution count (from Evolution 2) × Auric Rebirb × Golden Ascension
  - × Gilded Flight: +5% per Golden Echo collected since the last Rebirb, max 50%. A Rebirb uses them up
  - ×1.25 in a multiplayer room that is public or has 2+ players. The save doesn't show whether you're in one (nor does anything else on disk, and the game's network connections look the same either way), so the header has a **👥 Multiplayer** switch. It's off by default and remembered in `data/app_state.json`; it only changes the Rebirb payout
- **Golden Cascade** pays 0.1% of your **best** Rebirb payout per second, forever. That's 3.6 × best per hour, and it's most of your feather income. A Rebirb below your best adds nothing to it.
- **What a Rebirb resets.** Popcorn goes to 0 and every P-tree upgrade is wiped, including **Golden Popcorn Value and Auric Silo**, which you paid for in Golden Popcorn. Golden Popcorn, feathers and the Rebirb shop are kept.
- **When to Rebirb (assumption).** Each run starts from ~0 popcorn, so your best grows fastest if you Rebirb at about e (2.7) × your best payout. Below that, a "Save popcorn" goal shows the target and how long it takes at your popcorn income. At or above it, a "Rebirb now" goal shows the payout and the new cascade rate.
- **Spending popcorn.** When a Rebirb is due, popcorn purchases and the Golden Popcorn P-tree upgrades are held "after Rebirb". Otherwise, popcorn purchases show how many feathers of payout they cost.
- **Road to Dave: Rebirbs are planned, not assumed.** Feathers for Golden Popcorn Mult come from the cascade, and Rebirbs bring them sooner. But every Rebirb wipes Golden Popcorn Value, so feathers aren't free for the road. At each step where the payout would beat your best by 1.5× or more, the road simulates the rest of the trip both with and without Rebirbing now, and Rebirbs only if that reaches Dave at least 2% sooner.
  - A second pass re-runs the road at the same Rebirb times, skipping Golden Popcorn Value levels that wouldn't pay back before the next wipe. The faster of the two plans is kept.
  - While a road exists, the Rebirb goal follows it. It says either "Next Rebirb in ~X of Desert farming", "Rebirb now", or "Hold the Rebirb until Dave", and shows how much Golden Popcorn rebuying Golden Popcorn Value will cost.
  - The road assumes popcorn keeps coming in at your measured rate after a Rebirb. In reality Popcorn Value resets too, so the next Rebirb comes a bit later than planned.
- **Golden Popcorn Value goal.** This goal is always shown once the Desert tree is open, including at level 0 right after a Rebirb. It lists how many levels you can afford now, the Golden Popcorn gain, and the rebuy cost.

## Grain Silo
With the Nest's Grain Silo, popcorn AND seed gains are multiplied by 1 + 3.7 × log10(T ÷ 50,000 + 1).
- **Since the Dec 25 build**, T is the **peak** twigs you've held (`nest.resources.twigsPeak`, game `max(twigs, twigsPeak)`). Spending twigs doesn't lower it, so twig buys aren't marked "hold twigs" any more. The info goal shows the multiplier from your peak.
- **Older builds** (saves without `twigsPeak`): T was held twigs plus twigs invested in Cooperation, Interior and twig Nature items. There, a twig-income upgrade worth +g% only beat holding when its cost ≤ twigs held × ln(1 + g), and the app still applies that rule to those saves.
- **Nest plan reserve.** The Twig Value / Nest plan holds back twigs for unlocks worth more than twig income: the fish breeding unlock and, before you own it, Cooperation's Collection Post. Collection Post opens Companion Nutrition and Training Grounds (Parrot SP).

## Active / AFK mode
The header has a **🎮 Active / 😴 AFK** switch and an hours box (default 7, 1–16; stored in the browser). AFK mode is for leaving the game running while you sleep. It hides "What to play" and shows **😴 Before you sleep** (`gen_afk`), in order:
- **Keep the game running.** It can be hidden or minimized: the game's clock runs in a background worker (every 250 ms instead of 16 ms) and still simulates gulls, Parrot fights, Auto-Fishing and popcorn. The twigs, Field Notes SP and cultivation credit only covers time it couldn't simulate, or time while the game was closed. (Read from the game code, not timed on a PC.)
- **Tonight's activity**, whichever moves the main goals more:
  - Expedition SP farm: the deepest spot whose enemies have ≤60% of the health your Parrot can beat, so it survives unattended. Uses the SP/min at that spot; the Parrot won't push deeper on its own, so no growth trend. Main goal weighted ×1.5.
  - Bridge auto-fishing toward the next rod.
- **Its setup.** Expedition: Auto-attack and spend SP. Fishing: Auto-Fishing, gear, eat reel buffs, and enough bait for the night (with Moneta cost).
- **Automation.** Popcorn Auto-collect, Sparrow/Seagull/Dave auto toggles, seagull routes and gear, low gull bait.
- **Fish Market buffs** that help tonight's activity.
- **Rebirb** if due, and everything affordable now.
- **Ready when you wake**: goals whose ETA falls inside the night.

**Bait sizing (AFK).** The night targets the rod fish with the longest grind. Bait is sized to the catches needed to finish it with 90% odds (`fm.casts_for`), not the whole night, because auto-fishing keeps using bait after you have the fish. It's capped by your Moneta, with the expected catches with and without bait. Gulls share your bait stock; the AFK list says which bait they'll burn after their target is caught.
**No gear flip-flopping.** `best_setup_for` prefers your equipped rod tier, bait, hook and lure unless a change is >3% better per slot (`fm.STICKY`), so near-equal lures (Basic/Advanced/Pro often tie) stop swapping.
Not modelled: the Parrot Totem (needs 3 Parrot Rebirbs) for fighting while you fish elsewhere.

## Fishing prerequisites
Hook and lure goals follow the game's gates: the previous hook (`requiredHookId`, e.g. Gold → Diamond → Ancient), rod tier (`rodTierRequired`; lists the rods to craft to reach it), fishing level, Aquarium, and evolution (hidden until reached). A blocked item says "Unlock X (after Y + a tier-8 rod)", lists the steps first, ranks lower, and can't be "do now". Its prerequisite says what it's needed before. If a cost fish can't be caught yet, the goal says why (rod tier too low, Expedition fish for seagulls only).

**Echo Sunflowers first (after Echo Gardener).** Echo Sunflower levels are the only buy that raises Echo Seed income directly (+720/h per level, ×1.25 with Bee Visit). A level of cost C adding r/h goes first when C < S·r/(R+r), with S the rest of your Echo Seed spending and R today's Echo Seeds/h, i.e. when it gets the rest bought sooner (`echo_sf_plan`). Other Echo Seed buys rank after it, or wait when the next level is under 2 h away; the Echo Field main goal's buy list follows the same order.

**Fish-cost Desert buys** (Dune Scouts: 1 Mythic Mariana Phantom) say where the fish bites, the best own gear, the odds and the time for 90% odds, and the Seagull route if there is one. Over 100 h it's marked a long shot and ranked lower.

**Hook Memory.** The Fish Market workshop talent (after Abyssal Workshop) gives one target fish +0.01% roll weight per other fish you catch while it can bite (+0.02% with Prismatic Lens, +0.002% per Lens Polish), reset when you catch it (game `qN`/`GN`). `fm.hm_casts` solves the growing hazard for 90% odds. A fish counts as a Hook Memory target when the bonus at least halves its time (`HM_MIN_SPEEDUP`), which in practice means 1-in-100K-or-rarer fish you need once. Before Hook Memory is unlocked, goals that farm only such fish (Aquarium bait groups, Vigil Woods mythics, Dune Scouts' Mariana Phantom) say "(after Hook Memory)" and wait, and the unlock goal lists what it speeds up. Once owned, their times assume Hook Memory, the Floor 2/4/6 Phantoms get by-hand goals, and a "set Hook Memory to X" step picks a target in the pool you're fishing for your next rod: a fish you still need that bites with the same spot, rod and bait (`hm_rod_targets`). The fastest one the bonus at least halves wins, else the rarest one. The Craft rod goal names it too. Only when no rod fish is yours to catch does it pick the fastest target anywhere. A target that's already building a bonus in that pool is kept. The Prismatic Lens and each Lens Polish step say how many hours their bigger gain saves across those hunts, and rank higher the more they save. Running Fishing Luck contract buffs (uncommon+ weight ×(1 + sum)) count in one-off rare-fish times for the hours they have left (`fm.luck_buffs`, `fm.casts_segments`). Reel-speed buffs barely matter at this point: a catch is a fixed 0.5 s cast plus a reel the game floors at 0.2 s.

**Vigil Woods (floor 10) fish are caught by hand.** Seagull routes only go to Expedition floors 1, 2, 4 and 6, so Vigil Woods fish (Night mode, needs Parrot Rebirb III and floor 10 reached; game `sn`, `aQ`) only come from your own casts there. For a rod cost (the Omega rod's 30 Branch Dragonfish) the rod goal picks the best owned rod/hook/lure for that floor's pool (`fm.expedition_setup_for`; no bait helps there, Shiny Expedition Bait only raises shiny odds) and estimates the time for 90% odds. Floor-10 species not yet in the Aquarium, with no copy and none held for a rod, get one "Vigil Woods: catch N new species by hand" goal. Moon Serpent and Lake Guardian are 1-in-millions mythics, so that goal is a low-ranked long shot. `next_rod` skips evolution-locked rods. Sunflower/desert upgrades already followed parents, evolution, nest tier and Parrot Rebirb gates.

## Fish Market
`market_model.py` + `gen_market` (unlocked by the 700-point Aquarium milestone).
- **Contracts.** For each offer and accepted contract, BirbCalc values the buff in hours saved toward your main goals:
  - Parrot regen/HP/damage: how much sooner the next boss can be beaten with the buff on (Parrot model with the buff).
  - Parrot SP / attack / move speed: extra SP while farming.
  - Fishing speed/luck: fishing time saved. Shiny chance and fishing XP count as minor.
- **When to claim.** A buff starts when you claim.
  - **Stat buffs** (damage/HP/regen) are claimed now if the next boss is reachable within ~80% of the buff's duration with the buff. The buff keeps running while you grind and lowers the SP you need.
  - **Holding:** a stat buff is held ("claim later") only when the fight is further away than the buff lasts.
  - **Other buffs:** claim when you'll use them.
  - **Buff slots** (3 at reputation 3, 4 at 5; the same cap as accepted contracts). When they're full, a ready contract says when the first slot frees (which buff, at what time). If its value beats the weakest running buff's remaining value, it says "claim now, replacing X" instead (the game lets you swap one). A claim that would take the last slot warns when another accepted contract is worth more and is ready or under 2 h of fishing away.
  - **AFK mode** lists ready contracts under "Claim before sleeping". Finished contracts with a fishing or shiny buff that won't help tonight are left out, because the timer starts when you claim. Other buffs that won't help get "turn in for the reputation".
- **Reserved fish.** Claiming takes fish from your inventory even if they're reserved for a rod/hook/upgrade. BirbCalc only counts spare copies as ready and warns otherwise.
- **Seagulls** target fish for accepted contracts; shiny Expedition fish, which only gulls can catch, come before everything else. Offers show their daily-refresh countdown, slot limits (2, 3 at rep level 3, 4 at level 5) and the 3 h accept cooldown (it starts only when you abandon a contract).
- **Reputation** goal per level; a low-priority shiny-bait pick (the fish type with the most housed species missing a shiny).
- Active Fish Market buffs now count in the Parrot model (damage/HP added to the quest bonus, regen ×(1+v)).
- Parrot offers and the Odd Key have no purchase path in this game build.

## Parrot SP growth
Deep enemies take many hits, so kills per minute scale with damage. `parrot_model.kill_speed` assumes ~75% of each kill is spent hitting (the rest is travel), so kill speed scales with enemy health ÷ damage, capped at 6×. More SP → more damage → faster kills → more SP. **Measured growth trend.** `IncomeTracker.sp_trend` fits SP/min = e^a · (total SP)^α over your active farming steps from the last 6 h (idle steps dropped, reset at a Parrot Rebirb). On your save α ≈ 0.76: income grows almost in proportion to total SP. Every Parrot ETA (bosses, sacrifices, market buffs) uses the higher of the model and this trend, trusted up to 1000× the SP total it was fitted on. With it, Anubis went from ~32 h to ~1.8 h of active farming. Before that, the kill-speed change alone For the live save this took Anubis from "over 200 h" to ~93 h.

## Seagulls: what each should hold
The right-hand column has a **🐦 Seagulls** section, made by `seagull_model.py`. It shows only the gulls you've unlocked: 1 at first, 2 from Seagull Rebirb 3, and 3 from Rebirb 30.
- **Each card** shows the recommended rod, bait, hook, lure and doctrine. Anything that differs from what the gull holds now is highlighted, with the current item beside it.
- **Targets** come first from fish you still need for your next rod (even one still behind an Evolution, e.g. Echo's Expedition fish) and unlocked upgrades, then from species missing from the Aquarium. Each target shows its chance per gull catch.
- **Search.** The app tries every combination of owned rod, bait you have in stock, unlocked hook and lure, and doctrine (Balanced or Hunter). It uses the same catch table as your own fishing.
- **Doctrines** (from the game code):
  - **Hunter** rerolls 72% of below-rare catches and keeps the better one, but fishes 1.3× slower.
  - **Training** rerolls 56% of rare-or-better catches and keeps the worse one, so it's suggested only when nothing is left to target.
  - **Rare Routes** adds a 15% reroll, Seagull Rebirbs up to 95%, and **Gull Sonar** rolls every catch twice and keeps the rarer fish.
- **Gull 3** is the Specialist. It only catches rare or better, fishes 2.5× slower, and always uses Balanced, so it's planned with a rare+ pool.
- **Splitting targets.** One-off targets (a single new species) are spread across gulls. Multi-count crafting needs stay on every gull.
- **Bait** is shared and used up per catch; the card shows how much is left.
- **Routes.** With Scout Gull, each gull can also fish an Expedition floor you've reached (Floors 1, 2, 4 and 6). Those routes fish ×1.18 / 1.22 / 1.28 / 1.34 slower and catch only that floor's Expedition fish, by their catch chance and the rod's tier gate. Bait does nothing there, so none is used. Tackle Crate, once owned, adds a full below-rare reroll there. The card shows the best route per gull. Expedition fish missing from the Aquarium are targets: 1.5 for a Parrot buff, 2 for a popcorn/seed/Golden Popcorn buff.
- **Evolution vs rod focus.** The planner compares the next Evolution-road boss ETA with the next rod's fishing ETA. If the boss is closer (within 1.5× of the rod time), Parrot-buff Expedition fish rank above crafting fish, weighted by buff size (regen/HP/damage/SP full, attack speed 0.8, move speed 0.4). Otherwise crafting fish come first. The section shows which focus is active and why. Parrot buffs work from a fish-buff slot; housing the fish adds Aquarium points and Expedition-biome tiers (+2% Parrot damage each).
- **No churn.** On near-ties a gull keeps its current route and gear (a 1% preference per matching slot).
- **Limits.** The modest effects of forecasts, the hook's catch speed and the Specialist's daily legendary (Mariana Phantom on Floor 4) are left out.

## Mine (Crow Cave)
The Mine is the Crow's cave under Expedition Floor 1 (`mine_model.py`, data from the game's Mine tree list).
- **Opening it.** Needs Parrot Rebirb II and Feather Punch, Feather Armor and Parrot Aura each at Epic V (or legendary), then breaking the bars at the dungeon entrance. Until then there's one goal with a ✓/✗ checklist and a preview of the Mine tree.
- **Areas.** "Mine: beat the Area N giant ore" (minecart, 60 seconds) lists what the win unlocks: Legendary gear levels, the Desert tree's Mine upgrades and Mine tree nodes. The first win opens the Treasure Room.
- **Mine tree.** All 23 nodes (Crow Rebirb, Precise Peck, Rich Vein … Deep Rebirb). Each is a buy goal with its Brute Ore or Gold Ore cost, or a locked goal naming what it waits for: its parent, a giant-ore area, Deep Mine or the Floor 8 boss. Nodes without a listed price use the game's area/branch formula.
- **Crow Metal Drain / Metalwork.** This game version has Metalwork in the Parrot Forge switched off (`isCrowForgeMetalworkAvailable()` returns false), so the app suggests nothing for it. The extractor records the flag (`treeRules.metalworkAvailable`). Once a game update turns it on and you re-run the extractor, goals appear for Armor Plating, Core Edge and Aura Rivets, each opening at Legendary V of its gear piece.
- **Shop.** Ore Value, Mining Power and Charged Strike use the game's own cost tables.
- **Value model** (`mine_model.MineStats`, `mine_values` / `apply_mine_value`). Ports the game's ore HP per area, reward per ore (value × area multiplier × rarity reward × ore HP), rarity odds per area with the survey guarantees, Crow hit speed (crow level, rebirbs, Peck Rhythm/Unbroken Rhythm/Work Pulse, speed above the 0.18 s cap turning into damage), damage per hit (Mining Power 1.1^lvl, area milestones, tree damage nodes, crow rebirbs, the Precise Peck / Charged Strike / Seismic cycle) and the gap between ores. Each Mine purchase gets:
  - its extra Brute Ore/h in your current area, scaled to what you really earn. The app logs "ore earned this collapse run" next to the model's estimate and uses the ratio; this covers Birb's clicks, golden veins and buffs.
  - its share of the next giant. The giant check follows the game's damage code: Crow pecks every max(0.18 s, interval) with every 4th one charged (3 + min(3, Charged Strike − 1), +3 with Seismic Strike), plus Birb's auto-mine (one hit per Crow interval worth 0.3 × 0.28 / interval of a plain Crow hit), over ~59 s, against the giant's HP with a 5% margin. If an upgrade closes x% of the missing damage (log scale), it gets x% of the extra income from farming the next area.
  - a payback time, which sets its rank. The shared Brute Ore budget spends on the best payback first.
- **Area milestones** (`mine_model.milestone_state`). Each area has 4 milestones for damage dealt to its normal ores, at 20/45/70/90% of 12 × [10,15,20,30,40,50,60][area] × clamp(area,1,4) ore-HP units. Each pays a Brute Ore lump and gives +4% mine damage in that area, giant fight included. The app shows the next one for the area you farm, with an ETA from the measured damage rate (logged as `minedmg`). The giant goal says how many the giant's area has.
- **Mine Collapse** is a leftover from the old Mine: saves on the new journey system only migrate its fields, so the app ignores it. Rupture and Pickaxe are hidden in the shop (`C2`), so they get no goals.
- **Crow Rebirb** (`mine_model.crow_rebirb`). Rebirb n needs the Crow Rebirb node, Crow level 3/5/7/7/10/12/16/20 and giants 1–7 (Area N giant = mine area N). Past 8 it needs Deep Rebirb: level 20+5(n−8), giants 10+3(n−8). A Rebirb resets the Crow to level 1, but the game stores your peak level as training level and speed uses the higher of the two, so nothing is lost. Each one gives damage ×1.25, Crow XP ×1.25 and +0.5% golden ore chance. The speed ×1.06, lower speed floor and Ore Value ×1.12 bonuses only count the frozen `crowRebirbLegacyCount`, so new Rebirbs don't give them. So the rule is: **Rebirb as soon as it's available.** The goal shows the model's income and giant-damage gain. When you're not there yet, it says which requirement is missing, the XP still to go and an ETA from your measured Crow XP rate (logged as `crowxp`).
- **Giant goal.** Shows the damage you'd deal versus its HP. If that's not enough yet, it shows the Mining Power level that gets you there and what it costs.
- **Approximations.** Clean Extraction / Mineral Coffers are flat income factors. Golden veins, Gold Ore, collapse rewards and area-milestone ore bonuses aren't valued. Gold Ore nodes and Giant Slayer (only ×4/3 on giants) rank on what the model sees.

## Parrot artifacts (`artifact_opt.py`, "🦜 Parrot artifacts" section)

- **Rules from the game code.** 3 artifact slots, +1 at Parrot Rebirb I and +1 at Rebirb II. Only 2 copies of an artifact count. Mythic relics use their own relic slot (see Relics). Floor 1 drops only commons, Floor 2 up to uncommon, Floor 3+ up to legendary.
- **Shown:** what you have equipped; the best set from artifacts you own ("own", plus an "or" row when a quite different set is within 3%); and the best possible set using only rarities you've found ("ideal"). Each has a % gain over your equipped set. A folded table gives the ideal set for every stage: Floor 1, Floor 2, Floor 3+, after Rebirb I, after Rebirb II.
- **Fight simulator (`artifact_sim.py`).** Every set is played out hit by hit, with your gear, Temper, SP and buffs. Ported from the game: the attack cycle (0.5 s ÷ attack speed, hit at 0.1 s, no wait after a kill), regen halved for 3 s after each hit taken, enemy attack = health ÷ 25 (×1.12 for bosses), and every enemy in the group hitting on its own timer. It also adds bonuses the simple Parrot model leaves out: Spirit Momentum, Warpath, Parrot Vitality, Guarded Plumage, fish/aquarium/hybrid Parrot effects, the first mythic sacrifice, and the Desert combat-regen talent.
- **Rows.** **Boss push**, **Group push** (3 groups of 4) and **Lone enemy push** (4 lone enemies): the set that clears the toughest enemies in that layout without dying, within 120 s, averaged over six enemy attack rates (every 0.78 to 1.3 s). Right at the limit, wins and losses alternate with the hit timing, so the score counts the 1% health steps won across that zone. **Farm**: SP per minute against 3 groups of 4, with each set at its own best spot: every depth band up to your highest floor that it survives is considered, weighing SP per kill against kill speed.
- **Farm vs push.** Push sets lean defensive because their enemies are always at the edge of killing you. Once enemies die in one hit, damage does nothing for farming; only attack speed, move speed and SP bonuses do. Use the push rows where you can die (new bosses, Vigil Cave and Dungeon: their enemies are 400× and 160,000× floor 10's).
- **Effects.** Infusion adds +12% to stats and +4% to effect power per level. Divine Symbol cuts the in-combat regen penalty by 20% per copy. Depth Chronicle: +8% damage and HP per floor (+12% with 2), counting the floor you are on. Mythic Ledger: +8% damage per other artifact (+12% with 2). Predator Instinct only boosts the *first* hit on each enemy. Relentless Hunter gains +4% per hit on the same enemy, up to 7. Venom Tart's haste is nearly always on. Storm Locket hits the nearest 2 (3 with 2 copies) other enemies every 6th hit. Lone Strider Boot: +20% attack and move speed for 3 s after a kill. The simpler Parrot model that estimates grinding hours (`parrot_model.artifact_set_bonus`) still uses averaged values for these.
- **Relics** (`parrot_model.RELICS`). Heart of the Veil: +75% damage, +15% attack speed. Watcher's Oath: +100% max HP and regen. Unlike artifacts they multiply the summed bonuses: ×(1 + stat × (1 + 0.12 × infusion)), with the stat part doubled once Mythic Sacrifice III awakens them. Their effects (Storm Locket's chain, Echo Shell's regen) get the usual +4% per infusion, aren't doubled, and share the 2-copy limit with those artifacts. The equipped relic counts everywhere the Parrot's strength is used. For your current stage the picker tries each set with every relic you own and keeps the best; other stages assume no relic. Relic infusion isn't suggested as a goal.
- **Assumptions.** Only the group being fought attacks; groups are 230 px apart; a group stands within Storm Locket's range; health inside a group varies ±25%. Potions, dodging, poison, stuns, the afterimage and special boss attacks aren't simulated. Crow bonuses aren't included.
- **"Ideal"** sets are compared at your average equipped infusion, up to each rarity's max.
- **Search:** every set when there are at most 2,500 (your own artifacts, normally), otherwise a beam search with a quick score, a full re-score of the best 30 and single-swap polish. On a live save it scored as well as trying every combination. It runs in the background in up to 4 worker processes, and is cached until your artifacts, gear, floor or skill balance change; plain SP growth doesn't trigger it.

## Parrot Forge suggestions
These appear once the forge is unlocked: sacrifice milestone I reached, plus any gear upgraded or 10+ Spirit Aura (same rule as the game).
- **Gear (Feather Punch / Feather Armor / Parrot Aura).** The next step for each slot:
  - Levelling costs 10 / 100 / 500 / 1,000 aura of the gear's rarity (levels 1→2 … 4→5).
  - At level 5 you evolve with 1 aura of the next rarity. The multiplier stays the same (common 5 = uncommon 1), so the goal shows the gain after the next level too.
  - Legendary costs Gold Ore: 3 / 8 / 24 / 64 / 160 for Legendary I–V. Legendary I–II open after the Area 1 giant ore in the Mine, III–IV after Area 3, V after Area 5. Until then the goal is shown as locked.
  - **Temper** (after Legendary V, also paid in Gold Ore): Temper I–III cost 180 / 540 / 1,620 Gold Ore, give x1.25 each and open after the Area 5 / 6 / 7 giants. Eternal Temper then costs 25,000 Gold Ore x1.08 per level, gives about +1.3% per level, and opens in blocks of 10 per later giant (Area 7: 1–10, Area 8: 11–20, …). From Eternal Temper 30 it also costs Mythic Spirit Aura. The Parrot model includes Temper levels (`mine.expeditionCycle.refinements`), and each goal shows its effect on the toughest beatable enemy.
  - While the Mine is still closed, the Epic V levels it needs are marked "Needed to open the Mine" and ranked up. Other Epic-aura spends (infusions) wait until Epic V is paid for.
- **Infusion.** Only the single best infusion of an equipped artifact is shown, and only if it makes the Parrot at least 1% stronger. Artifacts with stats the model doesn't use (move speed, chests) are skipped.
- **Fusion.** Suggested when you have 3+ unequipped artifacts of one rarity. Costs 50 / 100 / 200 / 500 aura, and the result is random.
- **Ranking.** Goals are ranked by strength gained per aura, with higher rarities valued at 50 common each (the forge's conversion rate). Each goal shows the new toughest-beatable enemy and how many hours of grinding it saves for your next boss. If you can cover a shortfall by converting lower aura, the goal says so.
- **Aura ETA.** Aura income is tracked in common-equivalent units, so ETAs appear after the app has seen a few saves.

## Known approximations
- Sparrow time estimates count feeding XP only, so popcorn-pickup and Seagull XP make real progress a bit faster.
- The app doesn't simulate Expedition fights. It can't tell whether you can beat a boss yet, only what beating it unlocks.
- Upgrade unlock checks use the prerequisite, evolution, mine, nest and parrot fields. The game's "spirit reveal" and chain rules aren't modelled, so an occasional suggestion may not apply. Dismiss it.
- Levelled upgrades are treated as maxed at their base max level. Other upgrades can raise the cap.
- Estimates for Golden Feathers, popcorn and seeds are measured, not modelled. Rebirb and Evolution value isn't predicted.
- Nest: in this build twigs are only spent in the Nest, so Nest upgrades don't raise seeds, popcorn or feathers. The community goal's twig bonus isn't visible, so absolute twigs/h may read low, but the ranking is unaffected.
- Breeding: which buff to breed first uses fixed weights, not your real income mix. Swap the hybrid if you're pushing a specific stat, for example Parrot damage for a boss.
- Desert: Dave's background collection is counted as a flat ×2 Golden Popcorn estimate. Expedition effects (loot, aura, SP) use rough multipliers. Quest bonuses (V2, D2) and the Nest harvest multiplier are left out; they don't change the ranking. The Sandstorm branch's six Mine upgrades (Tempered Glass, Golden Reserve, Mineral Tracker, Golden Emblem, Dune Conductors, Golden Sand; paid in Brute Ore / Gold Ore, gated by Mine area) are listed with their prerequisites. Dune Conductors and Golden Sand aren't counted in the sandstorm value yet.
- Quests: "flock orders" (the online daily rules, v2) aren't modelled. Your save uses the offline v1 dailies. Floors you've never farmed have no kill rate, so they get no time estimate.
- Parrot: attack speeds, potions, artifact effects (only their stats count) and abilities aren't modelled. The 30 s / 120 s fight limit is a guess. While the limit isn't binding, the model favours Regen heavily. If your real kill speed says damage matters more, trust the game. Boss health assumes the boss sits in the deepest band. Treat Parrot hours as rough until a boss kill calibrates them.
- Expedition coverage is limited to sacrifice milestones and the castle-monster (Evolution VI) goal.

### Sacrifice milestones and measured SP income
- SP income is measured from save history as total SP earned (unspent + skills + sacrificed), so spending or sacrificing doesn't look like a loss. Every Parrot estimate (readiness, dailies, sacrifice ETAs) is scaled up to this measured income whenever it beats the strength model, since you farm stronger enemies as you upgrade.
- Sacrifice milestones are ranked by what they multiply compared with the milestone you have: popcorn and seeds count one each per doubling, SP counts 1.5 and aura amount 0.5. That gives a bonus of up to +45 (VI, popcorn ×2 and seeds ×2, gets +30).
- When the next milestone boosts popcorn or seeds and is at most 3 h away, the app tells you to hold SP for it. "Spend SP" then covers only the SP above what the milestone needs.

### Popcorn Value vs the next Rebirb
Popcorn Value lvl L → L+1 multiplies popcorn by (L+1)/L, which adds R/L popcorn per hour (R = measured popcorn income). Every Rebirb wipes it. A level is worth buying only if it earns back its cost before the next planned Rebirb (T = the road to Dave's Rebirb, otherwise the e × best rule): cost ≤ R·T/L. The goal suggests only the levels that pass this test. If none pass, it holds the goal "after Rebirb" and shows how much payout the purchase would cost.

### Sandstorm Harvest
In the game's `getPopcornCollectionMultiplier`, Sandstorm Harvest (`d_desert_popcorn_gain_x2`) doubles all collected popcorn, not only Desert popcorn (Desert Fever's ×5 is the Desert-only part). With Golden Cascade, that means ×2 Rebirb payouts and cascade feathers.
- The road to Dave scales popcorn income after buying it, so later Rebirbs (and Golden Popcorn Mult levels) come sooner.
- The road step gets +15 priority.
- In Desert rankings, the popcorn stream is weighted 1.6 when cascade is owned.

### Upgrade value and held-resource multipliers (all trees)
- **Value bonus:** every upgrade with a known income effect gets a value bonus of 15 per weighted doubling, capped at +45. Weights: popcorn 1.6 with cascade (popcorn = Rebirb payout = cascade), Golden Popcorn 0.9 (×1.5 while manual), seeds 0.8, SP 0.5. The effects come from `levelled_gain`: More Popcorn/Seeds/Feathers, Popcorn Value, Golden Popcorn Value, Golden Popcorn Mult, and the `SUN_GAIN` flat multipliers. Tiny effects get a tiny bonus.
- **Held-resource multipliers** (`held_mults`):
  - Seed Synergy: popcorn × (1 + 1.3·log10(1 + seeds/5e4)).
  - Golden Butter: popcorn × (1 + 0.5·log10(feathers + 1)).
  - Dune Bloom: Golden Popcorn from seeds held.
  - Feathered Harvest: Golden Popcorn from feathers held.
  - Grain Silo (twigs) is handled separately.

  A Popcorn Rebirb keeps seeds and feathers, so these multipliers carry over. Levelled upgrades that share a currency are planned together, best value per cost first. A level is bought only while its gain beats the extra multiplier it costs. Otherwise the goal is held ("hold seeds") with the amount you need to hold first. This is the same logic as the Grain Silo.
- **Trophy Bonus:** popcorn × (1 + 3·log10(1 + heaviest fish kg)). `gen_trophy` uses the game's weight roll (type × rarity range, rod tier, Master Lure ×1.25, cap 1.2 × max). It picks the species with the best expected trophy gain per hour of fishing and shows the expected time to a new record. Shiny and seagull weight bonuses are not modelled.
- **Nature's Subsidy** (`d_free_seeds`): once owned, upgrades and Sunflower-tree items that cost seeds only require holding the seeds; nothing is deducted (game `purchaseUpgrade` skips the deduction). So the app ignores seed-based held multipliers, counts a Desert path's seed need as its priciest seed step, never deducts seeds in the road sim, and counts every level whose cost ≤ seeds held as affordable. Before it's owned, seeds are spent and the "hold seeds" logic applies. Sparrow feeding always spends seeds. A few Seed buys are really spent even with Subsidy (Training Grounds). These go after the hold-only buys (`apply_seed_spend_order`): hold-only talents and Cooperation levels you can afford now are listed first and the spender is ranked right after them, titled "(after …)". A spender waits while a hold-only buy is under 2 h of Seed income away (`SEED_HOLD_WAIT_H`), because spending now would push that buy back. Open-ended levels (max 999, e.g. More Popcorn) don't hold it up.
- **Held feathers** also boost seeds through Seed Multiplier (`d_seed_multiplier`: seeds × (1 + 0.8·log10(1 + feathers/2e4))), on top of Golden Butter (popcorn) and Feathered Harvest (Golden Popcorn). Feather purchases (Golden Popcorn Mult, also on the road to Dave) show their temporary cost via `held_dip`: the loss right after buying and the average loss while cascade refills the feathers.

- **Fusion:** common artifacts are never suggested for fusion. Their aura goes to gear levels (10/100/500/1,000) or 50:1 conversion to uncommon aura. Higher-rarity fusion is random and unmodelled, so it only shows as an optional low-priority idea, never in "Do now".
- **Infusion:** only suggested for epic or better artifacts. Infusing common, uncommon or rare artifacts isn't worth the aura compared with gear.

### Fish left to donate (`aquarium_missing.py`, "🐟 Aquarium" section)
- **What it lists:** every species not in your Aquarium, grouped by where it bites (Bridge, Nest River, each Expedition floor, Mine Pond), quickest place first. Species already in your bag that the game lets you donate are listed on top.
- **Gear:** only what you own. Expedition floors and the Mine Pond get one rod, hook and lure per place: the setup expected to collect everything missing there soonest. The Bridge and Nest River get one setup per bait. No bait changes what bites on Expedition floors or in the Mine.
- **Times:** your own fishing for 90% odds of that fish, assuming Hook Memory is set to it when you own it and it at least halves the time. Over 100 hours is called a long shot. Copies the game holds back for unlocks are counted in.
- **Mine Pond:** the game treats it as Expedition floor 10001. It only needs the Mine entrance on Floor 1 open.

### Aquarium donations: shinies and Expedition fish
- Any species can be housed, including Expedition fish (`exp_f*`), so the donate goal counts them. "Catch missing species" still covers only bridge-pool fish.
- Shinies (game donate preview with `shiny=true`): one shiny per species can be donated, even if the normal one is already housed. It gives 2× rarity points (minus what the normal copy already gave), raises the shiny-chance bonus and also houses the species. If you hold both copies of a new species, only the shiny is suggested.

## Dave (after he's bought) — `dave_model.py`, `gen_dave_care`
Ported from the game's `getDave*`, `performDaveRebirb`, `purchaseDaveSeedTraining` and `calculateGoldenPopcornGainPerDrop`.
- **Level:** Golden Popcorn per drop × (1 + min(10, 0.01·level)). This applies to every drop, yours included.
- **Rebirb:** at level ≥ 100. Keeps the levels above 100, +1 instinct point, max 100. Each Rebirb also speeds Desert spawning by min(10, 1 + 0.9·√n). Milestones at 1/3/5/10/25/50/75/100 (×1.18 speed at 3, helper doves at 10 and 75, ×1.25 speed at 100). The app says to Rebirb as soon as Dave hits 100, since only his cheapest levels are lost, and suggests turning on auto-Rebirb.
- **Instincts:**
  - Gilded: Golden Popcorn ×(1+n), on all Golden Popcorn.
  - Travel (save key `scavenger`): Dave speed ×(1+0.3n).
  - Forage (save key `sweep`): 1+n pickups per peck, forage size 8+20n.

  The pick compares log gains, discounting Travel (0.6) and Forage (0.45), because they only boost Dave's own pickups and only while he's the limit. Points are refundable.
- **Seed Training:** costs 25,000 × 4e10^(L/50) seeds, really spent (no Nature's Subsidy). Each level gives Dave XP and pick rate ×(1+0.08L) and speed ×(1+0.02L, up to L=50). Levels are bought while their value beats the Seed Synergy loss.
- **Dave XP income** is tracked (`davexp`) for the "level 100" ETA.
- The skill-point upgrades (scan/sweep/instinct/storm) are disabled in the current game (`purchaseDaveUpgrade` returns false).

## Evolutions — the main goal (`gen_evolution`, "🏆 Main goal" section)
Ported from the game's `LL` / `YL` / `QE`. Evolutions I–V are reached by feeding the castle monster. Progress is the average of the fed fractions, and feeding spends the resources:

| To | Feed |
|---|---|
| I | 10M popcorn (needs Unlock Evolve) |
| II | 10B popcorn + 1K Moneta |
| III | 250B popcorn + 30M seeds |
| IV | 1Qa popcorn + 100K twigs + 10K Moneta |
| V | 1Qi popcorn + 1M twigs |

The goal shows each remaining resource with an ETA from measured income.

**Evolution VI** needs no feeding: it needs the castle monster rescued (`expedition.hasRescuedCastleMonster`), which happens after defeating the Archivist on Floor 9. The goal estimates Parrot grind hours per remaining boss with the calibrated SP model, farming the deepest floor reached at each stage. It stops at the first stage that needs more than 200 h at today's multipliers and names what's needed instead (Parrot Rebirb II at Floor 6, sacrifice milestones, Muad'Birb, Forge gear).

From Evolution II on, popcorn, seeds and feathers are multiplied by the evolution count. VI also gives ×2 Golden Popcorn, Nest IV, the Riverside and Carpentry. The goal stays in the generator for new runs and new games.

### Every unlocked upgrade is listed
- `gen_levelled` lists every levelled upgrade that's buyable, not only the ones already in the save. `lvl_available` checks that the tab is open (P always, PR after the first Rebirb, S with the seed shop, M with the Mine), the Sunflower unlock (`LVL_UNLOCK`: Golden Popcorn Value needs the Desert tree, Auric Silo needs Auric Blueprints) and the game's purchase exceptions (`m_pickaxe`/`m_rupture` never; `m_charged_strike` needs Precise Peck).
- **Auric Silo:** each level adds +2 popcorn cap (game `getMaxCapacity`, ×2 Popcorn Cap, ×1.1 Void Silo). It's valued at a quarter of the cap increase, since a cap only matters while the field is full. A Rebirb wipes it, like Golden Popcorn Value.
- `gen_coverage` is a safety net: any unlocked, unmaxed Sunflower, Desert or levelled upgrade that no planner mentions still gets a plain "Buy X" goal with cost and ETA.

**In-game names.** Goal text uses the game's English names. Expedition quests use the quest titles (Garden Cleanup, Serpent Sweep, March through Ash…). The Nest shop uses Tree Planting, Double Planting, Unlock Double/Quad Planting, Quad Planting and Grove Expansion. Colony buildings are Architect's Studio, Construction Dock and Colony Pavilion. Workbenches are Workbench 2/3. Dave's seed upgrade is Dave's Training.
