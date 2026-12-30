"""BirbCalc progress app: a local web UI with a live checklist of what to do next.

Run:  python birb_app.py          (opens http://127.0.0.1:8765)
      python birb_app.py --no-browser --port 9000

Reads the live save (birb_save.py) every poll, records income history, regenerates goals
(birb_goals.py) when the save revision changes, and detects completed goals.
Everything stays on this machine; the server only listens on 127.0.0.1.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import birb_goals as bg
import aquarium_missing as am
import artifact_opt as ao
import expedition_model as em
import seagull_model as sgm
import fishing_model as fm
import focus_model as fo
from birb_save import load_records

HERE = Path(__file__).parent
STATIC = HERE / "static"


def _artifact_plan(save: dict) -> dict | None:
    try:
        return ao.plan(save, workers=max(1, min(4, (os.cpu_count() or 1) // 2)))
    except Exception as e:  # never break the page over the optimizer
        return {"error": str(e)}


class AppState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.income = bg.IncomeTracker()
        self.tracker = bg.GoalTracker()
        self.cache: dict | None = None
        self.cache_key = None
        self.last_error: str | None = None
        self.recent_done: list[dict] = []
        self.afk_hours = 7.0
        self.last_artifacts: dict | None = None
        self.art_job: object | None = None
        self.art_lock = threading.Lock()

    def _artifacts(self, save: dict) -> None:
        """Artifact plan for self.cache. It takes a second or two, so a new one is worked out in the background while
        the page shows the previous one (artifactsPending tells the page to ask again soon). None once the
        Portal is reached: the Parrot no longer needs stronger sets, so the page hides the section."""
        if bg.parrot_done(save):
            self.cache["artifacts"], self.cache["artifactsPending"], self.art_job = None, False, None
            return
        done = ao.cached(save)
        self.cache["artifacts"] = done or self.last_artifacts
        self.cache["artifactsPending"] = done is None
        if done is not None:
            self.last_artifacts = done
        else:
            self.art_job = job = object()       # a newer save's job supersedes this one
            threading.Thread(target=self._artifact_job, args=(save, job), daemon=True).start()

    def _artifact_job(self, save: dict, job: object) -> None:
        with self.art_lock:                     # one at a time
            if job is not self.art_job:
                return
            res = _artifact_plan(save)
        with self.lock:
            self.last_artifacts = res
            if job is self.art_job and self.cache is not None:
                self.cache = {**self.cache, "artifacts": res, "artifactsPending": False}

    def toggle(self, key: str, gid: str) -> None:
        """Pin / dismiss: the goals themselves don't change, so patch the cached result instead of recomputing it."""
        self.tracker.toggle(key, gid)
        if self.cache is not None:
            self.cache = {**self.cache, key: list(self.tracker.state[key])}

    def set_room(self, on: bool) -> None:
        """Multiplayer switch: the save doesn't show whether you get the room bonus. The next poll recomputes the goals."""
        self.tracker.state["inRoom"] = on
        self.tracker.save()

    def set_goal(self, goal: str) -> None:
        """What you're going for ("" = everything): the save can't tell. The next poll recomputes the goals."""
        self.tracker.state["goal"] = goal if goal in fo.GOALS else ""
        self.tracker.save()

    def snapshot(self, force: bool = False) -> dict:
        # a refresh takes a few seconds: if one is already running, answer with the last result instead of queueing
        # (queued polls made the browser drop connections)
        if not self.lock.acquire(blocking=False):
            if self.cache is not None and not force:
                return {**self.cache, "now": time.time()}
            self.lock.acquire()
        try:
            return self._snapshot(force)
        finally:
            self.lock.release()

    def _snapshot(self, force: bool) -> dict:
        try:
            rec = load_records(retries=10)[0]
            save, rev = rec["save"], rec.get("revision")
            self.last_good = (save, rev, time.time())
            self.last_error = None
            self.main_stuck = main_save_stuck(rec)
            (HERE / "save.json").write_text(json.dumps(save, indent=1), encoding="utf-8")  # keep CLI tools current
        except Exception as e:
            # The game swaps its save blob every ~60 s, so an occasional failed read is normal: reuse the last good one.
            lg = getattr(self, "last_good", None)
            if lg and time.time() - lg[2] < 300:
                save, rev = lg[0], lg[1]
            else:
                self.last_error = f"live save unavailable ({e}); showing save.json"
                if not (HERE / "save.json").exists():        # first start: nothing older to show
                    raise
                save, rev = json.loads((HERE / "save.json").read_text(encoding="utf-8")), None
                self.main_stuck = None
        in_room = bool(self.tracker.state.get("inRoom"))
        goal = self.tracker.state.get("goal") or ""
        key = (rev, self.afk_hours, in_room, goal)
        if not force and self.cache is not None and key == self.cache_key:
            self.cache["now"] = time.time()
            self.cache["error"] = self.last_error
            self.cache["mainStuckSince"] = self.main_stuck
            return self.cache
        self.income.add(save, rev)
        rates = self.income.rates()
        goals = bg.generate(save, rates, afk_hours=self.afk_hours, in_room=in_room, goal=goal)
        newly = self.tracker.update(goals, save)
        self.recent_done = (newly + self.recent_done)[:20]
        s = fm.Setup.from_save(save)
        cur, best = fm.cycle_seconds(s), fm.cycle_seconds(s, fish_ids=fm.best_buff_loadout(s))
        self.cache = {
            "now": time.time(), "revision": rev, "error": self.last_error, "mainStuckSince": self.main_stuck,
            "savedAt": (rev or 0) / 1000, "inRoom": in_room, "goal": goal,
            "stats": {"evolution": save.get("evolutionCount"), "rebirbs": save.get("rebirthCount"),
                      "fishingLevel": s.level, "fishPerHour": cur["fish_per_hour"], "bestFishPerHour": best["fish_per_hour"],
                      "aquariumPoints": fm.aquarium_points(s), "fishRate": rates.get("fish"),
                      "historyMinutes": (self.income.rows[-1]["t"] - self.income.rows[0]["t"]) / 60 if len(self.income.rows) > 1 else 0},
            "expedition": {"bosses": em.boss_timers(save), "highestFloor": em.highest_floor(save),
                           "bossRespawnS": em.respawn_seconds(save, em.BOSS_RESPAWN_S),
                           "eliteRespawnS": em.respawn_seconds(save, em.ELITE_RESPAWN_S)},
            "seagulls": sgm.plan(save, goals),
            "aquarium": am.missing(save) if save.get("aquarium") else None,
            "goals": bg.goals_json(goals),
            "pinned": self.tracker.state["pinned"], "dismissed": self.tracker.state["dismissed"],
            "completed": self.tracker.state["completed"][:30], "newlyCompleted": newly,
        }
        self._artifacts({**save, fo.GOAL_KEY: goal})
        self.cache_key = key
        return self.cache


