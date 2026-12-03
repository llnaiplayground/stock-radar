# Close-only 10-point score backtest

This is a short research window, not a final verdict on the live score. A different sample, a point-in-time membership history, or a wider cost assumption can change the sign.

## Did score ≥ 8 beat the benchmark after fees?

- **US 1M**: score ≥ 8 **trailed** the SPY benchmark after the labeled fees. Cumulative net -0.12% versus benchmark 26.34% (excess -26.46%). Win rate of cohorts versus the benchmark price change over the same entry and exit: 39.13%. Versus the equal-weight universe, cumulative excess was -24.98% and cohort win rate was 56.52%. Mean cohort excess versus the benchmark was -0.96%. Score ≥ 5.5 cumulative excess versus the same benchmark was -10.78%.
- **US 3M**: score ≥ 8 **trailed** the SPY benchmark after the labeled fees. Cumulative net 5.51% versus benchmark 26.34% (excess -20.83%). Win rate of cohorts versus the benchmark price change over the same entry and exit: 33.33%. Versus the equal-weight universe, cumulative excess was -20.00% and cohort win rate was 47.62%. Mean cohort excess versus the benchmark was -3.49%. Score ≥ 5.5 cumulative excess versus the same benchmark was -1.78%.
- **HK 1M**: score ≥ 8 **beat** the 2800.HK benchmark after the labeled fees. Cumulative net 101.19% versus benchmark 30.98% (excess 70.21%). Win rate of cohorts versus the benchmark price change over the same entry and exit: 68.18%. Versus the equal-weight universe, cumulative excess was 65.91% and cohort win rate was 59.09%. Mean cohort excess versus the benchmark was 2.09%. Score ≥ 5.5 cumulative excess versus the same benchmark was -13.95%. The ≥ 8 book averaged only 3.2 names, so the cumulative figure is a concentrated outcome. Average invested fraction was 86.18% (cash when nothing qualified).
- **HK 3M**: score ≥ 8 **beat** the 2800.HK benchmark after the labeled fees. Cumulative net 46.63% versus benchmark 30.98% (excess 15.65%). Win rate of cohorts versus the benchmark price change over the same entry and exit: 65.00%. Versus the equal-weight universe, cumulative excess was 16.91% and cohort win rate was 60.00%. Mean cohort excess versus the benchmark was 3.30%. Score ≥ 5.5 cumulative excess versus the same benchmark was 3.28%. The ≥ 8 book averaged only 3.2 names, so the cumulative figure is a concentrated outcome. Average invested fraction was 76.13% (cash when nothing qualified, plus the sleeve stagger at the ends of the window).

## Results

Cumulative figures compound the stitched account from cash, including every rebalance fee exactly once. The 3-month account is three sleeves started 21 sessions apart, so it is only partly invested for the first and last 42 sessions; average invested fraction is in the table. That cash does not remove a completed cohort from the win rate. Along one sleeve, the product of (1 + cohort net return) equals the sleeve's ending wealth divided by its starting cash. Annualized one-way turnover near 1,000% means the selected names are replaced about once a month; 100% means the book is replaced about once a year.

