# PickVexa

Compares odds at every licensed sportsbook in the user's state and shows the best price on each bet, plus model-based value picks. 21+.

## How it fits together

| Part | What it is | Where |
| --- | --- | --- |
| Website | One static page (`site/index.html`) plus the data files it loads | Cloudflare Pages, publishes the `site/` folder |
| Accounts | Email sign-in link and Google sign-in; the user's state and 21+ check are saved on their account | Supabase Auth (free plan) |
| Odds | `scripts/odds_compare.py` (The Odds API) then `scripts/build_live.py` write `site/live.json` | GitHub Actions, `.github/workflows/refresh-odds.yml` |
| Model picks | `scripts/predict.py` writes `site/predictions.json` | Same workflow, morning run |

The workflow runs at 7 AM Eastern and then every two hours from noon to 9 PM Eastern, commits the new data, and Cloudflare republishes the site within a minute. About 60 Odds API credits per run, about 13,000 a month.

## Settings

- `site/config.js`: Supabase project URL and anon public key. Empty = preview mode (accounts kept in the visitor's browser only, nothing sent anywhere).
- Repository secret `ODDS_API_KEY`: The Odds API key, used only by the workflow.

## Run locally

```
cd site && python3 -m http.server 8000      # open http://localhost:8000
ODDS_API_KEY=... python3 scripts/odds_compare.py --exclude offshore,sweeps && python3 scripts/build_live.py
pip install numpy pandas && python3 scripts/predict.py
```

## Policy built into the page

Licensed sportsbooks only, filtered by the state the user picks (`BOOKSTATES` in `index.html`, approximate and worth checking against each state's regulator). Prediction markets are opt-in. Offshore and sweepstakes sites are never shown. Users confirm they are 21 or older before using the app.

See `SETUP.md` for the one-time account setup.
