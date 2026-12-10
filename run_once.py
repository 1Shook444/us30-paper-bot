"""One run of the US30 paper bot. Meant to be started by a scheduler.

Downloads the newest Dow 5-minute and daily bars, runs the strategy on the full
history, then writes:
    docs/state.json    machine-readable result
    docs/trades.csv    every trade
    docs/index.html    the dashboard page (self-contained, no scripts)

Because the engine replays the whole history each time, a run every 5 minutes
gives the same trades as a program that never stops.

Usage:  python run_once.py
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone

import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from strategy import DEFAULTS, run, stats  # noqa: E402

TICKER = "^DJI"
HERE = os.path.dirname(os.path.abspath(__file__))
DOCS = os.path.join(HERE, "docs")
START_EQUITY = DEFAULTS["equity"]


# ---------------------------------------------------------------- download
def download(interval: str, period: str, attempts: int = 4) -> pd.DataFrame:
    last = None
    for i in range(attempts):
        try:
            df = yf.download(TICKER, interval=interval, period=period,
                             auto_adjust=False, progress=False, threads=False)
            if df is None or df.empty:
                raise RuntimeError("empty download")
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = [c[0] for c in df.columns]
            df = df.rename(columns=str.lower)[
                ["open", "high", "low", "close", "volume"]].dropna()
            if interval == "1d":
                df.index = pd.to_datetime(df.index).tz_localize(None).normalize()
            else:
                df.index = pd.to_datetime(df.index, utc=True).tz_convert("America/New_York")
                cutoff = pd.Timestamp.now(tz="America/New_York") - pd.Timedelta(minutes=5)
                df = df[df.index <= cutoff]          # closed bars only
            return df.sort_index()
        except Exception as exc:
            last = exc
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"download failed ({interval}): {last}")


def market_open() -> bool:
    now = pd.Timestamp.now(tz="America/New_York")
    return now.weekday() <= 4 and pd.Timestamp("09:30").time() <= now.time() <= pd.Timestamp("16:00").time()


# --------------------------------------------------------------- the page
PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="{refresh}">
<title>US30 paper bot</title>
<style>
:root{{color-scheme:dark}}
*{{box-sizing:border-box}}
body{{background:#0e1117;color:#e6edf3;margin:0;padding:20px;
font:15px/1.55 -apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif}}
.wrap{{max-width:760px;margin:0 auto}}
h1{{font-size:20px;margin:0 0 4px}}
.sub{{color:#8b949e;font-size:13px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin:18px 0}}
.card{{background:#161b22;border:1px solid #21262d;border-radius:10px;padding:11px 13px}}
.k{{color:#8b949e;font-size:11px;text-transform:uppercase;letter-spacing:.04em}}
.v{{font-size:21px;font-weight:600;margin-top:3px}}
.g{{color:#3fb950}}.r{{color:#f85149}}.y{{color:#d29922}}
.note{{background:#161b22;border:1px solid #21262d;border-radius:10px;padding:11px 13px;
font-size:13px;color:#c9d1d9;margin-bottom:16px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{padding:7px 6px;text-align:left;border-bottom:1px solid #21262d;white-space:nowrap}}
th{{color:#8b949e;font-weight:500;font-size:11px;text-transform:uppercase}}
.tag{{padding:1px 7px;border-radius:99px;font-size:11px;border:1px solid #30363d}}
.buy{{color:#3fb950;border-color:#238636}}.sell{{color:#f85149;border-color:#8b2c2c}}
.foot{{color:#6e7681;font-size:12px;margin:20px 0 8px}}
</style></head><body><div class="wrap">
<h1>US30 paper bot &middot; 8 EMA break + retest</h1>
<div class="sub">{status}</div>
<div class="note">{note}</div>
<div class="grid">
<div class="card"><div class="k">Equity</div><div class="v">${equity}</div></div>
<div class="card"><div class="k">Net</div><div class="v {cls}">{net}</div></div>
<div class="card"><div class="k">Win rate</div><div class="v">{win}</div></div>
<div class="card"><div class="k">Avg R</div><div class="v">{avg_r}</div></div>
<div class="card"><div class="k">Max DD</div><div class="v y">{dd}</div></div>
<div class="card"><div class="k">Trades</div><div class="v">{n}</div></div>
<div class="card"><div class="k">Price</div><div class="v">{price}</div></div>
<div class="card"><div class="k">8 EMA</div><div class="v">{ema8}</div></div>
</div>
{chart}
<table><thead><tr><th>Side</th><th>Zone</th><th>Entry</th><th>Exit</th><th>P/L</th><th>TP</th><th>Why closed</th></tr></thead>
<tbody>{rows}</tbody></table>
<div class="foot">Paper trading only. No real orders. Prices: Yahoo Finance,
about 1 to 2 minutes behind. Account ${start:,.0f}, risk 1.5% per trade.
Stops 25 points, targets 50 / 75 / 100.<br>
Last check: {updated}{next_run}</div>
</div></body></html>"""


