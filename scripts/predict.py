"""
Game prediction model v2: NFL, NBA, NHL, college football, college basketball,
English Premier League.

What it does, in plain terms:
  1. Downloads every result for this season and last season from free public
     datasets hosted on GitHub (nflverse, sportsdataverse/ESPN, FPL-Core-Insights).
  2. Gives every team an OFFENSE rating (points/goals it scores vs an average
     defense) and a DEFENSE rating (what it holds an average offense to), plus
     one home edge for the league. Recent games count more than old ones, last
     season counts less, and small samples get pulled toward average.
  3. For an upcoming game:
        home score = league avg + home offense - away defense + home edge/2
        away score = league avg + away offense - home defense - home edge/2
        spread = home - away, total = home + away
     Win chance:
        * NFL, NBA, college: normal curve with the league's typical miss (sigma).
        * NHL and soccer: goals are rare, so each side's goals are treated as
          Poisson counts. Soccer gets home/draw/away; NHL splits ties (overtime)
          50/50.
  4. Backtests itself: replays this season one date/week at a time using only
     games played BEFORE that date.

Run:  python3 predict.py            (writes predictions.json next to this file)
      python3 predict.py NFL NHL    (only those leagues)
Needs: pandas, numpy, pyarrow (pip install pandas numpy pyarrow)
MLB is not included: it is in its offseason (no games until late March).
"""
import io
import json
import math
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import warnings

import numpy as np
import pandas as pd

warnings.simplefilter("ignore", pd.errors.PerformanceWarning)

OUT = Path(__file__).resolve().parent.parent / "site" / "predictions.json"
GH = "https://raw.githubusercontent.com/"
NFL_URL = GH + "nflverse/nfldata/master/data/games.csv"
SDV_URL = GH + "sportsdataverse/{repo}/main/{lg}/schedules/parquet/{lg}_schedule_{year}.parquet"
NHL_URL = GH + "sportsdataverse/fastRhockey-nhl-raw/main/nhl/schedules/parquet/nhl_schedule_{year}.parquet"
EPL_URL = GH + "olbauday/FPL-Core-Insights/main/data/{season}/"

# ---- Settings. Every number here is a GUESS, lightly tuned on past seasons. ----
# half_life_days: a game this many days old counts half as much as today's.
# last_season_weight: how much last season's games count relative to this one's.
# ridge: how hard ratings get pulled toward average (bigger = more cautious).
# sigma: typical miss on the final margin (normal-curve sports only).
SETTINGS = {
    "NFL": dict(name="NFL", half_life_days=120, last_season_weight=0.5, ridge=4.0,
                sigma=13.0, dist="normal", step="label", days_ahead=10),
    "NBA": dict(name="NBA", half_life_days=60, last_season_weight=0.4, ridge=2.0,
                sigma=14.0, dist="normal", step="date", days_ahead=4),
    "NHL": dict(name="NHL", half_life_days=180, last_season_weight=0.5, ridge=8.0,
                dist="poisson_ot", step="date", days_ahead=3),
    "CFB": dict(name="College football", half_life_days=180, last_season_weight=0.5,
                ridge=1.0, sigma=16.0, dist="normal", step="label", days_ahead=10),
    "CBB": dict(name="College basketball", half_life_days=180, last_season_weight=0.5,
                ridge=1.0, sigma=12.0, dist="normal", step="date", days_ahead=2),
    "EPL": dict(name="Premier League", half_life_days=150, last_season_weight=0.5,
                ridge=3.0, xg_weight=0.5, dist="poisson_3way", step="label", days_ahead=10),
}
MIN_GAMES_COLLEGE = 5  # GUESS: teams with fewer games are lower-division; pooled into one "Non-D1" team


def _get(url):
    with urllib.request.urlopen(url, timeout=90) as r:
        return r.read()


def _et(series_utc):
    t = pd.to_datetime(series_utc, utc=True).dt.tz_convert("America/New_York")
    return t.dt.tz_localize(None)


# ----------------------------------------------------------------- loaders
# Each returns one row per game: season, date (ET day), when, label, home, away,
# home_score, away_score (NaN if not played), neutral, market_spread, market_total.