def main_save_stuck(rec: dict) -> float | None:
    """When the game's main save (IndexedDB) last worked, if its Local Storage copy is over 5 minutes ahead of it."""
    main = rec.get("mainRevision")
    return main / 1000 if main and rec["revision"] - main > 300e3 else None


APP = AppState()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a) -> None:  # keep console quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass   # the browser gave up on this request (tab closed/reloaded); nothing to do

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:
        u = urlparse(self.path)
        try:
            if u.path in ("/", "/index.html"):
                return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/state":
                q = parse_qs(u.query)
                try:
                    APP.afk_hours = max(1.0, min(16.0, float((q.get("afk") or [APP.afk_hours])[0])))
                except ValueError:
                    pass
                return self._json(APP.snapshot(force="force" in q))
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            return
        except Exception:
            return self._json({"error": traceback.format_exc()}, 500)
        self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/api/room":
            with APP.lock:
                APP.set_room((q.get("on") or ["0"])[0] == "1")
            return self._json({"ok": True})
        if u.path == "/api/goal":
            with APP.lock:
                APP.set_goal((q.get("set") or [""])[0])
            return self._json({"ok": True})
        gid = (q.get("id") or [""])[0]
        key = {"/api/pin": "pinned", "/api/dismiss": "dismissed"}.get(u.path)
        if not key or not gid:
            return self._json({"error": "bad request"}, 400)
        with APP.lock:
            APP.toggle(key, gid)
        self._json({"ok": True})


def _warm_up() -> None:
    try:
        APP.snapshot()
    except Exception:
        pass    # the page's own request shows the error


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    url = f"http://127.0.0.1:{a.port}/"
    print(f"BirbCalc app running at {url}  (Ctrl+C to stop)")
    threading.Thread(target=_warm_up, daemon=True).start()      # first result is on its way before the page asks
    if not a.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
