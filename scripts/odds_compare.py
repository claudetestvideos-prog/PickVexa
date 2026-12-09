#!/usr/bin/env python3
"""Odds comparison v1: find the sportsbook with the best price for every bet.

Pulls moneyline (h2h), spread and total odds for upcoming games from
The Odds API (https://the-odds-api.com, v4) and, for each outcome, picks the
book paying the most. Writes a terminal summary and an HTML report.

Usage:
  python3 odds_compare.py --sample                      # offline demo data
  ODDS_API_KEY=xxx python3 odds_compare.py --sport americanfootball_nfl
  python3 odds_compare.py --list-sports                 # needs a key, costs 0 credits

Standard library only. No installs needed.

Credit cost on The Odds API: one odds call costs (markets x regions) credits,
so the default (3 markets, region "us") costs 9 credits per sport (3 markets x regions us, us2, us_ex).
"""
from __future__ import annotations

import argparse
import html
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

API_BASE = "https://api.the-odds-api.com/v4"
HERE = Path(__file__).resolve().parent
MARKET_LABELS = {"h2h": "Moneyline", "spreads": "Spread", "totals": "Total"}

# What kind of platform each book is. Anything not listed counts as a
# state-licensed US sportsbook. Availability varies by state for every kind.
# The "top" preset: the biggest US betting sports. Out-of-season ones are
# skipped automatically (the /sports call that checks this is free).
TOP_SPORTS = [
    ("americanfootball_nfl", "NFL"), ("americanfootball_ncaaf", "College football"),
    ("basketball_nba", "NBA"), ("basketball_ncaab", "College basketball"),
    ("baseball_mlb", "MLB"), ("icehockey_nhl", "NHL"), ("soccer_epl", "Premier League"),
]

KIND_LABELS = {
    "sportsbook": "Licensed sportsbook",
    "exchange": "Prediction market / exchange",
    "offshore": "Offshore book",
    "sweeps": "Social / sweepstakes",
}
BOOK_KIND = {
    # Prediction markets and betting exchanges (CFTC-regulated or peer-to-peer).
    "kalshi": "exchange", "polymarket": "exchange", "polymarket_us": "exchange",
    "novig": "exchange", "prophetx": "exchange", "betopenly": "exchange",
    "limitless": "exchange", "sporttrade": "exchange",
    # Offshore books: not licensed by any US state.
    "bovada": "offshore", "betonlineag": "offshore", "mybookieag": "offshore",
    "lowvig": "offshore", "betus": "offshore", "betanysports": "offshore",
    "betwhale": "offshore",
    # Social / sweepstakes apps.
    "fliff": "sweeps", "rebet": "sweeps",
}


def book_kind(key: str) -> str:
    return BOOK_KIND.get(key, "sportsbook")


# ---------------------------------------------------------------- odds math
def american_to_decimal(american: float) -> float:
    return 1 + (american / 100 if american > 0 else 100 / -american)


def decimal_to_american(dec: float) -> int:
    return round((dec - 1) * 100) if dec >= 2 else round(-100 / (dec - 1))


def fmt_american(dec: float) -> str:
    a = decimal_to_american(dec)
    return f"+{a}" if a > 0 else str(a)


def fmt_point(market: str, point) -> str:
    if point is None:
        return ""
    if market == "spreads":
        return f"{point:+g}"
    return f"{point:g}"


# ---------------------------------------------------------------- data in
def fetch_json(path: str, params: dict) -> tuple[object, dict]:
    url = f"{API_BASE}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "odds-compare/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        headers = {k.lower(): v for k, v in resp.headers.items()}
        return json.load(resp), headers


