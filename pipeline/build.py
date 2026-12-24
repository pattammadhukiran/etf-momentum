"""Build the ETF momentum site data and text reports from data/*.csv.gz.

Stages (in order):
  1. screen   - every NSE ETF (ISIN starting INF) still trading: liquidity, underlying index, tracking error, category
  2. ranking  - weekly momentum: annualised exponential regression slope x R^2, 200 DMA filter, one ETF per underlying
  3. backtest - monthly top-N rotation vs Nifty 50 BeES, point-in-time universe (no survivorship), costs included

Outputs: docs/data/{screen,ranking,backtest,meta}.json and reports/ETF_*.txt
Usage: python3 pipeline/build.py   (run from the repo root)
"""
import json, math, os, re, sys, datetime as dt
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, "config", "settings.json")))
OVR = json.load(open(os.path.join(ROOT, "config", "overrides.json")))
OUT_JSON = os.path.join(ROOT, "docs", "data")
OUT_TXT = os.path.join(ROOT, "reports")
CR = 1e7  # 1 crore rupees

BROAD = {"Nifty 50", "Nifty Next 50", "Nifty 100", "Nifty 200", "Nifty 500", "Nifty Midcap 150", "NIFTY Midcap 100",
         "Nifty Midcap 50", "Nifty Midcap Select", "Nifty Smallcap 250", "NIFTY Smallcap 100", "Nifty Smallcap 50",
         "Nifty Smallcap 500", "NIFTY LargeMidcap 250", "Nifty MidSmallcap 400", "Nifty Total Market", "Nifty 1000",
         "Nifty Microcap 250", "Nifty Next 100", "Nifty500 Multicap 50:25:25", "Nifty500 LargeMidSmall Equal-Cap Weighted"}
FACTOR_RX = re.compile(r"alpha|momentum|quality|low[- ]vol|value|equal|dividend|esg|shariah|beta|growth|liquid 15|"
                       r"multifactor|flexicap|ahimsa|top 1|top 2|fpi 150", re.I)
EXCLUDE_IDX_RX = re.compile(r"futures|TR |TR$|arbitrage|leverage|inverse|usd|dividend points|clean price|vix|1d rate|"
                            r"g-sec|gsec|bharat bond|sdl|sme emerge", re.I)
DEBT_IDX_RX = re.compile(r"g-sec|gsec|bharat bond|sdl", re.I)
BSE_RX = re.compile(r"SENSEX|BSE|SENETF|BSLSENETFG|MIDSELIETF|IVZBSEBK10|LICNETFSEN|BANKETFADD|SNXT30BEES|NEXT30ADD|"
                    r"SNXT50BETA", re.I)


def r2(x, n=2):
    return None if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else round(float(x), n)


# ---------------------------------------------------------------- data loading and split adjustment
def load():
    eq = pd.read_csv(os.path.join(ROOT, "data", "etf_eod.csv.gz"), dtype={"symbol": str, "isin": str, "series": str})
    eq = eq[eq["series"].isin(["EQ", "BE", "BZ"])].copy()
    eq = eq.sort_values(["symbol", "date"]).drop_duplicates(["symbol", "date"], keep="last")
    ix = pd.read_csv(os.path.join(ROOT, "data", "idx_close.csv.gz"))
    ix = ix.drop_duplicates(["date", "index"], keep="last")
    return link_renames(eq), ix


def link_renames(eq):
    """AMCs rename ETF symbols (SETFNIF50 -> SBINIFTY50, ICICINIFTY -> NIFTYIETF ...) and ISINs change at mergers and splits.
    Chain (symbol, ISIN) segments into one series when a segment starts within 10 sessions of an earlier segment ending
    and shares its symbol or its ISIN. Each series is labelled with its latest symbol; the old symbols are kept in 'aka'."""
    cal = sorted(set(eq["date"])); pos = {d: i for i, d in enumerate(cal)}
    seg = eq.groupby(["symbol", "isin"])["date"].agg(["min", "max"]).reset_index()
    seg["s"] = seg["min"].map(pos); seg["e"] = seg["max"].map(pos)
    seg = seg.sort_values(["s", "e"]).reset_index(drop=True)
    parent, has_succ = {}, set()
    for i, r in seg.iterrows():
        prev = seg[(seg.index != i) & (seg["e"] < r["s"]) & (seg["e"] >= r["s"] - 10) &
                   ((seg["symbol"] == r["symbol"]) | (seg["isin"] == r["isin"])) & (~seg.index.isin(list(has_succ)))]
        if len(prev):
            j = prev["e"].idxmax(); parent[i] = j; has_succ.add(j)
    root = {}
    for i in seg.index:
        k = i
        while k in parent: k = parent[k]
        root[i] = k
    seg["root"] = seg.index.map(root)
    last = seg.sort_values("e").groupby("root").last()["symbol"]
    # if two different chains end with the same symbol, suffix the older one
    lab = {}
    ends = seg.groupby("root")["e"].max()
    for sym, roots in last.groupby(last).groups.items():
        roots = sorted(roots, key=lambda x: ends[x])
        for n, rt in enumerate(roots):
            lab[rt] = sym if n == len(roots) - 1 else f"{sym}~{n + 1}"
    seg["series"] = seg["root"].map(lab)
    aka = seg.groupby("series")["symbol"].apply(lambda x: ",".join(dict.fromkeys(x)))
    m = seg.set_index(["symbol", "isin"])["series"]
    eq = eq.copy()
    eq["orig_symbol"] = eq["symbol"]
    eq["symbol"] = [m[(a, b)] for a, b in zip(eq["orig_symbol"], eq["isin"])]
    eq = eq.sort_values(["symbol", "date", "turnover"]).drop_duplicates(["symbol", "date"], keep="last")
    eq["aka"] = eq["symbol"].map(aka)
    return eq


