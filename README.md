# dr7-fantasy-data

NBA data for the dR7 Fantasy app. Pulled nightly on PC-SALEM and pushed here,
so the app, drapha-PC and Claude all read from one place.

## Contents

| Path | What it holds | Updated |
|---|---|---|
| `data/games/YYYY-MM-DD.json` | Every final game that date: per-player traditional + advanced + usage stats, team totals, starters/bench | Nightly, append-only |
| `data/injuries.json` | Current injuries by team, with status and return dates (ESPN) | Every run |
| `data/injury_report.json` | The NBA's official injury report: status, reason and a chance to play for today's and tomorrow's games | Every run, plus 10:30 AM (`run-injuries.bat`) |
| `data/odds.json` | Spread and over/under for upcoming games (ESPN) | Every run |
| `data/logs.json` | Last 30 games per player this season, with position (G/F/C) and usage | Every run |
| `data/dvp.json` | Defence by position: for each team and G/F/C (plus `all`), how much opponents produced versus their own per-minute norm (1.08 = 8% more), rank 1 = toughest, and `beta`, the per-stat weight the app gives the matchup (re-fit nightly, walk-forward; `tools/dvp_fit.py` prints the backtest) | Every run |
| `data/schedule.json` | Whole regular season: `games` = `[date (US Eastern), away, home]` for every game, for fantasy playoff planning (ESPN's public team schedules, 30 requests). Rewritten only when the schedule changes | Every run |
| `data/wowy.json` | Who gains when a teammate sits, from pbpstats.com (free, no key): per team, each player's season totals (minutes, offensive possessions, pts/reb/ast/3PM/stl/blk/TO, usage %), and the same totals in the minutes each of the team's top-4-minute players was off the floor. pbpstats can be slow, so each run refreshes the 15 stalest teams (older than 20 h; two runs a day cover all 30), stopping after 10 minutes; `--no-wowy` skips it | Every run (15 teams) |
| `data/meta.json` | Timestamp of the last run | Every run |
| `data/history/<season>_players.json.gz`, `_teams.json.gz` | Past regular seasons: every player game and team game (NBA.com LeagueGameLog), compact `cols` + `rows` | Once, with `--history` |

## Running it

    python pull.py              # last 3 days + injuries/odds, then push
    python pull.py --backfill   # whole season from SEASON_START
    python pull.py --days 7     # last 7 days
    python pull.py --no-push    # write files, skip git
    python pull.py --force      # rewrite dates already saved
    python pull.py --history 5  # one-off: last 5 past seasons into data/history/ (about 10 calls)

Dates already saved are skipped, so re-running is safe and cheap.

The 10:30 AM injury check is set up once by double-clicking `setup-injury-check.bat`.

## Reading it from a Worker

Files are served raw, no token needed:

    https://raw.githubusercontent.com/drapha7/dr7-fantasy-data/main/data/injuries.json

## Sources

- Box scores: stats.nba.com via `nba_api`. Only responds to residential IPs,
  which is why this runs on PC-SALEM rather than in the cloud.
- Injuries and odds: ESPN's public endpoints. Undocumented, so they can change.
