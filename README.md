# BirbCalc

pruu...

A local helper for the Steam game **Birb**. It reads your live save and shows a checklist of what to do next: what to
buy, fish, breed or farm, in what order, and how long each step takes. Goals tick off by themselves when the game saves
(about every 60 seconds).

![BirbCalc: main goals, do-now and next-up checklist with seagull, aquarium, boss and status panels](docs/screenshot.png)

This is a 100% vibe coded app. Every suggestion should be taken with a grain of popcorn. It tries to be efficient, but it
may not fit your exact scenario or the direction you want to go in, and you don't have to do what it says.

This is not a cheat or a save modifier. It runs on your PC, only reads the game's files and never changes your save. It
won't unlock achievements or get you ahead by any nefarious means.

## What the app shows
- **Going for:** pick Popcorn, Expedition, Portal or Fishing to put its steps first and get the fish, hybrid and contracts
  that suit it. Everything gives a balanced list.
- **Do now:** things that are free or that you can afford right now. Steps that share a currency are planned together, so
  you can afford all of them.
- **Next up:** what to work towards, with estimated times based on your income over the last hour.
- **Seagulls, Aquarium, bosses, daily quests:** what each seagull should hold, which fish you're missing and how to catch
  them, and which bosses are ready.
- **AFK:** switch from Active to AFK for a list of what to set up before you leave the game running.
- **Multiplayer:** turn it on while you're in a room that gives the ×1.25 Rebirb feather bonus. The save doesn't show this.

Hover or click a goal for the full explanation. 📌 pins it to Focus, and ✕ hides it.

How each suggestion is worked out is in [docs/how-it-works.md](docs/how-it-works.md).

## Setup
You need Windows or Linux, Birb from Steam (played at least once) and Python 3.10 or newer. No extra packages are needed.

### Windows

1. Download or clone this folder anywhere.
2. Check that `python --version` works in a terminal. If not, install Python from python.org and tick "Add Python to PATH".
3. Double-click `BirbCalc.bat`.
4. Open http://127.0.0.1:8765 if your browser doesn't open by itself.

### Linux
There's no batch file to run; start the Python script directly:

1. Download or clone this folder anywhere.
2. Check that `python3 --version` says 3.10 or newer. If not, install Python from your distribution's packages.
3. Open a terminal in the folder and run `python3 birb_app.py`. Press Ctrl+C to stop it.
4. Open http://127.0.0.1:8765 if your browser doesn't open by itself.

BirbCalc looks for the save in these places, also for Steam from Flatpak or Snap, and uses the newest one:

| Birb version | Save folder |
|---|---|
| Linux version | `~/.local/share/com.birb.game` |
| Windows version through Proton | `<Steam library>/steamapps/compatdata/4364930/pfx/drive_c/users/steamuser/AppData/Local/com.birb.game` |

If it says the save folder wasn't found, look for it with `find ~ -type d -name com.birb.game 2>/dev/null` and pass it on:
```
BIRB_SAVE_DIR="/path/to/com.birb.game" python3 birb_app.py
```
Linux support is new and hasn't been tried with the real Linux game yet. If it can't read your save, run
`python3 save_report.py` while Birb is open and open an issue with the `birbcalc_report.txt` it writes. The report lists
where the game keeps its files and why reading them failed, without your account ID or user name.

### While it runs
Keep the app open while you play. It measures your income as you go, so time estimates need a minute or two to appear.
After updating the app, close it and start it again.

Your pins, completed goals and income history are kept in `data/app_state.json`, `data/history.jsonl` and
`data/parrot_calib.json`. Delete them to start fresh.

## For developers
After a Birb patch, rebuild the game data from your own copy of the game (needs Node.js):
```
python tools/extract_assets.py "C:/Program Files (x86)/Steam/steamapps/common/Birb/birb.exe" game_assets
node tools/extract_game_data.js game_assets/assets data/game_data.json
```
More on this is in [docs/how-it-works.md](docs/how-it-works.md#after-a-game-update).

On Linux, use `python3` instead of `python`.

| Command | What it does |
|---|---|
| `python birb_save.py [--watch]` | Decode the live save to `save.json` |
| `python save_report.py` | Write `birbcalc_report.txt`: where the save is and whether it can be read |
| `python birb_goals.py` | Print the goal list in the terminal |
| `python fishing_model.py status\|reel\|buffs\|aquarium\|target <fish>` | Fishing calculator |
| `python -X utf8 tools/audit_goals.py [save.json]` | Check the goal list for mistakes |
| `python -X utf8 tools/regress.py OUT.json [save.json]` | Dump all goals for 16 save variants; run it before and after a change |
| `python -X utf8 tools/regress.py --diff A.json B.json` | Compare two of those dumps |
| `node tools/resolve.js NAME…` | Find where a minified game identifier is defined |

## License
The code is MIT licensed (see [LICENSE](LICENSE)). Birb, its names and its game data (the tables in `data/`,
extracted from the game) belong to the game's developer. BirbCalc is an unofficial fan tool and isn't affiliated
with them.
