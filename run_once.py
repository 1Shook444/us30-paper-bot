"""One run of the US30 paper bot. Meant to be started by a scheduler.

Downloads the newest Dow 5-minute and daily bars, runs the strategy on the full
history, then writes:
    docs/state.json    machine-readable result
    docs/trades.csv    every trade
    docs/index.html    the dashboard page (self-contained, no outside files)
    docs/bars/         saved 5-minute bars (one file per month)

Because the engine replays the whole history each time, a run every 5 minutes
gives the same trades as a program that never stops.

Usage:  python run_once.py
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from datetime import date, datetime, timezone

import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from strategy import DEFAULTS, run, stats  # noqa: E402

TICKER = "^DJI"
# The day the timer key stops working. Set this by hand when you make a new key.
KEY_EXPIRES = "2027-03-10"

# Yahoo keeps only 60 days of 5-minute bars, so the oldest trades fall out of
# the window as days pass. A closed trade must never change, so old trades are
# kept in docs/trades.csv and the account carries on from their last value.
# This one trade is older than the window now, so it is kept here.
HISTORY_SEED = [
    dict(side="sell", zone="supply",
         signal_time="2026-09-16 12:10:00-04:00",
         entry_time="2026-09-16 12:15:00-04:00",
         exit_time="2026-09-16 13:10:00-04:00",
         entry=52103.676200626454, pnl=3240.740740740741,
         equity=103240.74074074074, reason="stop", tps_hit=2),
]
TRADE_COLS = ["side", "zone", "signal_time", "entry_time", "exit_time",
              "entry", "pnl", "equity", "reason", "tps_hit"]
HERE = os.path.dirname(os.path.abspath(__file__))
DOCS = os.path.join(HERE, "docs")
BARS = os.path.join(DOCS, "bars")
START_EQUITY = DEFAULTS["equity"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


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


def keep_old_trades(window_start: pd.Timestamp) -> pd.DataFrame:
    """Closed trades from earlier runs that are older than the 60-day window."""
    rows = pd.DataFrame()
    path = os.path.join(DOCS, "trades.csv")
    if os.path.exists(path):
        try:
            rows = pd.read_csv(path)
        except Exception:
            rows = pd.DataFrame()
    if len(rows):
        t = pd.to_datetime(rows["entry_time"], utc=True, format="mixed")
        rows = rows[t < window_start.tz_convert("UTC")].copy()
        for col in ("signal_time", "entry_time", "exit_time"):
            rows[col] = pd.to_datetime(rows[col], utc=True, format="mixed") \
                .dt.tz_convert("America/New_York")
    if HISTORY_SEED:
        seed = pd.DataFrame(HISTORY_SEED)
        for col in ("signal_time", "entry_time", "exit_time"):
            seed[col] = pd.to_datetime(seed[col], utc=True, format="mixed") \
                .dt.tz_convert("America/New_York")
        rows = pd.concat([seed, rows], ignore_index=True) if len(rows) else seed
    if not len(rows):
        return pd.DataFrame()
    return (rows.drop_duplicates(subset=["entry_time"])
            .sort_values("entry_time").reset_index(drop=True))


def save_bars(closed: pd.DataFrame) -> int:
    """Save closed 5-minute bars to docs/bars/us30_5m_YYYY-MM.csv (one file per month)."""
    if closed.empty:
        return 0
    os.makedirs(BARS, exist_ok=True)
    cols = ["time", "open", "high", "low", "close", "volume"]
    bars = closed[["open", "high", "low", "close", "volume"]].copy()
    et = bars.index.tz_convert("America/New_York")
    bars["time"] = et.strftime("%Y-%m-%d %H:%M:%S%z")
    bars["month"] = et.strftime("%Y-%m")
    added = 0
    for month, chunk in bars.groupby("month", sort=True):
        path = os.path.join(BARS, f"us30_5m_{month}.csv")
        chunk = chunk[cols]
        old = pd.DataFrame(columns=cols)
        if os.path.exists(path):
            try:
                old = pd.read_csv(path).reindex(columns=cols)
            except Exception:
                old = pd.DataFrame(columns=cols)
        have = set(old["time"].astype(str))
        fresh = chunk[~chunk["time"].astype(str).isin(have)]
        added += len(fresh)
        if len(fresh) == 0 and os.path.exists(path):
            continue
        merged = pd.concat([old, fresh], ignore_index=True)
        merged = merged.drop_duplicates(subset=["time"], keep="last")
        merged = merged.sort_values("time").reset_index(drop=True)
        text = merged.to_csv(index=False, float_format="%.4f", lineterminator="\n")
        with open(path, "w") as fh:
            fh.write(text)
    return added


def market_open() -> bool:
    now = pd.Timestamp.now(tz="America/New_York")
    return now.weekday() <= 4 and pd.Timestamp("09:30").time() <= now.time() <= pd.Timestamp("16:00").time()


# --------------------------------------------------------------- the page
CSS = """
*{box-sizing:border-box}
html,body{margin:0}
body{background:#04060c;color:#dbe7f3;min-height:100vh;overflow-x:hidden;
font:15px/1.55 ui-sans-serif,-apple-system,"Segoe UI",Roboto,sans-serif}
body:before{content:"";position:fixed;inset:0;pointer-events:none;z-index:0;
background-image:linear-gradient(rgba(0,255,198,.05) 1px,transparent 1px),
linear-gradient(90deg,rgba(0,255,198,.05) 1px,transparent 1px);
background-size:46px 46px;-webkit-mask-image:radial-gradient(circle at 50% 0%,#000 0%,transparent 72%);
mask-image:radial-gradient(circle at 50% 0%,#000 0%,transparent 72%)}
.glow{position:fixed;border-radius:50%;filter:blur(90px);z-index:0;pointer-events:none}
.g1{width:540px;height:540px;top:-280px;left:-140px;background:rgba(0,255,198,.16)}
.g2{width:470px;height:470px;top:-210px;right:-150px;background:rgba(255,46,136,.13)}
.sky{position:fixed;inset:0;z-index:0;pointer-events:none;overflow:hidden}
.sky i{position:absolute;inset:-60%;opacity:.75;
background-image:radial-gradient(1.5px 1.5px at 24px 30px,#cffcff 50%,transparent 51%),
radial-gradient(1.1px 1.1px at 132px 88px,#ffffff 50%,transparent 51%),
radial-gradient(1.7px 1.7px at 208px 164px,#a5ebff 50%,transparent 51%),
radial-gradient(1.1px 1.1px at 76px 210px,#c6f5ff 50%,transparent 51%),
radial-gradient(1.3px 1.3px at 280px 52px,#ffffff 50%,transparent 51%),
radial-gradient(1px 1px at 160px 236px,#9fe8ff 50%,transparent 51%);
background-size:260px 240px,180px 200px,320px 280px,220px 260px,300px 220px,200px 300px;
animation:drift 120s linear infinite}
.sky i.b{opacity:.5;transform:scale(1.7);animation:drift 210s linear infinite reverse}
.sky i.c{opacity:.9;
background-image:radial-gradient(2.4px 2.4px at 40px 60px,#ffffff 45%,transparent 52%),
radial-gradient(2px 2px at 300px 130px,#c9fbff 45%,transparent 52%),
radial-gradient(2.2px 2.2px at 150px 300px,#e8feff 45%,transparent 52%);
background-size:420px 360px,380px 420px,500px 460px;
animation:drift 180s linear infinite,twinkle 5.5s ease-in-out infinite alternate}
.uap{position:absolute;top:2%;left:-16%;width:38px;height:14px;border-radius:50%;opacity:0;
background:linear-gradient(180deg,#e8feff,#57d8ff 55%,#1a6ea8);
box-shadow:0 0 18px rgba(90,225,255,.85),0 0 60px rgba(90,225,255,.3);
animation:swoop 165s linear infinite,blink 1.6s ease-in-out infinite alternate}
.uap:before{content:"";position:absolute;left:50%;top:-7px;width:16px;height:11px;
transform:translateX(-50%);border-radius:50% 50% 44% 44%;
background:radial-gradient(circle at 50% 28%,#f2ffff,#84e9ff 58%,#2596c9)}
.uap:after{content:"";position:absolute;left:50%;top:70%;width:100px;height:64px;
transform:translateX(-50%);pointer-events:none;
background:radial-gradient(ellipse at 50% 0%,rgba(130,240,255,.18),transparent 72%)}
.meteor{position:absolute;width:140px;height:2px;border-radius:2px;opacity:0;
background:linear-gradient(90deg,transparent,rgba(150,240,255,.25) 55%,#e8ffff);
animation:shoot 17s linear infinite}
.meteor:after{content:"";position:absolute;right:-2px;top:-1.5px;width:5px;height:5px;
border-radius:50%;background:#f4ffff;box-shadow:0 0 10px 3px rgba(150,240,255,.9)}
.m1{top:15%;left:78%}
.m2{top:43%;left:92%;animation-delay:9s;animation-duration:23s}
.m3{top:7%;left:44%;animation-delay:4s;animation-duration:19s}
.m4{top:64%;left:86%;animation-delay:14s;animation-duration:27s}
.m5{top:29%;left:62%;animation-delay:21s;animation-duration:31s}
.m6{top:80%;left:70%;animation-delay:2s;animation-duration:37s}
.galaxy{position:absolute;left:-25%;top:16%;width:150%;height:220px;transform:rotate(-18deg);
filter:blur(42px);pointer-events:none;opacity:.65;
background:linear-gradient(180deg,transparent,rgba(120,170,255,.07) 32%,
rgba(196,155,255,.12) 50%,rgba(120,170,255,.07) 68%,transparent)}
.neb{position:absolute;border-radius:50%;filter:blur(110px);pointer-events:none}
.n1{width:620px;height:420px;top:-140px;left:-180px;background:rgba(60,40,150,.26)}
.n2{width:520px;height:380px;top:4%;right:-170px;background:rgba(0,115,165,.2)}
.n3{width:720px;height:460px;bottom:-240px;left:18%;background:rgba(145,40,155,.16)}
.planet{position:absolute;top:-72px;right:-104px;width:236px;height:236px;border-radius:50%;
opacity:.82;pointer-events:none;animation:float 30s ease-in-out infinite alternate;
background:radial-gradient(circle at 30% 26%,#a5edff,#3c95cc 38%,#175a84 62%,#0a2c44 82%,#04141f 94%);
box-shadow:inset -30px -24px 70px rgba(0,0,0,.85),inset 12px 10px 34px rgba(160,240,255,.16),
0 0 90px rgba(80,195,255,.2)}
.planet:before,.planet:after{content:"";position:absolute;left:50%;top:50%;
width:380px;height:96px;transform:translate(-50%,-50%) rotate(-17deg);border-radius:50%
}
.planet:before{z-index:-1;border:4px solid rgba(175,235,255,.5);
box-shadow:0 0 20px rgba(120,210,255,.35),inset 0 0 18px rgba(120,210,255,.22)}
.planet:after{border:4px solid rgba(190,240,255,.62);clip-path:inset(50% 0 0 0);
filter:drop-shadow(0 0 10px rgba(120,210,255,.5))}
.wrap{position:relative;z-index:1;max-width:900px;margin:0 auto;padding:18px 16px 46px}
header{display:flex;justify-content:space-between;align-items:center;gap:10px;
flex-wrap:wrap;margin-bottom:16px}
.brand{font:600 14px/1 ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:.18em;
text-transform:uppercase;display:flex;align-items:center;gap:9px}
.logo{color:#00ffc6;text-shadow:0 0 14px #00ffc6}
.brand em{font-style:normal;color:#5b7391}
.pills{display:flex;gap:8px;flex-wrap:wrap;max-width:100%;justify-content:flex-end}
.pill{font:600 10.5px/1 ui-monospace,monospace;letter-spacing:.14em;padding:8px 11px;
white-space:nowrap;
border-radius:999px;border:1px solid rgba(0,255,198,.28);color:#9ffbe6;
background:rgba(0,255,198,.06);display:inline-flex;align-items:center;gap:7px}
.pill.off{border-color:rgba(255,190,80,.32);color:#ffd08a;background:rgba(255,190,80,.08)}
.dotlive{width:7px;height:7px;border-radius:50%;background:currentColor;
box-shadow:0 0 10px currentColor;animation:pulse 1.8s infinite}
.hero{background:linear-gradient(180deg,rgba(12,20,32,.97),rgba(6,10,18,.9));
border:1px solid rgba(0,255,198,.16);border-radius:18px;padding:20px;
position:relative;overflow:hidden;animation:rise .6s ease both;
box-shadow:0 0 0 1px rgba(0,255,198,.04),0 24px 60px -34px rgba(0,255,198,.55)}
.hero:after{content:"";position:absolute;inset:0;pointer-events:none;
background:radial-gradient(600px 170px at 12% 0%,rgba(0,255,198,.14),transparent 70%)}
.hero>*{position:relative;z-index:1}
.sweep{position:absolute;z-index:0;left:72%;top:38%;width:460px;height:460px;margin:-230px 0 0 -230px;
border-radius:50%;pointer-events:none;opacity:.38;filter:blur(16px);
background:conic-gradient(from 0deg,rgba(0,255,198,.20),rgba(0,255,198,0) 26%,transparent 100%);
-webkit-mask-image:radial-gradient(circle,#000 10%,rgba(0,0,0,.5) 55%,transparent 72%);
mask-image:radial-gradient(circle,#000 10%,rgba(0,0,0,.5) 55%,transparent 72%);
animation:sweep 12s linear infinite}
@keyframes sweep{to{transform:rotate(360deg)}}
.k{font:600 10px/1 ui-monospace,monospace;letter-spacing:.2em;color:#6d84a2}
.big{font:700 46px/1.05 ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:-.02em;
margin:11px 0 13px;background:linear-gradient(92deg,#eafffb,#00ffc6 55%,#22d3ee);
-webkit-background-clip:text;background-clip:text;color:transparent;
filter:drop-shadow(0 0 18px rgba(0,255,198,.35))}
.rowchips{display:flex;gap:8px;flex-wrap:wrap;position:relative;z-index:1}
.chip{font:600 12px/1 ui-monospace,monospace;padding:8px 10px;border-radius:9px;
border:1px solid rgba(120,160,200,.18);color:#93a7bf;background:rgba(120,160,200,.05)}
.chip.up{color:#00ff9d;border-color:rgba(0,255,157,.32);background:rgba(0,255,157,.07);
box-shadow:0 0 20px -7px #00ff9d}
.chip.dn{color:#ff6b85;border-color:rgba(255,107,133,.32);background:rgba(255,107,133,.07);
box-shadow:0 0 20px -7px #ff6b85}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(124px,1fr));gap:10px;margin:12px 0}
.tile{background:rgba(10,16,26,.78);border:1px solid rgba(90,140,190,.15);border-radius:13px;
padding:12px;position:relative;overflow:hidden;animation:rise .6s ease both;
transition:transform .35s cubic-bezier(.2,.8,.2,1),border-color .3s,box-shadow .3s}
.tile:hover{transform:translateY(-3px);border-color:rgba(0,255,198,.42);
box-shadow:0 16px 34px -20px rgba(0,255,198,.95)}
.tile:after{content:"";position:absolute;left:12px;right:12px;bottom:0;height:1px;opacity:.55;
background:linear-gradient(90deg,transparent,rgba(0,255,198,.75),transparent)}
.tile .v{font:700 19px/1.2 ui-monospace,monospace;margin-top:6px}
.card{background:rgba(9,14,23,.86);border:1px solid rgba(90,140,190,.14);border-radius:16px;
padding:14px 15px;margin-bottom:12px;animation:rise .6s ease both}
.chead{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px;
font:600 10.5px/1 ui-monospace,monospace;letter-spacing:.2em;color:#8fa6c2}
.mut{color:#5d7391;letter-spacing:.08em}
.tape{display:grid;grid-template-columns:repeat(auto-fit,minmax(108px,1fr));gap:12px}
.tape .v{font:700 21px/1.2 ui-monospace,monospace;margin-top:5px}
.tw{overflow-x:auto;-webkit-overflow-scrolling:touch;margin:0 -4px}
table{width:100%;border-collapse:collapse;font:13px/1.4 ui-monospace,monospace;min-width:580px}
th{font:600 9.5px/1 ui-monospace,monospace;letter-spacing:.16em;color:#61789a;text-align:left;
padding:8px 9px;border-bottom:1px solid rgba(90,140,190,.16)}
td{padding:9px;border-bottom:1px solid rgba(90,140,190,.08);white-space:nowrap}
tbody tr{animation:rise .5s ease both}
tbody tr:hover td{background:rgba(0,255,198,.05)}
.side{font:700 10px/1 ui-monospace,monospace;letter-spacing:.12em;padding:5px 8px;border-radius:6px}
.side.buy{color:#00ff9d;background:rgba(0,255,157,.1);border:1px solid rgba(0,255,157,.35);
box-shadow:0 0 14px -5px #00ff9d}
.side.sell{color:#ff6b85;background:rgba(255,107,133,.1);border:1px solid rgba(255,107,133,.35);
box-shadow:0 0 14px -5px #ff6b85}
.up{color:#00ff9d}.dn{color:#ff6b85}
.bars{display:inline-flex;gap:3px;vertical-align:middle}
.bar{width:9px;height:4px;border-radius:2px;background:rgba(120,160,200,.25)}
.bar.on{background:#00ffc6;box-shadow:0 0 8px #00ffc6}
.stale{margin-bottom:12px;padding:11px 13px;border-radius:12px;
font:600 11.5px/1.5 ui-monospace,monospace;letter-spacing:.05em;color:#ffd08a;
border:1px solid rgba(255,190,80,.42);background:rgba(255,190,80,.1);
box-shadow:0 0 24px -10px #ffbe50;animation:pulse 2.4s infinite}
.stale[hidden]{display:none}
.warn{color:#ffbe50}
.dot2{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:7px;
background:currentColor;box-shadow:0 0 10px currentColor;vertical-align:1px}
.filters{display:flex;gap:6px;margin-bottom:10px;flex-wrap:wrap}
.filters button{font:600 10px/1 ui-monospace,monospace;letter-spacing:.14em;color:#7c92ab;
background:rgba(120,160,200,.06);border:1px solid rgba(120,160,200,.18);
padding:7px 10px;border-radius:7px;cursor:pointer;transition:all .25s}
.filters button.on{color:#031a14;background:#00ffc6;border-color:#00ffc6;
box-shadow:0 0 18px -6px #00ffc6}
.flat{color:#8fa6c2;font:600 12px/1.7 ui-monospace,monospace;letter-spacing:.03em}
.pend{color:#7f93ab}
.eq{filter:drop-shadow(0 0 6px rgba(0,255,198,.7))}
.eqline{stroke-dasharray:3000;stroke-dashoffset:3000;
animation:draw 2.4s cubic-bezier(.2,.7,.2,1) .15s forwards}
footer{margin-top:8px;color:#5d7391;font-size:12px;line-height:1.75}
footer b{color:#9ffbe6;font-weight:600}
.footrow{display:flex;flex-wrap:wrap;gap:7px;margin:10px 0 6px}
.footrow span{font:600 10.5px/1 ui-monospace,monospace;letter-spacing:.1em;color:#9ffbe6;
border:1px solid rgba(0,255,198,.22);background:rgba(0,255,198,.05);padding:6px 9px;border-radius:7px}
@keyframes pulse{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.35;transform:scale(.72)}}
@keyframes rise{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
@keyframes draw{to{stroke-dashoffset:0}}
@keyframes drift{from{background-position:0 0,0 0,0 0,0 0}
to{background-position:-260px 240px,180px -200px,-320px -280px,220px 260px}}
@keyframes swoop{0%{transform:translate(-10vw,0);opacity:0}
44%{transform:translate(-10vw,0);opacity:0}
47%{opacity:1}
52%{transform:translate(38vw,-14px) rotate(2deg)}
58%{transform:translate(76vw,6px) rotate(-1deg)}
63%{transform:translate(128vw,-8px) rotate(2deg);opacity:1}
66%{transform:translate(150vw,0);opacity:0}
100%{transform:translate(150vw,0);opacity:0}}
@keyframes twinkle{from{opacity:.45}to{opacity:1}}
@keyframes blink{from{box-shadow:0 0 14px rgba(90,225,255,.7),0 0 50px rgba(90,225,255,.25)}
to{box-shadow:0 0 26px rgba(140,245,255,1),0 0 90px rgba(90,225,255,.5)}}
@keyframes shoot{0%{opacity:0;transform:translate(0,0) rotate(18deg)}
2%{opacity:.95}8%{opacity:.85}
14%{opacity:0;transform:translate(-300px,118px) rotate(18deg)}100%{opacity:0}}
@keyframes float{from{transform:translateY(-10px)}to{transform:translateY(12px)}}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
@media (max-width:520px){.big{font-size:36px}.hero{padding:16px}
.planet{width:170px;height:170px;top:-56px;right:-84px;opacity:.7}
.planet:before,.planet:after{width:272px;height:68px;border-width:3px}}
@media (max-width:640px){table{min-width:0;font-size:12px}th,td{padding:7px 6px}
th:nth-child(2),td:nth-child(2),th:nth-child(8),td:nth-child(8){display:none}}
"""

JS = """
(function(){
  var el=document.querySelector('[data-count]');
  if(!el||!window.matchMedia) return;
  if(window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  var to=parseFloat(el.dataset.count), t0=performance.now(), dur=1100;
  var f=new Intl.NumberFormat('en-US',{maximumFractionDigits:0});
  function step(n){
    var p=Math.min(1,(n-t0)/dur), e=1-Math.pow(1-p,3);
    el.textContent='$'+f.format(to*e);
    if(p<1) requestAnimationFrame(step);
  }
  requestAnimationFrame(step);
})();
(function(){
  var s=document.getElementById('stale');
  if(s){var t=parseInt(s.dataset.ts,10);
    if(t){var mins=Math.round((Date.now()/1000-t)/60);
      if(mins>=20){s.hidden=false;
        s.textContent='Last check '+mins+' minutes ago. The bot may be stopped. Open the Actions tab in GitHub to look.';}}}
  var btns=document.querySelectorAll('.filters button');
  var rows=document.querySelectorAll('tbody tr[data-pnl]');
  for(var i=0;i<btns.length;i++){btns[i].addEventListener('click',function(){
    for(var j=0;j<btns.length;j++){btns[j].classList.remove('on');}
    this.classList.add('on');
    var f=this.dataset.f;
    for(var k=0;k<rows.length;k++){
      var v=parseFloat(rows[k].dataset.pnl);
      var show=(f==='all')||(f==='win'&&v>=0)||(f==='loss'&&v<0);
      rows[k].style.display=show?'':'none';
    }
  });}
})();
(function(){
  var el=document.getElementById('tmr'), ag=document.getElementById('tmrage');
  if(!el) return;
  var ts=parseInt(el.dataset.ts,10); if(!ts) return;
  function f(){
    var m=Math.max(0,Math.floor((Date.now()/1000-ts)/60));
    if(ag) ag.textContent=(m<1?'just now':m+'m ago');
    var s=m<8?['LIVE','up']:(m<20?['SLOW','warn']:['STOPPED','dn']);
    el.className='v '+s[1];
    el.innerHTML='<i class="dot2"></i>'+s[0];
  }
  f(); setInterval(f,15000);
})();
"""


def chart(points: list[float], start: float) -> str:
    if len(points) < 2:
        return ""
    w, h, pl, pr, pt, pb = 720, 190, 8, 8, 16, 18
    lo, hi = min(min(points), start), max(max(points), start)
    span = (hi - lo) or 1

    def xy(i: int, v: float) -> tuple[float, float]:
        return (pl + i * (w - pl - pr) / (len(points) - 1),
                h - pb - (v - lo) / span * (h - pt - pb))

    pts = [xy(i, v) for i, v in enumerate(points)]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    area = (f"M{pts[0][0]:.1f},{h - pb} L" +
            " L".join(f"{x:.1f},{y:.1f}" for x, y in pts) +
            f" L{pts[-1][0]:.1f},{h - pb} Z")
    y0 = xy(0, start)[1]
    col = "#00ffc6" if points[-1] >= start else "#ff6b85"
    return (
        f'<svg viewBox="0 0 {w} {h}" style="width:100%;height:auto;display:block" '
        f'role="img" aria-label="equity curve">'
        f'<defs><linearGradient id="ar" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{col}" stop-opacity=".34"/>'
        f'<stop offset="1" stop-color="{col}" stop-opacity="0"/></linearGradient></defs>'
        f'<line x1="{pl}" y1="{y0:.1f}" x2="{w - pr}" y2="{y0:.1f}" '
        f'stroke="rgba(120,160,200,.28)" stroke-dasharray="4 5"/>'
        f'<text x="{w - pr}" y="{y0 - 6:.1f}" text-anchor="end" fill="#5d7391" '
        f'font-family="ui-monospace,monospace" font-size="10">START ${start:,.0f}</text>'
        f'<path d="{area}" fill="url(#ar)"/>'
        f'<polyline class="eq eqline" points="{line}" fill="none" stroke="{col}" '
        f'stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{pts[-1][0]:.1f}" cy="{pts[-1][1]:.1f}" r="3.6" fill="{col}"/>'
        f'</svg>'
    )


def zones(px: pd.DataFrame, price: float, n: int = 3, look: int = 300) -> dict:
    """Nearest swing high above the price and swing low below it."""
    tail = px.tail(look)
    hi, lo = tail["high"].to_numpy(), tail["low"].to_numpy()
    highs, lows = [], []
    for i in range(n, len(tail) - n):
        if hi[i] == hi[i - n:i + n + 1].max():
            highs.append(float(hi[i]))
        if lo[i] == lo[i - n:i + n + 1].min():
            lows.append(float(lo[i]))
    above = [v for v in highs if v > price]
    below = [v for v in lows if v < price]
    return dict(supply=round(min(above), 1) if above else None,
                demand=round(max(below), 1) if below else None)


def build_page(state: dict) -> str:
    rows = ""
    for i, t in enumerate(state["trades"]):
        side = t["side"]
        cls = "buy" if side == "buy" else "sell"
        pcls = "up" if t["pnl"] > 0 else ("dn" if t["pnl"] < 0 else "")
        day, hm = t["entry_time"][:10], t["entry_time"][11:16]
        d = f"{day[8:10]} {MONTHS[int(day[5:7]) - 1]}"
        bars = "".join('<i class="bar on"></i>' if k < t["tps_hit"]
                       else '<i class="bar"></i>' for k in range(3))
        rows += (f'<tr data-pnl="{t["pnl"]:.1f}" style="animation-delay:{min(i * 25, 400)}ms">'
                 f'<td><span class="side {cls}">{side.upper()}</span></td>'
                 f'<td class="mut">{t["zone"]}</td>'
                 f'<td>{d} <span class="mut">{hm}</span></td>'
                 f'<td>{t["entry"]:,.1f}</td>'
                 f'<td class="mut">{t["exit_time"][11:16]}</td>'
                 f'<td class="{pcls}">{t["pnl"]:+,.0f}</td>'
                 f'<td><span class="bars">{bars}</span></td>'
                 f'<td class="mut">{t["reason"]}</td></tr>')

    up = state["net"] > 0
    trend_up = state["daily_trend"] > 0
    gap = state["price"] - state["ema8"]
    since = state["trades"][-1]["entry_time"][:10] if state["trades"] else state["bar_time"][:10]
    since = f"{since[8:10]} {MONTHS[int(since[5:7]) - 1]}"
    open_pill = ('<span class="pill"><i class="dotlive"></i>MARKET OPEN</span>'
                 if state["market_open"] else
                 '<span class="pill off"><i class="dotlive"></i>MARKET CLOSED</span>')

    pf_txt = "&infin;" if state["pf"] is None else f"{state['pf']:.2f}"
    pf_cls = "up" if state["pf"] is None or state["pf"] >= 1 else "dn"
    tiles = [
        ("WIN RATE", f"{state['wins']:.0%}", ""),
        ("WINS", f"{state['win_trades']}", "up"),
        ("AVG R", f"{state['avg_r']:.2f}R", ""),
        ("PROFIT FACTOR", pf_txt, pf_cls),
        ("FULL WINS", f"{state['full_wins']}", "up"),
        ("FULL STOPS", f"{state['full_loss']}", "dn"),
        ("BEST STREAK", f"{state['best_streak']}", "up"),
        ("WORST STREAK", f"{state['worst_streak']}", "dn"),
        ("MAX DD", f"{state['dd']:.1%}", "dn"),
    ]
    zs = f"{state['zones']['supply']:,.1f}" if state["zones"].get("supply") else "&mdash;"
    zd = f"{state['zones']['demand']:,.1f}" if state["zones"].get("demand") else "&mdash;"
    tiles_html = "".join(
        f'<div class="tile" style="animation-delay:{i * 60}ms">'
        f'<div class="k">{k}</div><div class="v {c}">{v}</div></div>'
        for i, (k, v, c) in enumerate(tiles))

    live_note = (f"{state['live_trades']} live" if state["live_trades"]
                 else "no live trade yet")
    note = (f"<b>{state['live_trades']}</b> live paper trade(s) since "
            f"{state['bot_start'][:16]} UTC &middot; P/L "
            f"<b>${state['live_net']:,.0f}</b>. "
            if state["live_trades"] else
            f"No live paper trade yet since <b>{state['bot_start'][:16]} UTC</b>. ")

    # ---- timer and key health, read from the last check time
    age_m = max(0, int((time.time() - state["updated_ts"]) // 60))
    if age_m < 8:
        tmr_cls, tmr_txt = "up", "LIVE"
    elif age_m < 20:
        tmr_cls, tmr_txt = "warn", "SLOW"
    else:
        tmr_cls, tmr_txt = "dn", "STOPPED"
    age_txt = "just now" if age_m < 1 else f"{age_m}m ago"
    try:
        key_days = (date.fromisoformat(KEY_EXPIRES) - date.today()).days
    except ValueError:
        key_days = 0
    if key_days > 21:
        key_word, key_cls, key_txt = "KEY RENEWAL IN", "up", f"{key_days} days"
    elif key_days > 0:
        key_word, key_cls, key_txt = "RENEW KEY IN", "warn", f"{key_days} days"
    else:
        key_word, key_cls, key_txt = "NEW KEY NEEDED", "dn", "now"

    op = state.get("open_trade")
    if op:
        side_cls = "up" if op["side"] == "buy" else "dn"
        now_cls = "up" if op["points"] >= 0 else "dn"
        tp_cells = "".join(
            f'<div><div class="k">TP{k + 1}{" &#10003;" if k < op["tps_hit"] else ""}</div>'
            f'<div class="v {"up" if k < op["tps_hit"] else "pend"}">{v:,.1f}</div></div>'
            for k, v in enumerate(op["tps"]))
        op_card = (
            '<section class="card" style="animation-delay:90ms">'
            '<div class="chead"><span>OPEN TRADE</span><span class="mut">IN PROGRESS</span></div>'
            '<div class="tape">'
            f'<div><div class="k">SIDE</div><div class="v {side_cls}">{op["side"].upper()}</div></div>'
            f'<div><div class="k">ENTRY</div><div class="v">{op["entry"]:,.1f}</div></div>'
            f'<div><div class="k">STOP LOSS</div><div class="v dn">{op["stop"]:,.1f}</div></div>'
            f'{tp_cells}'
            f'<div><div class="k">NOW</div><div class="v {now_cls}">{op["points"]:+,.1f} pts</div></div>'
            '</div></section>')
    else:
        op_card = (
            '<section class="card" style="animation-delay:90ms">'
            '<div class="chead"><span>OPEN TRADE</span><span class="mut">FLAT</span></div>'
            '<div class="flat">No active trade(s)</div></section>')

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="60">
<meta name="color-scheme" content="dark">
<title>US30 // paper bot</title><style>{CSS}</style></head>
<body>
<div class="glow g1"></div><div class="glow g2"></div>
<div class="sky" aria-hidden="true"><i></i><i class="b"></i><i class="c"></i>
<span class="galaxy"></span><span class="neb n1"></span><span class="neb n2"></span><span class="neb n3"></span>
<span class="planet"></span>
<span class="uap"></span><span class="meteor m1"></span><span class="meteor m2"></span>
<span class="meteor m3"></span><span class="meteor m4"></span><span class="meteor m5"></span>
<span class="meteor m6"></span></div>
<div class="wrap">
<div id="stale" class="stale" data-ts="{state['updated_ts']}" hidden></div>
<header>
  <div class="brand"><span class="logo">&#9672;</span>US30 <em>// PAPER BOT</em></div>
  <div class="pills">{open_pill}
    <span class="pill">{'TREND UP' if trend_up else 'TREND DOWN'}</span></div>
</header>

<section class="hero">
  <span class="sweep"></span>
  <div class="k">ACCOUNT EQUITY</div>
  <div class="big" data-count="{state['equity']:.2f}">${state['equity']:,.0f}</div>
  <div class="rowchips">
    <span class="chip {'up' if up else 'dn'}">${state['net']:+,.0f} ({state['ret']:+.1%})</span>
    <span class="chip">since {since}</span>
    <span class="chip {'up' if state['week_net'] >= 0 else 'dn'}">7D ${state['week_net']:+,.0f} &middot; {state['week_trades']} trades</span>
    <span class="chip">{state['total_trades']} trades &middot; 1.5% risk</span>
  </div>
</section>

<section class="stats">{tiles_html}</section>

{op_card}

<section class="card" style="animation-delay:100ms">
  <div class="chead"><span>SYSTEM</span><span class="mut">TIMER &amp; KEY</span></div>
  <div class="tape">
    <div><div class="k">TIMER</div>
      <div class="v {tmr_cls}" id="tmr" data-ts="{state['updated_ts']}">
        <i class="dot2"></i>{tmr_txt}</div></div>
    <div><div class="k">LAST CHECK</div><div class="v" id="tmrage">{age_txt}</div></div>
    <div><div class="k">NEXT CHECK</div><div class="v mut">5 min</div></div>
    <div><div class="k">{key_word}</div><div class="v {key_cls}">{key_txt}</div></div>
  </div>
  <div class="mut" style="font-size:11px;margin-top:9px;line-height:1.6">
    Timer turns amber after 8 minutes and red after 20 minutes with no check.
    Key date is set by hand in run_once.py.</div>
</section>

<section class="card" style="animation-delay:120ms">
  <div class="chead"><span>EQUITY CURVE</span><span class="mut">LAST 60 DAYS</span></div>
  {chart(state['equity_series'], START_EQUITY)}
</section>

<section class="card" style="animation-delay:180ms">
  <div class="chead"><span>LIVE TAPE</span><span class="mut">{state['bar_time']} NY</span></div>
  <div class="tape">
    <div><div class="k">PRICE</div><div class="v">{state['price']:,.1f}</div></div>
    <div><div class="k">8 EMA</div><div class="v">{state['ema8']:,.1f}</div></div>
    <div><div class="k">GAP</div><div class="v {'up' if gap > 0 else 'dn'}">{gap:+,.1f}</div></div>
    <div><div class="k">DAILY TREND</div><div class="v {'up' if trend_up else 'dn'}">{'UP' if trend_up else 'DOWN'}</div></div>
    <div><div class="k">SUPPLY</div><div class="v dn">{zs}</div></div>
    <div><div class="k">DEMAND</div><div class="v up">{zd}</div></div>
  </div>
</section>

<section class="card" style="animation-delay:240ms">
  <div class="chead"><span>TRADE LOG</span><span class="mut">{live_note} &middot; NEWEST FIRST</span></div>
  <div class="filters"><button data-f="all" class="on">ALL</button><button data-f="win">WINS</button><button data-f="loss">LOSSES</button></div>
  <div class="tw"><table><thead><tr><th>SIDE</th><th>ZONE</th><th>ENTRY</th><th>PRICE</th>
  <th>EXIT</th><th>P/L</th><th>TP</th><th>CLOSED BY</th></tr></thead>
  <tbody>{rows or '<tr><td colspan="8" class="mut">No trades yet.</td></tr>'}</tbody></table></div>
</section>

<footer>{note}
<div class="footrow"><span>STOPS 25 PTS</span><span>TARGETS 50 / 75 / 100</span>
<span>ACCOUNT $100,000</span><span>RISK 1.5%</span></div>

Paper trading only &mdash; no real orders. Prices from Yahoo Finance, 1&ndash;2 minutes behind.
Last check <b>{state['updated']}</b>. Fresh check about every 5 minutes on trading days.</footer>
</div>
<script>{JS}</script>
</body></html>"""


# -------------------------------------------------------------------- main
# ---------------------------------------------------------------- phone alert
def notify(text: str) -> bool:
    """Send one message to the phone. Returns True if it was accepted."""
    url = os.environ.get("DISCORD_WEBHOOK", "").strip()
    if not url:
        print("alert skipped (no webhook set)")
        return False
    body = json.dumps({"content": text, "username": "US30 Paper Bot"}).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json",
                                "User-Agent": "us30-paper-bot"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
        print("alert sent")
        return True
    except Exception as exc:                 # a failed alert must not stop the bot
        print(f"alert failed: {exc}")
        return False


def tkey(t: dict) -> str:
    # An open trade moves its exit_time to the newest bar on every run.
    # Use only side and entry_time so it sends one message, not one per run.
    if t["reason"] == "still open":
        return f"open|{t['side']}|{t['entry_time']}"
    return f"closed|{t['side']}|{t['entry_time']}|{t['exit_time']}|{t['reason']}"


def notify_alerts(old: dict, state: dict) -> None:
    """Say something only when a trade opens or closes since the last run."""
    if not old.get("bot_start"):             # first run: no history to compare
        return
    new = (state.get("trades") or [None])[0]
    prev = (old.get("trades") or [None])[0]
    if not new or (prev and tkey(new) == tkey(prev)):
        return
    side = new["side"].upper()
    entry = float(new["entry"])
    sgn = 1 if new["side"] == "buy" else -1
    if new["reason"] == "still open":
        sl = entry - sgn * DEFAULTS["sl_pts"]
        t1, t2, t3 = (entry + sgn * t for t in DEFAULTS["tps"])
        notify(f"**NEW PAPER TRADE**\nUS30 {side} at {entry:,.1f}"
               f"\nStop {sl:,.1f} (25 points)"
               f"\nTargets {t1:,.1f} / {t2:,.1f} / {t3:,.1f}"
               f"\nPaper trade only. No real money.")
        return
    pnl = float(new["pnl"])
    notify(f"**TRADE CLOSED — {'WIN' if pnl >= 0 else 'LOSS'}**"
           f"\nUS30 {side} at {entry:,.1f}"
           f"\nClosed by: {new['reason']}"
           f"\nResult: {'+' if pnl >= 0 else '-'}${abs(pnl):,.0f}"
           f"\nAccount now ${state['equity']:,.0f}.")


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

    # Save new closed 5-minute bars so research can use bars older than Yahoo's
    # 60-day window. A save problem must never stop the trading check.
    try:
        saved_bars = save_bars(closed)
    except Exception as exc:
        saved_bars = 0
        print(f"WARN could not save bars: {exc}")

    # Keep the trades that are now too old to download, and size the new ones
    # from the equity those old trades ended on. This stops the count and the
    # totals from moving when the 60-day window slides forward.
    archive = keep_old_trades(closed.index[0])
    start_equity = float(archive["equity"].iloc[-1]) if len(archive) else START_EQUITY
    trades = run(closed, daily, equity=start_equity)
    if trades.empty:
        print("ERROR engine returned no trades")
        return 1
    if len(archive):
        trades = pd.concat([archive, trades], ignore_index=True)[TRADE_COLS]
    st = stats(trades, START_EQUITY)

    bot_start = old.get("bot_start") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    live = trades[trades["entry_time"].apply(
        lambda t: t.tz_convert("UTC").strftime("%Y-%m-%d %H:%M:%S") >= bot_start)]

    pnl = trades["pnl"]
    gross_w = float(pnl[pnl > 0].sum())
    gross_l = float(-pnl[pnl < 0].sum())
    pf = round(gross_w / gross_l, 2) if gross_l else None
    bw = bl = cw = cl = 0
    for v in pnl:
        if v > 0:
            cw, cl = cw + 1, 0
        elif v < 0:
            cl, cw = cl + 1, 0
        bw, bl = max(bw, cw), max(bl, cl)
    week = trades[trades["exit_time"] >=
                  pd.Timestamp.now(tz="America/New_York") - pd.Timedelta(days=7)]
    ot = trades[trades["reason"] == "still open"]
    open_trade = None
    if len(ot):
        r = ot.iloc[-1]
        sgn = 1 if r["side"] == "buy" else -1
        open_trade = dict(side=r["side"], entry=round(float(r["entry"]), 1),
                          stop=round(float(r["entry"]) - sgn * DEFAULTS["sl_pts"], 1),
                          tps=[round(float(r["entry"]) + sgn * t, 1) for t in DEFAULTS["tps"]],
                          points=round((float(m5["close"].iloc[-1]) - float(r["entry"])) * sgn, 1),
                          tps_hit=int(r["tps_hit"]))
    z = zones(closed, float(m5["close"].iloc[-1]))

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
        win_trades=int((trades["pnl"] >= 0).sum()),
        pf=pf, best_streak=bw, worst_streak=bl,
        week_trades=int(len(week)), week_net=round(float(week["pnl"].sum()), 2),
        open_trade=open_trade, zones=z,
        updated_ts=int(datetime.now(timezone.utc).timestamp()),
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

    # phone alerts: one message when a trade opens or closes
    state["alert_ok"] = bool(old.get("alert_ok"))   # keep the test "sent" flag
    if not state["alert_ok"] and notify(
            "**PHONE ALERTS ARE ON**\nYou will get one message here when "
            "the bot opens or closes a paper trade."):
        state["alert_ok"] = True                 # show the test only once
    notify_alerts(old, state)

    with open(state_path, "w") as fh:
        json.dump(state, fh, indent=1)
    with open(os.path.join(DOCS, "index.html"), "w") as fh:
        fh.write(build_page(state))
    trades.assign(
        signal_time=trades["signal_time"].astype(str),
        entry_time=trades["entry_time"].astype(str),
        exit_time=trades["exit_time"].astype(str),
    ).to_csv(os.path.join(DOCS, "trades.csv"), index=False)

    print(f"bars {len(closed)}  last {state['bar_time']}  price {state['price']}  new saved {saved_bars}")
    print(f"trades {st['trades']}  net ${st['net']:,.0f} ({st['ret']:+.1%})  "
          f"win {st['win']:.1%}  avgR {st['avg_r']:.2f}  dd {st['dd']:.1%}")
    print(f"live since {bot_start}: {len(live)} trades, ${live['pnl'].sum():,.0f}")
    print("wrote docs/index.html, docs/state.json, docs/trades.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