SPLIT_FACTORS = [2, 4, 5, 10, 20, 25, 50, 100, 1000]


def adjust(eq):
    """Return eq with column 'ret' (split-adjusted daily return vs the previous traded close) and 'adj' price.
    NSE bhavcopy prev close is NOT adjusted for ETF unit splits, so a split shows up as a ~ -90% (1:10) day.
    A day whose move is > 35% and becomes < 12% after a clean split/consolidation factor is treated as a split."""
    eq = eq.copy()
    eq["pc_obs"] = eq.groupby("symbol")["close"].shift()
    raw = eq["close"] / eq["pc_obs"] - 1
    ret = raw.copy()
    splits = []
    big = raw.abs() > 0.35
    for i in eq.index[big.fillna(False)]:
        c, p = eq.at[i, "close"], eq.at[i, "pc_obs"]
        best = None
        for f in SPLIT_FACTORS:
            for k in (f, 1.0 / f):
                a = c * k / p - 1
                if abs(a) < 0.12 and (best is None or abs(a) < abs(best[1])):
                    best = (k, a)
        if best:
            ret.at[i] = best[1]
            splits.append({"symbol": eq.at[i, "symbol"], "date": eq.at[i, "date"], "factor": round(1 / best[0], 4)})
    # manual factors (e.g. face value change 10 -> 7)
    for s in OVR.get("manual_split_factors", []):
        m = (eq["symbol"] == s["symbol"]) & (eq["date"] == s["date"])
        ret[m] = eq.loc[m, "close"] * s["factor"] / eq.loc[m, "pc_obs"] - 1
    eq["ret"] = ret
    # adjusted price anchored to the latest close
    eq["growth"] = (1 + eq["ret"].fillna(0)).groupby(eq["symbol"]).cumprod()
    last_g = eq.groupby("symbol")["growth"].transform("last")
    last_c = eq.groupby("symbol")["close"].transform("last")
    eq["adj"] = eq["growth"] / last_g * last_c
    return eq, splits


# ---------------------------------------------------------------- stage 1: screen
def screen(eq, ix, cal):
    sc = CFG["screen"]
    last = cal[-1]
    win = cal[-sc["liquidity_window_sessions"]:]
    twin = cal[-(sc["tracking_window_sessions"] + 1):]
    alive = eq.groupby("symbol")["date"].max()
    alive = alive[alive >= cal[-5]].index
    e = eq[eq["symbol"].isin(alive)]

    # returns matrices on the trading calendar (NaN where not traded that day or the day before)
    R = e.pivot(index="date", columns="symbol", values="adj").reindex(cal).pct_change(fill_method=None)
    ixp = ix.pivot(index="date", columns="index", values="close").reindex(cal)
    IR = ixp.pct_change(fill_method=None)
    eq_idx = [c for c in IR.columns if not EXCLUDE_IDX_RX.search(c)]
    debt_idx = [c for c in IR.columns if DEBT_IDX_RX.search(c)]
    Rt, IRt = R.loc[twin[1:]], IR.loc[twin[1:]]

    rows = []
    gold_ref = Rt.get("GOLDBEES")
    silver_ref = Rt.get("SILVERBEES")
    n50 = IRt.get("Nifty 50")
    for s in alive:
        g = e[e["symbol"] == s]
        gw = g[g["date"].isin(win)]
        tv = gw.set_index("date")["turnover"].reindex(win).fillna(0)
        r = Rt[s]
        obs = r.notna().sum()
        vol = r.std() * math.sqrt(250) * 100 if obs > 20 else np.nan
        row = {"symbol": s, "aka": ",".join(x for x in g["aka"].iloc[-1].split(",") if x != s), "isin": g["isin"].iloc[-1], "last_close": r2(g["close"].iloc[-1]),
               "listed_since": g["date"].iloc[0], "history_sessions": int(len(g)),
               "med_turnover_cr": r2(tv.median() / CR, 2), "med_turnover_20d_cr": r2(tv.iloc[-20:].median() / CR, 2),
               "days_traded_pct": r2((tv > 0).mean() * 100, 1), "vol_pct": r2(vol, 1)}
        cat, und, te, best, best_c, noise = classify(s, r, IRt, eq_idx, debt_idx, gold_ref, silver_ref, n50, vol, obs)
        row.update({"category": cat, "underlying": und, "corr_to_underlying": r2(best_c, 3) if und == best else None,
                    "tracking_error_pct": r2(te, 2), "close_noise_bp": r2(noise, 0), "corr_nifty50": r2(r.corr(n50) if obs > 60 else np.nan, 2)})
        # tracking difference over the window (price index; ETF prices include reinvested dividends)
        if und == best and best:
            m = r.notna() & IRt[best].notna()
            row["tracking_diff_pct"] = r2(((1 + r[m]).prod() - (1 + IRt[best][m]).prod()) * 100, 2)
        else:
            row["tracking_diff_pct"] = None
        # tiers
        te_ok = (row["tracking_error_pct"] is None or row["tracking_error_pct"] <= sc["max_tracking_error_pct"]) and \
                (row["close_noise_bp"] is None or row["close_noise_bp"] <= sc["max_close_noise_bp"])
        liq = row["med_turnover_cr"] or 0
        if cat == "Unmatched":
            tier = "Fail"
        elif liq >= sc["pass_min_median_turnover_cr"] and row["days_traded_pct"] >= sc["min_days_traded_pct"] and te_ok \
                and row["history_sessions"] >= sc["min_history_sessions"]:
            tier = "Pass"
        elif liq >= sc["watch_min_median_turnover_cr"] and row["days_traded_pct"] >= 90:
            tier = "Watch"
        else:
            tier = "Fail"
        reasons = []
        if liq < sc["pass_min_median_turnover_cr"]: reasons.append("turnover below %.0f cr" % sc["pass_min_median_turnover_cr"])
        if row["days_traded_pct"] < sc["min_days_traded_pct"]: reasons.append("not traded every day")
        if row["tracking_error_pct"] is not None and row["tracking_error_pct"] > sc["max_tracking_error_pct"]:
            reasons.append("tracking error above %.0f%%" % sc["max_tracking_error_pct"])
        if row["close_noise_bp"] is not None and row["close_noise_bp"] > sc["max_close_noise_bp"]:
            reasons.append("close strays from index by more than %d bp a day" % sc["max_close_noise_bp"])
        if row["history_sessions"] < sc["min_history_sessions"]: reasons.append("under 1 year of history")
        if cat == "Unmatched": reasons.append("underlying not identified")
        row["tier"], row["why_not"] = tier, "; ".join(reasons) if tier != "Pass" else ""
        rows.append(row)
    df = pd.DataFrame(rows)
    # representative ETF per underlying = most liquid passing ETF
    df["representative"] = False
    p = df[df["tier"] == "Pass"].sort_values("med_turnover_cr", ascending=False)
    p = p[p["underlying"].notna()]
    df.loc[p.drop_duplicates("underlying").index, "representative"] = True
    order = ["Broad market", "Sector / thematic", "Factor / smart beta", "Gold / silver", "International", "Debt / liquid", "Unmatched"]
    df["cat_order"] = df["category"].map({c: i for i, c in enumerate(order)})
    df = df.sort_values(["cat_order", "tier", "med_turnover_cr"], ascending=[True, True, False]).drop(columns="cat_order")
    return df