def load_nfl(season):
    df = pd.read_csv(io.BytesIO(_get(NFL_URL)), low_memory=False)
    df = df[df.season.isin([season - 1, season])].copy()
    out = pd.DataFrame({
        "season": df.season, "date": pd.to_datetime(df.gameday),
        "label": "Week " + df.week.astype(str), "home": df.home_team, "away": df.away_team,
        "home_score": df.home_score, "away_score": df.away_score,
        "neutral": df.location.eq("Neutral"),
        "market_spread": df.spread_line,  # nflverse: + means home favored
        "market_total": df.total_line,
        "home_qb": df.home_qb_name, "away_qb": df.away_qb_name,
    })
    out["when"] = out.date.dt.strftime("%a %b %-d") + " " + df.gametime.fillna("").astype(str) + " ET"
    return out.reset_index(drop=True)


def _load_espn(repo, lg, years, label_week=False):
    frames = []
    for y in years:
        d = pd.read_parquet(io.BytesIO(_get(SDV_URL.format(repo=repo, lg=lg, year=y))))
        frames.append(d.assign(season=y))
    d = pd.concat(frames, ignore_index=True)
    local = _et(d.date)
    done = d.status_type_completed.astype(bool)
    out = pd.DataFrame({
        "season": d.season, "date": local.dt.normalize(), "kick": local,
        "when": np.where(local.dt.hour.eq(0) & local.dt.minute.eq(0),
                         local.dt.strftime("%a %b %-d, time TBD"),
                         local.dt.strftime("%a %b %-d, %-I:%M %p ET")),
        "home": d.home_abbreviation, "away": d.away_abbreviation,
        "home_name": d.home_display_name, "away_name": d.away_display_name,
        "home_score": pd.to_numeric(d.home_score, errors="coerce").where(done),
        "away_score": pd.to_numeric(d.away_score, errors="coerce").where(done),
        "neutral": d.neutral_site.astype(bool),
        "note": d.notes_headline.fillna("") if "notes_headline" in d else "",
        "market_spread": np.nan, "market_total": np.nan,
    })
    if label_week and "week" in d:
        out["label"] = np.where(d.season_type.eq(3), "Bowls & playoff", "Week " + d.week.astype(str))
    else:
        out["label"] = out.date.dt.strftime("%a %b %-d")
    # Drop games that were postponed/cancelled with no date, or both teams missing
    return out.dropna(subset=["home", "away"]).reset_index(drop=True)


def _pool_small_programs(g, season):
    """College only: teams with very few games are lower-division opponents.
    Pool them into one 'Non-D1' team so they don't get average ratings."""
    cur = g[g.season == season]
    n = pd.concat([cur.home, cur.away]).value_counts()
    small = set(n[n < MIN_GAMES_COLLEGE].index)
    prev = g[g.season != season]
    n_prev = pd.concat([prev.home, prev.away]).value_counts()
    small |= set(n_prev[n_prev < MIN_GAMES_COLLEGE].index) - set(n[n >= MIN_GAMES_COLLEGE].index)
    for c in ("home", "away"):
        g[c + "_shown"] = g[c]
        g.loc[g[c].isin(small), c] = "Non-D1"
    return g


def load_nba(season):
    return _load_espn("hoopR-nba-raw", "nba", (season - 1, season))


def load_cbb(season):
    g = _load_espn("hoopR-mbb-raw", "mbb", (season - 1, season))
    return _pool_small_programs(g, season)


def load_cfb(season):
    g = _load_espn("cfbfastR-cfb-raw", "cfb", (season - 1, season), label_week=True)
    return _pool_small_programs(g, season)


def load_nhl(season):
    frames = []
    for y in (season - 1, season):
        d = pd.read_parquet(io.BytesIO(_get(NHL_URL.format(year=y))))
        frames.append(d[d.game_type == "R"].assign(season=y))
    d = pd.concat(frames, ignore_index=True)
    local = _et(d.game_time)
    done = d.game_state.isin(["OFF", "FINAL"])
    out = pd.DataFrame({
        "season": d.season, "date": local.dt.normalize(), "kick": local,
        "when": local.dt.strftime("%a %b %-d, %-I:%M %p ET"),
        "home": d.home_team_abbr, "away": d.away_team_abbr,
        "home_name": d.home_team_name, "away_name": d.away_team_name,
        "home_score": pd.to_numeric(d.home_score, errors="coerce").where(done),
        "away_score": pd.to_numeric(d.away_score, errors="coerce").where(done),
        "neutral": False, "market_spread": np.nan, "market_total": np.nan,
    })
    out["label"] = out.date.dt.strftime("%a %b %-d")
    return out


