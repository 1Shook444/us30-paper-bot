"""US30 "one candle 8EMA break + retest" — rules engine.

`run(px, daily)` takes 5-minute bars and daily bars and returns the trade list.
No file access, no network, no charts: the same code is used by the backtest,
the live dashboard and the cloud job.

px    : 5-minute bars, index = timezone-aware America/New_York, columns
        open/high/low/close/volume.
daily : daily bars, index = plain dates (no timezone), same columns.

Rules
  1. 5-minute chart, 8 EMA.
  2. Trade only with the daily trend (yesterday's close vs daily 20 EMA).
  3. Signal: ONE 5-minute candle crosses the 8 EMA and closes through it with a
     big body (>= 0.55 x ATR14 and >= 1.8 x the average body of the 3 before).
  4. Signal candle must start in minute 0-25 of the hour.
  5. Wait up to 8 candles for a pullback to the 8 EMA, enter at the EMA level.
  6. Stop 25 points. Targets 50/75/100, three equal parts.
  7. TP1 -> stop to break-even. TP2 -> stop to TP1.
  8. Flat by 15:55 New York.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

DEFAULTS = dict(
    equity=100_000.0,
    risk_pct=0.015,
    sl_pts=25.0,
    tps=(50.0, 75.0, 100.0),
    spread_pts=2.0,
    ema_len=8,
    daily_ema=20,
    max_wait=8,
    min_body_atr=0.55,
    vs_prev=1.8,
    first_half_of_hour=True,
    touch_tol=2.0,
    be_after_tp1=True,
    sl_to_tp1_after_tp2=True,
    session_end="15:55",
)


def run(px: pd.DataFrame, daily: pd.DataFrame, **kw) -> pd.DataFrame:
    p = {**DEFAULTS, **kw}
    x = px.copy()
    if x.empty:
        return pd.DataFrame()

    x["ema"] = x["close"].ewm(span=p["ema_len"], adjust=False).mean()
    x["ema_prev"] = x["ema"].shift(1)
    x["atr"] = (x["high"] - x["low"]).rolling(14).mean()
    x["body"] = (x["close"] - x["open"]).abs()
    x["prev3"] = x["body"].shift(1).rolling(3).mean()
    x["date"] = x.index.date

    d_ema = daily["close"].ewm(span=p["daily_ema"], adjust=False).mean()
    trend = pd.Series(np.where(daily["close"] > d_ema, 1, -1),
                      index=daily.index).shift(1)  # yesterday only, no look-ahead
    trend = trend.reindex(pd.DatetimeIndex(sorted(set(x["date"]))), method="ffill")
    x["trend"] = x["date"].map(dict(zip(trend.index, trend.values)))

    up, dn = x["close"] > x["ema"], x["close"] < x["ema"]
    cross_up = up & (x["close"].shift(1) <= x["ema"].shift(1))
    cross_dn = dn & (x["close"].shift(1) >= x["ema"].shift(1))
    momentum = (x["body"] >= p["min_body_atr"] * x["atr"]) & (x["body"] >= p["vs_prev"] * x["prev3"])
    hour_ok = x.index.minute <= 25 if p["first_half_of_hour"] else True

    signals = x[((cross_up & (x["trend"] > 0)) | (cross_dn & (x["trend"] < 0))) & momentum & hour_ok]

    equity, trades, busy = p["equity"], [], None
    end_time = pd.Timestamp(p["session_end"]).time()

    for ts, s in signals.iterrows():
        if busy is not None and ts <= busy:
            continue
        side = 1 if up.loc[ts] else -1

        entry = entry_ts = None
        for t2, b in x.loc[x.index > ts].head(p["max_wait"]).iterrows():
            level = b["ema_prev"]              # MA level known before this bar
            if (b["close"] < level) if side == 1 else (b["close"] > level):
                break                          # trend lost before entry
            touched = (b["low"] <= level + p["touch_tol"]) if side == 1 else (
                b["high"] >= level - p["touch_tol"])
            if touched:
                entry_ts, entry = t2, level
                break
        if entry is None:
            continue

        entry += side * p["spread_pts"]
        sl = entry - side * p["sl_pts"]
        tps = [entry + side * t for t in p["tps"]]
        units = equity * p["risk_pct"] / (p["sl_pts"] + p["spread_pts"])
        part = units / len(tps)
        filled = [False] * len(tps)
        remaining, realized, reason, exit_ts, last = units, 0.0, None, None, None

        for t3, b in x.loc[x.index >= entry_ts].iterrows():
            if ((b["low"] <= sl) if side == 1 else (b["high"] >= sl)):  # stop first
                realized += side * (sl - entry) * remaining
                exit_ts, reason, remaining = t3, "stop", 0.0
                break
            for i, tpv in enumerate(tps):
                if filled[i]:
                    continue
                if ((b["high"] >= tpv) if side == 1 else (b["low"] <= tpv)):
                    filled[i] = True
                    realized += side * (tpv - entry) * part
                    remaining -= part
                    if i == 0 and p["be_after_tp1"]:
                        sl = entry
                    elif i == 1 and p["sl_to_tp1_after_tp2"]:
                        sl = tps[0]
            if remaining <= 1e-9:
                exit_ts, reason = t3, "all targets"
                break
            if t3.time() >= end_time:
                realized += side * (b["close"] - entry) * remaining
                exit_ts, reason, remaining = t3, "session close", 0.0
                break
            last = t3
        if reason is None:
            exit_ts, reason = last or entry_ts, "still open"

        equity += realized
        busy = exit_ts
        trades.append(dict(
            side="buy" if side == 1 else "sell",
            zone="demand" if side == 1 else "supply",
            signal_time=ts, entry_time=entry_ts, exit_time=exit_ts,
            entry=entry, pnl=realized, equity=equity,
            reason=reason, tps_hit=sum(filled),
        ))

    return pd.DataFrame(trades)


def stats(trades: pd.DataFrame, start_equity: float = DEFAULTS["equity"]) -> dict:
    if trades.empty:
        return dict(trades=0, net=0.0, ret=0.0, final=start_equity, win=0.0,
                    avg_r=0.0, dd=0.0, full_wins=0, full_loss=0)
    r = trades["pnl"] / (start_equity * DEFAULTS["risk_pct"])
    peak = trades["equity"].cummax()
    return dict(
        trades=len(trades), net=float(trades["pnl"].sum()),
        ret=float(trades["pnl"].sum() / start_equity),
        final=float(trades["equity"].iloc[-1]) if not trades.empty else start_equity,
        win=float((trades["pnl"] > 0).mean()), avg_r=float(r.mean()),
        dd=float(((trades["equity"] - peak) / peak).min()),
        full_wins=int((trades["tps_hit"] == 3).sum()),
        full_loss=int((trades["tps_hit"] == 0).sum()),
    )