def sparkline(points: list[float]) -> str:
    if len(points) < 2:
        return ""
    w, h, pad = 700, 120, 6
    lo, hi = min(points), max(points)
    span = (hi - lo) or 1
    step = (w - 2 * pad) / (len(points) - 1)
    coords = " ".join(
        f"{pad + i * step:.1f},{h - pad - (v - lo) / span * (h - 2 * pad):.1f}"
        for i, v in enumerate(points))
    colour = "#3fb950" if points[-1] >= points[0] else "#f85149"
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" '
            f'style="margin:6px 0 14px" aria-label="equity curve">'
            f'<polyline points="{coords}" fill="none" stroke="{colour}" stroke-width="2"/>'
            f'</svg>')


def build_page(state: dict) -> str:
    rows = ""
    for t in state["trades"]:
        cls = "buy" if t["side"] == "buy" else "sell"
        pcls = "g" if t["pnl"] > 0 else ("r" if t["pnl"] < 0 else "")
        rows += (f"<tr><td><span class='tag {cls}'>{t['side'].upper()}</span></td>"
                 f"<td>{t['zone']}</td><td>{t['entry']}<br><span class='sub'>"
                 f"{t['entry_time'][5:]}</span></td><td>{t['exit_time'][5:]}</td>"
                 f"<td class='{pcls}'>{t['pnl']:+,.0f}</td><td>{t['tps_hit']}/3</td>"
                 f"<td>{t['reason']}</td></tr>")
    trend = "up (buy only)" if state["daily_trend"] > 0 else "down (sell only)"
    status = (f"Last bar {state['bar_time']} New York &middot; "
              f"{'market open' if state['market_open'] else 'market closed'} "
              f"&middot; daily trend {trend}")
    if state["live_trades"]:
        note = (f"Live paper trades since {state['bot_start'][:16]} UTC: "
                f"<b>{state['live_trades']}</b> &middot; P/L "
                f"<b>${state['live_net']:,.0f}</b>. "
                f"The table also shows older trades from the same engine.")
    else:
        note = (f"No live paper trade yet since {state['bot_start'][:16]} UTC. "
                f"The trades below are the same engine on the last "
                f"60 days of real prices.")
    return PAGE.format(
        refresh=60,
        status=status, note=note,
        equity=f"{state['equity']:,.0f}",
        net=f"${state['net']:+,.0f} ({state['ret']:+.1%})",
        cls="g" if state["net"] > 0 else "r",
        win=f"{state['wins']:.0%}", avg_r=f"{state['avg_r']:.2f}R",
        dd=f"{state['dd']:.1%}", n=state["total_trades"],
        price=f"{state['price']:,}", ema8=f"{state['ema8']:,}",
        chart=sparkline(state["equity_series"]),
        rows=rows or "<tr><td colspan=7 class='sub'>No trades yet.</td></tr>",
        start=START_EQUITY, updated=state["updated"],
        next_run=". Checks run about every 5 minutes on trading days.",
    )