def load_epl(season_end):
    frames = []
    for y in (season_end - 1, season_end):
        season = f"{y - 1}-{y}"
        try:
            teams = pd.read_csv(io.BytesIO(_get(EPL_URL.format(season=season) + "teams.csv")))
        except urllib.error.HTTPError:
            continue  # season not in the dataset
        code = dict(zip(teams.code, teams.short_name))
        full = dict(zip(teams.code, teams.name))
        for gw in range(1, 39):
            url = EPL_URL.format(season=season) + f"By%20Gameweek/GW{gw}/matches.csv"
            try:
                m = pd.read_csv(io.BytesIO(_get(url)), low_memory=False)
            except urllib.error.HTTPError:
                break
            m = m[m.tournament.eq("prem")] if "tournament" in m else m
            m = m.assign(season=y, home=m.home_team.map(code), away=m.away_team.map(code),
                         home_name=m.home_team.map(full), away_name=m.away_team.map(full))
            frames.append(m)
    d = pd.concat(frames, ignore_index=True).drop_duplicates("match_id", keep="last")
    ko = pd.to_datetime(d.kickoff_time.astype(str).str[:19], format="%Y-%m-%dT%H:%M:%S")
    local = _et(ko.dt.tz_localize("Europe/London"))  # GUESS: kickoff times are UK local
    done = d.finished.astype(str).eq("True")
    out = pd.DataFrame({
        "season": d.season, "date": local.dt.normalize(), "kick": local,
        "when": local.dt.strftime("%a %b %-d, %-I:%M %p ET"),
        "label": "Matchweek " + d.gameweek.astype(int).astype(str),
        "home": d.home, "away": d.away, "home_name": d.home_name, "away_name": d.away_name,
        "home_score": pd.to_numeric(d.home_score, errors="coerce").where(done),
        "away_score": pd.to_numeric(d.away_score, errors="coerce").where(done),
        "home_xg": pd.to_numeric(d.home_expected_goals_xg, errors="coerce").where(done),
        "away_xg": pd.to_numeric(d.away_expected_goals_xg, errors="coerce").where(done),
        "neutral": False, "market_spread": np.nan, "market_total": np.nan,
    })
    return out.dropna(subset=["home", "away"]).reset_index(drop=True)


# ----------------------------------------------------------------- model
def fit(played, as_of, season, s):
    """Weighted ridge regression: score = mu + off[team] - def[opp] +/- hfa/2."""
    teams = sorted(set(played.home) | set(played.away))
    idx = {t: i for i, t in enumerate(teams)}
    n, G = len(teams), len(played)
    age = (as_of - played.date).dt.days.to_numpy()
    w = 0.5 ** (age / s["half_life_days"])
    w = w * np.where(played.season.to_numpy() == season, 1.0, s["last_season_weight"])
    hf = np.where(played.neutral.to_numpy(dtype=bool), 0.0, 0.5)
    h = played.home.map(idx).to_numpy()
    a = played.away.map(idx).to_numpy()
    hs = played.home_score.to_numpy(float)
    as_ = played.away_score.to_numpy(float)
    xw = s.get("xg_weight", 0)
    if xw and "home_xg" in played:  # soccer: blend real goals with expected goals (xG)
        hx, ax = played.home_xg.to_numpy(float), played.away_xg.to_numpy(float)
        hs = np.where(np.isnan(hx), hs, (1 - xw) * hs + xw * hx)
        as_ = np.where(np.isnan(ax), as_, (1 - xw) * as_ + xw * ax)

    X = np.zeros((2 * G, 2 * n + 2))
    r = np.arange(G)
    X[:, 0] = 1.0
    X[r, 1], X[G + r, 1] = hf, -hf
    X[r, 2 + h] = 1.0;  X[r, 2 + n + a] = -1.0      # home scoring
    X[G + r, 2 + a] = 1.0;  X[G + r, 2 + n + h] = -1.0  # away scoring
    y = np.concatenate([hs, as_])
    ws = np.concatenate([w, w])
    P = np.diag([0.0, 0.0] + [s["ridge"]] * (2 * n))
    beta = np.linalg.solve(X.T @ (X * ws[:, None]) + P, X.T @ (y * ws))
    return dict(mu=beta[0], hfa=beta[1],
                off={t: beta[2 + i] for t, i in idx.items()},
                dfn={t: beta[2 + n + i] for t, i in idx.items()})