| Market | Horizon | Group | Window | Cohorts (invested) | Avg names | Cum net | Benchmark cum net | Excess cum | Mean cohort excess | Win rate | Max DD | Ann. one-way turnover | Avg invested | Fee / start NAV |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| US | 1M | score ≥ 8 | 2024-12-05 → 2026-11-10 | 23 (23) | 11.22 | -0.12% | 26.34% | -26.46% | -0.96% | 39.13% | -31.20% | 1177.95% | 99.79% | 2.03% |
| US | 1M | score ≥ 5.5 | 2024-12-05 → 2026-11-10 | 23 (23) | 113.00 | 15.56% | 26.34% | -10.78% | -0.39% | 39.13% | -18.68% | 974.71% | 99.79% | 2.00% |
| US | 1M | equal-weight universe | 2024-12-05 → 2026-11-10 | 23 (23) | 479.96 | 24.85% | 26.34% | -1.48% | -0.06% | 39.13% | -16.49% | 90.16% | 99.79% | 0.20% |
| US | 1M | benchmark SPY |  |  |  | 26.34% |  |  |  |  | -18.76% |  | 100% | one round trip |
| US | 3M | score ≥ 8 | 2024-12-05 → 2026-11-10 | 21 (21) | 11.52 | 5.51% | 26.34% | -20.83% | -3.49% | 33.33% | -22.29% | 355.56% | 90.83% | 0.66% |
| US | 3M | score ≥ 5.5 | 2024-12-05 → 2026-11-10 | 21 (21) | 114.76 | 24.56% | 26.34% | -1.78% | -0.64% | 42.86% | -17.51% | 302.62% | 90.97% | 0.64% |
| US | 3M | equal-weight universe | 2024-12-05 → 2026-11-10 | 21 (21) | 478.33 | 25.50% | 26.34% | -0.83% | -0.62% | 42.86% | -15.92% | 71.83% | 91.11% | 0.16% |
| US | 3M | benchmark SPY |  |  |  | 26.34% |  |  |  |  | -18.76% |  | 100% | one round trip |
| HK | 1M | score ≥ 8 | 2024-12-17 → 2026-11-06 | 22 (19) | 3.23 | 101.19% | 30.98% | 70.21% | 2.09% | 68.18% | -24.48% | 999.65% | 86.18% | 13.12% |
| HK | 1M | score ≥ 5.5 | 2024-12-17 → 2026-11-06 | 22 (22) | 26.32 | 17.03% | 30.98% | -13.95% | -0.55% | 40.91% | -25.44% | 901.85% | 99.78% | 9.05% |
| HK | 1M | equal-weight universe | 2024-12-17 → 2026-11-06 | 22 (22) | 84.82 | 35.28% | 30.98% | 4.31% | 0.08% | 54.55% | -17.41% | 91.12% | 99.78% | 0.93% |
| HK | 1M | benchmark 2800.HK |  |  |  | 30.98% |  |  |  |  | -20.10% |  | 100% | one round trip |
| HK | 3M | score ≥ 8 | 2024-12-17 → 2026-11-06 | 20 (17) | 3.20 | 46.63% | 30.98% | 15.65% | 3.30% | 65.00% | -16.04% | 290.30% | 76.13% | 3.03% |
| HK | 3M | score ≥ 5.5 | 2024-12-17 → 2026-11-06 | 20 (20) | 26.25 | 34.26% | 30.98% | 3.28% | 1.32% | 60.00% | -16.48% | 286.72% | 90.68% | 3.01% |
| HK | 3M | equal-weight universe | 2024-12-17 → 2026-11-06 | 20 (20) | 84.80 | 29.72% | 30.98% | -1.26% | 0.68% | 60.00% | -17.55% | 71.03% | 90.81% | 0.70% |
| HK | 3M | benchmark 2800.HK |  |  |  | 30.98% |  |  |  |  | -20.10% |  | 100% | one round trip |

### Equal-weight universe (same dates, same fee model)

| Market | Horizon | Group | Cum excess vs equal-weight | Cohort win rate vs equal-weight |
| --- | --- | --- | --- | --- |
| US | 1M | score ≥ 8 | -24.98% | 56.52% |
| US | 1M | score ≥ 5.5 | -9.29% | 34.78% |
| US | 3M | score ≥ 8 | -20.00% | 47.62% |
| US | 3M | score ≥ 5.5 | -0.95% | 42.86% |
| HK | 1M | score ≥ 8 | 65.91% | 59.09% |
| HK | 1M | score ≥ 5.5 | -18.26% | 36.36% |
| HK | 3M | score ≥ 8 | 16.91% | 60.00% |
| HK | 3M | score ≥ 5.5 | 4.54% | 55.00% |

## Definitions

