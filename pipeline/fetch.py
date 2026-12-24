"""Append new NSE bhavcopy days to data/etf_eod.csv.gz (ETFs only, ISIN starting INF) and data/idx_close.csv.gz.

Runs on GitHub Actions: NSE's archive (nsearchives.nseindia.com) is reachable from GitHub's runners.
  python3 pipeline/fetch.py                 # fetch every weekday after the last date in the file, up to today (IST)
  BACKFILL_SESSIONS=260 python3 pipeline/fetch.py   # also re-fetch the last N weekdays to fill open/high/low/trades
Holidays return 404 and are skipped. Never deletes existing rows except to replace a re-fetched date.
Data seeded from an earlier NSE bhavcopy download (Jan 2012 onwards).
"""
import csv, datetime as dt, gzip, io, os, sys, time, urllib.error, urllib.request, zipfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EQ_F = os.path.join(ROOT, "data", "etf_eod.csv.gz")
IX_F = os.path.join(ROOT, "data", "idx_close.csv.gz")
LOG_F = os.path.join(ROOT, "data", "fetch_log.txt")
H = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
     "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.nseindia.com/"}
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
EQ_COLS = ["date", "symbol", "series", "isin", "open", "high", "low", "close", "prevclose", "turnover", "trades"]


def get(url):
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            time.sleep(3 * (i + 1))
        except Exception:
            time.sleep(3 * (i + 1))
    return "ERR"


def num(v):
    try: return float(str(v).replace(",", "").strip())
    except Exception: return None


def unzip(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        n = next(x for x in z.namelist() if x.lower().endswith(".csv"))
        return z.read(n).decode("utf-8", "replace")


def eq_day(d):
    srcs = [("udiff", f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"),
            ("old", f"https://nsearchives.nseindia.com/content/historical/EQUITIES/{d.year}/{MON[d.month-1]}/cm{d:%d}{MON[d.month-1]}{d.year}bhav.csv.zip")]
    if d < dt.date(2024, 7, 1): srcs = srcs[::-1]
    errs = []
    for tag, url in srcs:
        raw = get(url)
        if raw is None: errs.append(tag + ":404"); continue
        if raw == "ERR": errs.append(tag + ":err"); continue
        try:
            rows = []
            for r in csv.DictReader(io.StringIO(unzip(raw))):
                r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
                if tag == "udiff":
                    s, sym, isin = r.get("SctySrs"), r.get("TckrSymb"), r.get("ISIN")
                    o, h, l, c, pc = (num(r.get(k)) for k in ("OpnPric", "HghPric", "LwPric", "ClsPric", "PrvsClsgPric"))
                    tv, tr = num(r.get("TtlTrfVal")), num(r.get("TtlNbOfTxsExctd"))
                else:
                    s, sym, isin = r.get("SERIES"), r.get("SYMBOL"), r.get("ISIN")
                    o, h, l, c, pc = (num(r.get(k)) for k in ("OPEN", "HIGH", "LOW", "CLOSE", "PREVCLOSE"))
                    tv, tr = num(r.get("TOTTRDVAL")), num(r.get("TOTALTRADES"))
                if s not in ("EQ", "BE", "BZ") or c is None or not (isin or "").startswith("INF"): continue
                rows.append([d.isoformat(), sym, s, isin, o, h, l, c, pc, tv, tr])
            if rows: return tag, rows
            errs.append(tag + ":empty")
        except Exception as e:
            errs.append(f"{tag}:parse {e}")
    return "|".join(errs), None


def idx_day(d):
    for url in (f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv",
                f"https://archives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv"):
        raw = get(url)
        if raw in (None, "ERR"): continue
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8", "replace"))))
        if not rows: continue
        head = [h.strip().lower() for h in rows[0]]
        try:
            ni = next(i for i, h in enumerate(head) if "index name" in h)
            ci = next(i for i, h in enumerate(head) if "clos" in h)
        except StopIteration:
            continue
        out = [[d.isoformat(), r[ni].strip(), num(r[ci])] for r in rows[1:] if len(r) > ci and num(r[ci]) is not None]
        if out: return out
    return None


def day(d):
    tag, eq = eq_day(d)
    ix = idx_day(d) if eq else None
    time.sleep(0.3)
    return d, tag, eq, ix


def read(path):
    with gzip.open(path, "rt", newline="") as f:
        r = csv.reader(f); head = next(r)
        return head, list(r)


def write(path, head, rows):
    tmp = path + ".tmp"
    with gzip.open(tmp, "wt", newline="") as f:
        w = csv.writer(f); w.writerow(head); w.writerows(rows)
    os.replace(tmp, path)


def main():
    eq_head, eq_rows = read(EQ_F)
    ix_head, ix_rows = read(IX_F)
    assert eq_head == EQ_COLS, eq_head
    last = max(r[0] for r in eq_rows)
    now_ist = dt.datetime.utcnow() + dt.timedelta(hours=5, minutes=30)
    today = now_ist.date() if now_ist.hour >= 18 else now_ist.date() - dt.timedelta(days=1)  # bhavcopy is out by ~6 PM IST
    start = dt.date.fromisoformat(last) + dt.timedelta(days=1)
    days = [start + dt.timedelta(i) for i in range((today - start).days + 1)]
    days = [d for d in days if d.weekday() < 5]
    back = int(os.environ.get("BACKFILL_SESSIONS", "0") or 0)
    if back:
        have = sorted({r[0] for r in eq_rows})[-back:]
        days = sorted(set(days) | {dt.date.fromisoformat(x) for x in have})
    if not days:
        print("up to date:", last); return
    print(f"fetching {len(days)} day(s): {days[0]} .. {days[-1]}", flush=True)
    with ThreadPoolExecutor(3) as ex:
        res = sorted(ex.map(day, days), key=lambda x: x[0])
    got = {d.isoformat(): (eq, ix) for d, tag, eq, ix in res if eq}
    with open(LOG_F, "a") as g:
        for d, tag, eq, ix in res:
            g.write(f"{now_ist:%Y-%m-%d %H:%M} IST  {d} {tag} etf={len(eq or [])} idx={len(ix or [])}\n")
    if not got:
        print("no new trading days (holiday, weekend or file not out yet)"); return
    eq_rows = [r for r in eq_rows if r[0] not in got] + [r for eq, _ in got.values() for r in eq]
    new_ix = [r for _, ix in got.values() for r in (ix or [])]
    ix_dates = {r[0] for r in new_ix}
    ix_rows = [r for r in ix_rows if r[0] not in ix_dates] + new_ix
    eq_rows.sort(key=lambda r: (r[0], r[1])); ix_rows.sort(key=lambda r: (r[0], r[1]))
    write(EQ_F, eq_head, eq_rows); write(IX_F, ix_head, ix_rows)
    print(f"saved {len(got)} trading day(s); latest {max(got)}; ETF rows {sum(len(e) for e, _ in got.values())}")


if __name__ == "__main__":
    main()
