# BirbCalc

This is a 100% vibe coded app.

A local helper for the Steam game **Birb**. It reads your live save and the game's own data, then shows a
checklist of what to do next: what to buy, catch, breed or farm, in what order, and how long each step takes.
Goals tick off by themselves when the game saves.

![BirbCalc: main goals, do-now and next-up checklist with seagull, artifact, boss and status panels](docs/screenshot.png)

Everything runs on your PC. The app only reads the game's files and never changes your save.

The game updates its data files every 60 seconds, and the app will auto refresh as these updates happen.

## What the app shows
- **Do now:** free or affordable actions, such as eating better reel fish, donating new species, or upgrades you can buy right now.
- **Next up:** other goals ranked by estimated time to finish. Estimates come from your measured income over the last hour (including Nest wood and planks), so keep the app open while you play. Income measured before your last Evolution is ignored, since an Evolution restarts the run; ETAs need about a minute of play after one. They also use the fishing model.
- **Completed goals:** detected automatically each time the game saves (about every 60 s).
- **Pin (📌):** keeps a goal in Focus.
- **Dismiss (✕):** hides a suggestion that doesn't apply to you.
- **Shared budget:** buy-now goals that spend the same currency are planned together (Brute Ore, popcorn, Moneta, Spirit Aura, Gold Ore …). The app takes the cheapest next level or item first, the way you'd click through the shop, until the balance runs out. So with enough for 2 Ore Value + 1 Mining Power it says exactly that, and anything left over shows as "Next after …" with how much more you need. Twigs, Grain Silo / held-multiplier seeds and feathers, and Golden Popcorn on the road to Dave keep their own planners.
- **Details:** each goal shows only its first sentence. Hover it for the full explanation (one sentence per line), or click it to expand it in place. Section notes (boss rotation, seagull routes, AFK, ETAs) are behind the ⓘ next to each heading.
- **Compact sections:** each Seagull card follows the in-game layout: doctrine, then rod / bait / hook / lure, then location. Slots to change are highlighted with ←; hover any slot for what it is now and why. Daily quests shrink to one line while they're all done. Completed shows the last 5 (the rest fold under "older"), and Dismissed is folded.

How each suggestion is worked out (formulas, game-code sources, known approximations) is in
[docs/how-it-works.md](docs/how-it-works.md).

## Requirements
- Windows, with Birb installed from Steam and played at least once (the save is read from
  `%LOCALAPPDATA%\com.birb.game`).
- Python 3.10 or newer. No extra packages are needed.
- Node.js, only if you rebuild the game data after a patch (see below).

## Setup
1. Download or clone this folder anywhere.
2. Make sure `python` works in a terminal (`python --version`). If not, install Python from python.org and tick
   "Add Python to PATH".
3. Double-click `BirbCalc.bat`, or run `python birb_app.py`.
4. Open http://127.0.0.1:8765 if your browser doesn't open by itself.

Keep the app open while you play: time estimates come from the income it measures over the last hour, so they
need a minute or two of play before they appear. After updating any `.py` file, close the window and start
`BirbCalc.bat` again; changes to `static/index.html` only need a browser refresh.

Your own state is kept in `data/app_state.json` (pins, dismissals, completions), `data/history.jsonl` (income
snapshots) and `data/parrot_calib.json`. Delete them to start fresh.

## After a game update
The game-derived tables in `data/` (`game_data.json`, `artifacts.json`) are included, so a fresh copy runs as-is.
When Birb gets a patch, rebuild them from your own copy of the game (needs Node.js):
```
python tools/extract_assets.py "C:/Program Files (x86)/Steam/steamapps/common/Birb/birb.exe" game_assets
node tools/extract_game_data.js game_assets/assets data/game_data.json
```
Cost cross-checks and notes on the extractor are in [docs/how-it-works.md](docs/how-it-works.md#after-a-game-update).

## Command-line tools
| Command | What it does |
|---|---|
| `python birb_save.py [--watch]` | Decode the live save to `save.json` |
| `python fishing_model.py status\|reel\|buffs\|aquarium\|target <fish>` | Fishing calculator (`--best-buffs`, `--live`) |
| `python birb_goals.py` | Print the goal list in the terminal |
| `node tools/resolve.js NAME…` | Print where a minified game identifier is defined, following imports across chunks |
| `python -X utf8 tools/audit_goals.py [save.json]` | Check the goal list (live save + low/high-balance and after-Rebirb variants) for text/logic slips: levels past max, title vs completion-check level, "now" goals you can't afford, "+0%", blank inserts |
| `python -X utf8 tools/regress.py OUT.json [save.json]` / `--diff A.json B.json` | Refactor safety net: dump every goal, seagull and aquarium plan for 16 save variants with a frozen clock, then diff two dumps (run before and after a change) |

## Publishing
`.gitignore` keeps your save, app state, income history, Parrot calibration and the extracted game files
(`game_assets/`, older `game_assets_*` builds) out of the repo. Uncomment the `data/game_data.json` and
`data/artifacts.json` lines there to leave the game-derived tables out too; users then rebuild them with the
commands above.

## License
The code is MIT licensed (see [LICENSE](LICENSE)). Birb, its names and its game data (the tables in `data/`,
extracted from the game) belong to the game's developer. BirbCalc is an unofficial fan tool and isn't affiliated
with them.