- **Score.** Daily BOLL → MACD → KDJ → RSI 10-point snapshot from `analyzer.py` (BOLL 20/2, MACD 12/26/9, KDJ 9/3/3, RSI 6,12,24). Point caps are BOLL 2, MACD 3, KDJ 3, RSI 2. The weekly scorer is a different point scale and is not in this test. Thresholds are ≥ 8 and ≥ 5.5, matching the live page. ≥ 5.5 includes names that also score ≥ 8.
- **No look-ahead.** The universe is the frozen snapshot in `backtest/universes/`, not the live TradingView top-25 screen. US names are ineligible before the Wikipedia date-added. Liquidity is the trailing 20-session average of close×volume on the signal date (floor 5,000,000 USD or HKD). A name also needs 120 completed bars so the EMA/KDJ recursion is warm. The live scanner requires 36 bars inside a 6-month download; 120 is a stricter warmup, not a new formula. The book is filled at the next session's close. High and low of each completed daily bar are read because the existing KDJ and RSI-divergence rules use them. No future bar is read.
- **Prices.** Yahoo adjusted daily OHLC (`auto_adjust=True`). Close-to-close total return, local currency. This is not the raw exchange print after a later split or dividend.
- **Holds.** 21 and 63 benchmark sessions, about one and three months. Non-overlapping inside each sleeve. Three-month results stagger three sleeves.
- **Benchmark.** US primary is SPY; HK primary is 2800.HK (Tracker Fund). Cumulative benchmark return is buy-and-hold between the strategy's first entry close and last exit close, minus one round trip on that schedule. Cohort win rate compares each strategy hold with the benchmark's **price** change over those same closes (the ETF is not charged a fresh round trip on every cohort). `^GSPC` / `^HSI`, when present, are price-index references only.
- **Equal-weight.** Every name that passes the same date's history and liquidity tests, ignoring the score. Same rebalance dates and the same fee-on-turnover model.
- **Cohort net return.** Price change of that hold, after the fee to enter it. The fee to leave is the next hold's entry fee, except the last hold, which also pays the final sale. A cash cohort (nothing qualified) has return 0.
- **Win rate.** Share of cohorts whose net return exceeds the comparison return. Versus the ETF, the comparison is the ETF price change between the same closes, not a fresh ETF round trip each month. Versus equal-weight, both sides use this same net-of-actual-turnover definition. Ties are not wins.
- **Turnover.** On a rebalance, one-way turnover is `0.5 * (bought weight + sold weight)` measured against portfolio equity that day. Annualized turnover sums those fractions and divides by the window length in years. Going from cash to fully invested is 0.5 one-way; replacing the whole book is 1.0.
- **Max drawdown.** Peak-to-trough of the fee-inclusive equity curve, including the flat cash periods outside the holds (those flats do not deepen the drawdown).
- **Survivorship.** The frozen snapshot omits companies that left the S&P 500 or Hang Seng before 2026-12-03. Those names are absent, which biases both the score groups and the equal-weight universe upward versus a true historical membership list. SPY and 2800.HK still reflect the historical index, including names that later dropped out.

## Fee assumptions

These are conservative public-schedule stand-ins. They are not this user's brokerage costs.

- **US** buy 0.0500% / sell 0.0530% of traded notional. Assumption, not a brokerage invoice. 0.05% per side stands in for commission and is higher than typical $0-commission US retail brokers. An extra 0.003% of sell notional is a round buffer above recent published SEC Section 31 rates, which change and are not modeled year by year. No bid-ask spread is modeled; fills are adjusted closes.
- **HK** buy 0.2205% / sell 0.2205% of traded notional. Assumption, not a brokerage invoice. Stamp duty is held at the pre-17-Nov-2023 statutory 0.13% per side for the whole sample (the statutory rate is 0.10% after that date). HKEX trading fee 0.00565%, SFC levy 0.0027%, AFRC levy 0.00015%, and a 0.002% CCASS-style settlement approximation (real CCASS fee has a HKD min/max) are added per side. Commission-style assumption is 0.08% per side, above many online brokers and not this user's costs. No bid-ask spread is modeled; fills are adjusted closes.

## Coverage

- **US**: snapshot 2026-12-03 from https://en.wikipedia.org/wiki/List_of_S%26P_500_companies. Universe 503, scored with history 501, missing/failed 0, shorter than 120 bars 2. Median eligible names per signal 478.0. Benchmark SPY. Tradable ETF, adjusted close, one round-trip fee on the cumulative path. Master calendar 2023-06-05 → 2026-12-01 (877 sessions). Daily moves larger than 50% while the window was open: 2.
  Largest absolute daily moves (kept in the test): MRNA 2026-08-19 176.97%, ECHO 2025-08-26 70.25%.
- **HK**: snapshot 2026-12-03 from https://en.wikipedia.org/wiki/Hang_Seng_Index. Universe 85, scored with history 85, missing/failed 0, shorter than 120 bars 0. Median eligible names per signal 85.0. Benchmark 2800.HK. Tradable ETF, adjusted close, one round-trip fee on the cumulative path. Master calendar 2023-06-05 → 2026-12-03 (860 sessions). Daily moves larger than 50% while the window was open: 0.

## What this does not change

The live site, `index.html`, the daily/weekly scanner thresholds, and `update_radar.yml` are outside this backtest. Nothing here is a trading instruction.

