"""Offline check of the who-guards-whom table: python tools/test_matchups.py"""
import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pull
import nba_api.stats.endpoints as E
from nba_api.stats.static import teams
tri = {t["id"]: t["abbreviation"] for t in teams.get_teams()}; BOS, CLE = 1610612738, 1610612739
assert [pull.matchup_cell(h, u) for h, u in ((70, 10), (73, 20), (80, 25), (90, 30))] == [0, 1, 14, 20]
P = [(1, "Paul George", BOS, "80", .26), (2, "Franz Wagner", CLE, "82", .28), (3, "Jimmy Butler III", CLE, "79", .25), (4, "No Height", CLE, None, .2)]
bio = [{"PLAYER_ID": i, "PLAYER_NAME": n, "TEAM_ID": t, "PLAYER_HEIGHT_INCHES": h, "USG_PCT": u} for i, n, t, h, u in P]
row = lambda o, d, s, m, a: {"OFF_PLAYER_ID": o, "DEF_PLAYER_ID": d, "MATCHUP_TIME_SEC": s, "MATCHUP_FGM": m, "MATCHUP_FGA": a}
T = [row(2, 1, 600, 3, 8), row(3, 1, 300, 4, 6), row(1, 3, 500, 5, 10), row(4, 1, 99, 1, 1), row(1, 2, 0, 0, 0), {"OFF_PLAYER_ID": 1, "DEF_PLAYER_ID": 2, "MATCHUP_MIN": "1:30", "MATCHUP_FGM": 0, "MATCHUP_FGA": 1}]
J = pull.matchup_table(bio, T, tri); g = J["players"]["paulgeorge"]
assert set(J["players"]) == {"paulgeorge", "franzwagner", "jimmybutler"}, "no height = left out; suffixes dropped"
assert g["g"] == [["franzwagner", "Franz Wagner", 600, 3, 8], ["jimmybutler", "Jimmy Butler III", 300, 4, 6]] and g["d"] == [[11, 300, 4, 6], [17, 600, 3, 8]], g
assert g["by"] == [["jimmybutler", "Jimmy Butler III", 500, 5, 10], ["franzwagner", "Franz Wagner", 90, 0, 1]] and g["t"] == "BOS" and g["u"] == 26.0
assert J["lg"] == [[11, 4, 6], [14, 5, 11], [17, 3, 8]]
# the build: 1 + 30 calls, written once a day, and refused tables keep the old file
calls = []; pull.time.sleep = lambda s: None; pull.DATA = tempfile.mkdtemp(); pull.log = lambda m: calls.append(m); fail = set()
pull.rows = lambda ep, name: ep or []
E.LeagueDashPlayerBioStats = lambda **k: bio
def M(**k): calls.append(k["def_team_id_nullable"]); return None if k["def_team_id_nullable"] in fail else T if k["def_team_id_nullable"] == BOS else [row(9, 9, 1, 0, 0)]
E.LeagueSeasonMatchups = M; path = os.path.join(pull.DATA, "matchups.json")
pull.build_matchups(); assert sum(isinstance(c, int) for c in calls) == 30; assert json.load(open(path, encoding="utf-8"))["players"]["paulgeorge"]["h"] == 80
calls.clear(); pull.build_matchups(); assert not calls, "fresh file: no calls"
j = json.load(open(path, encoding="utf-8")); j["asOf"] = "2026-01-01T00:00:00"; json.dump(j, open(path, "w")); fail.update(list(tri)[:6]); pull.build_matchups()
assert sum(isinstance(c, int) for c in calls) == 4 and json.load(open(path))["asOf"] == "2026-01-01T00:00:00", "stops asking and keeps the old file"
print("matchups ok")