def te_weekly(r, ri):
    """Tracking error from non-overlapping 5-session returns, annualised. Daily ETF closes carry premium/discount noise that
    reverses the next day, which inflates a daily-return tracking error; weekly blocks remove most of it."""
    m = r.notna() & ri.notna()
    a, b = np.log1p(r.where(m, 0.0)), np.log1p(ri.where(m, 0.0))
    k = np.arange(len(a)) // 5
    d = (a.groupby(k).sum() - b.groupby(k).sum())
    d = d[m.groupby(k).sum().values >= 4]
    return d.std() * math.sqrt(50) * 100 if len(d) >= 12 else np.nan


def close_noise(r, ri):
    """Daily close-vs-reference noise in basis points: std. dev. of (ETF daily return - reference daily return).
    A proxy for how far the ETF's close strays from fair value, i.e. the premium/discount swing a trader faces."""
    m = r.notna() & ri.notna()
    return (r[m] - ri[m]).std() * 1e4 if m.sum() >= 60 else np.nan


def weekly(df):
    """Non-overlapping 5-session log-return blocks (NaN days count as 0). Works on a Series or DataFrame."""
    lr = np.log1p(df.fillna(0.0))
    k = np.arange(len(lr)) // 5
    return lr.groupby(k).sum()


def classify(s, r, IRt, eq_idx, debt_idx, gold_ref, silver_ref, n50, vol, obs):
    """Category, underlying index, tracking error %, best NSE index match, its weekly correlation, close noise (bp).
    Matching uses weekly returns, because daily ETF closes carry premium/discount noise that reverses next day."""
    sc = CFG["screen"]
    ok_idx = [c for c in eq_idx + debt_idx if IRt[c].notna().mean() >= 0.9]
    rw = weekly(r); IW = weekly(IRt[ok_idx]) if ok_idx else pd.DataFrame()
    wc = lambda ref: rw.corr(weekly(ref)) if ref is not None and obs > 60 else np.nan
    cg, cs, cn = wc(gold_ref), wc(silver_ref), wc(n50)
    best, best_c = None, np.nan
    if obs > 60 and len(ok_idx):
        cc = IW.corrwith(rw)
        cand = cc[cc >= sc["index_match_min_corr"]].index
        if len(cand):
            tes = (IW[cand].sub(rw, axis=0)).std()
            best = tes.idxmin(); best_c = cc[best]
    ref = IRt[best] if best else None
    und, te = best, (te_weekly(r, ref) if best else np.nan)
    o = OVR.get("category", {}).get(s)
    if o:
        cat, und = o.get("category"), o.get("underlying", und)
        if o.get("te") == "na": te, ref = np.nan, None
    elif vol == vol and vol < 1.5:
        cat, und, te, ref = "Debt / liquid", "Overnight / liquid", np.nan, None
    elif s == "GOLDBEES" or (s != "SILVERBEES" and cg == cg and cg > 0.9 and not (cs == cs and cs > cg)):
        cat, und, ref = "Gold / silver", "Gold", gold_ref
        te = te_weekly(r, gold_ref) if s != "GOLDBEES" else np.nan
    elif s == "SILVERBEES" or (cs == cs and cs > 0.9):
        cat, und, ref = "Gold / silver", "Silver", silver_ref
        te = te_weekly(r, silver_ref) if s != "SILVERBEES" else np.nan
    elif best and DEBT_IDX_RX.search(best):
        cat = "Debt / liquid"
    elif best:
        cat = "Broad market" if best in BROAD else ("Factor / smart beta" if FACTOR_RX.search(best) else "Sector / thematic")
    elif vol == vol and vol < 8:
        cat, und = "Debt / liquid", "Debt (index not in NSE data)"
    else:
        cat, und = "Unmatched", None
    if BSE_RX.search(s) and not o and cat not in ("Gold / silver", "Debt / liquid"):
        name = "BSE Sensex" if re.search("SENS|SNX", s) and not re.search("NXT|NEXT", s) else \
            "BSE 500" if "500" in s else "BSE Sensex Next" if re.search("NXT|NEXT", s) else "BSE index (nearest NSE: %s)" % best
        und, te, ref = name, np.nan, None
        if cat == "Unmatched": cat = "Broad market"
    noise = close_noise(r, ref) if ref is not None and s not in ("GOLDBEES", "SILVERBEES") else np.nan
    return cat, und, te, best, best_c, noise


