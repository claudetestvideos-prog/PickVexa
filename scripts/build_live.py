"""Slim odds_compare.py output into app/live.json for the app page.

Run after odds_compare.py:
  python3 build_live.py                       # reads ../odds-comparison/best_odds.json
  python3 build_live.py --src other.json      # any odds_compare.py output
Games are grouped by sport_key into the app's sport ids (NFL NBA NCAAF NCAAB NHL MLB SOC).
Sports in the source replace those in live.json; other sports already there are kept.
Keeps only the main line of each market.
"""
import argparse, json, os

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, 'best_odds.json')
OUT = os.path.join(HERE, '..', 'site', 'live.json')
SPORT_IDS = {'americanfootball_nfl': 'NFL', 'basketball_nba': 'NBA', 'americanfootball_ncaaf': 'NCAAF',
             'basketball_ncaab': 'NCAAB', 'icehockey_nhl': 'NHL', 'baseball_mlb': 'MLB'}


def sport_id(key):
    return SPORT_IDS.get(key) or ('SOC' if key.startswith('soccer_') else None)


def fair(rows):
    """No-vig probabilities from licensed sportsbook average prices (falls back to all)."""
    ps = []
    for r in rows:
        sb = [p for p, _, k in r['all'] if k == 'sportsbook'] or [p for p, _, _ in r['all']]
        ps.append(1 / (sum(sb) / len(sb)))
    s = sum(ps)
    return [round(p / s, 4) for p in ps]


def side(r):
    return [[p, t, k] for p, t, k in r['all']]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sport', help='sport id for files without sport_key (older output)', default='NFL')
    ap.add_argument('--src', default=SRC)
    args = ap.parse_args()
    d = json.load(open(args.src))
    by_sport = {}
    for g in d['games']:
        sid = sport_id(g['sport_key']) if g.get('sport_key') else args.sport
        if not sid:
            continue
        m, out = g['markets'], {'home': g['home'], 'away': g['away'], 'start': g['start']}
        h2h = {r['name']: r for r in m.get('h2h', {}).get('rows', [])}
        if g['home'] in h2h and g['away'] in h2h:
            a, h = h2h[g['away']], h2h[g['home']]
            if 'Draw' in h2h:  # soccer: three-way moneyline
                dr = h2h['Draw']
                out['ml'] = {'away': side(a), 'home': side(h), 'draw': side(dr), 'fair': fair([a, h, dr])}
            else:
                out['ml'] = {'away': side(a), 'home': side(h), 'fair': fair([a, h])}
        rows = m.get('spreads', {}).get('rows', [])
        if rows:
            r0 = rows[0]
            other = next((r for r in rows if r['name'] != r0['name'] and r['point'] == -r0['point']), None)
            if other:
                h, a = (r0, other) if r0['name'] == g['home'] else (other, r0)
                out['sp'] = {'point_home': h['point'], 'away': side(a), 'home': side(h), 'fair': fair([a, h])}
        rows = m.get('totals', {}).get('rows', [])
        if rows:
            r0 = rows[0]
            other = next((r for r in rows if r['name'] != r0['name'] and r['point'] == r0['point']), None)
            if other:
                o, u = (r0, other) if r0['name'] == 'Over' else (other, r0)
                out['tot'] = {'point': o['point'], 'over': side(o), 'under': side(u), 'fair': fair([o, u])}
        out['league'] = g.get('sport', '')
        by_sport.setdefault(sid, []).append(out)
    try:
        live = json.load(open(OUT))
    except (OSError, ValueError):
        live = {}
    sports = live.get('sports') or ({'NFL': live} if live.get('games') else {})
    for sid, games in by_sport.items():
        games.sort(key=lambda x: x['start'])
        sports[sid] = {'generated': d['meta']['generated'], 'games': games}
    live = {'generated': max(v['generated'] for v in sports.values()), 'sports': sports}
    json.dump(live, open(OUT, 'w'), separators=(',', ':'))
    print(f'wrote {OUT}: ' + ', '.join(f'{k} {len(v["games"])}' for k, v in sports.items()))


if __name__ == '__main__':
    main()
