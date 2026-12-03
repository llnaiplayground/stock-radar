# Close-only backtest of the daily 10-point score

This backtest asks one question: over a fixed historical window, did the **existing daily** BOLL → MACD → KDJ → RSI 10-point score (the same function the live radar uses) beat a same-period benchmark after a labeled fee assumption?

It does not change the live site, `index.html`, scanner thresholds, or `.github/workflows/update_radar.yml`.

The weekly 10-point engine is a different point scale and is not tested here.

## Run

```bash
python backtest/score_backtest.py --self-check
python backtest/score_backtest.py --years 2 --markets US,HK --out backtest/results
```

`--years` is 1 to 5 (default 2). The committed results are a 2-year window because a full market history is heavier than this check needs, and a short window is not a final verdict.

GitHub Actions runs the same command only when someone starts **Score backtest** with `workflow_dispatch`. It is not on a schedule. The workflow uploads `backtest/results` as an artifact and does not push to the repository. No API keys or broker credentials are used.

## What is reused

`backtest/score_backtest.py` calls `calculate_indicators`, `detect_rsi_divergence`, and `_score_daily_snapshot` in `analyzer.py`. Parameters and point caps stay there:

| Gate | Parameters | Points |
| --- | --- | --- |
| BOLL | 20, 2 | 2 |
| MACD | 12, 26, 9 | 3 |
| KDJ | 9, 3, 3 | 3 |
| RSI | 6, 12, 24 | 2 |

Groups are score ≥ 8 and score ≥ 5.5, the same cutoffs as the live page. The ≥ 5.5 group includes names that also score ≥ 8.

## No look-ahead

- The universe is the frozen file in `backtest/universes/` (Wikipedia S&P 500 and Hang Seng constituents as of 2026-12-03). It is not “today’s TradingView top 25”.
- US names are ineligible before the Wikipedia date-added. Names removed from the index before the snapshot are missing (survivorship bias). That bias hits the score groups and the equal-weight universe. SPY and 2800.HK still track the historical index.
- A name is scored on a date only if it already has 120 completed daily bars and its own trailing 20-session average dollar volume (close × volume) is at least 5,000,000 in USD or HKD. That is a liquidity floor as of the signal date, not a market-cap rank. Yahoo’s current market cap is not used.
- The score on session S uses bars on or before S. The fill is the **next** session’s close. High and low of each completed bar are read because the live KDJ and RSI-divergence rules use them. Nothing is filled intraday.

120 bars is a stricter warmup than the live scanner’s 36-bar floor inside a 6-month download. It does not change the formula. It avoids scoring a cold EMA.

## Prices

Yahoo Finance daily OHLC with `auto_adjust=True` (split and dividend adjusted), via the same `yfinance` dependency the scanner already uses. The live scanner sets `auto_adjust=False` on a short recent window so the on-screen price matches the exchange quote. Over several years, raw closes treat a split as a crash. This backtest uses the adjusted series for **both** the score and the P&L. Levels can differ from a later-adjusted exchange print. Returns are close-to-close total returns in local currency (USD, HKD), not converted.

## Holds, benchmark, costs

- **1 month** = exit 21 benchmark sessions after the entry close. One sleeve, non-overlapping.
- **3 months** = exit 63 sessions later. Three sleeves start 21 sessions apart, so the account is only partly invested for the first and last 42 sessions. Average invested fraction is reported. Cohort stats use the completed holds.
- **US benchmark:** SPY, buy-and-hold from the first strategy entry to the last exit, minus one round trip. `^GSPC` is a price-index reference only.
- **HK benchmark:** 2800.HK (Tracker Fund of Hong Kong). `^HSI` is a price-index reference only.
- **Equal-weight:** every name that passes that date’s history and liquidity tests, same rebalance dates, same turnover fees. This is the same-universe control.

Cohort win rate versus the ETF uses the ETF’s price change over that same entry and exit, not a new ETF fee every month. The single ETF round trip is on the cumulative benchmark return.

Fees are a conservative **public-schedule assumption**, not this user’s brokerage costs, and not a spread model. The exact components are in `FEE_SCHEDULES` inside `score_backtest.py` and are reprinted in `results/summary.md`.

- **HK, each side:** stamp duty held at the pre-17-Nov-2023 statutory 0.13% for the whole sample, HKEX trading fee 0.00565%, SFC levy 0.0027%, AFRC levy 0.00015%, a 0.002% CCASS-style approximation (the real fee has a HKD minimum and maximum), plus a 0.08% commission-style assumption. About 0.2205% per side.
- **US:** 0.05% commission-style assumption per side, plus 0.003% of sell notional as a regulatory-fee buffer above recent SEC Section 31 rates. Many US retail brokers charge $0.

Turnover is `0.5 * (weight bought + weight sold)` against that day’s equity. Replacing the whole book is 1.0 one-way. Leaving cash for a full book is 0.5.

## Output

`backtest/results/` contains `summary.md`, `summary.json`, `cohorts.csv`, and `nav.csv`. Downloaded prices stay in `backtest/data_cache/` and are gitignored.

Nothing here is a trading instruction.