def load_live(sport: str, regions: str, markets: str, bookmakers: str | None):
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        sys.exit("Set ODDS_API_KEY (free key from https://the-odds-api.com) or use --sample.")
    params = {"apiKey": key, "regions": regions, "markets": markets,
              "oddsFormat": "decimal", "dateFormat": "iso"}
    if bookmakers:  # bookmakers overrides regions on the API side
        params.pop("regions")
        params["bookmakers"] = bookmakers
    data, headers = fetch_json(f"/sports/{sport}/odds", params)
    used, left = headers.get("x-requests-used"), headers.get("x-requests-remaining")
    if left is not None:
        print(f"[api] {sport}: {len(data)} events. Credits used this month: {used}, remaining: {left}", file=sys.stderr)
    return data


def normalize_prices(events: list) -> list:
    """Accept decimal or American prices; store decimal internally."""
    for ev in events:
        for bk in ev.get("bookmakers", []):
            for mk in bk.get("markets", []):
                for oc in mk.get("outcomes", []):
                    p = float(oc["price"])
                    oc["price"] = american_to_decimal(p) if abs(p) >= 100 else p
                # -10000 (decimal 1.01) is a placeholder for an empty order book
                # on some exchanges, not a real price, so drop it.
                mk["outcomes"] = [oc for oc in mk.get("outcomes", []) if oc["price"] > 1.011]
    return events


# ---------------------------------------------------------------- analysis
def analyze_event(ev: dict) -> dict:
    """For each market, group outcomes by (name, line) and keep the best price.

    Spreads and totals are only comparable at the same line, so a -3.5 at one
    book and a -3 at another are listed as separate rows.
    """
    books = {bk["key"]: bk["title"] for bk in ev.get("bookmakers", [])}
    # market -> (name, point) -> list of (decimal price, book title)
    grid: dict = defaultdict(lambda: defaultdict(list))
    for bk in ev.get("bookmakers", []):
        for mk in bk.get("markets", []):
            for oc in mk.get("outcomes", []):
                grid[mk["key"]][(oc["name"], oc.get("point"))].append(
                    (oc["price"], bk["title"], book_kind(bk["key"])))

    markets = {}
    for mkey in ("h2h", "spreads", "totals"):
        if mkey not in grid:
            continue
        rows = []
        for (name, point), quotes in grid[mkey].items():
            quotes.sort(key=lambda q: -q[0])
            best = quotes[0][0]
            avg = sum(q[0] for q in quotes) / len(quotes)
            by_kind = {}
            for p, b, k in quotes:  # quotes are sorted, so the first per kind is its best
                if k not in by_kind:
                    by_kind[k] = {"price": p, "books": []}
                if abs(p - by_kind[k]["price"]) < 1e-9:
                    by_kind[k]["books"].append(b)
            rows.append({
                "name": name, "point": point, "n_books": len(quotes),
                "best_price": best,
                "best_books": [b for p, b, k in quotes if abs(p - best) < 1e-9],
                "best_kind": quotes[0][2],
                "best_by_kind": by_kind,
                "worst_price": quotes[-1][0],
                "avg_price": avg,
                "all": quotes,
            })
        # Most-quoted line first, then by name for stable output.
        rows.sort(key=lambda r: (-r["n_books"], str(r["name"]), r["point"] or 0))
        markets[mkey] = {"rows": rows, "pair": best_pair(mkey, rows, ev)}
    return {"id": ev.get("id"), "home": ev["home_team"], "away": ev["away_team"],
            "start": ev["commence_time"], "sport": ev.get("sport_title", ""),
            "sport_key": ev.get("sport_key", ""),
            "n_books": len(books),
            "books": [{"key": k, "title": t, "kind": book_kind(k)} for k, t in books.items()],
            "markets": markets}