def classify_all(eq, ix, cal):
    """Classify every ETF that ever traded (delisted ones too) from its own last 250 traded sessions,
    so the backtest universe is not limited to today's survivors."""
    R = eq.pivot(index="date", columns="symbol", values="adj").reindex(cal).pct_change(fill_method=None)
    IR = ix.pivot(index="date", columns="index", values="close").reindex(cal).pct_change(fill_method=None)
    eq_idx = [c for c in IR.columns if not EXCLUDE_IDX_RX.search(c)]
    debt_idx = [c for c in IR.columns if DEBT_IDX_RX.search(c)]
    out = {}
    for s in R.columns:
        r_full = R[s]
        idx = r_full.dropna().index[-250:]
        if len(idx) < 80:
            continue
        r = r_full.loc[idx]; IRt = IR.loc[idx]
        vol = r.std() * math.sqrt(250) * 100
        cat, und, te, best, bc, _ = classify(s, r, IRt, eq_idx, debt_idx, R["GOLDBEES"].loc[idx],
                                          R["SILVERBEES"].loc[idx], IRt["Nifty 50"], vol, len(idx))
        out[s] = {"category": cat, "underlying": und}
    return pd.DataFrame.from_dict(out, orient="index")


# ---------------------------------------------------------------- stage 2: momentum
def mom_score(px, n):
    """Annualised exponential regression slope x R^2 over the last n prices (Clenow-style). px: 1-D array."""
    y = np.log(px[-n:])
    if len(y) < n or np.isnan(y).any(): return np.nan, np.nan, np.nan
    x = np.arange(n)
    b, a = np.polyfit(x, y, 1)
    yhat = a + b * x
    ss_res = ((y - yhat) ** 2).sum(); ss_tot = ((y - y.mean()) ** 2).sum()
    rsq = 1 - ss_res / ss_tot if ss_tot > 0 else 0
    ann = (math.exp(b * 250) - 1) * 100
    return ann * rsq, ann, rsq


def ranking(eq, scr, cal):
    rk = CFG["ranking"]; n, dma = rk["lookback_sessions"], rk["dma_sessions"]
    reps = scr[(scr["representative"]) & (scr["category"].isin(rk["rankable_categories"]))]
    P = eq[eq["symbol"].isin(reps["symbol"])].pivot(index="date", columns="symbol", values="adj").reindex(cal).ffill(limit=3)
    rows = []
    for _, r in reps.iterrows():
        px = P[r["symbol"]].values
        score, ann, rsq = mom_score(px, n)
        ma = np.nanmean(px[-dma:]) if np.isfinite(px[-dma:]).sum() >= dma * 0.95 else np.nan
        last = px[-1]
        rows.append({"symbol": r["symbol"], "category": r["category"], "underlying": r["underlying"],
                     "close": r2(last), "score": r2(score, 1), "ann_slope_pct": r2(ann, 1), "r2": r2(rsq, 3),
                     "dma200": r2(ma), "pct_above_dma": r2((last / ma - 1) * 100, 1) if ma == ma else None,
                     "above_dma": bool(last > ma) if ma == ma else False,
                     "ret_1m_pct": r2((px[-1] / px[-22] - 1) * 100, 1), "ret_3m_pct": r2((px[-1] / px[-64] - 1) * 100, 1),
                     "ret_6m_pct": r2((px[-1] / px[-127] - 1) * 100, 1) if len(px) > 127 else None,
                     "med_turnover_cr": r["med_turnover_cr"]})
    df = pd.DataFrame(rows).sort_values("score", ascending=False)
    df["rank"] = range(1, len(df) + 1)
    elig = df[df["above_dma"] & (df["score"] > 0)]
    df["eligible"] = df["symbol"].isin(elig["symbol"])
    df["pick_rank"] = df["symbol"].map({s: i + 1 for i, s in enumerate(elig["symbol"])})
    return df