# -------------------------------------------------------------------- main
def main() -> int:
    os.makedirs(DOCS, exist_ok=True)
    state_path = os.path.join(DOCS, "state.json")

    old = {}
    if os.path.exists(state_path):
        try:
            with open(state_path) as f:
                old = json.load(f)
        except Exception:
            old = {}

    try:
        m5 = download("5m", "60d")
        daily = download("1d", "2y")
    except Exception as exc:
        print(f"ERROR {exc}")
        return 1

    if len(m5) < 200 or daily.empty:
        print(f"ERROR not enough data ({len(m5)} bars)")
        return 1

    closed = m5.iloc[:-1] if len(m5) > 1 else m5   # last bar may still form
    trades = run(closed, daily)
    if trades.empty:
        print("ERROR engine returned no trades")
        return 1
    st = stats(trades, START_EQUITY)

    bot_start = old.get("bot_start") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    live = trades[trades["entry_time"].apply(
        lambda t: t.tz_convert("UTC").strftime("%Y-%m-%d %H:%M:%S") >= bot_start)]

    eq = [round(float(v), 2) for v in trades["equity"].tolist()]
    if len(eq) > 240:                       # keep the page small
        idx = [round(i * (len(eq) - 1) / 239) for i in range(240)]
        eq = [eq[i] for i in idx]

    def f(t):
        return t.strftime("%Y-%m-%d %H:%M")

    state = dict(
        updated=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        bot_start=bot_start,
        ticker=TICKER,
        market_open=market_open(),
        bar_time=closed.index[-1].strftime("%Y-%m-%d %H:%M"),
        price=round(float(m5["close"].iloc[-1]), 1),
        ema8=round(float(closed["close"].ewm(span=8, adjust=False).mean().iloc[-1]), 1),
        daily_trend=1 if daily["close"].iloc[-1] > daily["close"].ewm(span=20, adjust=False).mean().iloc[-1] else -1,
        equity=round(st["final"], 2),
        net=round(st["net"], 2), ret=round(st["ret"], 4),
        wins=round(st["win"], 4), avg_r=round(st["avg_r"], 3),
        dd=round(st["dd"], 4), total_trades=st["trades"],
        full_wins=st["full_wins"], full_loss=st["full_loss"],
        live_trades=int(len(live)), live_net=round(float(live["pnl"].sum()), 2),
        equity_series=eq,
        trades=[dict(side=r.side, zone=r.zone,
                     signal_time=f(r.signal_time), entry_time=f(r.entry_time),
                     exit_time=f(r.exit_time), entry=round(r.entry, 1),
                     pnl=round(r.pnl, 1), tps_hit=int(r.tps_hit), reason=r.reason)
                for r in trades.tail(30).itertuples()][::-1],
    )

    with open(state_path, "w") as fh:
        json.dump(state, fh, indent=1)
    with open(os.path.join(DOCS, "index.html"), "w") as fh:
        fh.write(build_page(state))
    trades.assign(
        signal_time=trades["signal_time"].astype(str),
        entry_time=trades["entry_time"].astype(str),
        exit_time=trades["exit_time"].astype(str),
    ).to_csv(os.path.join(DOCS, "trades.csv"), index=False)

    print(f"bars {len(closed)}  last {state['bar_time']}  price {state['price']}")
    print(f"trades {st['trades']}  net ${st['net']:,.0f} ({st['ret']:+.1%})  "
          f"win {st['win']:.1%}  avgR {st['avg_r']:.2f}  dd {st['dd']:.1%}")
    print(f"live since {bot_start}: {len(live)} trades, ${live['pnl'].sum():,.0f}")
    print("wrote docs/index.html, docs/state.json, docs/trades.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