def norm_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _pois(lam, kmax=12):
    k = np.arange(kmax + 1)
    return np.exp(-lam + k * np.log(lam) - np.array([math.lgamma(i + 1) for i in k]))


def predict_game(m, home, away, neutral, s):
    hf = 0.0 if neutral else m["hfa"] / 2
    hp = m["mu"] + m["off"].get(home, 0) - m["dfn"].get(away, 0) + hf
    ap = m["mu"] + m["off"].get(away, 0) - m["dfn"].get(home, 0) - hf
    out = dict(home_pts=hp, away_pts=ap, spread=hp - ap, total=hp + ap, draw=0.0)
    if s["dist"] == "normal":
        out["home_win"] = norm_cdf((hp - ap) / s["sigma"])
    else:
        hp, ap = max(hp, 0.15), max(ap, 0.15)
        grid = np.outer(_pois(hp), _pois(ap))  # P(home=i, away=j)
        ph, pd_, pa = np.tril(grid, -1).sum(), np.trace(grid), np.triu(grid, 1).sum()
        if s["dist"] == "poisson_ot":  # NHL: ties go to OT/shootout, ~coin flip (GUESS)
            out["home_win"] = ph + pd_ / 2
        else:
            out["home_win"], out["draw"] = ph, pd_
    out["away_win"] = 1 - out["home_win"] - out["draw"]
    return out


# ----------------------------------------------------------------- backtest
def run_backtest(games, season, s):
    cur = games[(games.season == season) & games.home_score.notna()]
    rows = []
    for _, block in cur.groupby(s["step"], sort=False):
        as_of = block.date.min()
        hist = games[games.home_score.notna() & (games.date < as_of)]
        if (hist.season == season).sum() < 20:
            continue  # skip the first few days/weeks of the season
        m = fit(hist, as_of, season, s)
        for g in block.itertuples():
            p = predict_game(m, g.home, g.away, g.neutral, s)
            rows.append(dict(margin=g.home_score - g.away_score,
                             total=g.home_score + g.away_score,
                             mkt_spread=g.market_spread, mkt_total=g.market_total,
                             spread=p["spread"], pred_total=p["total"],
                             home_win=p["home_win"], draw=p["draw"], away_win=p["away_win"]))
    return pd.DataFrame(rows)


def summarize(p):
    if p.empty:
        return {}
    actual = np.sign(p.margin)  # 1 home, 0 draw, -1 away
    pick = np.select([(p.home_win >= p.away_win) & (p.home_win >= p.draw),
                      (p.away_win > p.home_win) & (p.away_win >= p.draw)], [1, -1], 0)
    out = dict(
        games=int(len(p)),
        winner_pct=round(float((pick == actual).mean()), 3),
        brier=round(float(((p.home_win - (actual > 0)) ** 2).mean()), 4),
        spread_mae=round(float((p.spread - p.margin).abs().mean()), 2),
        total_mae=round(float((p.pred_total - p.total).abs().mean()), 2),
        margin_sd=round(float((p.margin - p.spread).std()), 2),
    )
    mk = p.dropna(subset=["mkt_spread"])
    if len(mk):
        out["market_games"] = int(len(mk))
        out["market_spread_mae"] = round(float((mk.mkt_spread - mk.margin).abs().mean()), 2)
        out["market_total_mae"] = round(float((mk.mkt_total - mk.total).abs().mean()), 2)
        edge = mk.spread - mk.mkt_spread
        bets = mk[edge.abs() >= 1.5]
        res = np.sign(bets.margin - bets.mkt_spread)
        side = np.sign(bets.spread - bets.mkt_spread)
        ok = res != 0
        out["edge_bets"] = int(ok.sum())
        out["edge_bet_win_pct"] = round(float((res[ok] == side[ok]).mean()), 3) if ok.sum() else None
    return out