# ---------------------------------------------------------------- stage 3: backtest
def backtest(eq, ix, cal, cats):
    bt, rk = CFG["backtest"], CFG["ranking"]
    n, dma, top = rk["lookback_sessions"], rk["dma_sessions"], bt["top_n"]
    cost = bt["cost_per_side_pct"] / 100
    rankable = set(cats[cats["category"].isin(rk["rankable_categories"])].index)
    e = eq[eq["symbol"].isin(rankable)]
    P = e.pivot(index="date", columns="symbol", values="adj").reindex(cal)
    TV = e.pivot(index="date", columns="symbol", values="turnover").reindex(cal).fillna(0)
    Rt = P.pct_change(fill_method=None)
    medtv = TV.rolling(120, min_periods=100).median()
    Pf = P.ffill(limit=3)
    # cash: Nifty 1D Rate Index where available, else fixed rate
    ixp = ix.pivot(index="date", columns="index", values="close").reindex(cal)
    cash = ixp.get("Nifty 1D Rate Index", pd.Series(index=cal, dtype=float)).pct_change(fill_method=None)
    fixed = (1 + bt["cash_rate_before_index_pct"] / 100) ** (1 / 250) - 1
    cash = cash.where(cash.notna() & (cash.abs() < 0.01), fixed)
    bench = bt["benchmark"]
    br = eq[eq["symbol"] == bench].set_index("date")["ret"].reindex(cal).fillna(0)
    n50 = ixp["Nifty 50"].pct_change(fill_method=None).fillna(0)

    dates = pd.Index(cal)
    me = dates.to_series().groupby(pd.Index([d[:7] for d in cal])).last().values  # month-end trading days
    me = [d for d in me if d >= bt["start"]]
    if me and me[-1] == cal[-1]:
        me = me[:-1]  # the current month is not over yet: its last day so far is not a month-end
    wts = {}  # rebalance -> weights, applied from the next session's close
    log = []
    for d in me:
        i = dates.get_loc(d)
        if i < max(n, dma) + 5: continue
        cand = []
        for s in rankable:
            if medtv.at[d, s] < bt["backtest_min_median_turnover_cr"] * CR or np.isnan(medtv.at[d, s]): continue
            px = Pf[s].values[: i + 1]
            if np.isnan(px[-dma:]).mean() > 0.05: continue
            score, ann, rsq = mom_score(px, n)
            if not score == score: continue
            ma = np.nanmean(px[-dma:])
            cand.append((s, score, px[-1] > ma, medtv.at[d, s], cats.at[s, "underlying"]))
        # one ETF per underlying: most liquid
        by = {}
        for c in sorted(cand, key=lambda c: -c[3]):
            by.setdefault(c[4] or c[0], c)
        uni = list(by.values())
        if len(uni) < bt["min_distinct_underlyings"]:
            continue
        uni.sort(key=lambda c: -c[1])
        picks = [c[0] for c in uni if c[2] and c[1] > 0][:top]
        w = {s: 1.0 / top for s in picks}
        if len(picks) < top: w["CASH"] = (top - len(picks)) / top
        wts[d] = w
        log.append({"date": d, "universe": len(uni), "picks": picks, "cash_slots": top - len(picks),
                    "top10": [[c[0], r2(c[1], 1), bool(c[2])] for c in uni[:10]]})
    if not wts:
        return None
    first = dates.get_loc(min(wts))
    # daily simulation: weights set at rebalance close, trade executed at next session close
    cur, eq_curve, bench_curve, n50_curve = {}, [1.0], [1.0], [1.0]
    turn, out_dates, pending = 0.0, [cal[first + 1]], None
    trade_log = []
    reb = sorted(wts)
    for k in range(first + 1, len(cal) - 1 + 1):
        d = cal[k]
        prev = cal[k - 1]
        if prev in wts: pending = wts[prev]
        # portfolio return for day d with current weights (drift-adjusted)
        if k > first + 1:
            pr = 0.0; tot = 0.0; newcur = {}
            for s, w in cur.items():
                r = cash[d] if s == "CASH" else (Rt.at[d, s] if Rt.at[d, s] == Rt.at[d, s] else 0.0)
                pr += w * r; newcur[s] = w * (1 + r); tot += w * (1 + r)
            cur = {s: v / tot for s, v in newcur.items()} if tot > 0 else cur
            eq_curve.append(eq_curve[-1] * (1 + pr))
            bench_curve.append(bench_curve[-1] * (1 + br[d])); n50_curve.append(n50_curve[-1] * (1 + n50[d]))
            out_dates.append(d)
        if pending is not None:
            keys = set(cur) | set(pending)
            t = sum(abs(pending.get(s, 0) - cur.get(s, 0)) for s in keys if s != "CASH")
            # cost on traded value of ETFs (cash legs free)
            eq_curve[-1] *= (1 - t * cost)
            turn += t / 2
            trade_log.append({"date": d, "turnover": r2(t / 2, 3)})
            cur = dict(pending); pending = None
    curve = pd.DataFrame({"date": out_dates, "strategy": eq_curve, "benchmark": bench_curve, "nifty50_index": n50_curve})
    return curve, log, turn


def stats(curve, col, years):
    s = curve[col].values
    cagr = (s[-1] / s[0]) ** (1 / years) - 1
    peak = np.maximum.accumulate(s); dd = (s / peak - 1).min()
    r = pd.Series(s).pct_change().dropna()
    vol = r.std() * math.sqrt(250)
    sharpe = (r.mean() * 250) / vol if vol > 0 else np.nan
    return {"cagr_pct": r2(cagr * 100, 1), "max_dd_pct": r2(dd * 100, 1), "vol_pct": r2(vol * 100, 1),
            "sharpe_rf0": r2(sharpe, 2), "total_return_pct": r2((s[-1] / s[0] - 1) * 100, 0),
            "mar": r2(cagr / abs(dd), 2) if dd < 0 else None}


