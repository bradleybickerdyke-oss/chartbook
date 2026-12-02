#!/usr/bin/env python3
"""
Nightly Chartbook
=================
A cross-asset chart pack modeled on what Stan Druckenmiller described in a 2009
interview: about 272 charts every evening covering stock-market groups,
commodities, currency crosses and fixed-income markets, each in daily, weekly
and monthly form, read through "second-derivative" rate of change.

His actual chart list and formulas were never published. The market list and
indicator settings below are this program's own choices; edit them freely.

Default list: 89 markets x 3 timeframes + 5 monthly-only global yields = 272 charts.

Usage
  pip install -r requirements.txt
  python chartbook.py                       # writes chartbook.html next to this file
  python chartbook.py --out docs/index.html # write somewhere else
  python chartbook.py --open                # open it in your browser when done
  python chartbook.py --demo                # fake data, no internet (layout test only)

Data: Yahoo Finance (via the yfinance package) and FRED (St. Louis Fed). Both free,
no API keys. Yahoo data is unofficial and occasionally has gaps or bad prints.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

# ----------------------------------------------------------------------------
# SETTINGS - change these to taste
# ----------------------------------------------------------------------------
TIMEZONE = "America/Chicago"   # used for the "updated" stamp
TZ_LABEL = "CT"

# Bars shown on each chart. Indicators need extra history before the first bar.
BARS = {"D": 260, "W": 260, "M": 240}   # ~1 year daily, ~5 years weekly, 20 years monthly
WARMUP = 60

# Indicator settings (the page computes everything from these).
PARAMS = {
    "fast": 10,    # fast moving average, in bars
    "slow": 40,    # slow moving average, in bars
    "mom": 13,     # momentum = rate of change over this many bars (1st derivative)
    "smooth": 3,   # EMA smoothing applied to momentum
    "accel": 4,    # acceleration = change in smoothed momentum over this many bars (2nd derivative)
    "depth": 0.5,  # a turn only counts when momentum is at least this many std devs from zero
}


def Y(sym, name, kind="price"):
    """Yahoo Finance series. kind='rate' for yields (changes shown in basis points)."""
    return {"sym": sym, "name": name, "src": "yahoo", "kind": kind}


def F(sym, name, kind="rate", monthly=False):
    """FRED series (fred.stlouisfed.org). monthly=True for monthly-only data."""
    return {"sym": sym, "name": name, "src": "fred", "kind": kind, "monthly": monthly}


# bucket -> group -> markets. Add or remove lines freely.
MARKETS = {
    "Stocks": {
        "US indexes": [
            Y("^GSPC", "S&P 500"), Y("^NDX", "Nasdaq 100"), Y("^RUT", "Russell 2000"),
            Y("^DJT", "Dow Transports"), Y("RSP", "S&P 500 Equal Weight"),
        ],
        "Sectors": [
            Y("XLK", "Technology"), Y("XLF", "Financials"), Y("XLE", "Energy"),
            Y("XLV", "Health Care"), Y("XLI", "Industrials"), Y("XLY", "Consumer Discretionary"),
            Y("XLP", "Consumer Staples"), Y("XLU", "Utilities"), Y("XLB", "Materials"),
            Y("XLRE", "Real Estate"), Y("XLC", "Communication Services"),
        ],
        "Industry groups": [
            Y("SMH", "Semiconductors"), Y("IGV", "Software"), Y("KRE", "Regional Banks"),
            Y("IAI", "Brokers & Exchanges"), Y("KIE", "Insurance"), Y("ITB", "Homebuilders"),
            Y("XRT", "Retail"), Y("JETS", "Airlines"), Y("XME", "Metals & Mining"),
            Y("GDX", "Gold Miners"), Y("COPX", "Copper Miners"), Y("XOP", "Oil & Gas Producers"),
            Y("OIH", "Oil Services"), Y("XBI", "Biotech"), Y("ITA", "Aerospace & Defense"),
            Y("URA", "Uranium"), Y("ARKK", "Speculative Growth (ARKK)"),
        ],
        "World": [
            Y("^N225", "Japan Nikkei 225"), Y("^KS11", "Korea KOSPI"), Y("^TWII", "Taiwan TAIEX"),
            Y("^HSI", "Hong Kong Hang Seng"), Y("000001.SS", "China Shanghai Composite"),
            Y("^BSESN", "India Sensex"), Y("^GDAXI", "Germany DAX"), Y("^STOXX50E", "Euro Stoxx 50"),
            Y("^FTSE", "UK FTSE 100"), Y("^BVSP", "Brazil Bovespa"), Y("EEM", "Emerging Markets"),
        ],
    },
    "Commodities": {
        "Energy": [
            Y("CL=F", "WTI Crude Oil"), Y("BZ=F", "Brent Crude Oil"),
            Y("NG=F", "Natural Gas"), Y("RB=F", "Gasoline"),
        ],
        "Metals": [
            Y("GC=F", "Gold"), Y("SI=F", "Silver"), Y("HG=F", "Copper"),
            Y("PL=F", "Platinum"), Y("PA=F", "Palladium"),
        ],
        "Agriculture & livestock": [
            Y("ZC=F", "Corn"), Y("ZW=F", "Wheat"), Y("ZS=F", "Soybeans"),
            Y("KC=F", "Coffee"), Y("CC=F", "Cocoa"), Y("LE=F", "Live Cattle"),
        ],
        "Crypto & broad index": [
            Y("BTC-USD", "Bitcoin"), Y("ETH-USD", "Ether"), Y("DBC", "Broad Commodities (DBC)"),
        ],
    },
    "Currencies": {
        "Dollar & majors": [
            Y("DX-Y.NYB", "US Dollar Index"), Y("EURUSD=X", "EUR/USD"), Y("JPY=X", "USD/JPY"),
            Y("GBPUSD=X", "GBP/USD"), Y("AUDUSD=X", "AUD/USD"), Y("CAD=X", "USD/CAD"),
            Y("CHF=X", "USD/CHF"),
        ],
        "Emerging & crosses": [
            Y("CNY=X", "USD/CNY"), Y("MXN=X", "USD/MXN"), Y("KRW=X", "USD/KRW"),
            Y("BRL=X", "USD/BRL"), Y("EURJPY=X", "EUR/JPY"), Y("AUDJPY=X", "AUD/JPY"),
        ],
    },
    "Rates & credit": {
        "US Treasury yields": [
            Y("^IRX", "3-Month T-Bill Yield", "rate"), F("DGS2", "2-Year Treasury Yield"),
            Y("^FVX", "5-Year Treasury Yield", "rate"), Y("^TNX", "10-Year Treasury Yield", "rate"),
            Y("^TYX", "30-Year Treasury Yield", "rate"),
        ],
        "Curve, real yields & spreads": [
            F("T10Y2Y", "2s10s Yield Curve"), F("DFII10", "10-Year Real Yield (TIPS)"),
            F("T10YIE", "10-Year Breakeven Inflation"), F("BAMLH0A0HYM2", "High-Yield Credit Spread"),
        ],
        "Bond markets": [
            Y("TLT", "Long Treasuries (TLT)"), Y("LQD", "Investment-Grade Corporates (LQD)"),
            Y("HYG", "High-Yield Bonds (HYG)"), Y("EMB", "Emerging-Market Bonds (EMB)"),
            Y("BWX", "International Government Bonds (BWX)"),
        ],
        "Global 10-year yields (monthly)": [
            F("IRLTLT01DEM156N", "Germany 10-Year Yield", monthly=True),
            F("IRLTLT01JPM156N", "Japan 10-Year Yield", monthly=True),
            F("IRLTLT01GBM156N", "UK 10-Year Yield", monthly=True),
            F("IRLTLT01ITM156N", "Italy 10-Year Yield", monthly=True),
            F("IRLTLT01FRM156N", "France 10-Year Yield", monthly=True),
        ],
    },
}

# ----------------------------------------------------------------------------
# DATA
# ----------------------------------------------------------------------------
try:
    pd.Grouper(freq="ME")
    MONTH_RULE = "ME"
except Exception:  # pandas < 2.2
    MONTH_RULE = "M"


def clean(s: pd.Series, kind: str) -> pd.Series | None:
    if s is None or len(s) == 0:
        return None
    s = pd.to_numeric(s, errors="coerce").dropna()
    idx = pd.DatetimeIndex(s.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    s.index = idx.normalize()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    if kind == "price":
        s = s[s > 0]  # drops bad prints (and the -$37 WTI day in April 2020)
    return s.astype(float) if len(s) else None


def fetch_yahoo(m: dict, start: str) -> pd.Series | None:
    import yfinance as yf
    for attempt in range(3):
        try:
            df = yf.Ticker(m["sym"]).history(start=start, interval="1d", auto_adjust=True)
            if df is not None and not df.empty and "Close" in df:
                s = clean(df["Close"], m["kind"])
                if s is not None and m["kind"] == "rate" and s.tail(20).median() > 20:
                    s = s / 10.0  # some Yahoo yield tickers are quoted x10
                return s
        except Exception as e:  # rate limits, network blips
            print(f"    retry {attempt + 1} {m['sym']}: {e}", file=sys.stderr)
        time.sleep(2 + 3 * attempt)
    return None


def fetch_fred(m: dict, start: str) -> pd.Series | None:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={m['sym']}&cosd={start}"
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (chartbook)"})
            with urllib.request.urlopen(req, timeout=40) as r:
                text = r.read().decode("utf-8", "replace")
            df = pd.read_csv(io.StringIO(text), na_values=["."])
            s = pd.Series(df.iloc[:, 1].values, index=pd.to_datetime(df.iloc[:, 0]))
            return clean(s, m["kind"])
        except Exception as e:
            print(f"    retry {attempt + 1} {m['sym']}: {e}", file=sys.stderr)
            time.sleep(2 + 3 * attempt)
    return None


def synth(m: dict, rng: np.random.Generator, today: pd.Timestamp) -> pd.Series:
    """Fake random-walk data for --demo (layout testing only)."""
    start = today - pd.DateOffset(years=26)
    if m.get("monthly"):
        idx = pd.date_range(start, today, freq="MS")
    elif m["sym"].endswith("-USD"):
        idx = pd.date_range(start, today, freq="D")
    else:
        idx = pd.bdate_range(start, today)
    n = len(idx)
    if m["kind"] == "rate":
        base = rng.uniform(0.3, 5.0)
        step = 0.12 if m.get("monthly") else 0.035
        v = np.empty(n)
        v[0] = base
        eps = rng.normal(0, step, n)
        for t in range(1, n):
            v[t] = v[t - 1] + 0.003 * (base - v[t - 1]) + eps[t]
    else:
        vol = rng.uniform(0.006, 0.022) * (3 if m.get("monthly") else 1)
        drift = np.repeat(rng.normal(0.0002, 0.0012, n // 90 + 1), 90)[:n]
        v = rng.uniform(20, 3000) * np.exp(np.cumsum(drift + rng.normal(0, vol, n)))
    return pd.Series(v, index=idx)


def last_per(s: pd.Series, rule: str) -> pd.Series:
    """Last observation of each week/month, keeping its real date."""
    return s.groupby(pd.Grouper(freq=rule)).tail(1)


def encode(s: pd.Series) -> dict:
    days = np.asarray(s.index.values, dtype="datetime64[D]").astype("int64")
    return {
        "t0": int(days[0]),
        "dt": np.diff(days).astype(int).tolist(),
        "v": [float(f"{x:.6g}") for x in s.values],
    }


# ----------------------------------------------------------------------------
# BUILD
# ----------------------------------------------------------------------------
def now_local() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(TIMEZONE))
    except Exception:
        return datetime.now()


def build(demo: bool) -> tuple[dict, list]:
    if not demo:
        try:
            import yfinance  # noqa: F401
        except ImportError:
            sys.exit("yfinance is not installed. Run:  pip install -r requirements.txt")
    now = now_local()
    today = pd.Timestamp(now.date())
    start = (today - pd.DateOffset(years=26)).strftime("%Y-%m-%d")
    rng = np.random.default_rng(int(today.strftime("%Y%m%d")))
    flat = [(b, g, m) for b, groups in MARKETS.items() for g, ms in groups.items() for m in ms]
    out, failed = [], []
    for k, (bucket, group, m) in enumerate(flat, 1):
        if demo:
            s = synth(m, rng, today)
        else:
            s = fetch_fred(m, start) if m["src"] == "fred" else fetch_yahoo(m, start)
            time.sleep(0.25)
        if s is None or len(s) < 30:
            print(f"[{k:3}/{len(flat)}] {m['sym']:16} FAILED", file=sys.stderr)
            failed.append({"sym": m["sym"], "name": m["name"]})
            continue
        if m.get("monthly"):
            tf = {"M": encode(s.tail(BARS["M"] + WARMUP))}
            note = "Monthly data only (OECD via FRED), published with a lag of a month or more."
        else:
            tf = {
                "D": encode(s.tail(BARS["D"] + WARMUP)),
                "W": encode(last_per(s, "W-FRI").tail(BARS["W"] + WARMUP)),
                "M": encode(last_per(s, MONTH_RULE).tail(BARS["M"] + WARMUP)),
            }
            note = ""
        out.append({"sym": m["sym"], "name": m["name"], "bucket": bucket, "group": group,
                    "kind": m["kind"], "src": m["src"], "note": note, "tf": tf})
        print(f"[{k:3}/{len(flat)}] {m['sym']:16} ok  last {s.index[-1].date()}  {s.iloc[-1]:.6g}")
    payload = {
        "demo": demo,
        "generated": f"{now:%a, %b} {now.day}, {now.year}, {now.hour % 12 or 12}:{now:%M %p} {TZ_LABEL}",
        "genDay": int((today - pd.Timestamp("1970-01-01")).days),
        "params": {**PARAMS, "bars": BARS},
        "markets": out,
        "failed": failed,
        "total": len(flat),
    }
    return payload, failed


def main() -> None:
    ap = argparse.ArgumentParser(description="Build the nightly chartbook HTML page.")
    ap.add_argument("--out", default=str(Path(__file__).with_name("chartbook.html")))
    ap.add_argument("--demo", action="store_true", help="use fake data (no internet needed)")
    ap.add_argument("--open", action="store_true", help="open the page when done")
    a = ap.parse_args()

    payload, failed = build(a.demo)
    if len(payload["markets"]) < payload["total"] * 0.5:
        sys.exit(f"Only {len(payload['markets'])} of {payload['total']} markets loaded; "
                 "not overwriting the page. Check your internet connection or try again later.")
    data = json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")
    html = TEMPLATE.replace("__PAYLOAD__", data)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    n_charts = sum(len(m["tf"]) for m in payload["markets"])
    print(f"\nWrote {out}  ({n_charts} charts, {len(html) / 1e6:.1f} MB)"
          + (f"  - {len(failed)} markets failed: {', '.join(f['sym'] for f in failed)}" if failed else ""))
    if a.open:
        webbrowser.open(out.resolve().as_uri())


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Nightly Chartbook</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;700;800&display=swap" rel="stylesheet">
<style>
/* VOICE: a trading desk's evening chart pack - terse, exact, no decoration.
   IDEA: the printed chart book a macro fund gets at 4:30 every night.
   PICTURE: the charts themselves; a breadth strip and a turn list on top.
   COLOUR and TYPE: white / ink #101418, one yellow slab on the key figure; teal up, red down; Manrope.
   LAYOUT: finding first, then turns, then every chart grouped by asset class. */
:root{color-scheme:light dark;
 --bg:#fff;--ink:#101418;--mut:#5b6470;--rule:#e2e5e9;--card:#fff;--soft:#f4f6f8;--hi:#ffd84a;--hink:#101418;
 --up:#00897b;--dn:#d93a3b;--mx:#9aa3ad;--fast:#257de0;--slow:#f47230;--upa:rgba(0,137,123,.22);--dna:rgba(217,58,59,.22)}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme=light])){
 --bg:#101418;--ink:#eef1f4;--mut:#9aa4b0;--rule:#27313b;--card:#151b21;--soft:#1b232b;--hi:#ffd84a;--hink:#101418;
 --up:#2bb39a;--dn:#eb6263;--mx:#5d6773;--fast:#338ced;--slow:#e76624;--upa:rgba(43,179,154,.25);--dna:rgba(235,98,99,.25)}}
:root[data-theme=dark]{color-scheme:dark;
 --bg:#101418;--ink:#eef1f4;--mut:#9aa4b0;--rule:#27313b;--card:#151b21;--soft:#1b232b;--hi:#ffd84a;--hink:#101418;
 --up:#2bb39a;--dn:#eb6263;--mx:#5d6773;--fast:#338ced;--slow:#e76624;--upa:rgba(43,179,154,.25);--dna:rgba(235,98,99,.25)}
:root[data-theme=light]{color-scheme:light}
*{box-sizing:border-box;min-width:0}
[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 Manrope,system-ui,-apple-system,"Segoe UI",sans-serif;overflow-x:clip}
.band{padding:clamp(20px,3.5vw,44px) max(4vw,14px)}
.wrap{max-width:1240px;margin:0 auto}
h1{font-size:clamp(28px,4.4vw,46px);line-height:1.06;margin:.2em 0 .25em;font-weight:800;text-wrap:balance;letter-spacing:-.01em}
h2{font-size:24px;line-height:1.15;margin:0 0 6px;font-weight:800}
h3{font-size:17px;margin:0 0 8px;font-weight:700}
.kick{color:var(--mut);margin:0;font-weight:500}
.sub{color:var(--mut);margin:0 0 18px;max-width:70ch}
.demo{background:var(--dn);color:#fff;font-weight:700;text-align:center;padding:10px 14px}
.figs{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);gap:clamp(16px,3vw,40px);align-items:start}
.slab{background:var(--hi);color:var(--hink);padding:16px 18px;border-radius:4px}
.slab b{display:block;font-size:clamp(40px,6vw,60px);line-height:1;font-weight:800}
.slab span{font-weight:600}
.br{display:grid;grid-template-columns:5.5em minmax(0,1fr) 4.6em;align-items:center;gap:10px;margin:6px 0}
.br .lab{font-weight:700}.br .n{text-align:right;font-variant-numeric:tabular-nums;color:var(--mut);white-space:nowrap}
.bar{display:flex;gap:2px;height:22px}
.bar i{display:block;height:100%}
.bar i:first-child{border-radius:4px 0 0 4px}.bar i:last-child{border-radius:0 4px 4px 0}
.key{display:flex;flex-wrap:wrap;gap:6px 16px;color:var(--mut);font-size:14px;margin-top:8px}
.sw{display:inline-block;width:12px;height:12px;border-radius:3px;vertical-align:-1px;margin-right:5px}
.turns{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px 32px;margin-top:14px}
.turns ol{list-style:none;margin:0;padding:0}
.turns li{border-top:1px solid var(--rule)}
.turns button{all:unset;box-sizing:border-box;cursor:pointer;display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:2px 10px;width:100%;padding:10px 2px;min-height:44px}
.turns button:focus-visible{outline:2px solid var(--fast);outline-offset:2px}
.turns .t2{color:var(--mut);white-space:nowrap;font-variant-numeric:tabular-nums}
.empty{color:var(--mut);padding:10px 0}
.up{color:var(--up)}.dn{color:var(--dn)}
details.glance{margin-top:6px}
details.glance summary{cursor:pointer;font-weight:700;padding:10px 0;min-height:44px}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:7px 8px;border-bottom:1px solid var(--rule);text-align:left}
th{font-size:14px;color:var(--mut);font-weight:600}
td.c{text-align:center;font-weight:700;white-space:nowrap;width:5.5em}
td.c.u{color:var(--up)}td.c.d{color:var(--dn)}td.c.x{color:var(--mut)}
tr.gr td{background:var(--soft);font-weight:700;font-size:14px}
tbody tr[data-go]{cursor:pointer}tbody tr[data-go]:hover td{background:var(--soft)}
.controls{background:var(--bg);padding:10px 0;border-bottom:1px solid var(--rule);display:flex;flex-wrap:wrap;gap:8px;align-items:center}
@media (min-width:900px){.controls{position:sticky;top:0;z-index:5}}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chipb{font:inherit;font-size:15px;font-weight:600;border:1px solid var(--rule);background:var(--card);color:var(--ink);border-radius:999px;padding:0 14px;min-height:40px;cursor:pointer}
.chipb[aria-pressed=true]{background:var(--ink);color:var(--bg);border-color:var(--ink)}
.chipb:focus-visible,input:focus-visible{outline:2px solid var(--fast);outline-offset:2px}
input[type=search]{font:inherit;font-size:16px;border:1px solid var(--rule);background:var(--card);color:var(--ink);border-radius:8px;padding:0 12px;min-height:40px;width:min(240px,100%)}
.count{color:var(--mut);font-size:14px;margin-left:auto;white-space:nowrap}
.legend{display:flex;flex-wrap:wrap;gap:6px 18px;color:var(--mut);font-size:14px;margin:12px 0 4px}
.ln{display:inline-block;width:18px;height:0;border-top:2px solid;vertical-align:4px;margin-right:6px}
.bkt>h2{margin-top:26px;padding-top:12px;border-top:3px solid var(--ink)}
.grp>h3{margin:22px 0 6px;color:var(--mut)}
#book.one .grp,.grp.solo{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px}
#book.one .grp>h3,.grp.solo>h3{grid-column:1/-1;margin-bottom:0}
#book.one .mk,.grp.solo .mk{margin:0}
.grp.solo .cards{grid-template-columns:minmax(0,1fr)}
.mk{margin:10px 0 18px}
.mh{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;margin-bottom:6px}
.mh h4{margin:0;font-size:18px;font-weight:700}
.sym{color:var(--mut);font-size:14px}
.note{color:var(--mut);font-size:13px;width:100%}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px}
.card{background:var(--card);border:1px solid var(--rule);border-radius:8px;padding:10px 10px 8px;scroll-margin-top:120px}
.card.flash{outline:3px solid var(--hi);outline-offset:2px}
.ch{display:flex;align-items:baseline;gap:8px}
.ch .tf{font-weight:700}
.ch .last{margin-left:auto;font-weight:700;font-variant-numeric:tabular-nums;white-space:nowrap}
.ch .chg{font-size:14px;font-variant-numeric:tabular-nums;white-space:nowrap}
.pos{color:var(--up)}.neg{color:var(--dn)}
.st{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0 4px}
.chip{font-size:13px;font-weight:700;padding:2px 8px;border-radius:999px;background:var(--soft);white-space:nowrap}
.chip.u{color:var(--up)}.chip.d{color:var(--dn)}.chip.x{color:var(--mut)}
.chip.tu{background:var(--up);color:#fff}.chip.td{background:var(--dn);color:#fff}
.fig{position:relative;height:250px;touch-action:pan-y}
.fig>svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}
.cf{color:var(--mut);font-size:13px;margin-top:2px}
.cf.stale{color:var(--dn);font-weight:700}
svg text{font:11.5px Manrope,system-ui,sans-serif;fill:var(--mut)}
.px{fill:none;stroke:var(--ink);stroke-width:1.6;stroke-linejoin:round}
.fa{fill:none;stroke:var(--fast);stroke-width:1.5}
.sl{fill:none;stroke:var(--slow);stroke-width:1.5}
.gl{stroke:var(--rule);stroke-width:1}
.zero{stroke:var(--mx);stroke-width:1}
.ap{fill:var(--upa)}.an{fill:var(--dna)}
.al{fill:none;stroke:var(--ink);stroke-width:1.1;opacity:.75}
.mu{fill:var(--up)}.md{fill:var(--dn)}
.xh{stroke:var(--mut);stroke-width:1;stroke-dasharray:3 3}
.tip{position:absolute;top:4px;z-index:3;pointer-events:none;background:var(--ink);color:var(--bg);font-size:13px;line-height:1.35;padding:7px 9px;border-radius:6px;min-width:9.5em;font-variant-numeric:tabular-nums}
.tip b{display:block}
.tip span{display:flex;justify-content:space-between;gap:10px}
footer{color:var(--mut);border-top:1px solid var(--rule)}
footer p{max-width:75ch}
footer h2{color:var(--ink);font-size:20px}
@media (max-width:760px){.figs{grid-template-columns:minmax(0,1fr)}.turns{grid-template-columns:minmax(0,1fr)}}
@media (max-width:600px){.fig{height:230px}.count{margin-left:0;width:100%}th,td{padding:7px 4px}td.c{width:4.2em}
 .chips{flex-wrap:nowrap;overflow-x:auto;width:100%;scrollbar-width:none}.chips::-webkit-scrollbar{display:none}.chipb{flex:none}
 #fturn{flex:none}input[type=search]{flex:1;width:auto}}
@media (prefers-reduced-motion:no-preference){.card.flash{transition:outline-color .6s}}
</style>
</head>
<body>
<div id="demo" class="demo" hidden>DEMO DATA - fake random prices for testing the layout. Not real markets.</div>
<header class="band"><div class="wrap">
  <p class="kick">Nightly Chartbook &middot; <span id="stamp"></span></p>
  <h1 id="headline">Loading charts&hellip;</h1>
  <p class="sub" id="sub"></p>
  <div class="figs">
    <div>
      <h3>Stock groups in an uptrend</h3>
      <div id="breadth"></div>
      <div class="key"><span><i class="sw" style="background:var(--up)"></i>Uptrend</span><span><i class="sw" style="background:var(--mx)"></i>Mixed</span><span><i class="sw" style="background:var(--dn)"></i>Downtrend</span></div>
    </div>
    <div class="slab" id="slab"></div>
  </div>
</div></header>

<section class="band" style="background:var(--soft)"><div class="wrap">
  <h2>Momentum turns on the latest bars</h2>
  <p class="sub" style="margin:0">Acceleration (the second derivative) crossed zero in the last two bars while momentum was still clearly pointing the other way. Monthly and weekly turns are listed first. Tap one to jump to its chart.</p>
  <div class="turns">
    <div><h3 class="up">&#8599; Bottoming</h3><ol id="tup"></ol></div>
    <div><h3 class="dn">&#8600; Rolling over</h3><ol id="tdn"></ol></div>
  </div>
  <details class="glance" id="glance"><summary>Every market at a glance</summary>
    <div style="overflow-x:auto"><table><thead><tr><th>Market</th><th>Daily</th><th>Weekly</th><th>Monthly</th></tr></thead><tbody id="grid"></tbody></table></div>
  </details>
</div></section>

<section class="band" style="padding-top:8px"><div class="wrap">
  <div class="controls">
    <div class="chips" id="fb"></div>
    <div class="chips" id="ft"></div>
    <button class="chipb" id="fturn" aria-pressed="false">Turns only</button>
    <input type="search" id="q" placeholder="Search: gold, XLE, yen" aria-label="Search markets">
    <span class="count" id="count"></span>
  </div>
  <div class="legend"><span><i class="ln" style="border-color:var(--ink)"></i>Price</span><span><i class="ln" id="lgf" style="border-color:var(--fast)"></i><span id="lgfast"></span></span><span><i class="ln" style="border-color:var(--slow)"></i><span id="lgslow"></span></span><span>Middle panel: momentum &middot; bottom panel: acceleration</span><span><b class="up">&#9650;</b>/<b class="dn">&#9660;</b> on the acceleration line: past turns</span></div>
  <div id="book"></div>
  <p class="empty" id="none" hidden>No charts match these filters.</p>
</div></section>

<footer class="band"><div class="wrap">
  <h2>How to read it</h2>
  <p><b>Trend:</b> uptrend when price is above its slow average and the fast average is above the slow one; downtrend is the mirror image; anything else is mixed.</p>
  <p id="mdef"></p>
  <p><b>Where this comes from:</b> In a 2009 interview Stan Druckenmiller said he gets 272 charts every night at about 4:30, covering stock groups, commodities, currency crosses and bond markets worldwide, in daily, weekly and monthly form, built on second-derivative rate of change. He never published the list or the formulas, so this is a reconstruction, not his system. He also said he will "never invest just on a chart" &mdash; most of his ideas start with fundamentals and the chart confirms or vetoes them.</p>
  <p><b>Data:</b> Yahoo Finance (unofficial, occasional bad prints) and FRED, St. Louis Fed. Weekly and monthly bars are built from daily closes; the latest weekly or monthly bar can still be in progress. Not investment advice.</p>
  <p id="fails"></p>
</div></footer>

<script id="payload" type="application/json">__PAYLOAD__</script>
<script>
{
const P = JSON.parse(document.getElementById('payload').textContent);
const PR = P.params, TFS = ['D', 'W', 'M'], TFN = {D: 'Daily', W: 'Weekly', M: 'Monthly'};
const MS = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const $ = id => document.getElementById(id);

/* ---------- indicators: the one place they are defined ---------- */
function sma(v, n) {
  const o = new Array(v.length).fill(null); let s = 0;
  for (let i = 0; i < v.length; i++) { s += v[i]; if (i >= n) s -= v[i - n]; if (i >= n - 1) o[i] = s / n; }
  return o;
}
function ema(v, n) {
  const o = new Array(v.length).fill(null), k = 2 / (n + 1); let p = null;
  for (let i = 0; i < v.length; i++) { if (v[i] == null) continue; p = p == null ? v[i] : p + k * (v[i] - p); o[i] = p; }
  return o;
}
function indicators(v, kind) {
  const n = PR.mom;
  const raw = v.map((c, i) => i < n ? null : kind === 'rate' ? (c - v[i - n]) * 100 : (c / v[i - n] - 1) * 100);
  const mom = ema(raw, PR.smooth);
  const acc = mom.map((m, i) => (i >= PR.accel && m != null && mom[i - PR.accel] != null) ? m - mom[i - PR.accel] : null);
  const ok = mom.filter(x => x != null), mu = ok.reduce((s, x) => s + x, 0) / (ok.length || 1);
  const sd = Math.sqrt(ok.reduce((s, x) => s + (x - mu) ** 2, 0) / (ok.length || 1));
  return {fast: sma(v, PR.fast), slow: sma(v, PR.slow), mom, acc, sd};
}
function turnAt(ind, j) {
  const a = ind.acc[j], a0 = ind.acc[j - 1], m = ind.mom[j];
  if (a == null || a0 == null || m == null) return null;
  const d = PR.depth * ind.sd;
  if (a0 <= 0 && a > 0 && m < -d) return 'bottoming';
  if (a0 >= 0 && a < 0 && m > d) return 'rolling';
  return null;
}
function signal(v, ind) {
  const i = v.length - 1, c = v[i], f = ind.fast[i], s = ind.slow[i];
  let trend = 'mixed';
  if (f != null && s != null) { if (c > s && f > s) trend = 'up'; else if (c < s && f < s) trend = 'down'; }
  let turn = null;
  for (let j = i; j >= Math.max(1, i - 1) && !turn; j--) turn = turnAt(ind, j);
  return {trend, turn, mom: ind.mom[i], acc: ind.acc[i]};
}

/* ---------- formatting ---------- */
const dd = d => new Date(d * 864e5);
const dLong = (d, tf) => { const x = dd(d); return tf === 'M' ? `${MS[x.getUTCMonth()]} ${x.getUTCFullYear()}` : `${MS[x.getUTCMonth()]} ${x.getUTCDate()}, ${x.getUTCFullYear()}`; };
const dAxis = (d, tf) => { const x = dd(d); return tf === 'M' ? String(x.getUTCFullYear()) : tf === 'W' ? `${MS[x.getUTCMonth()]} '${String(x.getUTCFullYear()).slice(2)}` : `${MS[x.getUTCMonth()]} ${x.getUTCDate()}`; };
function fv(v, kind) {
  if (v == null || !isFinite(v)) return '–';
  if (kind === 'rate') return v.toFixed(2) + '%';
  const a = Math.abs(v);
  return a >= 1000 ? v.toLocaleString('en-US', {maximumFractionDigits: 0}) : a >= 10 ? v.toFixed(2) : v.toFixed(4);
}
function fd(m, kind, dp) {
  if (m == null || !isFinite(m)) return '–';
  const s = m > 0 ? '+' : m < 0 ? '−' : '', a = Math.abs(m);
  return kind === 'rate' ? s + a.toFixed(0) + ' bp' : s + a.toFixed(dp ?? 1) + '%';
}
const axv = (v, kind) => { if (kind === 'rate') return v.toFixed(2); const a = Math.abs(v); return a >= 10000 ? (v / 1000).toFixed(a >= 1e5 ? 0 : 1) + 'k' : a >= 100 ? v.toFixed(0) : a >= 10 ? v.toFixed(1) : v.toFixed(a >= 1 ? 2 : 3); };

/* ---------- model ---------- */
const wd = d => (d + 4) % 7; // 0 = Sunday
function inProgress(tf, last) {
  const g = P.genDay;
  if (tf === 'W') return g - last < 7 && wd(g) >= 1 && wd(g) <= 4;
  if (tf === 'M') {
    const x = dd(g), y = dd(last);
    if (x.getUTCFullYear() !== y.getUTCFullYear() || x.getUTCMonth() !== y.getUTCMonth()) return false;
    let e = Date.UTC(x.getUTCFullYear(), x.getUTCMonth() + 1, 0) / 864e5;
    while (wd(e) === 0 || wd(e) === 6) e--;
    return g < e;
  }
  return false;
}
const markets = P.markets.map((m, k) => {
  m.key = 'm' + k; m.series = {};
  for (const tf of TFS) {
    const t = m.tf[tf]; if (!t) continue;
    const d = [t.t0]; for (const x of t.dt) d.push(d[d.length - 1] + x);
    const v = t.v, ind = indicators(v, m.kind), n = v.length;
    const chg = n > 1 ? (m.kind === 'rate' ? (v[n - 1] - v[n - 2]) * 100 : (v[n - 1] / v[n - 2] - 1) * 100) : null;
    const st0 = Math.max(0, n - PR.bars[tf]), win = v.slice(st0), wlo = Math.min(...win), whi = Math.max(...win);
    m.series[tf] = {d, v, ind, s: signal(v, ind), start: st0, chg, lg: m.kind === 'price' && wlo > 0 && whi / wlo > 3,
      prog: m.tf.D ? inProgress(tf, d[n - 1]) : false, stale: tf === 'D' && P.genDay - d[n - 1] > 6};
  }
  return m;
});
const byKey = Object.fromEntries(markets.map(m => [m.key, m]));
const nCharts = markets.reduce((a, m) => a + Object.keys(m.series).length, 0);

/* ---------- header ---------- */
if (P.demo) $('demo').hidden = false;
$('stamp').textContent = 'updated ' + P.generated;
const turns = [];
for (const m of markets) for (const tf of TFS) { const S = m.series[tf]; if (S && S.s.turn) turns.push({m, tf, S}); }
const rank = {M: 0, W: 1, D: 2};
turns.sort((a, b) => rank[a.tf] - rank[b.tf] || Math.abs(b.S.s.mom) - Math.abs(a.S.s.mom));
const tU = turns.filter(t => t.S.s.turn === 'bottoming'), tD = turns.filter(t => t.S.s.turn === 'rolling');
$('headline').textContent = turns.length
  ? `${tU.length} ${tU.length === 1 ? 'chart' : 'charts'} bottoming, ${tD.length} rolling over`
  : 'No momentum turns on tonight’s charts';
$('sub').textContent = `${nCharts} charts across ${markets.length} markets — daily, weekly and monthly.`;
const wk = turns.filter(t => t.tf !== 'D').length;
$('slab').innerHTML = `<b>${wk}</b><span>weekly or monthly ${wk === 1 ? 'turn' : 'turns'} tonight &mdash; the slower, rarer signals</span>`;

const stocks = markets.filter(m => m.bucket === 'Stocks');
$('breadth').innerHTML = TFS.map(tf => {
  const c = {up: 0, mixed: 0, down: 0}; let n = 0;
  for (const m of stocks) { const S = m.series[tf]; if (S) { c[S.s.trend]++; n++; } }
  const w = k => n ? (c[k] / n * 100).toFixed(2) : 0;
  return `<div class="br"><span class="lab">${TFN[tf]}</span><span class="bar" role="img" aria-label="${c.up} up, ${c.mixed} mixed, ${c.down} down"><i style="width:${w('up')}%;background:var(--up)"></i><i style="width:${w('mixed')}%;background:var(--mx)"></i><i style="width:${w('down')}%;background:var(--dn)"></i></span><span class="n">${c.up} of ${n}</span></div>`;
}).join('');

const tItem = t => `<li><button data-go="c-${t.m.key}-${t.tf}"><span><b>${esc(t.m.name)}</b></span><span class="t2">${TFN[t.tf]} &middot; mom ${fd(t.S.s.mom, t.m.kind)}</span></button></li>`;
$('tup').innerHTML = tU.length ? tU.map(tItem).join('') : '<li class="empty">None tonight</li>';
$('tdn').innerHTML = tD.length ? tD.map(tItem).join('') : '<li class="empty">None tonight</li>';

/* ---------- at-a-glance table ---------- */
let g = '', lastG = '';
for (const m of markets) {
  if (m.group !== lastG) { g += `<tr class="gr"><td colspan="4">${esc(m.bucket)} &middot; ${esc(m.group)}</td></tr>`; lastG = m.group; }
  g += `<tr data-go="${m.key}"><td>${esc(m.name)}</td>` + TFS.map(tf => {
    const S = m.series[tf]; if (!S) return '<td class="c x">–</td>';
    const s = S.s, cls = s.trend === 'up' ? 'u' : s.trend === 'down' ? 'd' : 'x';
    const gl = s.trend === 'up' ? '▲' : s.trend === 'down' ? '▼' : '◆';
    const tn = s.turn === 'bottoming' ? ' ↗' : s.turn === 'rolling' ? ' ↘' : '';
    const lab = (s.trend === 'mixed' ? 'Mixed' : s.trend === 'up' ? 'Uptrend' : 'Downtrend') + (s.turn ? (s.turn === 'bottoming' ? ', bottoming' : ', rolling over') : '');
    return `<td class="c ${cls}" title="${lab}" aria-label="${lab}">${gl}${tn}</td>`;
  }).join('') + '</tr>';
}
$('grid').innerHTML = g;

/* ---------- chart book ---------- */
$('lgfast').textContent = `${PR.fast}-bar average`;
$('lgslow').textContent = `${PR.slow}-bar average`;
$('mdef').innerHTML = `<b>Momentum (first derivative):</b> percent change over ${PR.mom} bars (basis points for yields and spreads), smoothed with a ${PR.smooth}-bar average. <b>Acceleration (second derivative):</b> change in that momentum over ${PR.accel} bars. <b>Bottoming</b> = acceleration turns up through zero while momentum is still clearly negative (more than ${PR.depth} standard deviations below zero); <b>rolling over</b> = the reverse. The second derivative turns before the first, which turns before price trend &mdash; early, and often wrong on its own.`;
function card(m, tf, S) {
  const s = S.s;
  const tr = s.trend === 'up' ? '<span class="chip u">▲ Uptrend</span>' : s.trend === 'down' ? '<span class="chip d">▼ Downtrend</span>' : '<span class="chip x">◆ Mixed</span>';
  const tn = s.turn === 'bottoming' ? '<span class="chip tu">↗ Bottoming</span>' : s.turn === 'rolling' ? '<span class="chip td">↘ Rolling over</span>' : '';
  const last = S.d[S.d.length - 1];
  return `<div class="card" id="c-${m.key}-${tf}" data-tf="${tf}" data-turn="${s.turn ? 1 : 0}">
<div class="ch"><span class="tf">${TFN[tf]}</span><span class="last">${fv(S.v[S.v.length - 1], m.kind)}</span><span class="chg ${S.chg > 0 ? 'pos' : S.chg < 0 ? 'neg' : ''}">${fd(S.chg, m.kind, 2)}</span></div>
<div class="st">${tr}${tn}<span class="chip x">mom ${fd(s.mom, m.kind)}</span></div>
<div class="fig" data-m="${m.key}" data-tf="${tf}"><svg role="img" aria-label="${esc(m.name)} ${TFN[tf]} chart"></svg><div class="tip" hidden></div></div>
<div class="cf${S.stale ? ' stale' : ''}">${S.stale ? 'Stale: last data ' : 'As of '}${dLong(last, tf)}${S.prog ? ' &middot; bar in progress' : ''}${S.lg ? ' &middot; log scale' : ''}</div></div>`;
}
let h = '', bk = null, gp = null;
for (const m of markets) {
  if (m.bucket !== bk) { if (bk) h += '</section></section>'; h += `<section class="bkt"><h2>${esc(m.bucket)}</h2>`; bk = m.bucket; gp = null; }
  if (m.group !== gp) { if (gp) h += '</section>'; const solo = markets.every(x => x.group !== m.group || Object.keys(x.series).length === 1); h += `<section class="grp${solo ? ' solo' : ''}"><h3>${esc(m.group)}</h3>`; gp = m.group; }
  h += `<article class="mk" id="${m.key}"><div class="mh"><h4>${esc(m.name)}</h4><span class="sym">${esc(m.sym)}</span>${m.note ? `<span class="note">${esc(m.note)}</span>` : ''}</div><div class="cards">`
    + TFS.filter(tf => m.series[tf]).map(tf => card(m, tf, m.series[tf])).join('') + '</div></article>';
}
if (bk) h += '</section></section>';
$('book').innerHTML = h;
if (P.failed && P.failed.length) $('fails').innerHTML = `<b>Couldn’t load tonight:</b> ${P.failed.map(f => esc(f.name) + ' (' + esc(f.sym) + ')').join(', ')}.`;

/* ---------- drawing ---------- */
let cid = 0;
function draw(fig) {
  const m = byKey[fig.dataset.m], tf = fig.dataset.tf, S = m.series[tf], svg = fig.firstElementChild;
  const W = fig.clientWidth, H = fig.clientHeight; if (W < 60 || H < 60) return;
  fig._w = W;
  const R = W < 360 ? 40 : 48, L = 2, T = 6, B = 18, iw = W - L - R;
  const a = S.start, v = S.v, I = S.ind, n = v.length - a;
  const X = i => L + (n <= 1 ? iw / 2 : (i - a) / (n - 1) * iw);
  const pH = Math.round((H - T - B) * 0.56), gap = 7, sH = Math.round((H - T - B - pH - 2 * gap) / 2);
  const p0 = T, p1 = T + pH, m0 = p1 + gap, m1 = m0 + sH, q0 = m1 + gap, q1 = q0 + sH;
  let lo = Infinity, hi = -Infinity;
  for (let i = a; i < v.length; i++) for (const arr of [v, I.fast, I.slow]) { const x = arr[i]; if (x != null) { if (x < lo) lo = x; if (x > hi) hi = x; } }
  const lg = S.lg && lo > 0, f = lg ? Math.log : (x => x);
  let flo = f(lo), fhi = f(hi); const pad = (fhi - flo) * 0.06 || Math.abs(fhi) * 0.01 || 1; flo -= pad; fhi += pad;
  const Y = x => p1 - (f(x) - flo) / (fhi - flo) * pH;
  const inv = y => { const t = flo + (p1 - y) / pH * (fhi - flo); return lg ? Math.exp(t) : t; };
  const path = (arr, YY) => { let s = '', pen = false; for (let i = a; i < arr.length; i++) { const x = arr[i]; if (x == null) { pen = false; continue; } s += (pen ? 'L' : 'M') + X(i).toFixed(1) + ' ' + YY(x).toFixed(1); pen = true; } return s; };
  const id = 'k' + (++cid);
  let o = '';
  for (let k = 0; k < 4; k++) {
    const y = p0 + 8 + k * (pH - 16) / 3;
    o += `<line class="gl" x1="${L}" x2="${L + iw}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}"/><text x="${W - 2}" y="${(y + 4).toFixed(1)}" text-anchor="end">${axv(inv(y), m.kind)}</text>`;
  }
  function sub(arr, y0, y1, name) {
    let mx = 0; for (let i = a; i < arr.length; i++) { const x = arr[i]; if (x != null && Math.abs(x) > mx) mx = Math.abs(x); }
    mx = mx || 1; const z = (y0 + y1) / 2, sc = (y1 - y0) / 2 / mx, YY = x => z - x * sc;
    let ar = '', pen = false, lx = 0;
    for (let i = a; i < arr.length; i++) {
      const x = arr[i];
      if (x == null) { if (pen) { ar += `L${lx} ${z}Z`; pen = false; } continue; }
      const px = X(i).toFixed(1), py = YY(x).toFixed(1);
      ar += pen ? `L${px} ${py}` : `M${px} ${z}L${px} ${py}`; pen = true; lx = px;
    }
    if (pen) ar += `L${lx} ${z}Z`;
    const c = id + name;
    let mk = '';
    if (name === 'q') for (let i = Math.max(a, 1); i < v.length; i++) {
      const t = turnAt(I, i); if (!t) continue;
      const x = X(i).toFixed(1);
      mk += t === 'bottoming' ? `<path class="mu" d="M${x} ${(z + 2).toFixed(1)}l3.5 6h-7z"/>` : `<path class="md" d="M${x} ${(z - 2).toFixed(1)}l3.5 -6h-7z"/>`;
    }
    return `<clipPath id="${c}a"><rect x="0" y="${y0 - 1}" width="${W}" height="${(z - y0 + 1).toFixed(1)}"/></clipPath><clipPath id="${c}b"><rect x="0" y="${z}" width="${W}" height="${(y1 - z + 1).toFixed(1)}"/></clipPath>`
      + `<path class="ap" clip-path="url(#${c}a)" d="${ar}"/><path class="an" clip-path="url(#${c}b)" d="${ar}"/>`
      + `<line class="zero" x1="${L}" x2="${L + iw}" y1="${z}" y2="${z}"/><path class="al" d="${path(arr, YY)}"/>`
      + `<text x="${W - 2}" y="${(z + 4).toFixed(1)}" text-anchor="end">${name === 'm' ? 'Mom' : 'Accel'}</text>` + mk;
  }
  o += sub(I.mom, m0, m1, 'm') + sub(I.acc, q0, q1, 'q');
  o += `<path class="sl" d="${path(I.slow, Y)}"/><path class="fa" d="${path(I.fast, Y)}"/><path class="px" d="${path(v, Y)}"/>`;
  const nl = W < 360 ? 3 : 4;
  for (let k = 0; k < nl; k++) {
    const i = a + Math.round(k * (n - 1) / (nl - 1)), anc = k === 0 ? 'start' : k === nl - 1 ? 'end' : 'middle';
    o += `<text x="${X(i).toFixed(1)}" y="${H - 3}" text-anchor="${anc}">${dAxis(S.d[i], tf)}</text>`;
  }
  o += `<line class="xh" x1="0" x2="0" y1="${p0}" y2="${q1}" visibility="hidden"/>`;
  svg.innerHTML = o;
  fig._g = {X, a, n, L, iw, W};
  if (!fig._b) { fig._b = 1; bindTip(fig); }
}
function bindTip(fig) {
  const tip = fig.querySelector('.tip');
  const show = e => {
    const G = fig._g; if (!G) return;
    const m = byKey[fig.dataset.m], S = m.series[fig.dataset.tf], r = fig.getBoundingClientRect();
    const x = e.clientX - r.left;
    const i = Math.min(S.v.length - 1, Math.max(G.a, G.a + Math.round((x - G.L) / G.iw * (G.n - 1))));
    const xh = fig.querySelector('.xh'), px = G.X(i);
    xh.setAttribute('x1', px); xh.setAttribute('x2', px); xh.setAttribute('visibility', 'visible');
    const I = S.ind, k = m.kind;
    tip.innerHTML = `<b>${dLong(S.d[i], fig.dataset.tf)}</b><span>Close <i>${fv(S.v[i], k)}</i></span><span>${PR.fast}-bar <i>${fv(I.fast[i], k)}</i></span><span>${PR.slow}-bar <i>${fv(I.slow[i], k)}</i></span><span>Mom <i>${fd(I.mom[i], k)}</i></span><span>Accel <i>${fd(I.acc[i], k)}</i></span>`;
    tip.hidden = false;
    const tw = tip.offsetWidth;
    tip.style.left = (px > G.W / 2 ? Math.max(0, px - tw - 10) : Math.min(G.W - tw, px + 10)) + 'px';
  };
  const hide = () => { tip.hidden = true; const xh = fig.querySelector('.xh'); if (xh) xh.setAttribute('visibility', 'hidden'); };
  fig.addEventListener('pointermove', show);
  fig.addEventListener('pointerdown', show);
  fig.addEventListener('pointerleave', hide);
  fig.addEventListener('pointercancel', hide);
}
const figs = [...document.querySelectorAll('.fig')];
const io = new IntersectionObserver(es => { for (const e of es) { e.target._vis = e.isIntersecting; if (e.isIntersecting && e.target._w !== e.target.clientWidth) draw(e.target); } }, {rootMargin: '600px 0px'});
const ro = new ResizeObserver(es => { for (const e of es) if (e.target._vis && e.target._w !== e.target.clientWidth) draw(e.target); });
for (const f of figs) { io.observe(f); ro.observe(f); }

/* ---------- filters ---------- */
const st = {b: 'All', tf: 'All', turns: false, q: ''};
try { Object.assign(st, JSON.parse(localStorage.getItem('chartbook-filters') || '{}'), {q: ''}); } catch (e) {}
const buckets = ['All', ...new Set(markets.map(m => m.bucket))];
const chipRow = (el, opts, key, lab) => {
  el.innerHTML = opts.map(o => `<button class="chipb" data-v="${esc(o)}" aria-pressed="${st[key] === o}">${esc(lab ? lab(o) : o)}</button>`).join('');
  el.addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; st[key] = b.dataset.v; apply(); });
};
chipRow($('fb'), buckets, 'b');
chipRow($('ft'), ['All', ...TFS], 'tf', o => o === 'All' ? 'All timeframes' : TFN[o]);
$('fturn').addEventListener('click', () => { st.turns = !st.turns; apply(); });
$('q').addEventListener('input', e => { st.q = e.target.value; apply(); });
function apply() {
  for (const b of document.querySelectorAll('#fb button')) b.setAttribute('aria-pressed', b.dataset.v === st.b);
  for (const b of document.querySelectorAll('#ft button')) b.setAttribute('aria-pressed', b.dataset.v === st.tf);
  $('fturn').setAttribute('aria-pressed', st.turns);
  const q = st.q.trim().toLowerCase(); let shown = 0;
  for (const m of markets) {
    const el = $(m.key);
    const ok = (st.b === 'All' || m.bucket === st.b) && (!q || (m.name + ' ' + m.sym + ' ' + m.group).toLowerCase().includes(q));
    let any = false;
    for (const c of el.querySelectorAll('.card')) {
      const on = ok && (st.tf === 'All' || c.dataset.tf === st.tf) && (!st.turns || c.dataset.turn === '1');
      c.hidden = !on; if (on) { any = true; shown++; }
    }
    el.hidden = !any;
  }
  for (const s of document.querySelectorAll('.grp')) s.hidden = !s.querySelector('.mk:not([hidden])');
  for (const s of document.querySelectorAll('.bkt')) s.hidden = !s.querySelector('.grp:not([hidden])');
  $('book').classList.toggle('one', st.tf !== 'All' || st.turns);
  $('count').textContent = `${shown} of ${nCharts} charts`;
  $('none').hidden = shown > 0;
  try { localStorage.setItem('chartbook-filters', JSON.stringify({b: st.b, tf: st.tf, turns: st.turns})); } catch (e) {}
}
apply();

function go(id) {
  st.b = 'All'; st.tf = 'All'; st.turns = false; st.q = ''; $('q').value = ''; apply();
  const el = $(id); if (!el) return;
  el.scrollIntoView({behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start'});
  const c = el.classList.contains('card') ? el : el.querySelector('.card');
  if (c) { c.classList.add('flash'); setTimeout(() => c.classList.remove('flash'), 1800); }
}
document.addEventListener('click', e => { const t = e.target.closest('[data-go]'); if (t) go(t.dataset.go); });
}
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