# ----------------------------------------------------------------- upcoming
def upcoming(games, season, s, as_of):
    m = fit(games[games.home_score.notna()], as_of, season, s)
    fut = games[(games.season == season) & games.home_score.isna() &
                (games.date >= as_of) & (games.date <= as_of + pd.Timedelta(days=s["days_ahead"]))]
    out = []
    for g in fut.sort_values(["date", "kick"] if "kick" in fut else ["date"]).itertuples():
        p = predict_game(m, g.home, g.away, g.neutral, s)
        dp = 2 if s["dist"] != "normal" else 1
        r = dict(when=g.when, label=g.label,
                 home=getattr(g, "home_shown", g.home), away=getattr(g, "away_shown", g.away),
                 neutral=bool(g.neutral),
                 home_pts=round(p["home_pts"], dp), away_pts=round(p["away_pts"], dp),
                 spread=round(p["spread"], dp), total=round(p["total"], dp),
                 home_win=round(p["home_win"], 3), away_win=round(p["away_win"], 3))
        if p["draw"]:
            r["draw"] = round(p["draw"], 3)
        note = getattr(g, "note", "")
        if isinstance(note, str) and note:
            r["note"] = note
        if not pd.isna(g.market_spread):
            r["market_spread"], r["market_total"] = float(g.market_spread), float(g.market_total)
        for k in ("home_qb", "away_qb", "home_name", "away_name"):
            if isinstance(getattr(g, k, None), str):
                r[k] = getattr(g, k)
        out.append(r)
    cur_teams = set(games[games.season == season].home) | set(games[games.season == season].away)
    dp = 2 if s["dist"] != "normal" else 1
    ratings = sorted(
        ({"team": t, "off": round(m["off"][t], dp), "def": round(m["dfn"][t], dp),
          "net": round(m["off"][t] + m["dfn"][t], dp)}
         for t in m["off"] if t in cur_teams and t != "Non-D1"),
        key=lambda r: -r["net"])
    return out, ratings, dict(league_avg=round(m["mu"], dp), home_edge=round(m["hfa"], 2))


LOADERS = {"NFL": load_nfl, "NBA": load_nba, "NHL": load_nhl,
           "CFB": load_cfb, "CBB": load_cbb, "EPL": load_epl}


def seasons(today):
    fall = today.year if today.month >= 7 else today.year - 1  # season that started this fall
    return {"NFL": fall, "CFB": fall, "NBA": fall + 1, "NHL": fall + 1, "CBB": fall + 1, "EPL": fall + 1}


def main(only=None):
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    prev = json.loads(OUT.read_text()) if OUT.exists() else {}
    result = {"generated": datetime.now(timezone.utc).isoformat(timespec="minutes"),
              "settings": SETTINGS, "leagues": prev.get("leagues", {}) if only else {}}
    for lg, season in seasons(today).items():
        if only and lg not in only:
            continue
        s = SETTINGS[lg]
        try:
            print(f"[{lg}] downloading...", file=sys.stderr)
            g = LOADERS[lg](season)
            played = g[g.home_score.notna() & (g.season == season)]
            print(f"[{lg}] backtesting on {len(played)} games...", file=sys.stderr)
            bt = summarize(run_backtest(g, season, s))
            games, ratings, league = upcoming(g, season, s, today)
        except Exception as e:  # one broken feed shouldn't sink the rest
            print(f"[{lg}] FAILED: {e}", file=sys.stderr)
            continue
        result["leagues"][lg] = dict(
            name=s["name"], season=int(season), dist=s["dist"],
            data_through=played.date.max().strftime("%Y-%m-%d") if len(played) else None,
            backtest=bt, games=games, ratings=ratings, league=league)
        print(f"[{lg}] {len(games)} upcoming games; backtest {bt}", file=sys.stderr)
    OUT.write_text(json.dumps(result, indent=1))
    print(f"wrote {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main(set(sys.argv[1:]) or None)
