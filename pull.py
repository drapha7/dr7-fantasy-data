"""
dR7 Fantasy - NBA data pull for PC-SALEM.

Pulls finished-game box scores from stats.nba.com (via nba_api) and
injuries/odds from ESPN, writes them into data/ as JSON, then commits
and pushes to the GitHub data repo.

Usage
-----
  python pull.py                 # incremental: last 3 days + injuries/odds
  python pull.py --backfill      # whole season from SEASON_START
  python pull.py --days 7        # last 7 days
  python pull.py --no-push       # write files, skip git
  python pull.py --injuries      # only the NBA's official injury report (10:30 AM check)
  python pull.py --history 5     # one-off: last 5 past seasons of game logs into data/history/

Run from inside the cloned repo folder.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import traceback
from datetime import date, datetime, timedelta

import requests

from nba_api.stats.endpoints import (
    ScoreboardV2,
    BoxScoreTraditionalV3,
    BoxScoreAdvancedV3,
    BoxScoreUsageV3,
    LeagueGameLog,
)

# ----------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------
SEASON_START = date(2026, 10, 1)   # scan starts here; empty dates are skipped
REQUEST_PAUSE = 1.0                # seconds between stats.nba.com calls
TIMEOUT = 60                       # per-request timeout, seconds
MAX_RETRIES = 3
STATUS_FINAL = 3                   # GAME_STATUS_ID for a completed game

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
GAMES_DIR = os.path.join(DATA, "games")
SEASON_DIR = os.path.join(DATA, "season")
HISTORY_DIR = os.path.join(DATA, "history")
LOG_PATH = os.path.join(ROOT, "pull.log")

ESPN_SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
ESPN_SUMMARY = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary"
ESPN_TEAMS = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams"
SEASON_END = date(2027, 4, 20)     # last regular-season day to keep in schedule.json
PBP = "https://api.pbpstats.com"   # free, no key: possession-level on/off ("with or without you")
PBP_SEASON = "2026-27"
WOWY_TEAMS_PER_RUN = 15            # 15 stalest teams per run: with runs at 3 AM and 5 PM, every team refreshes daily
WOWY_KEY_PLAYERS = 4               # per team: what changes when each of its top-4-minute players sits
WOWY_MAX_AGE_H = 20                # a team refreshed within this many hours is left alone
WOWY_BUDGET_S = 600                # stop starting new teams after 10 minutes; the rest wait for the next run


def log(msg):
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def retry(fn, what):
    """Call fn() with backoff. Returns None if every attempt fails."""
    delay = 5
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            return fn()
        except Exception as exc:
            if attempt == MAX_RETRIES:
                log(f"  FAILED {what}: {exc}")
                return None
            log(f"  retry {attempt}/{MAX_RETRIES} for {what} in {delay}s ({exc})")
            time.sleep(delay)
            delay *= 3
    return None


def rows(endpoint, dataset_name):
    """Return a list of dicts for one dataset of an nba_api endpoint."""
    if endpoint is None:
        return []
    try:
        normalized = endpoint.get_normalized_dict()
    except Exception as exc:
        log(f"  could not read {dataset_name}: {exc}")
        return []
    for key, value in normalized.items():
        if key.lower() == dataset_name.lower():
            return value or []
    return []


# ----------------------------------------------------------------------
# stats.nba.com
# ----------------------------------------------------------------------
def games_on(day):
    """Finished games for a date. Returns list of (game_id, matchup_label)."""
    sb = retry(
        lambda: ScoreboardV2(game_date=day.strftime("%Y-%m-%d"), timeout=TIMEOUT),
        f"scoreboard {day}",
    )
    time.sleep(REQUEST_PAUSE)
    if sb is None:
        return None  # distinguish "call failed" from "no games"

    out = []
    seen = set()
    for g in rows(sb, "GameHeader"):
        if g.get("GAME_STATUS_ID") == STATUS_FINAL and g["GAME_ID"] not in seen:
            seen.add(g["GAME_ID"])  # the scoreboard sometimes lists a game twice
            out.append((g["GAME_ID"], g.get("GAMECODE", "")))
    return out


def box_score(game_id):
    """All three box score views for one game, merged per player."""
    trad = retry(lambda: BoxScoreTraditionalV3(game_id=game_id, timeout=TIMEOUT),
                 f"traditional {game_id}")
    time.sleep(REQUEST_PAUSE)
    if trad is None:
        return None

    adv = retry(lambda: BoxScoreAdvancedV3(game_id=game_id, timeout=TIMEOUT),
                f"advanced {game_id}")
    time.sleep(REQUEST_PAUSE)

    use = retry(lambda: BoxScoreUsageV3(game_id=game_id, timeout=TIMEOUT),
                f"usage {game_id}")
    time.sleep(REQUEST_PAUSE)

    players = {}
    for r in rows(trad, "PlayerStats"):
        players[r["personId"]] = dict(r)

    for label, ep in (("adv", adv), ("usg", use)):
        if ep is None:
            continue
        for r in rows(ep, "PlayerStats"):
            pid = r.get("personId")
            if pid not in players:
                continue
            for k, v in r.items():
                # keep identity columns from traditional, add the new metrics
                if k not in players[pid]:
                    players[pid][k] = v

    return {
        "gameId": game_id,
        "players": list(players.values()),
        "teams": rows(trad, "TeamStats"),
        "teamsAdvanced": rows(adv, "TeamStats") if adv else [],
        "starterBench": rows(trad, "TeamStarterBenchStats"),
    }


def pull_date(day, force=False):
    """Write data/games/YYYY-MM-DD.json for one date. Returns True if written."""
    path = os.path.join(GAMES_DIR, f"{day.isoformat()}.json")
    if os.path.exists(path) and not force:
        return False

    found = games_on(day)
    if found is None:
        log(f"{day}: scoreboard unavailable, skipping (will retry next run)")
        return False
    if not found:
        return False

    log(f"{day}: {len(found)} final game(s)")
    games = []
    for game_id, code in found:
        bs = box_score(game_id)
        if bs is None:
            log(f"  {game_id} ({code}) skipped")
            continue
        bs["gameCode"] = code
        games.append(bs)
        log(f"  {game_id} ({code}) {len(bs['players'])} players")

    if not games:
        return False

    os.makedirs(GAMES_DIR, exist_ok=True)
    payload = {"date": day.isoformat(), "pulledAt": datetime.now().isoformat(timespec="seconds"), "games": games}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, separators=(",", ":"))
    return True


# ----------------------------------------------------------------------
# ESPN: injuries and odds
# ----------------------------------------------------------------------
def et_date(iso):
    """A UTC tip time ("2026-10-21T00:00Z") as its US Eastern date. Daylight time runs from the
    second Sunday of March to the first Sunday of November (no tzdata needed on Windows)."""
    t = datetime.fromisoformat(iso.replace("Z", "+00:00")).replace(tzinfo=None)
    y = t.year
    mar, nov = date(y, 3, 8), date(y, 11, 1)
    dst_start = datetime(y, 3, 8 + (6 - mar.weekday()) % 7, 7)   # 2 AM EST = 7 AM UTC
    dst_end = datetime(y, 11, 1 + (6 - nov.weekday()) % 7, 6)    # 2 AM EDT = 6 AM UTC
    return (t - timedelta(hours=4 if dst_start <= t < dst_end else 5)).date().isoformat()


def build_schedule():
    """Whole regular season, for fantasy playoff planning: data/schedule.json.

    games: [date (US Eastern), away, home] for every regular-season game, from ESPN's public
    team schedules (30 requests). The file is only rewritten when the schedule changed, so most
    runs push nothing.
    """
    games, seen, source = [], set(), "espn"
    fix = {"GS": "GSW", "NY": "NYK", "NO": "NOP", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS", "PHO": "PHX", "BRK": "BKN", "CHO": "CHA"}
    for team_id in range(1, 31):  # ESPN's 30 NBA team ids
        try:
            js = requests.get(f"{ESPN_TEAMS}/{team_id}/schedule", params={"season": SEASON_START.year + 1, "seasontype": 2}, timeout=30).json()
        except Exception as exc:
            log(f"schedule: ESPN team {team_id} failed: {exc}")
            continue
        for ev in js.get("events", []):
            if ev.get("id") in seen or (ev.get("seasonType") or {}).get("type") not in (None, 2):
                continue
            comp = (ev.get("competitions") or [{}])[0]
            sides = {c.get("homeAway"): fix.get(c["team"]["abbreviation"], c["team"]["abbreviation"]) for c in comp.get("competitors", [])}
            if "home" in sides and "away" in sides and ev.get("date"):
                seen.add(ev.get("id"))
                games.append([et_date(ev["date"]), sides["away"], sides["home"]])
        time.sleep(0.3)
    games = sorted({tuple(g) for g in games if SEASON_START.isoformat() <= g[0] <= SEASON_END.isoformat()})
    if len(games) < 500:
        log(f"schedule: only {len(games)} games found, keeping the old file")
        return
    path = os.path.join(DATA, "schedule.json")
    body = {"season": f"{SEASON_START.year}-{str(SEASON_START.year + 1)[2:]}", "source": source, "games": [list(g) for g in games]}
    try:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
        if old.get("games") == body["games"]:
            log(f"schedule.json: unchanged ({len(games)} games)")
            return
    except Exception:
        pass
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(body, fh, separators=(",", ":"))
    log(f"schedule.json: {len(games)} games from {source}")


def espn_snapshot():
    """Injuries and betting lines for today's and tomorrow's slates."""
    injuries, odds = {}, []
    for offset in (0, 1):
        day = (date.today() + timedelta(days=offset)).strftime("%Y%m%d")
        try:
            sb = requests.get(ESPN_SCOREBOARD, params={"dates": day}, timeout=30).json()
        except Exception as exc:
            log(f"ESPN scoreboard {day} failed: {exc}")
            continue

        for ev in sb.get("events", []):
            try:
                s = requests.get(ESPN_SUMMARY, params={"event": ev["id"]}, timeout=30).json()
            except Exception as exc:
                log(f"ESPN summary {ev['id']} failed: {exc}")
                continue

            for block in s.get("injuries", []):
                abbr = block.get("team", {}).get("abbreviation")
                for item in block.get("injuries", []):
                    ath = item.get("athlete", {})
                    # A team on today's and tomorrow's slate appears twice; keep one entry per player.
                    if any(x.get("id") == ath.get("id") for x in injuries.get(abbr, [])):
                        continue
                    injuries.setdefault(abbr, []).append({
                        "name": ath.get("displayName"),
                        "id": ath.get("id"),
                        "status": item.get("status"),
                        "detail": (item.get("details") or {}).get("detail"),
                        "returnDate": (item.get("details") or {}).get("returnDate"),
                    })

            comp = (s.get("header", {}).get("competitions") or [{}])[0]
            line = (s.get("pickcenter") or [{}])[0]
            odds.append({
                "espnEventId": ev["id"],
                "name": ev.get("name"),
                "date": ev.get("date"),
                "spread": line.get("spread"),
                "overUnder": line.get("overUnder"),
                "provider": (line.get("provider") or {}).get("name"),
                "neutralSite": comp.get("neutralSite"),
            })
            time.sleep(0.3)

    os.makedirs(DATA, exist_ok=True)
    stamp = datetime.now().isoformat(timespec="seconds")
    with open(os.path.join(DATA, "injuries.json"), "w", encoding="utf-8") as fh:
        json.dump({"pulledAt": stamp, "teams": injuries}, fh, separators=(",", ":"))
    with open(os.path.join(DATA, "odds.json"), "w", encoding="utf-8") as fh:
        json.dump({"pulledAt": stamp, "games": odds}, fh, separators=(",", ":"))

    log(f"ESPN: injuries for {len(injuries)} team(s), odds for {len(odds)} game(s)")


# ----------------------------------------------------------------------
# history: whole past seasons in two calls each (LeagueGameLog)
# ----------------------------------------------------------------------
def season_label(start_year):
    return f"{start_year}-{str(start_year + 1)[2:]}"


def pull_history(n, force=False):
    """Past n regular seasons: every player game and every team game.
    Writes data/history/<season>_players.json.gz and _teams.json.gz as
    {"season", "cols", "rows"} (compact). Seasons already saved are skipped."""
    import gzip
    os.makedirs(HISTORY_DIR, exist_ok=True)
    first = SEASON_START.year - 1
    wrote = 0
    for y in range(first, first - n, -1):
        season = season_label(y)
        for kind, flag in (("players", "P"), ("teams", "T")):
            path = os.path.join(HISTORY_DIR, f"{season}_{kind}.json.gz")
            if os.path.exists(path) and not force:
                log(f"history {season} {kind}: already saved")
                continue
            ep = retry(lambda: LeagueGameLog(season=season, season_type_all_star="Regular Season",
                                             player_or_team_abbreviation=flag, timeout=TIMEOUT),
                       f"history {season} {kind}")
            time.sleep(REQUEST_PAUSE * 3)
            data = rows(ep, "LeagueGameLog")
            if not data:
                log(f"history {season} {kind}: no rows (call failed or empty)")
                continue
            cols = list(data[0].keys())
            out = {"season": season, "pulledAt": datetime.now().isoformat(timespec="seconds"),
                   "cols": cols, "rows": [[r.get(c) for c in cols] for r in data]}
            with gzip.open(path, "wt", encoding="utf-8") as fh:
                json.dump(out, fh, separators=(",", ":"), ensure_ascii=False)
            log(f"history {season} {kind}: {len(data)} rows -> {os.path.basename(path)}")
            wrote += 1
    return wrote


# ----------------------------------------------------------------------
# player_priors.json: last season's per-game average and game-to-game spread
# for every player, so the app's prop model has a starting point in the first
# weeks of a season. Built from data/history; keyed like the Worker's normName.
# ----------------------------------------------------------------------
PRIOR_STATS = {"pts": ["PTS"], "reb": ["REB"], "ast": ["AST"], "tpm": ["FG3M"], "stl": ["STL"], "blk": ["BLK"],
               "pra": ["PTS", "REB", "AST"], "pa": ["PTS", "AST"], "pr": ["PTS", "REB"], "ra": ["REB", "AST"], "sb": ["STL", "BLK"]}


def prior_key(name):
    import unicodedata, re
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^a-z ]", " ", s)
    return "".join(t for t in s.split() if t and t not in ("jr", "sr", "ii", "iii", "iv"))


def build_priors():
    import gzip, statistics
    season = season_label(SEASON_START.year - 1)
    path = os.path.join(HISTORY_DIR, f"{season}_players.json.gz")
    if not os.path.exists(path):
        log(f"player_priors: no history for {season}; run --history first")
        return
    d = json.load(gzip.open(path, "rt", encoding="utf-8"))
    ix = {c: i for i, c in enumerate(d["cols"])}
    per = {}
    for r in d["rows"]:
        if (r[ix["MIN"]] or 0) < 10:
            continue
        per.setdefault(r[ix["PLAYER_ID"]], {"name": r[ix["PLAYER_NAME"]], "games": []})["games"].append(r)
    out = {}
    for pid, v in per.items():
        gs = v["games"]
        if len(gs) < 15:
            continue
        m, sd = {}, {}
        for k, cols in PRIOR_STATS.items():
            vals = [sum((g[ix[c]] or 0) for c in cols) for g in gs]
            m[k] = round(statistics.mean(vals), 2)
            sd[k] = round(statistics.stdev(vals), 2)
        out[prior_key(v["name"])] = {"id": pid, "g": len(gs), "min": round(statistics.mean(g[ix["MIN"]] for g in gs), 1), "m": m, "s": sd}
    with open(os.path.join(DATA, "player_priors.json"), "w", encoding="utf-8") as fh:
        json.dump({"season": season, "players": out}, fh, separators=(",", ":"), ensure_ascii=False)
    log(f"player_priors.json: {len(out)} players from {season}")


# ----------------------------------------------------------------------
# git
# ----------------------------------------------------------------------
def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def push():
    status = git("status", "--porcelain", "data")
    if not status.stdout.strip():
        log("git: nothing changed")
        return
    git("add", "data")
    msg = f"data: {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    commit = git("commit", "-m", msg)
    if commit.returncode != 0 and "nothing to commit" not in commit.stdout.lower():
        log(f"git commit failed: {commit.stdout}{commit.stderr}")
        return
    pulled = git("pull", "--rebase", "--autostash")
    if pulled.returncode != 0:
        log(f"git pull --rebase failed: {pulled.stderr.strip()}")
    result = git("push")
    if result.returncode != 0:
        log(f"git push failed: {result.stderr.strip()}")
    else:
        log("git: pushed")


# ----------------------------------------------------------------------
# ---------------------------------------------------------------------------
# logs.json: one compact file the app's Worker reads (last 30 regular-season
# games per player, newest first). Keyed by normalized name so ESPN names match.
# ---------------------------------------------------------------------------
def norm_name(s):
    import re, unicodedata
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    toks = [t for t in re.sub(r"[^a-z ]", " ", s).split() if t not in ("jr", "sr", "ii", "iii", "iv")]
    return "".join(toks)


# ----------------------------------------------------------------------
# Positions and defence by position
# ----------------------------------------------------------------------
DVP_STATS = ("pts", "reb", "ast", "tpm", "stl", "blk")
DVP_PRIOR_GAMES = 10   # team-wide ratio: shrink toward 1.0 by this many average player-games
DVP_POS_GAMES = 40     # position ratio: shrink toward the team-wide ratio by this many


def player_index_positions():
    """NBA.com player index: one call, POSITION for every player ('G', 'G-F', 'F-C', 'C').
    Returns {personId: 'G'|'F'|'C'} using the first listed position, or {} on failure."""
    try:
        from nba_api.stats.endpoints import PlayerIndex
        d = retry(lambda: PlayerIndex(league_id="00", season=season_label(SEASON_START.year), timeout=TIMEOUT).get_normalized_dict(), "player index")
        out = {}
        for r in (d or {}).get("PlayerIndex", []):
            pos = (r.get("POSITION") or "").strip()
            if pos and pos[0] in "GFC":
                out[r.get("PERSON_ID")] = pos[0]
        log(f"player index: {len(out)} positions")
        return out
    except Exception:
        log(f"player index: failed, using box-score starts and stat guesses\n{traceback.format_exc()}")
        return {}


def guess_position(logrows):
    """Last resort for a bench player NBA.com did not list: per-36 rebounds/blocks/assists."""
    m = sum(g["min"] for g in logrows) or 1
    p36 = lambda k: sum(g.get(k, 0) for g in logrows) * 36 / m
    if p36("reb") >= 10.5 or p36("blk") >= 1.8:
        return "C"
    if p36("ast") >= 5.0:
        return "G"
    return "F"


def assign_positions(per, index=None):
    """G / F / C for every player: most frequent starting position, else the NBA.com
    player index, else a guess from his stats. Writes rec['pos'] and rec['posFrom']."""
    if index is None:
        index = player_index_positions()
    for rec in per.values():
        starts = rec.get("_starts") or {}
        if starts:
            rec["pos"], rec["posFrom"] = max(starts, key=starts.get), "starts"
        elif index.get(rec.get("pid")):
            rec["pos"], rec["posFrom"] = index[rec["pid"]], "index"
        elif rec["log"]:
            rec["pos"], rec["posFrom"] = guess_position(rec["log"]), "guess"


def dvp_table(per, before=None, since=None):
    """Defence by position, measured against expectation.

    For every player-game: expected stat = the player's own per-minute rate in his OTHER
    games x his minutes that night. For each opponent and position (G/F/C) the ratio
    sum(actual) / sum(expected) says how much that defence gives up versus normal:
    1.08 = 8% more than those players usually produce. Each ratio is shrunk toward 1.0 by
    DVP_PRIOR_GAMES average player-games. Optional before/since limit the dates (backtest)."""
    totals = {}
    for rec in per.values():
        rows = [g for g in rec["log"] if (before is None or g["date"] < before) and (since is None or g["date"] >= since)]
        rows_all = [g for g in rec["log"] if before is None or g["date"] < before]
        pos = rec.get("pos")
        if pos not in ("G", "F", "C") or len(rows_all) < 5:
            continue
        mins = sum(g["min"] for g in rows_all)
        if mins < 60:
            continue
        sums = {k: sum(g.get(k, 0) for g in rows_all) for k in DVP_STATS}
        for g in rows:
            if g["min"] < 6 or mins - g["min"] <= 0:
                continue
            cell = totals.setdefault(g["opp"], {}).setdefault(pos, {"n": 0, "a": {k: 0.0 for k in DVP_STATS}, "e": {k: 0.0 for k in DVP_STATS}})
            cell["n"] += 1
            for k in DVP_STATS:
                cell["a"][k] += g.get(k, 0)
                cell["e"][k] += (sums[k] - g.get(k, 0)) / (mins - g["min"]) * g["min"]  # leave this game out
    # Two levels: the team's ratio over all positions (shrunk toward 1.0), then each
    # position's ratio shrunk toward its team's. Early in the season a position has few
    # games and leans on the team number; it earns its own as the games pile up.
    keys = DVP_STATS + ("pra",)
    val = lambda c, k: sum(c[k2] for k2 in ("pts", "reb", "ast")) if k == "pra" else c[k]
    avg = {}
    for pos in ("G", "F", "C", "all"):
        cells = [c for t in totals.values() for p2, c in t.items() if pos in (p2, "all")]
        n = sum(c["n"] for c in cells) or 1
        avg[pos] = {k: sum(val(c["e"], k) for c in cells) / n for k in keys}
    out = {}
    for team, bypos in totals.items():
        A = {k: sum(val(c["a"], k) for c in bypos.values()) for k in keys}
        E = {k: sum(val(c["e"], k) for c in bypos.values()) for k in keys}
        teamr = {}
        for k in keys:
            K = DVP_PRIOR_GAMES * avg["all"][k]
            teamr[k] = (A[k] + K) / (E[k] + K) if E[k] + K > 0 else 1.0
        out[team] = {"all": {k: round(teamr[k], 3) for k in keys}}
        out[team]["all"]["n"] = sum(c["n"] for c in bypos.values())
        for pos, c in bypos.items():
            r = {}
            for k in keys:
                K = DVP_POS_GAMES * avg[pos][k]
                r[k] = round((val(c["a"], k) + K * teamr[k]) / (val(c["e"], k) + K), 3) if val(c["e"], k) + K > 0 else round(teamr[k], 3)
            r["n"] = c["n"]
            out[team][pos] = r
    for pos in ("G", "F", "C", "all"):  # rank 1 = gives up least = toughest matchup
        order = sorted((t for t in out if pos in out[t]), key=lambda t: out[t][pos]["pra"])
        for i, t in enumerate(order):
            out[t][pos]["rank"] = i + 1
    return out


DVP_BETA_PRIOR = {"pts": 0.3, "reb": 0.2, "ast": 0.4, "tpm": 0.2, "stl": 0.2, "blk": 0.2, "pra": 0.35}
DVP_BETA_WEIGHT = 2000  # player-games the prior is worth when blending with the measured beta


def fit_dvp_beta(per, max_dates=20):
    """How strongly each stat follows the matchup, measured walk-forward on this season:
    for each recent date D, ratios from games before D vs how far players landed from
    their own expectation on D. Least-squares beta in actual/expected ~ ratio ** beta,
    blended with DVP_BETA_PRIOR by sample size and kept within 0..0.8. The app multiplies
    a projection by ratio ** beta, so 0 = ignore the matchup, 1 = take it at face value."""
    import math
    dates = sorted({g["date"] for r in per.values() for g in r["log"]})
    test = dates[len(dates) // 2:][-max_dates:]
    keys = tuple(DVP_BETA_PRIOR)
    xs = {k: [] for k in keys}
    for D in test:
        table = dvp_table(per, before=D)
        for rec in per.values():
            pos = rec.get("pos")
            prior = [g for g in rec["log"] if g["date"] < D]
            if pos not in ("G", "F", "C") or len(prior) < 5:
                continue
            mins = sum(g["min"] for g in prior)
            for g in rec["log"]:
                if g["date"] != D or g["min"] < 15:
                    continue
                cell = table.get(g["opp"], {}).get(pos)
                if not cell:
                    continue
                for k in keys:
                    ks = ("pts", "reb", "ast") if k == "pra" else (k,)
                    exp = sum(sum(h.get(s2, 0) for h in prior) for s2 in ks) / mins * g["min"]
                    if exp >= 1.0:
                        xs[k].append((math.log(cell[k]), math.log((sum(g.get(s2, 0) for s2 in ks) + 0.5) / (exp + 0.5))))
    out = {}
    for k in keys:
        v, prior = xs[k], DVP_BETA_PRIOR[k]
        if len(v) < 50:
            out[k] = {"beta": prior, "measured": None, "n": len(v)}
            continue
        mx = sum(a for a, _ in v) / len(v); my = sum(b for _, b in v) / len(v)
        sxx = sum((a - mx) ** 2 for a, _ in v); sxy = sum((a - mx) * (b - my) for a, b in v)
        b = sxy / sxx if sxx else 0.0
        w = len(v) / (len(v) + DVP_BETA_WEIGHT)
        out[k] = {"beta": round(min(0.8, max(0.0, w * b + (1 - w) * prior)), 3), "measured": round(b, 3), "n": len(v)}
    return out


def build_dvp(per):
    table = dvp_table(per)
    try:
        beta = fit_dvp_beta(per)
    except Exception:
        log(f"dvp beta fit failed, using priors\n{traceback.format_exc()}")
        beta = {k: {"beta": v, "measured": None, "n": 0} for k, v in DVP_BETA_PRIOR.items()}
    src = {}
    for rec in per.values():
        src[rec.get("posFrom", "none")] = src.get(rec.get("posFrom", "none"), 0) + 1
    out = {"asOf": datetime.now().isoformat(timespec="seconds"), "priorGames": DVP_PRIOR_GAMES, "posGames": DVP_POS_GAMES,
           "stats": list(DVP_STATS) + ["pra"], "beta": beta, "positionsFrom": src, "teams": table}
    with open(os.path.join(DATA, "dvp.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, separators=(",", ":"))
    log(f"dvp.json: {len(table)} teams; positions from {src}")


def build_logs():
    per = load_player_games()
    assign_positions(per)
    try:
        build_dvp(per)
    except Exception:
        log(f"dvp.json: failed, app keeps team-wide defence\n{traceback.format_exc()}")
    for rec in per.values():
        rec["log"] = rec["log"][:30]
        rec.pop("_starts", None)
    out = {"asOf": datetime.now().isoformat(timespec="seconds"), "players": per}
    with open(os.path.join(DATA, "logs.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, separators=(",", ":"), ensure_ascii=False)
    log(f"logs.json: {len(per)} players")


def load_player_games():
    """Every regular-season player-game this season from data/games, newest first per player."""
    import glob
    per = {}
    seen = set()
    for f in sorted(glob.glob(os.path.join(GAMES_DIR, "*.json"))):
        with open(f, encoding="utf-8") as fh:
            d = json.load(fh)
        for g in d.get("games", []):
            if not str(g.get("gameId", "")).startswith("002"):
                continue  # regular season only
            code = g.get("gameCode", "")
            try:
                away, home = code.split("/")[1][:3], code.split("/")[1][3:]
            except Exception:
                continue
            for p in g.get("players", []):
                m = p.get("minutes") or ""
                if ":" not in m:
                    continue
                if (g["gameId"], p.get("personId")) in seen:
                    continue
                seen.add((g["gameId"], p.get("personId")))
                a, b = m.split(":")[:2]
                mins = int(a) + int(b) / 60
                if mins <= 0:
                    continue
                t = p.get("teamTricode")
                name = f"{p.get('firstName', '')} {p.get('familyName', '')}".strip()
                rec = per.setdefault(norm_name(name), {"name": name, "pid": p.get("personId"), "team": t, "pos": "", "log": []})
                rec["team"] = t
                if p.get("position"):  # only starters get one in the box score; count them
                    starts = rec.setdefault("_starts", {})
                    starts[p["position"]] = starts.get(p["position"], 0) + 1
                rec["log"].append({
                    "date": d["date"], "opp": away if t == home else home, "home": t == home, "min": round(mins, 1),
                    "pts": p.get("points", 0), "reb": p.get("reboundsTotal", 0), "ast": p.get("assists", 0),
                    "stl": p.get("steals", 0), "blk": p.get("blocks", 0), "tpm": p.get("threePointersMade", 0),
                    "to": p.get("turnovers", 0), "fgm": p.get("fieldGoalsMade", 0), "fga": p.get("fieldGoalsAttempted", 0),
                    "ftm": p.get("freeThrowsMade", 0), "fta": p.get("freeThrowsAttempted", 0),
                    "usg": p.get("usagePercentage"),
                    "st": 1 if p.get("position") else 0,  # started (only starters get a position in the box score)
                })
    for rec in per.values():
        rec["log"].sort(key=lambda x: x["date"], reverse=True)
    return per


# ----------------------------------------------------------------------
# pbpstats: who gains when a teammate sits ("with or without you")
# ----------------------------------------------------------------------
WOWY_FIELDS = (("min", "Minutes"), ("poss", "OffPoss"), ("pts", "Points"), ("reb", "Rebounds"), ("ast", "Assists"),
               ("tpm", "FG3M"), ("stl", "Steals"), ("blk", "Blocks"), ("to", "Turnovers"), ("usg", "Usage"))


def pbp_players(team_id, extra=None):
    """Season totals per player for one team, optionally filtered (e.g. a teammate off the floor)."""
    params = {"Season": PBP_SEASON, "SeasonType": "Regular Season", "TeamId": team_id, "Type": "Player"}
    params.update(extra or {})
    def call():
        r = requests.get(f"{PBP}/get-wowy-stats/nba", params=params, timeout=120, headers={"User-Agent": "dr7-fantasy-data"})
        r.raise_for_status()
        return r.json()
    d = retry(call, f"pbpstats {team_id} {extra or ''}")
    time.sleep(1.0)
    if not d:
        return None
    out = {}
    for row in d.get("multi_row_table_data") or []:
        name = row.get("Name") or ""
        rec = {k: round(float(row.get(src) or 0), 1) for k, src in WOWY_FIELDS}
        if rec["min"] > 0:
            rec["n"] = name
            rec["id"] = str(row.get("EntityId") or "")
            out[norm_name(name)] = rec
    return out


def build_wowy():
    """data/wowy.json: per team, every player's totals, and the same totals in the minutes each of the
    team's top-4-minute players was OFF the floor. The app turns these into per-minute rates and usage,
    so it can show who picks up shots, rebounds and assists when a questionable player sits."""
    path = os.path.join(DATA, "wowy.json")
    try:
        with open(path, encoding="utf-8") as fh:
            cur = json.load(fh)
        if cur.get("season") != PBP_SEASON:
            cur = {}
    except (OSError, ValueError):
        cur = {}
    teams = cur.get("teams") or {}
    lst = retry(lambda: requests.get(f"{PBP}/get-teams/nba", timeout=60).json(), "pbpstats teams")
    if not lst or not lst.get("teams"):
        log("wowy.json: pbpstats unreachable, kept the old file")
        return
    now = datetime.now()
    def age(t):
        try:
            return (now - datetime.fromisoformat(teams[t["text"]]["at"])).total_seconds() / 3600
        except Exception:
            return 1e9
    todo = sorted(lst["teams"], key=age, reverse=True)
    todo = [t for t in todo if age(t) >= WOWY_MAX_AGE_H][:WOWY_TEAMS_PER_RUN]
    if not todo:
        log("wowy.json: every team fresh")
        return
    done, t0 = 0, time.time()
    for t in todo:
        if time.time() - t0 > WOWY_BUDGET_S:
            log(f"  wowy: 10-minute budget used, {len(todo) - done} team(s) left for the next run")
            break
        tri, tid = t["text"], t["id"]
        base = pbp_players(tid)
        if not base:
            continue
        rec = {"at": now.isoformat(timespec="seconds"), "id": tid, "players": base, "off": {}}
        for key, p in sorted(base.items(), key=lambda kv: -kv[1]["min"])[:WOWY_KEY_PLAYERS]:
            off = pbp_players(tid, {"0Exactly0OnFloor": p["id"]})
            if off is not None:
                off.pop(key, None)
                rec["off"][key] = {"n": p["n"], "players": off}
        teams[tri] = rec
        done += 1
        log(f"  wowy {tri}: {len(base)} players, {len(rec['off'])} key players")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"asOf": now.isoformat(timespec="seconds"), "season": PBP_SEASON, "source": "pbpstats.com", "teams": teams},
                  fh, separators=(",", ":"), ensure_ascii=False)
    log(f"wowy.json: {done} team(s) refreshed, {len(teams)} in file")


# ---------------------------------------------------------------------------
# zones.json: where shots come from, for the app's offence and defence maps.
# Five zones, [made, attempted] each: rim, paint, mid-range, corner 3, above-the-break 3.
# Defence is by the closest defender: NBA.com only splits that by shot type, not by spot on the floor.
# ---------------------------------------------------------------------------
ZONES = (("Restricted Area",), ("In The Paint (Non-RA)",), ("Mid-Range",), ("Left Corner 3", "Right Corner 3"), ("Above the Break 3",))
ZONE_DEF = (("rim", "Less Than 6Ft", "LT_06"), ("two", "2 Pointers", "FG2"), ("three", "3 Pointers", "FG3"))


def zone_rows(ep):
    """Shot-location tables have a two-level header: (id columns, {zone: [made, attempted]}) per row."""
    rs = ep.get_dict()["resultSets"]
    rs = rs[0] if isinstance(rs, list) else rs
    top, cols = rs["headers"][0], rs["headers"][1]["columnNames"]
    skip, span, cats = top["columnsToSkip"], top["columnSpan"], top["columnNames"]
    out = []
    for r in rs["rowSet"]:
        by = {c: (int(r[skip + i * span] or 0), int(r[skip + i * span + 1] or 0)) for i, c in enumerate(cats)}
        out.append((dict(zip(cols[:skip], r[:skip])), [[sum(by[c][k] for c in z) for k in (0, 1)] for z in ZONES]))
    return out


def zone_season(season):
    """{'players': {key: {id, n, t, s, d}}, 'teams': {tri: zones allowed}} for one season, or None if a table is missing."""
    from nba_api.stats.endpoints import LeagueDashPlayerShotLocations, LeagueDashTeamShotLocations, LeagueDashPtDefend
    from nba_api.stats.static import teams as static_teams
    tri = {t["id"]: t["abbreviation"] for t in static_teams.get_teams()}
    ep = retry(lambda: LeagueDashPlayerShotLocations(season=season, timeout=TIMEOUT), f"player zones {season}")
    time.sleep(REQUEST_PAUSE)
    op = retry(lambda: LeagueDashTeamShotLocations(season=season, measure_type_simple="Opponent", timeout=TIMEOUT), f"opponent zones {season}")
    time.sleep(REQUEST_PAUSE)
    if ep is None or op is None:
        return None
    players = {}
    for h, z in zone_rows(ep):
        if sum(a for _, a in z):
            players[norm_name(h["PLAYER_NAME"])] = {"id": h["PLAYER_ID"], "n": h["PLAYER_NAME"], "t": h["TEAM_ABBREVIATION"], "s": z}
    teams = {tri[h["TEAM_ID"]]: z for h, z in zone_rows(op) if h["TEAM_ID"] in tri}
    for key, cat, pre in ZONE_DEF:
        dep = retry(lambda: LeagueDashPtDefend(season=season, defense_category=cat, timeout=TIMEOUT), f"defence {cat} {season}")
        time.sleep(REQUEST_PAUSE)
        for r in rows(dep, "LeagueDashPTDefend"):
            made = r.get("FGM_LT_06" if pre == "LT_06" else pre + "M")
            att = r.get("FGA_LT_06" if pre == "LT_06" else pre + "A")
            usual = r.get("NS_LT_06_PCT" if pre == "LT_06" else f"NS_{pre}_PCT")
            p = players.get(norm_name(r["PLAYER_NAME"]))
            if p and att and usual is not None:
                p.setdefault("d", {})[key] = [int(made or 0), int(att), round(usual, 3)]  # what these shooters usually hit
    return {"players": players, "teams": teams} if players and len(teams) == 30 else None


def build_zones():
    path = os.path.join(DATA, "zones.json")
    try:
        with open(path, encoding="utf-8") as fh:
            cur = json.load(fh)
    except (OSError, ValueError):
        cur = {}
    this, last = season_label(SEASON_START.year), season_label(SEASON_START.year - 1)
    now = zone_season(this)
    if not now:
        log("zones.json: NBA.com gave no zone tables, kept the old file")
        return
    prev = cur.get("last") if cur.get("lastSeason") == last else None
    prev = prev or zone_season(last)  # a finished season never changes: fetched once
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"asOf": datetime.now().isoformat(timespec="seconds"), "source": "NBA.com", "season": this, "lastSeason": last if prev else None,
                   "zones": ["rim", "paint", "mid", "corner3", "top3"], "now": now, "last": prev}, fh, separators=(",", ":"), ensure_ascii=False)
    log(f"zones.json: {len(now['players'])} players, {len(now['teams'])} defences")


# ----------------------------------------------------------------------
# matchups.json: who guards whom this season (NBA.com matchup tracking), for the matchup card
#   Offensive players are grouped by height and usage (a "cell"). Each defender keeps his time and shots allowed per
#   cell, so the app can guess who will guard a player from who has guarded players like him.
#   Checked Dec 29, 2026 on 1,075 player-vs-team pairs: his real main defender was in the top 3 guesses 74% of the time
#   (49% when size and role are ignored). It describes a matchup; it does not change any projection.
# ----------------------------------------------------------------------
MATCHUP_MAX_AGE_H = 20   # 32 calls, so once a day is enough


def matchup_cell(height, usage):
    """Height in 2-inch steps from 6'0" (0-6), usage under 17 / 17-24 / 24+ (0-2) -> one number."""
    return max(0, min(6, int((height - 72) // 2))) * 3 + (0 if usage < 17 else 1 if usage < 24 else 2)


def matchup_table(bio, tables, tri):
    """bio: rows of the player bio table. tables: matchup rows (dicts), all teams. -> players + league shooting per cell."""
    info = {}
    for r in bio:
        try:
            info[r["PLAYER_ID"]] = (r["PLAYER_NAME"], tri.get(r["TEAM_ID"], r.get("TEAM_ABBREVIATION")), int(float(r["PLAYER_HEIGHT_INCHES"])), round(float(r["USG_PCT"]) * 100, 1))
        except (KeyError, TypeError, ValueError):
            continue
    league, cells, guarded, by = {}, {}, {}, {}
    for r in tables:
        o, d = r["OFF_PLAYER_ID"], r["DEF_PLAYER_ID"]
        sec = r.get("MATCHUP_TIME_SEC")
        if sec is None:  # older replies only have "12:38"
            mm, _, ss = str(r.get("MATCHUP_MIN") or "0:0").partition(":")
            sec = float(mm or 0) * 60 + float(ss or 0)
        sec, m, a = int(sec), int(r.get("MATCHUP_FGM") or 0), int(r.get("MATCHUP_FGA") or 0)
        if o not in info or d not in info or sec <= 0:
            continue
        c = matchup_cell(info[o][2], info[o][3])
        lg = league.setdefault(c, [0, 0])
        lg[0] += m
        lg[1] += a
        for box in (cells.setdefault(d, {}).setdefault(c, [0, 0, 0]), guarded.setdefault(d, {}).setdefault(o, [0, 0, 0]), by.setdefault(o, {}).setdefault(d, [0, 0, 0])):
            box[0] += sec
            box[1] += m
            box[2] += a
    top = lambda t, n: [[norm_name(info[k][0]), info[k][0]] + v for k, v in sorted(t.items(), key=lambda kv: -kv[1][0])[:n]]
    players = {}
    for pid, (name, team, h, u) in info.items():
        if pid in cells or pid in by:
            players[norm_name(name)] = {"n": name, "t": team, "h": h, "u": u, "c": matchup_cell(h, u),
                                        "d": [[c] + v for c, v in sorted(cells.get(pid, {}).items())], "g": top(guarded.get(pid, {}), 5), "by": top(by.get(pid, {}), 12)}
    return {"lg": [[c] + v for c, v in sorted(league.items())], "players": players}


def build_matchups():
    path = os.path.join(DATA, "matchups.json")
    try:
        with open(path, encoding="utf-8") as fh:
            age = datetime.now() - datetime.fromisoformat(json.load(fh)["asOf"])
        if age < timedelta(hours=MATCHUP_MAX_AGE_H):
            return
    except (OSError, ValueError, KeyError):
        pass
    from nba_api.stats.endpoints import LeagueDashPlayerBioStats, LeagueSeasonMatchups
    from nba_api.stats.static import teams as static_teams
    tri = {t["id"]: t["abbreviation"] for t in static_teams.get_teams()}
    season = season_label(SEASON_START.year)
    bio = rows(retry(lambda: LeagueDashPlayerBioStats(season=season, timeout=TIMEOUT), "player heights and usage"), "LeagueDashPlayerBioStats")
    time.sleep(REQUEST_PAUSE)
    if not bio:
        log("matchups.json: no player table, kept the old file")
        return
    tables, missed = [], 0
    for tid in tri:
        got = rows(retry(lambda: LeagueSeasonMatchups(season=season, def_team_id_nullable=tid, timeout=TIMEOUT), f"matchups {tri[tid]}"), "SeasonMatchups")
        time.sleep(REQUEST_PAUSE)
        tables += got
        missed += not got
        if missed > 3:  # NBA.com is refusing: stop asking
            break
    if missed > 3:
        log("matchups.json: too many teams missing, kept the old file")
        return
    out = matchup_table(bio, tables, tri)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"asOf": datetime.now().isoformat(timespec="seconds"), "source": "NBA.com", "season": season, **out}, fh, separators=(",", ":"), ensure_ascii=False)
    log(f"matchups.json: {len(out['players'])} players, {len(tables)} pairs" + (f", {missed} team(s) missing" if missed else ""))


# ----------------------------------------------------------------------
# injury_report.json: the NBA's official injury report, with a chance to play
#   Read three times a day: the 3 AM and 5 PM pulls, and 10:30 AM (run-injuries.bat).
#   The app falls back to ESPN by itself when this file is more than 12 hours old.
# ----------------------------------------------------------------------
REPORT_URL = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_{:%Y-%m-%d_%I_%M%p}.pdf"
# Share of rotation players (15+ min) in each status at 5 PM ET who played, 2024-25 to Dec 2026.
PLAYED = {"Out": 0.0, "Doubtful": 0.01, "Probable": 0.97, "Available": 0.97}
Q_BASE = 0.55
# Questionable: logistic fit on 2,438 player-games. Trained on 2024-25 alone and tested on later games: Brier 0.234,
# against 0.248 for status alone. The body part barely matters; whether he played his team's last game matters most.
Q_PART = (("illness", r"- (non-covid )?illness|illness; |flu|gastro|virus|migraine|covid", -0.060), ("achilles", r"achilles", -0.063),
          ("ankle", r"ankle", 0.139), ("knee", r"knee|patell|menisc|acl|mcl", 0.116), ("hamstring", r"hamstring", -0.374),
          ("calf", r"calf|soleus", 0.020), ("groin", r"groin|adductor", -0.037), ("thigh", r"quad|thigh", 0.009), ("hip", r"hip|glute", 0.0),
          ("back", r"back|lumbar|spine|sacro|disc", 0.092), ("foot", r"foot|toe|plantar|heel|midfoot|metatars", -0.051),
          ("shoulder", r"shoulder|rotator|labr|trap", -0.247), ("hand", r"hand|wrist|finger|thumb", 0.106), ("arm", r"elbow|arm|bicep|tricep", -0.103),
          ("face", r"face|nose|nasal|eye|head|jaw|tooth|teeth|orbital", 0.320), ("ribs", r"rib|abdom|oblique|chest|core", 0.052))
Q_TYPE = (("repair", r"surg|tear|torn|fractur|repair|stress", 0.045), ("management", r"manag|recover|recond|maint", 0.282), ("sprain", r"sprain", -0.106),
          ("strain", r"strain", 0.082), ("contusion", r"contus|bruis", -0.035), ("soreness", r"sore|tight|irrit|inflam", -0.091),
          ("spasms", r"spasm", -0.239), ("tendin", r"tendin|tendon", 0.142))
# Habits: times listed Questionable / times he played (teams, then players with 7+ listings who differ from average)
Q_TEAMS = "NOP 56/30,IND 108/80,GSW 129/87,CLE 83/38,MIL 82/39,PHX 81/35,DAL 126/70,BKN 38/22,SAS 59/45,CHA 53/22,NYK 86/53,POR 161/81,PHI 106/61,HOU 69/38,MEM 119/68,DET 73/36,LAL 68/44,BOS 75/32,WAS 32/17,ATL 81/43,MIN 77/50,OKC 58/32,SAC 41/22,LAC 58/34,MIA 88/44,UTA 61/31,CHI 119/55,TOR 98/53,ORL 44/16,DEN 109/56"
Q_PLAYERS = ("jamalmurray 29/13,aarongordon 25/9,anthonyedwards 25/21,lebronjames 24/21,joshgiddey 22/9,pjwashington 22/9,stephencurry 21/18,jamorant 19/8,andrewwiggins 18/8,"
             "graysonallen 18/5,andrewnembhard 18/14,joelembiid 18/15,tarieason 17/6,tjmcconnell 16/12,nikolajokic 16/11,garypayton 15/6,brandonwilliams 15/11,kawhileonard 15/13,"
             "lukadoncic 14/14,jalenbrunson 14/11,victorwembanyama 14/10,scottiebarnes 14/10,ayodosunmu 14/6,jonathankuminga 13/9,cadecunningham 13/4,joshhart 13/11,carislevert 12/3,"
             "quentingrimes 12/5,jaysontatum 12/8,jalensmith 12/5,santialdama 12/8,deandreayton 11/3,mylesturner 11/4,calebmartin 11/3,jamesharden 11/4,aaronnesmith 11/9,stephoncastle 11/9,"
             "scoothenderson 10/4,davionmitchell 10/3,samhauser 10/4,ivicazubac 10/9,domantassabonis 10/8,quintenpost 10/8,dorianfinneysmith 9/2,najimarshall 9/6,anferneesimons 9/3,"
             "mikeconley 9/2,desmondbane 9/7,ajgreen 9/3,guisantos 9/6,chetholmgren 9/6,micahpotter 9/6,garytrent 8/3,devinbooker 8/6,kyrieirving 8/3,jrueholiday 8/3,klaythompson 8/2,"
             "traeyoung 8/6,keyontegeorge 8/6,ruihachimura 7/1,jaracewalker 7/7,matasbuzelis 7/5,marcussmart 7/5,rjbarrett 7/5,alhorford 7/1,zaccharierisacher 7/5,zionwilliamson 7/5,"
             "juliusrandle 7/7,vitkrejci 7/2,jaylinwilliams 7/2")


def habit(table, key, prior):
    """How far above or below 55% this team or player has been, pulled toward 55% by `prior` listings."""
    for item in table.split(","):
        k, v = item.rsplit(" ", 1)
        if k == key:
            n, y = map(int, v.split("/"))
            return (y + Q_BASE * prior) / (n + prior) - Q_BASE
    return 0.0


def play_chance(status, reason, key, team, log=None, team_dates=None, day=None):
    """Chance he plays, 0 to 1. Questionable uses the fit when he is a rotation player with 8+ games this season."""
    import math, re
    if status in PLAYED:
        return PLAYED[status]
    past = sorted((g for g in (log or []) if g.get("min", 0) > 0 and (not day or g["date"] < day)), key=lambda g: g["date"])
    mins = [g["min"] for g in past[-10:]]
    if len(past) < 8 or sum(mins) / len(mins) < 15:
        return Q_BASE
    missed = sum(1 for d in (team_dates or []) if past[-1]["date"] < d and (not day or d < day))
    low = reason.lower()
    first = lambda rules: next((w for _, rx, w in rules if re.search(rx, low)), 0.0)
    z = -0.165 + first(Q_PART) + first(Q_TYPE) + (0.882 if missed >= 4 else 0.592 if missed >= 2 else 0.738 if missed == 1 else 0.0)
    z += 0.172 * (sum(mins) / len(mins) - 25) / 8 + 0.670 * 2 * habit(Q_PLAYERS, key, 4) + 0.636 * 2 * habit(Q_TEAMS, team, 20)
    return round(1 / (1 + math.exp(-z)), 3)


def report_rows(pages):
    """pages: one list of (x, y from the top, word) per page. Columns sit at fixed places: date, time, matchup, team,
    player, status, reason. A long reason wraps above and below its row, so each piece goes to the nearest status."""
    import re
    rows, date_, match, team = [], None, "", ""
    for words in pages:
        words = [w for w in words if w[1] < 535]                       # drop the page footer
        head = [w[1] for w in words if w[2] in ("Matchup", "Status")]
        words = [w for w in words if w[1] > (max(head) + 3 if head else 70)]  # and the title and header
        cell = lambda y, a, b: " ".join(w[2] for w in sorted(words) if a <= w[0] < b and abs(w[1] - y) <= 1.5).strip()
        lines = []
        for y in sorted({round(w[1], 1) for w in words}):
            if lines and y - lines[-1] <= 1.5:
                continue
            lines.append(y)
        here = []
        for y in lines:
            m = re.match(r"(\d\d)/(\d\d)/(\d{4})$", cell(y, 0, 110))
            if m:
                date_ = f"{m[3]}-{m[1]}-{m[2]}"
            if "@" in cell(y, 195, 262):
                match = cell(y, 195, 262)
            team = cell(y, 262, 424) or team
            status = cell(y, 580, 662)
            if status:
                here.append([date_, match, team, cell(y, 424, 580), status, [], y])
        for w in sorted((w for w in words if w[0] >= 662), key=lambda w: (round(w[1]), w[0])):
            near = min(here, key=lambda r: abs(r[6] - w[1]), default=None)
            if near and abs(near[6] - w[1]) <= 22:
                near[5].append(w[2])
        rows += [r[:5] + [" ".join(r[5])] for r in here if "," in r[3] and r[0]]
    return rows


def eastern_now():
    """US Eastern time without needing a time zone database (Windows has none)."""
    from datetime import timezone
    u = datetime.now(timezone.utc).replace(tzinfo=None)
    first = lambda month, nth: (lambda d: d + timedelta(days=(6 - d.weekday()) % 7 + 7 * (nth - 1)))(datetime(u.year, month, 1))
    summer = first(3, 2) + timedelta(hours=7) <= u < first(11, 1) + timedelta(hours=6)
    return u - timedelta(hours=4 if summer else 5)


def build_injury_report():
    try:
        import io
        import pdfplumber
    except ImportError:
        log("injury_report.json: skipped, run setup-injury-check.bat once to add the PDF reader")
        return False
    from nba_api.stats.static import teams as static_teams
    et = eastern_now()
    t = et.replace(minute=et.minute // 15 * 15, second=0, microsecond=0)
    pdf = None
    for _ in range(16):  # newest first, back four hours
        r = requests.get(REPORT_URL.format(t), timeout=30)
        if r.status_code == 200 and r.content[:4] == b"%PDF":
            pdf = r.content
            break
        t -= timedelta(minutes=15)
        time.sleep(0.3)
    if not pdf:
        log("injury_report.json: no NBA report in the last four hours, kept the old file")
        return False
    # the file has no space characters, only 2-point gaps between words, so split on small gaps
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        rows = report_rows([[(w["x0"], w["top"], w["text"]) for w in p.extract_words(x_tolerance=1.2)] for p in doc.pages])
    if not rows:
        log("injury_report.json: the report could not be read, kept the old file")
        return False
    try:
        with open(os.path.join(DATA, "logs.json"), encoding="utf-8") as fh:
            players = json.load(fh)["players"]
    except (OSError, ValueError, KeyError):
        players = {}
    tri = {x["full_name"]: x["abbreviation"] for x in static_teams.get_teams()}
    tri["LA Clippers"] = "LAC"
    dates = {}
    for p in players.values():
        for g in p.get("log", []):
            dates.setdefault(p.get("team"), {}).setdefault(g["date"], 0)
            dates[p.get("team")][g["date"]] += 1
    out = []
    for day, match, team, name, status, why in rows:
        if "G League" in why:
            continue
        last, first = [x.strip().replace("- ", "-") for x in name.split(",", 1)]
        key, abbr = norm_name(f"{first} {last}"), tri.get(team, "")
        rec = players.get(key, {})
        real = [d for d, n in dates.get(rec.get("team"), {}).items() if n >= 5]
        why = why.replace("Injury/Illness - ", "").replace("Injury/Illness -", "").strip()
        out.append({"k": key, "n": f"{first} {last}", "t": abbr, "d": day, "st": status, "why": why,
                    "p": play_chance(status, "- " + why, key, abbr, rec.get("log"), real, day)})
    with open(os.path.join(DATA, "injury_report.json"), "w", encoding="utf-8") as fh:
        json.dump({"at": datetime.utcnow().isoformat(timespec="seconds") + "Z", "report": t.strftime("%Y-%m-%d %I:%M %p ET"), "source": "NBA official injury report", "rows": out},
                  fh, separators=(",", ":"), ensure_ascii=False)
    log(f"injury_report.json: {len(out)} players, report of {t:%b %d %I:%M %p} ET")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true", help="scan the whole season")
    ap.add_argument("--days", type=int, default=3, help="how many days back (default 3)")
    ap.add_argument("--force", action="store_true", help="rewrite dates already saved")
    ap.add_argument("--no-push", action="store_true", help="skip git commit and push")
    ap.add_argument("--no-espn", action="store_true", help="skip injuries and odds")
    ap.add_argument("--no-wowy", action="store_true", help="skip pbpstats on/off (with-or-without-you) data")
    ap.add_argument("--history", type=int, default=0, help="one-off: pull this many past seasons, then stop")
    ap.add_argument("--injuries", action="store_true", help="only the NBA injury report, then stop (the 10:30 AM check)")
    args = ap.parse_args()

    if args.injuries:
        if build_injury_report() and not args.no_push:
            push()
        return

    if args.history:
        log(f"=== history: last {args.history} season(s)")
        wrote = pull_history(args.history, force=args.force)
        build_priors()
        log(f"=== history done: {wrote} file(s) written")
        if not args.no_push:
            push()
        return

    os.makedirs(GAMES_DIR, exist_ok=True)
    os.makedirs(SEASON_DIR, exist_ok=True)

    yesterday = date.today() - timedelta(days=1)
    start = SEASON_START if args.backfill else yesterday - timedelta(days=args.days - 1)

    log(f"=== pull start: {start} -> {yesterday} ({'backfill' if args.backfill else 'incremental'})")

    written = 0
    day = start
    while day <= yesterday:
        try:
            if pull_date(day, force=args.force):
                written += 1
        except Exception:
            log(f"{day}: unhandled error\n{traceback.format_exc()}")
        day += timedelta(days=1)

    if not args.no_espn:
        espn_snapshot()

    try:
        build_schedule()
    except Exception:
        log(f"schedule.json: error\n{traceback.format_exc()}")

    try:
        build_logs()
    except Exception:
        log(f"logs.json: error\n{traceback.format_exc()}")

    try:
        build_injury_report()
    except Exception:
        log(f"injury_report.json: error, kept the old file\n{traceback.format_exc()}")

    try:
        build_zones()
    except Exception:
        log(f"zones.json: error, kept the old file\n{traceback.format_exc()}")

    try:
        build_matchups()
    except Exception:
        log(f"matchups.json: error, kept the old file\n{traceback.format_exc()}")

    if not args.no_wowy:
        try:
            build_wowy()
        except Exception:
            log(f"wowy.json: error, kept the old file\n{traceback.format_exc()}")

    with open(os.path.join(DATA, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump({
            "lastRun": datetime.now().isoformat(timespec="seconds"),
            "lastGameDate": yesterday.isoformat(),
            "datesWritten": written,
        }, fh, indent=2)

    log(f"=== done: {written} date file(s) written")

    if not args.no_push:
        push()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("interrupted")
        sys.exit(1)
