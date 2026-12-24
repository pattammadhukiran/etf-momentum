# Changelog

## v1.0.1 (25 Dec 2026)

- **C11** Root page now forwards to the website in `docs/`, so the site works whether Pages serves the repo root or the `docs/` folder.
- **C12** Backtest no longer treats the last day of an unfinished month as a month-end rebalance (it showed a 24 Dec rebalance).
- **C13** Ranking tab notes that the backtest universe is wider (≥ ₹1 cr) than the Pass-tier ranking (≥ ₹5 cr), so their picks can differ.

## v1.0.0 (24 Dec 2026)

First version.

- **C1** ETF universe: every NSE security with an ISIN starting INF in series EQ/BE/BZ, from NSE bhavcopy, Jan 2012 onwards.
- **C2** Symbol renames chained by ISIN and symbol continuity (a segment that starts within 10 sessions of another ending and shares its symbol or ISIN joins it). Old symbols shown as "was …".
- **C3** Unit splits detected automatically (move over 35% that becomes under 12% after a clean factor 2, 4, 5, 10, 20, 25, 50, 100, 1000), plus a manual list in `config/overrides.json`.
- **C4** Underlying index matched by weekly-return correlation (≥ 0.90) and lowest weekly tracking error against ~150 NSE indices. Gold and silver ETFs matched to GOLDBEES / SILVERBEES. Overseas ETFs and Bharat 22 labelled by hand. BSE-index ETFs labelled Sensex / BSE 500 with tracking error not measured.
- **C5** Screen tiers. Pass: median daily traded value ≥ ₹5 cr over 120 sessions, traded on ≥ 98% of sessions, weekly tracking error ≤ 3%/yr, close noise ≤ 60 bp/day, ≥ 250 sessions of history. Watch: ≥ ₹1 cr and ≥ 90% of sessions.
- **C6** Representative ETF per underlying = the most liquid passing ETF.
- **C7** Ranking: annualised exponential regression slope × R² over 90 sessions; eligible if close > 200-day average and score > 0. Debt/liquid excluded.
- **C8** Backtest: month-end ranking on the point-in-time universe (120-session median value ≥ ₹1 cr, one ETF per underlying, at least 6 underlyings), top 3 equal weight, empty slots in cash (Nifty 1D Rate Index, 7%/yr before Jun 2016), filled at the next session's close, 0.15% cost per side, benchmark NIFTYBEES.
- **C9** Sensitivity grid (lookback 63/90/126 × held 2/3/5) and a looser-liquidity long-sample run from 2015.
- **C10** Daily GitHub Actions job, static site in `docs/`, text reports in `reports/`.