def summarise_bt(curve, log, turn):
    y = (pd.Timestamp(curve["date"].iloc[-1]) - pd.Timestamp(curve["date"].iloc[0])).days / 365.25
    m = curve.assign(mo=curve["date"].str[:7]).groupby("mo").last()
    mr = m[["strategy", "benchmark", "nifty50_index"]].pct_change().dropna()
    yr = curve.assign(y=curve["date"].str[:4]).groupby("y").last()[["strategy", "benchmark"]]
    first_y = curve.assign(y=curve["date"].str[:4]).groupby("y").first()[["strategy", "benchmark"]]
    yearly = []
    prev = None
    for yy in yr.index:
        base = prev if prev is not None else first_y.loc[yy]
        yearly.append({"year": yy, "strategy_pct": r2((yr.loc[yy, "strategy"] / base["strategy"] - 1) * 100, 1),
                       "benchmark_pct": r2((yr.loc[yy, "benchmark"] / base["benchmark"] - 1) * 100, 1)})
        prev = yr.loc[yy]
    cash_months = sum(1 for l in log if l["cash_slots"] > 0)
    return {"start": curve["date"].iloc[0], "end": curve["date"].iloc[-1], "years": r2(y, 1),
            "strategy": stats(curve, "strategy", y), "benchmark": stats(curve, "benchmark", y),
            "nifty50_price_index": stats(curve, "nifty50_index", y),
            "hit_rate_vs_benchmark_pct": r2((mr["strategy"] > mr["benchmark"]).mean() * 100, 1),
            "months": int(len(mr)), "annual_turnover_x": r2(turn / y, 2),
            "months_with_cash": cash_months, "avg_universe": r2(np.mean([l["universe"] for l in log]), 1),
            "min_universe": int(min(l["universe"] for l in log)), "yearly": yearly}


def sensitivity(eq, ix, cal, cats):
    out = []
    base_n, base_top = CFG["ranking"]["lookback_sessions"], CFG["backtest"]["top_n"]
    for n in (63, 90, 126):
        for top in (2, 3, 5):
            CFG["ranking"]["lookback_sessions"], CFG["backtest"]["top_n"] = n, top
            res = backtest(eq, ix, cal, cats)
            if not res: continue
            s = summarise_bt(*res)
            out.append({"lookback": n, "top_n": top, "cagr_pct": s["strategy"]["cagr_pct"], "max_dd_pct": s["strategy"]["max_dd_pct"],
                        "hit_rate_pct": s["hit_rate_vs_benchmark_pct"], "turnover_x": s["annual_turnover_x"]})
    CFG["ranking"]["lookback_sessions"], CFG["backtest"]["top_n"] = base_n, base_top
    # longer sample: looser liquidity so the early years have enough choices
    b = CFG["backtest"]; keep = (b["backtest_min_median_turnover_cr"], b["min_distinct_underlyings"])
    b["backtest_min_median_turnover_cr"], b["min_distinct_underlyings"] = 0.25, 5
    res = backtest(eq, ix, cal, cats)
    if res:
        s = summarise_bt(*res)
        out.append({"lookback": base_n, "top_n": base_top, "variant": "loose liquidity (Rs 0.25 cr, 5 underlyings) from " + s["start"],
                    "cagr_pct": s["strategy"]["cagr_pct"], "max_dd_pct": s["strategy"]["max_dd_pct"],
                    "hit_rate_pct": s["hit_rate_vs_benchmark_pct"], "turnover_x": s["annual_turnover_x"],
                    "bench_cagr_pct": s["benchmark"]["cagr_pct"], "bench_max_dd_pct": s["benchmark"]["max_dd_pct"]})
    b["backtest_min_median_turnover_cr"], b["min_distinct_underlyings"] = keep
    return out


# ---------------------------------------------------------------- text reports
def fmt_table(df, cols, heads, widths):
    line = "  ".join(h.ljust(w) if i == 0 else h.rjust(w) for i, (h, w) in enumerate(zip(heads, widths)))
    out = [line, "-" * len(line)]
    for _, r in df.iterrows():
        cells = []
        for i, (c, w) in enumerate(zip(cols, widths)):
            v = r[c]; v = "" if v is None or (isinstance(v, float) and math.isnan(v)) else v
            v = str(v)[:w]
            cells.append(v.ljust(w) if i == 0 or isinstance(r[c], str) and i < 2 else v.rjust(w))
        out.append("  ".join(cells))
    return "\n".join(out)


