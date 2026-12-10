# US30 paper bot — free cloud version

GitHub runs the bot every 5 minutes on its own computers and publishes a web
page with the results. Your computer can be off. No bank card is needed.

Paper trading only. No real orders are sent.

## Why 5 minutes is enough

The bot reads closed 5-minute candles from history. Every run rebuilds the full
picture, so a late or skipped run loses nothing: the next run sees the same
candle and the same trade. Stops and targets come from each candle's high and
low, so the check speed does not change the result.

## Setup (about 10 minutes)

1. **Make a free account** at github.com.
2. **New repository**: click the `+` at the top right → *New repository*.
   Name it `us30-paper-bot`. Choose **Public**. Click *Create repository*.
   A public repo is fine here: there are no passwords or secrets in it, and
   public repos get unlimited free run time.
3. **Upload the files**: on the empty repo page click *uploading an existing
   file*. Drag in everything from this `bot` folder:
   - `run_once.py`
   - `strategy.py`
   - `requirements.txt`
   - `README.md`
   - the `.github` folder (inside it: `workflows/paper.yml`)
   - the `docs` folder

   Then click *Commit changes*.

   Drag-and-drop sometimes hides the `.github` folder. If it does not appear in
   your repo, make it by hand: *Add file* → *Create new file*, type
   `.github/workflows/paper.yml` in the name box, paste the content of that file
   from this folder, then *Commit changes*.

4. **Let the bot save its results**: repo → *Settings* → *Actions* → *General* →
   *Workflow permissions* → choose **Read and write permissions** → *Save*.
5. **First run**: repo → *Actions* tab → if it asks, click *I understand my
   workflows, enable them* → pick *US30 paper bot* on the left → *Run workflow* →
   *Run workflow*. Wait about 2 minutes. A green tick means it worked.
6. **Turn on the web page**: repo → *Settings* → *Pages* → under *Build and
   deployment* set Source = **Deploy from a branch**, Branch = **main**,
   folder = **/docs** → *Save*. After 1–2 minutes your page is live at:

   ```
   https://YOUR-USERNAME.github.io/us30-paper-bot/
   ```

   Open it on your phone and bookmark it.

## What you will see

- Equity, net profit, win rate, average R, max drawdown, trade count.
- Live price against the 8 EMA and the daily trend.
- A small equity line and the last 30 trades with side, zone (demand/supply),
  entry, exit, P/L and which targets were hit.
- "Live paper trades since ..." counts only trades that happened after the bot
  started. Older trades are the same engine on the last 60 days of real prices.

The page refreshes itself every minute; a fresh check lands about every 5
minutes on trading days.

## Good to know

- GitHub's timer is not exact. It can run a few minutes late. This does not
  affect the trades.
- GitHub pauses scheduled jobs in a repo that has no activity for 60 days. The
  bot saves a result on every run, so this will not happen.
- Prices come from Yahoo Finance and are about 1–2 minutes behind. That is fine
  for paper testing, not for real orders.
- The bot checks 2 years of daily bars and 60 days of 5-minute bars, then runs
  the rules. Default rules live in `strategy.py` (`DEFAULTS`): 1.5% risk, 25
  point stop, targets 50/75/100, spread 2 points.
- To stop the bot: repo → *Actions* → *US30 paper bot* → `...` → *Disable
  workflow*.