def best_pair(mkey: str, rows: list, ev: dict):
    """Best price on both sides of the main line, plus the combined margin.

    Margin = sum of implied probs - 1. A normal single-book margin is ~4-5%.
    Taking each side at its best book lowers it; a negative margin would be
    an arbitrage (guaranteed profit across two books).
    """
    if mkey == "h2h":
        sides = [r for r in rows if r["point"] is None]
        if len(sides) != 2:  # 3-way markets (soccer draw) handled as-is
            sides = [r for r in rows if r["point"] is None]
    else:
        # Main line = the line quoted by the most books for the first side.
        main = rows[0]
        if mkey == "spreads":
            other = [r for r in rows if r["name"] != main["name"] and r["point"] == -main["point"]]
        else:
            other = [r for r in rows if r["name"] != main["name"] and r["point"] == main["point"]]
        sides = [main] + other[:1]
    if len(sides) < 2:
        return None
    margin = sum(1 / r["best_price"] for r in sides) - 1
    # Fair (no-vig) odds come from the market average, not from the best
    # prices, so one outlier book does not skew them.
    avg_book = sum(1 / r["avg_price"] for r in sides)
    fair = [(r["name"], (1 / r["avg_price"]) / avg_book) for r in sides]
    sb = [r["best_by_kind"].get("sportsbook") for r in sides]
    sb_margin = sum(1 / x["price"] for x in sb) - 1 if all(sb) else None
    return {"sides": [(r["name"], r["point"]) for r in sides], "margin": margin,
            "margin_sportsbooks_only": sb_margin,
            "uses_exchange": any(r["best_kind"] == "exchange" for r in sides), "fair": fair}


# ---------------------------------------------------------------- output
def to_local(iso: str, tz_name: str | None) -> str:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if tz_name:
        try:
            from zoneinfo import ZoneInfo
            dt = dt.astimezone(ZoneInfo(tz_name))
        except Exception:
            pass
    return dt.strftime("%a %b %d, %I:%M %p %Z").replace(" 0", " ")


def print_report(results: list, tz_name: str | None):
    for g in results:
        print(f"\n{g['away']} @ {g['home']}  ({to_local(g['start'], tz_name)}, {g['n_books']} books)")
        for mkey, m in g["markets"].items():
            print(f"  {MARKET_LABELS[mkey]}")
            for r in m["rows"]:
                line = fmt_point(mkey, r["point"])
                label = f"{r['name']} {line}".strip()
                spread = r["best_price"] - r["worst_price"]
                print(f"    {label:<34} best {fmt_american(r['best_price']):>6} at "
                      f"{', '.join(r['best_books']) + ' [' + r['best_kind'] + ']':<40} (worst {fmt_american(r['worst_price'])}, "
                      f"{r['n_books']} book{'s' if r['n_books'] != 1 else ''})")
            if m["pair"]:
                pr = m["pair"]
                tag = "margin"
                if pr["margin"] < 0:
                    tag = "margin (below 0 before exchange fees)" if pr["uses_exchange"] else "ARBITRAGE"
                sbm = pr["margin_sportsbooks_only"]
                sbs = f", licensed sportsbooks only {sbm*100:+.2f}%" if sbm is not None else ""
                print(f"    -> best-of-market {tag}: {pr['margin']*100:+.2f}%{sbs}")