def write_reports(meta, scr, rk, bt, sens, splits):
    os.makedirs(OUT_TXT, exist_ok=True)
    sc = CFG["screen"]
    p = scr[scr["tier"] == "Pass"]
    t = [f"NSE ETF UNIVERSE AND LIQUIDITY SCREEN  v{CFG['version']}", f"Data to: {meta['data_to']}  (NSE bhavcopy)", "",
         "CUT-OFFS",
         f"  Pass : median daily traded value >= Rs {sc['pass_min_median_turnover_cr']:.0f} cr over the last {sc['liquidity_window_sessions']} sessions,",
         f"         traded on >= {sc['min_days_traded_pct']:.0f}% of sessions, price tracking error <= {sc['max_tracking_error_pct']:.0f}% a year (where measurable),",
         f"         at least {sc['min_history_sessions']} sessions of history.",
         f"  Watch: median traded value >= Rs {sc['watch_min_median_turnover_cr']:.0f} cr and traded on >= 90% of sessions.",
         "  Tracking error = annualised std. dev. of (ETF close return - underlying index close return), last 250 sessions.",
         "  It mixes true tracking error with the ETF's premium/discount noise to iNAV, which is what a trader actually pays.",
         "  Representative (*) = most liquid passing ETF for each underlying; only these go into the momentum ranking.", "",
         f"COUNTS  ETFs trading now: {len(scr)}  Pass: {len(p)}  Watch: {(scr['tier']=='Watch').sum()}  Fail: {(scr['tier']=='Fail').sum()}  "
         f"Distinct underlyings passing: {p['underlying'].nunique()}", ""]
    for cat in scr["category"].unique():
        d = scr[(scr["category"] == cat) & (scr["tier"] != "Fail")].copy()
        if d.empty: continue
        d["sym"] = d["symbol"] + np.where(d["representative"], "*", "")
        d["und"] = d["underlying"].fillna("").str.replace("BSE index (nearest NSE: ", "BSE (~", regex=False)
        t.append(f"== {cat.upper()} ==")
        t.append(fmt_table(d, ["sym", "und", "tier", "med_turnover_cr", "days_traded_pct", "tracking_error_pct", "tracking_diff_pct", "listed_since"],
                           ["Symbol", "Underlying", "Tier", "MedTV cr", "Days%", "TE%", "TD 1y%", "Since"],
                           [12, 34, 5, 9, 6, 6, 7, 10]))
        t.append("")
    t += ["WHAT IS NOT IN THIS SCREEN",
          "  - Bid-ask spread and iNAV premium/discount: not in bhavcopy and NSE's live ETF page is not reachable from here.",
          "    The daily job stores high/low/trade counts from now on; a spread estimate can be added once 3+ months build up.",
          "  - Expense ratio: AMFI's site is not reachable from here, so TER is not included. Check it on the AMC factsheet.",
          "  - BSE-index ETFs (Sensex, BSE 500 etc.): BSE index closes are not in NSE data, so their tracking error is not measured.",
          "  - Gold/silver tracking error is measured against GOLDBEES / SILVERBEES, not against the metal price.",
          "  - International ETFs often trade at large premiums to iNAV when AMCs hit overseas investment limits. Not measurable here.",
          f"  - Unit splits detected and adjusted automatically: {len(splits)} (list in docs/data/meta.json).", ""]
    open(os.path.join(OUT_TXT, "ETF_Screen.txt"), "w").write("\n".join(t))

    rkc = CFG["ranking"]
    t = [f"NSE ETF WEEKLY MOMENTUM RANKING  v{CFG['version']}", f"As of close: {meta['data_to']}", "",
         f"Score = annualised exponential regression slope x R^2 over the last {rkc['lookback_sessions']} sessions.",
         f"Filter: close above its {rkc['dma_sessions']}-day moving average and score > 0. One ETF per underlying (the most liquid passing one).",
         "Universe: Pass-tier ETFs in broad, sector/thematic, factor, gold/silver and international. Debt and liquid ETFs are excluded.", ""]
    rr = rk.copy(); rr["ok"] = np.where(rr["eligible"], "yes", "no")
    t.append(fmt_table(rr, ["rank", "symbol", "underlying", "score", "ann_slope_pct", "r2", "pct_above_dma", "ok", "ret_3m_pct", "med_turnover_cr"],
                       ["#", "Symbol", "Underlying", "Score", "Slope%", "R2", ">200DMA%", "Pass", "3m%", "MedTV cr"],
                       [3, 12, 30, 7, 7, 6, 8, 5, 7, 9]))
    picks = rk[rk["eligible"]].head(CFG["backtest"]["top_n"])
    t += ["", "Current top %d (would be held from the next rebalance): %s" % (CFG["backtest"]["top_n"], ", ".join(picks["symbol"]) or "none (all cash)"),
          "This is a research output from a rules-based screen, not advice."]
    open(os.path.join(OUT_TXT, "ETF_Ranking.txt"), "w").write("\n".join(t))

    if bt:
        b = CFG["backtest"]; s = bt["summary"]
        t = [f"NSE ETF MONTHLY TOP-{b['top_n']} ROTATION BACKTEST  v{CFG['version']}", f"Period: {s['start']} to {s['end']} ({s['years']} years, {s['months']} months)", "",
             "RULES",
             f"  At each month-end close rank the point-in-time universe by slope x R^2 ({rkc['lookback_sessions']} sessions).",
             f"  Hold the top {b['top_n']} that are above their 200 DMA, equal weight; empty slots sit in cash (Nifty 1D Rate Index; {b['cash_rate_before_index_pct']}%/yr before Jun 2016).",
             "  Trades are filled at the NEXT session's close (no same-day look-ahead).",
             f"  Universe at each date: ETFs that existed then, with 120-session median traded value >= Rs {b['backtest_min_median_turnover_cr']} cr, one per underlying.",
             f"  Costs: {b['cost_per_side_pct']}% per side on traded value (brokerage, exchange fees, stamp duty, spread and impact). No taxes.",
             f"  Benchmark: {b['benchmark']} buy and hold (split adjusted).", "",
             "RESULTS                 Strategy    Nifty BeES   Nifty 50 (price)",
             f"  CAGR %              {s['strategy']['cagr_pct']:>9}    {s['benchmark']['cagr_pct']:>9}    {s['nifty50_price_index']['cagr_pct']:>9}",
             f"  Max drawdown %      {s['strategy']['max_dd_pct']:>9}    {s['benchmark']['max_dd_pct']:>9}    {s['nifty50_price_index']['max_dd_pct']:>9}",
             f"  Volatility %        {s['strategy']['vol_pct']:>9}    {s['benchmark']['vol_pct']:>9}    {s['nifty50_price_index']['vol_pct']:>9}",
             f"  CAGR / |MaxDD|      {s['strategy']['mar']:>9}    {s['benchmark']['mar']:>9}    {s['nifty50_price_index']['mar']:>9}",
             f"  Total return %      {s['strategy']['total_return_pct']:>9}    {s['benchmark']['total_return_pct']:>9}    {s['nifty50_price_index']['total_return_pct']:>9}",
             "",
             f"  Months beating the benchmark: {s['hit_rate_vs_benchmark_pct']}%",
             f"  One-way turnover: {s['annual_turnover_x']}x a year",
             f"  Months with at least one slot in cash: {s['months_with_cash']} of {s['months']}",
             f"  Universe size (distinct underlyings): average {s['avg_universe']}, smallest {s['min_universe']}", "",
             "YEAR BY YEAR (%)", "  Year   Strategy   Benchmark"]
        t += [f"  {y['year']}  {y['strategy_pct']:>9}  {y['benchmark_pct']:>10}" for y in s["yearly"]]
        t += ["", "SENSITIVITY (lookback sessions x number held)", "  Lookback  TopN   CAGR%   MaxDD%   Hit%   Turnover x"]
        t += [f"  {x['lookback']:>8}  {x['top_n']:>4}  {x['cagr_pct']:>6}  {x['max_dd_pct']:>7}  {x['hit_rate_pct']:>5}  {x['turnover_x']:>10}"
              + (f"   <- {x['variant']}; benchmark {x['bench_cagr_pct']}% CAGR, {x['bench_max_dd_pct']}% max DD" if x.get("variant") else "")
              for x in sens]
        t += ["", "HONEST LIMITS"] + ["  - " + x for x in bt["caveats"]]
        open(os.path.join(OUT_TXT, "ETF_Backtest.txt"), "w").write("\n".join(t))


