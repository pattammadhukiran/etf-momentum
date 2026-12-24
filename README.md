# NSE ETF Momentum

A rules-based research site for NSE-listed ETFs, rebuilt every trading evening by GitHub Actions and served by GitHub Pages from `docs/`.

1. **ETF screen**: every ETF still trading on NSE, grouped as broad market, sector/thematic, factor, gold/silver, international and debt/liquid, with liquidity, underlying index, tracking error and a Pass / Watch / Fail tier.
2. **Weekly momentum ranking**: the most liquid passing ETF for each underlying, ranked by annualised exponential regression slope × R² (90 sessions), with a 200-day moving average filter.
3. **Backtest**: monthly top-3 rotation against buy-and-hold Nifty 50 BeES, survivorship-free universe, next-day fills, costs included.

Not investment advice. Educational and research use only.

## How it runs

| Piece | What it does |
|---|---|
| `.github/workflows/daily.yml` | Weekdays 19:15 IST (retry 22:00 IST): fetch new bhavcopy days, rebuild, commit. Also runs on any push to `pipeline/` or `config/`, and by hand from the Actions tab (with an optional back-fill of high/low/trades). |
| `pipeline/fetch.py` | Downloads NSE cash-market bhavcopy (ETF rows only) and the daily index-close file from NSE's archive. |
| `pipeline/build.py` | Split adjustment, symbol-rename chaining, screen, ranking, backtest. Writes `docs/data/*.json` and `reports/*.txt`. |
| `docs/` | Static website (plain HTML/JS, no build step). |
| `config/settings.json` | All cut-offs and rule parameters. |
| `config/overrides.json` | Manual labels (overseas ETFs, Bharat 22) and manual split factors. |
| `reports/` | Plain-text versions of the three outputs, refreshed each run. |

Run locally: `pip install pandas numpy && python3 pipeline/build.py` (add `--fast` to skip the sensitivity runs).

## Data notes

- Source: NSE bhavcopy from January 2012 (seeded from an earlier bhavcopy download), then appended daily.
- NSE's previous-close field is not adjusted for ETF unit splits, so splits are detected from clean ratio jumps (1:2, 1:10, 1:100 …) and adjusted.
- AMCs rename ETF symbols often (SETFNIF50 → SBINIFTY50, ICICINIFTY → NIFTYIETF). Series are chained through ISIN and symbol continuity.
- Tracking error is measured on weekly returns versus the matched NSE index; daily close-vs-index noise is reported separately as "close noise" (a stand-in for the premium/discount swing at the close).
- Not available: live bid-ask spread, iNAV premium/discount, expense ratio, BSE index closes.

## GitHub limits worth knowing

- Scheduled runs can start 10 to 30 minutes late, and GitHub pauses schedules after 60 days without commits (the daily data commits count as activity).
- The site is static: it changes after each evening run, not during market hours.

See `CHANGELOG.md` for versions.