def write_html(results: list, out: Path, tz_name: str | None, source: str):
    e = html.escape
    cards = []
    sports_seen = []
    for g in results:
        if g["sport"] not in sports_seen:
            sports_seen.append(g["sport"])
            n = sum(1 for x in results if x["sport"] == g["sport"])
            cards.append(f"<h2 class=sport id='s{len(sports_seen)}'>{e(g['sport'])} "
                         f"<span class='muted small'>{n} games</span></h2>")
        sections = []
        for mkey, m in g["markets"].items():
            trs = []
            for r in m["rows"]:
                label = f"{r['name']} {fmt_point(mkey, r['point'])}".strip()
                others = ", ".join(f"{e(b)} {fmt_american(p)}" for p, b, k in r["all"][len(r["best_books"]):])
                kinds = "<br>".join(
                    f"<span class=tag>{e(KIND_LABELS[k])}</span> {fmt_american(v['price'])} {e(', '.join(v['books']))}"
                    for k, v in sorted(r["best_by_kind"].items(), key=lambda kv: -kv[1]["price"]))
                trs.append(
                    f"<tr><td>{e(label)}</td><td class=best>{fmt_american(r['best_price'])}</td>"
                    f"<td>{e(', '.join(r['best_books']))}<br><span class=tag>{e(KIND_LABELS[r['best_kind']])}</span></td>"
                    f"<td class=small>{kinds}</td>"
                    f"<td class=muted>{fmt_american(r['avg_price'])}</td>"
                    f"<td class='muted small'>{others or '&mdash;'}</td></tr>")
            pair = ""
            if m["pair"]:
                mg = m["pair"]["margin"] * 100
                arb = mg < 0 and not m["pair"]["uses_exchange"]
                cls = "arb" if arb else "muted"
                note = " (arbitrage)" if arb else (" (below 0 only before exchange fees)" if mg < 0 else "")
                sbm = m["pair"]["margin_sportsbooks_only"]
                sbs = f" Licensed sportsbooks only: {sbm*100:+.2f}%." if sbm is not None else ""
                fair = ", ".join(f"{e(n)} {p*100:.1f}%" for n, p in m["pair"]["fair"])
                pair = (f"<p class='{cls} small'>Best-of-market margin {mg:+.2f}%{note}.{sbs}"
                        f" No-vig fair odds (market average): {fair}.</p>")
            sections.append(
                f"<h3>{MARKET_LABELS[mkey]}</h3><div class=scroll><table><thead><tr><th>Bet</th>"
                f"<th>Best</th><th>Where</th><th>Best by platform type</th><th>Avg</th><th>Other books</th></tr></thead>"
                f"<tbody>{''.join(trs)}</tbody></table></div>{pair}")
        cards.append(
            f"<section class=card><h2>{e(g['away'])} @ {e(g['home'])}</h2>"
            f"<p class='muted small'>{e(to_local(g['start'], tz_name))} &middot; {g['n_books']} books</p>"
            f"{''.join(sections)}</section>")
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out.write_text(f"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Best Odds Board</title>
<style>
:root{{--bg:#f7f7f5;--card:#fff;--fg:#1d1d1b;--muted:#6b6b66;--line:#e4e4df;--best:#0a7d3b;--arb:#b4235a}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151514;--card:#1f1f1d;--fg:#ececea;--muted:#9b9b95;--line:#33332f;--best:#4fd187;--arb:#ff7aa8}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}}
main{{max-width:960px;margin:0 auto;padding:24px 16px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin:16px 0}}
h1{{margin:0 0 4px}}h2{{margin:0;font-size:18px}}h3{{margin:16px 0 6px;font-size:14px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}}
table{{border-collapse:collapse;width:100%}}th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);white-space:nowrap}}
th{{font-size:12px;color:var(--muted);font-weight:600}}.best{{color:var(--best);font-weight:700}}
.muted{{color:var(--muted)}}.small{{font-size:13px}}.arb{{color:var(--arb);font-weight:600}}.scroll{{overflow-x:auto}}
h2.sport{{margin:32px 0 0;font-size:22px}}nav a{{color:inherit}}
.tag{{display:inline-block;font-size:11px;padding:0 6px;border-radius:9px;border:1px solid var(--line);color:var(--muted)}}
</style></head><body><main>
<h1>Best odds board</h1>
<p class='muted small'>Source: {e(source)} &middot; generated {generated}. Prices in American odds. Spreads and totals compare only at the same line. Exchange and prediction market prices are shown before their trading fees. Check that a platform is legal in your state before betting.</p>
<nav class=small>{' &middot; '.join(f"<a href='#s{i+1}'>{e(sp)}</a>" for i, sp in enumerate(sports_seen))}</nav>
{''.join(cards) or '<p>No upcoming games returned.</p>'}
</main></body></html>""", encoding="utf-8")


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sport", default="top",
                    help="'top' (NFL, college football, NBA, college basketball, MLB, NHL, Premier "
                         "League) or comma list of sport keys, e.g. basketball_nba,mma_mixed_martial_arts")
    ap.add_argument("--regions", default="us,us2,us_ex",
                    help="us, us2 (more US books), us_ex (Kalshi, Polymarket, Novig, ProphetX...), "
                         "uk, eu, au. Cost = markets x regions credits per call")
    ap.add_argument("--exclude", default="", help="platform types to leave out, e.g. offshore,sweeps")
    ap.add_argument("--days", type=float, default=8, help="only games starting within this many days")
    ap.add_argument("--markets", default="h2h,spreads,totals")
    ap.add_argument("--bookmakers", help="comma list of book keys, overrides --regions")
    ap.add_argument("--sample", action="store_true", help="use bundled sample data, no key needed")
    ap.add_argument("--input", help="analyze a saved API JSON file instead of calling the API")
    ap.add_argument("--save-raw", help="save the raw API response to this path")
    ap.add_argument("--html", default=str(HERE / "best_odds.html"), help="HTML report path")
    ap.add_argument("--json", dest="json_out", default=str(HERE / "best_odds.json"),
                    help="analysis as JSON (read by the app)")
    ap.add_argument("--tz", default="America/New_York", help="time zone for game times")
    ap.add_argument("--list-sports", action="store_true", help="list in-season sports (free call)")
    a = ap.parse_args()

    if a.list_sports:
        key = os.environ.get("ODDS_API_KEY") or sys.exit("Set ODDS_API_KEY first.")
        sports, _ = fetch_json("/sports", {"apiKey": key})
        for s in sports:
            print(f"{s['key']:<40} {s['title']}")
        return

    if a.sample or a.input:
        path = Path(a.input) if a.input else HERE / "sample_odds.json"
        events = json.loads(path.read_text())
        source = f"file {path.name}" + (" (made-up sample data)" if a.sample else "")
    else:
        key = os.environ.get("ODDS_API_KEY") or sys.exit("Set ODDS_API_KEY or use --sample.")
        wanted = [k for k, _ in TOP_SPORTS] if a.sport == "top" else \
            [k.strip() for k in a.sport.split(",") if k.strip()]
        active = {s["key"] for s in fetch_json("/sports", {"apiKey": key})[0]}
        skipped = [k for k in wanted if k not in active]
        if skipped:
            print(f"[api] out of season, skipped: {', '.join(skipped)}", file=sys.stderr)
        events = []
        for sk in (k for k in wanted if k in active):
            try:
                events += load_live(sk, a.regions, a.markets, a.bookmakers)
            except urllib.error.HTTPError as err:  # e.g. a market a sport doesn't offer
                print(f"[api] {sk} failed: {err}", file=sys.stderr)
        played = [k for k in wanted if k in active]
        source = f"The Odds API, {', '.join(played)}, region {a.bookmakers or a.regions}"
        if a.save_raw:
            Path(a.save_raw).write_text(json.dumps(events, indent=1))

    events = normalize_prices(events)
    if a.exclude:
        drop = {k.strip() for k in a.exclude.split(",") if k.strip()}
        for ev in events:
            ev["bookmakers"] = [b for b in ev["bookmakers"] if book_kind(b["key"]) not in drop]
    if not (a.sample or a.input):
        cutoff = datetime.now(timezone.utc).timestamp() + a.days * 86400
        events = [ev for ev in events if datetime.fromisoformat(
            ev["commence_time"].replace("Z", "+00:00")).timestamp() <= cutoff]
    order = {k: i for i, (k, _) in enumerate(TOP_SPORTS)}
    events.sort(key=lambda x: (order.get(x.get("sport_key"), 99), x.get("sport_key", ""), x["commence_time"]))
    results = [analyze_event(ev) for ev in events]
    print_report(results, a.tz)
    write_html(results, Path(a.html), a.tz, source)
    print(f"\nHTML report: {a.html}")
    if a.json_out:
        meta = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source": source, "price_format": "decimal", "kinds": KIND_LABELS}
        Path(a.json_out).write_text(json.dumps({"meta": meta, "games": results}, indent=1, default=str))


if __name__ == "__main__":
    main()