def main():
    eq, ix = load()
    eq, splits = adjust(eq)
    cal = sorted(set(eq["date"]))
    meta = {"version": CFG["version"], "built_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "data_from": cal[0], "data_to": cal[-1], "splits_adjusted": splits, "settings": CFG}
    scr = screen(eq, ix, cal)
    rk = ranking(eq, scr, cal)
    cats = classify_all(eq, ix, cal)
    alive = scr.set_index("symbol")[["category", "underlying"]]
    cats = pd.concat([cats.drop(alive.index, errors="ignore"), alive])  # today's ETFs: use the screen's classification
    meta["classified_all"] = int(len(cats))
    res = backtest(eq, ix, cal, cats)
    bt = None; sens = []
    if res:
        curve, log, turn = res
        summ = summarise_bt(curve, log, turn)
        sens = sensitivity(eq, ix, cal, cats) if "--fast" not in sys.argv else []
        cv = curve.iloc[::5].copy()
        if cv["date"].iloc[-1] != curve["date"].iloc[-1]: cv = pd.concat([cv, curve.iloc[[-1]]])
        bt = {"summary": summ, "curve": cv.round(4).to_dict("records"), "rebalances": log[-36:], "sensitivity": sens,
              "caveats": [
                  "Survivorship: the universe is built from every ETF in bhavcopy at each date, including ones later delisted, so it is "
                  "survivorship-free. Category and underlying are assigned from each ETF's own last 250 sessions (for delisted ETFs, the year "
                  "before they stopped trading). That uses later information for the label only, never for returns.",
                  "Short menu early on: before about 2018 India had few liquid ETFs (Nifty, Bank, Gold, Junior, a few sector funds), so early "
                  "years are a rotation among a handful of choices. Many sector and factor ETFs launched in 2020-2024.",
                  "Prices are ETF closes, which include premium/discount to NAV. International ETFs in particular traded at large premiums in "
                  "2022-2024 when new subscriptions were capped.",
                  "Equal weight, not ATR risk parity: bhavcopy history here has closes only, so true ATR is not available. Can be added once "
                  "the daily job has collected high/low.",
                  "Taxes ignored. Short-term capital gains on monthly rotation would reduce net returns materially.",
                  "One test of one rule set on %.0f years (the menu only reaches 6 liquid underlyings in late 2018). The looser-liquidity run "
                  "from 2015 in the sensitivity table is the longer-sample check. Small rule changes move results by several points of CAGR." % summ["years"],
                  "Correlated picks: Nifty Bank and Nifty Private Bank count as different underlyings, so two bank ETFs can be held together."]}
        meta["backtest_start"] = summ["start"]
    os.makedirs(OUT_JSON, exist_ok=True)
    clean = lambda df: json.loads(df.to_json(orient="records"))
    json.dump(meta, open(os.path.join(OUT_JSON, "meta.json"), "w"), indent=1)
    json.dump(clean(scr), open(os.path.join(OUT_JSON, "screen.json"), "w"))
    json.dump(clean(rk), open(os.path.join(OUT_JSON, "ranking.json"), "w"))
    json.dump(bt, open(os.path.join(OUT_JSON, "backtest.json"), "w"))
    write_reports(meta, scr, rk, bt, sens, splits)
    print("data to", cal[-1], "| ETFs", len(scr), "| pass", (scr["tier"] == "Pass").sum(), "| ranked", len(rk))
    if bt: print(json.dumps(bt["summary"]["strategy"]), json.dumps(bt["summary"]["benchmark"]))


if __name__ == "__main__":
    main()
