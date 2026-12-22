"""Track record for Apollo: per-player season averages for the last 3 seasons + 9-cat rank.
Reads data/history/<season>_players.json.gz (pull.py --history), writes data/player_history.json.
Run: python tools/history_summary.py [data_dir]"""
import gzip, json, os, re, sys, unicodedata, statistics as S
DATA = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), '..', 'data')
def norm(n):
    n = unicodedata.normalize('NFD', n); n = ''.join(c for c in n if unicodedata.category(c) != 'Mn').lower()
    n = re.sub(r'\b(jr|sr|ii|iii|iv)\b\.?', '', n); return re.sub(r'[^a-z]', '', n)
files = sorted(f for f in os.listdir(os.path.join(DATA, 'history')) if f.endswith('_players.json.gz'))[-3:]
seasons, out = [], {}
for f in files:
    d = json.load(gzip.open(os.path.join(DATA, 'history', f))); c = {k: i for i, k in enumerate(d['cols'])}; seasons.append(d['season'])
    agg = {}
    for r in d['rows']:
        if not r[c['MIN']]: continue
        a = agg.setdefault(r[c['PLAYER_ID']], {'name': r[c['PLAYER_NAME']], 'team': r[c['TEAM_ABBREVIATION']], 'g': 0, 'min': 0, **{k: 0 for k in ['pts','reb','ast','tpm','stl','blk','to','fgm','fga','ftm','fta']}})
        a['team'] = r[c['TEAM_ABBREVIATION']]; a['g'] += 1; a['min'] += r[c['MIN']] or 0
        for k, col in [('pts','PTS'),('reb','REB'),('ast','AST'),('tpm','FG3M'),('stl','STL'),('blk','BLK'),('to','TOV'),('fgm','FGM'),('fga','FGA'),('ftm','FTM'),('fta','FTA')]: a[k] += r[c[col]] or 0
    # 9-cat value per game (z vs players with 20+ games and 15+ mpg), turnovers counted; pct cats weighted by volume
    pool = [a for a in agg.values() if a['g'] >= 20 and a['min'] / a['g'] >= 15]
    pg = lambda a, k: a[k] / a['g']
    st = {k: (S.mean(pg(a, k) for a in pool), S.pstdev(pg(a, k) for a in pool)) for k in ['pts','reb','ast','tpm','stl','blk','to']}
    lfg = sum(a['fgm'] for a in pool) / sum(a['fga'] for a in pool); lft = sum(a['ftm'] for a in pool) / sum(a['fta'] for a in pool)
    imp = lambda a, m, t, lg: (a[m] - lg * a[t]) / a['g']
    sfg = S.pstdev(imp(a, 'fgm', 'fga', lfg) for a in pool); sft = S.pstdev(imp(a, 'ftm', 'fta', lft) for a in pool)
    def val(a):
        v = sum((pg(a, k) - st[k][0]) / st[k][1] for k in ['pts','reb','ast','tpm','stl','blk']) - (pg(a, 'to') - st['to'][0]) / st['to'][1]
        return v + imp(a, 'fgm', 'fga', lfg) / sfg + imp(a, 'ftm', 'fta', lft) / sft
    ranked = sorted([a for a in agg.values() if a['g'] >= 20], key=val, reverse=True)
    rank = {id(a): i + 1 for i, a in enumerate(ranked)}
    for a in agg.values():
        if a['g'] < 5: continue
        row = [d['season'], a['team'], a['g'], round(a['min'] / a['g'], 1)] + [round(a[k] / a['g'], 2) for k in ['pts','reb','ast','tpm','stl','blk','to','fgm','fga','ftm','fta']] + [rank.get(id(a))]
        p = out.setdefault(norm(a['name']), {'name': a['name'], 's': []}); p['s'].append(row)
body = {'seasons': seasons, 'cols': ['season','team','g','min','pts','reb','ast','tpm','stl','blk','to','fgm','fga','ftm','fta','rank'], 'players': out}
json.dump(body, open(os.path.join(DATA, 'player_history.json'), 'w'), separators=(',', ':'))
print(len(out), 'players', seasons)
