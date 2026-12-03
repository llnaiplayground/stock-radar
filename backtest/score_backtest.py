# -*- coding: utf-8 -*-
"""
Close-only backtest of the live daily 10-point score.

The score is not reimplemented here. Signals call analyzer.calculate_indicators,
analyzer.detect_rsi_divergence, and analyzer._score_daily_snapshot, which are the
same functions the live scanner uses. This file does not change live scoring.

Execution is close-to-close:
  * the score on session S uses only bars dated on or before S
  * the book is bought at the next session close (S+1), not at the signal close
  * a 1-month hold is 21 master-calendar sessions; a 3-month hold is 63
  * nothing is filled intraday

Prices are Yahoo Finance daily OHLC with auto_adjust=True (split and dividend
adjusted). The live scanner downloads auto_adjust=False on a short recent window
so the quote matches the exchange print. A multi-year unadjusted series treats a
split as a crash, which would distort both this score and the P&L. Adjusted bars
are therefore used for the score and the P&L together. Levels can differ from a
historical exchange print after a later split or dividend. Returns are
close-to-close total returns in local currency (USD for US, HKD for HK).

Fees below are a labeled public-schedule assumption. They are not anyone's
brokerage invoice, cost basis, or account terms.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analyzer import (  # noqa: E402
    BOLL_PERIOD,
    BOLL_STD,
    KDJ_M1,
    KDJ_M2,
    KDJ_N,
    MACD_FAST,
    MACD_SIGNAL,
    MACD_SLOW,
    RSI_PERIODS,
    _score_daily_snapshot,
    calculate_indicators,
    detect_rsi_divergence,
)

# Same display cutoffs the live page uses (analyzer.evaluate_stock and
# daily_scanner.MIN_PUBLIC_SCORE). Self-check reads those sources so a drift
# fails the test instead of silently scoring a different rule.
SCORE_STRICT = 8.0
SCORE_LOOSE = 5.5

HOLD_SESSIONS = {"1M": 21, "3M": 63}
N_SLEEVES = {"1M": 1, "3M": 3}
MIN_VALID_BARS = 120
# Liquidity floor known on the signal date. Not a top-N ranking.
MIN_DOLLAR_ADV20 = {"US": 5_000_000.0, "HK": 5_000_000.0}
WARMUP_MONTHS = 18
BATCH_SIZE = 40


@dataclass(frozen=True)
class FeeSchedule:
    """Per-side rates as a fraction of traded notional (0.001 = 0.1%)."""

    market: str
    buy_rate: float
    sell_rate: float
    components: dict
    notes: str


def _hk_fee() -> FeeSchedule:
    # Conservative public HK schedule. Stamp duty uses the pre-2023-11-17
    # statutory 0.13% per side for the whole sample so the later 0.10% rate is
    # not assumed. Commission is an assumption, not a broker tariff.
    components = {
        "stamp_duty_per_side": 0.0013,
        "hkex_trading_fee_per_side": 0.0000565,
        "sfc_levy_per_side": 0.000027,
        "afrc_levy_per_side": 0.0000015,
        "ccass_fee_per_side_approx": 0.00002,
        "commission_style_assumption_per_side": 0.0008,
    }
    per_side = float(sum(components.values()))
    return FeeSchedule(
        market="HK",
        buy_rate=per_side,
        sell_rate=per_side,
        components=components,
        notes=(
            "Assumption, not a brokerage invoice. Stamp duty is held at the "
            "pre-17-Nov-2023 statutory 0.13% per side for the whole sample "
            "(the statutory rate is 0.10% after that date). HKEX trading fee "
            "0.00565%, SFC levy 0.0027%, AFRC levy 0.00015%, and a 0.002% "
            "CCASS-style settlement approximation (real CCASS fee has a HKD "
            "min/max) are added per side. Commission-style assumption is "
            "0.08% per side, above many online brokers and not this user's costs. "
            "No bid-ask spread is modeled; fills are adjusted closes."
        ),
    )


def _us_fee() -> FeeSchedule:
    commission = 0.0005  # 5 bps per side, assumption
    sec_sell = 0.00003  # 0.3 bp sell-side regulatory buffer, assumption
    return FeeSchedule(
        market="US",
        buy_rate=commission,
        sell_rate=commission + sec_sell,
        components={
            "commission_style_assumption_per_side": commission,
            "sell_side_regulatory_fee_assumption": sec_sell,
        },
        notes=(
            "Assumption, not a brokerage invoice. 0.05% per side stands in for "
            "commission and is higher than typical $0-commission US retail "
            "brokers. An extra 0.003% of sell notional is a round buffer above "
            "recent published SEC Section 31 rates, which change and are not "
            "modeled year by year. No bid-ask spread is modeled; fills are "
            "adjusted closes."
        ),
    )


FEE_SCHEDULES = {"US": _us_fee(), "HK": _hk_fee()}


@dataclass
class UniverseName:
    ticker: str
    name: str
    date_added: pd.Timestamp | None = None
    extra: dict = field(default_factory=dict)


def load_universe(market: str) -> tuple[list[UniverseName], dict]:
    manifest_path = ROOT / "backtest" / "universes" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    block = manifest["us" if market == "US" else "hk"]
    frame = pd.read_csv(ROOT / "backtest" / "universes" / block["file"])
    names: list[UniverseName] = []
    for row in frame.itertuples(index=False):
        added = None
        if hasattr(row, "date_added") and pd.notna(row.date_added):
            parsed = pd.to_datetime(row.date_added, errors="coerce")
            if pd.notna(parsed):
                added = pd.Timestamp(parsed).normalize()
        names.append(
            UniverseName(
                ticker=str(row.yahoo_ticker).strip(),
                name=str(row.name),
                date_added=added,
            )
        )
    return names, {"manifest": manifest, "market_block": block}


def clean_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = out.columns.get_level_values(0)
    needed = ["Open", "High", "Low", "Close", "Volume"]
    if any(col not in out.columns for col in needed):
        return pd.DataFrame()
    idx = pd.to_datetime(out.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    out.index = pd.DatetimeIndex(idx).normalize()
    out = out[~out.index.duplicated(keep="last")].sort_index()
    for col in needed:
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["Close", "High", "Low"])
    out = out[out["Close"] > 0]
    return out[needed]


def _cache_file(cache_dir: Path, ticker: str) -> Path:
    safe = ticker.replace("^", "_idx_").replace("/", "_")
    return cache_dir / f"{safe}.csv"


def _read_cache(path: Path, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame | None:
    if not path.exists():
        return None
    try:
        df = pd.read_csv(path, parse_dates=["Date"], index_col="Date")
    except Exception:
        return None
    df = clean_ohlcv(df)
    if df.empty:
        return None
    if df.index.min() > start + pd.Timedelta(days=10):
        return None
    if df.index.max() < end - pd.Timedelta(days=12):
        return None
    return df


def _write_cache(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    out.index.name = "Date"
    out.to_csv(path)


def _split_download(df: pd.DataFrame, tickers: list[str]) -> dict[str, pd.DataFrame]:
    found: dict[str, pd.DataFrame] = {}
    if df is None or df.empty:
        return found
    if isinstance(df.columns, pd.MultiIndex):
        have = set(df.columns.get_level_values(0))
        for ticker in tickers:
            if ticker not in have:
                continue
            cleaned = clean_ohlcv(df[ticker])
            if not cleaned.empty:
                found[ticker] = cleaned
        return found
    if len(tickers) == 1:
        cleaned = clean_ohlcv(df)
        if not cleaned.empty:
            found[tickers[0]] = cleaned
    return found


def _yf_download(tickers: list[str], start: pd.Timestamp, end: pd.Timestamp) -> dict[str, pd.DataFrame]:
    import yfinance as yf

    yf.set_tz_cache_location("/tmp/yf-tz-backtest")
    last_error = None
    for attempt in range(3):
        try:
            raw = yf.download(
                tickers,
                start=start.strftime("%Y-%m-%d"),
                end=end.strftime("%Y-%m-%d"),
                interval="1d",
                auto_adjust=True,
                group_by="ticker",
                threads=False,
                progress=False,
                timeout=60,
            )
            return _split_download(raw, tickers)
        except Exception as exc:  # network / parser; retry then split
            last_error = exc
            time.sleep(2 ** attempt)
    print(f"[WARN] download failed for {tickers[:3]}... ({last_error})")
    return {}


def download_closes(
    tickers: list[str],
    start: pd.Timestamp,
    end: pd.Timestamp,
    cache_dir: Path,
    batch_size: int = BATCH_SIZE,
) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Return cleaned OHLC frames. Missing tickers are listed, not invented."""
    frames: dict[str, pd.DataFrame] = {}
    need: list[str] = []
    for ticker in tickers:
        cached = _read_cache(_cache_file(cache_dir, ticker), start, end)
        if cached is not None:
            frames[ticker] = cached
        else:
            need.append(ticker)
    print(f"[DATA] cache hit {len(frames)} / need download {len(need)}")
    missing: list[str] = []
    for offset in range(0, len(need), batch_size):
        batch = need[offset : offset + batch_size]
        print(f"[DATA] downloading {offset + 1}-{offset + len(batch)} of {len(need)}")
        got = _yf_download(batch, start, end)
        retry = [ticker for ticker in batch if ticker not in got]
        for ticker in retry:
            single = _yf_download([ticker], start, end)
            if ticker in single:
                got[ticker] = single[ticker]
        for ticker in batch:
            frame = got.get(ticker)
            if frame is None or len(frame) < 30:
                missing.append(ticker)
                continue
            frames[ticker] = frame
            _write_cache(_cache_file(cache_dir, ticker), frame)
        time.sleep(0.3)
    return frames, missing


def attach_indicators(frame: pd.DataFrame) -> pd.DataFrame:
    ind = calculate_indicators(frame)
    dollar = ind["Close"] * ind["Volume"].fillna(0.0)
    ind["dollar_adv20"] = dollar.rolling(20, min_periods=20).mean()
    return ind


_SCORE_FIELDS = (
    "Close",
    "High",
    "Low",
    "BOLL_UPPER",
    "BOLL_MID",
    "BOLL_LOWER",
    "DIF",
    "DEA",
    "MACD_HIST",
    "K",
    "D",
    "J",
    "RSI1",
)


def score_at(frame: pd.DataFrame, ts: pd.Timestamp) -> float | None:
    """Daily 10-point score using only rows on or before ts."""
    if ts not in frame.index:
        return None
    hist = frame.loc[:ts]
    if int(hist["Close"].notna().sum()) < MIN_VALID_BARS:
        return None
    window = hist.tail(40)
    if len(window) < 31:
        return None
    if any(col not in window.columns for col in _SCORE_FIELDS):
        return None
    tail = window.loc[:, list(_SCORE_FIELDS)].iloc[-2:]
    if not np.isfinite(tail.to_numpy(dtype=float)).all():
        return None
    try:
        divergence = detect_rsi_divergence(window)
        total, _details = _score_daily_snapshot(window, divergence)
    except Exception:
        return None
    if total is None or not np.isfinite(total):
        return None
    return float(total)


def eligible_at(frame: pd.DataFrame, ts: pd.Timestamp, min_dollar: float, date_added: pd.Timestamp | None) -> bool:
    """Point-in-time tradability. Uses the signal close only, never a future cap rank."""
    if date_added is not None and ts < date_added:
        return False
    if ts not in frame.index:
        return False
    hist = frame.loc[:ts]
    if int(hist["Close"].notna().sum()) < MIN_VALID_BARS:
        return False
    adv = hist["dollar_adv20"].iloc[-1]
    if not np.isfinite(adv) or float(adv) < min_dollar:
        return False
    close = hist["Close"].iloc[-1]
    return bool(np.isfinite(close) and float(close) > 0)


def select_names(scored: dict[str, float | None], threshold: float | None) -> list[str]:
    """threshold None keeps every scored (already eligible) name. Equal weight later."""
    picked = []
    for ticker, score in scored.items():
        if threshold is None:
            picked.append(ticker)
        elif score is not None and score >= threshold:
            picked.append(ticker)
    return sorted(picked)


def build_events(
    signal_indices: list[int],
    names_by_signal: dict[int, list[str]],
    hold: int,
    n_dates: int,
) -> list[dict]:
    """Enter at the close AFTER the signal. Exit hold sessions later, or roll."""
    entries = []
    for signal_idx in signal_indices:
        entry = signal_idx + 1
        exit_idx = entry + hold
        if entry >= n_dates or exit_idx >= n_dates:
            continue
        entries.append((signal_idx, entry, exit_idx))
    events = []
    for signal_idx, entry, _exit_idx in entries:
        events.append(
            {
                "idx": entry,
                "signal_idx": signal_idx,
                "names": list(names_by_signal.get(signal_idx, [])),
                "kind": "enter",
            }
        )
    if entries:
        events.append(
            {
                "idx": entries[-1][2],
                "signal_idx": None,
                "names": [],
                "kind": "liquidate",
            }
        )
    return events


def sleeve_signal_indices(
    n_dates: int,
    anchor: int,
    phase: int,
    hold: int,
    first_entry: int,
) -> list[int]:
    indices = []
    signal_idx = anchor + phase
    while signal_idx + 1 + hold < n_dates:
        if signal_idx + 1 >= first_entry:
            indices.append(signal_idx)
        signal_idx += hold
    return indices


def rebalance(cash, shares, last_price, raw_today, target_names, fee: FeeSchedule):
    equity = cash + sum(shares[n] * last_price[n] for n in list(shares) if n in last_price)
    if equity <= 0:
        return cash, {}, 0.0, 0.0, 0.0, [], equity, equity
    old_w = {n: shares[n] * last_price[n] / equity for n in shares if n in last_price}
    tradable = [n for n in target_names if n in raw_today and last_price.get(n, 0) > 0]
    new_w = {n: 1.0 / len(tradable) for n in tradable} if tradable else {}
    keys = set(old_w) | set(new_w)
    buys = sum(max(new_w.get(n, 0.0) - old_w.get(n, 0.0), 0.0) for n in keys)
    sells = sum(max(old_w.get(n, 0.0) - new_w.get(n, 0.0), 0.0) for n in keys)
    if buys < 1e-8 and sells < 1e-8:
        return cash, shares, 0.0, 0.0, 0.0, tradable if tradable else list(shares), equity, equity
    fee_rate = buys * fee.buy_rate + sells * fee.sell_rate
    equity_after = equity * (1.0 - fee_rate)
    if new_w:
        new_shares = {n: equity_after * w / last_price[n] for n, w in new_w.items()}
        new_cash = 0.0
    else:
        new_shares = {}
        new_cash = equity_after
    return new_cash, new_shares, buys, sells, fee_rate, tradable, equity, equity_after


def simulate(dates, raw_close: pd.DataFrame, events: list[dict], fee: FeeSchedule, initial_cash: float):
    """Buy-and-hold between rebalances. Marks use the session close; no bfill."""
    event_at: dict[int, list[dict]] = {}
    for event in events:
        event_at.setdefault(int(event["idx"]), []).append(event)
    names = list(raw_close.columns)
    values = raw_close.to_numpy(dtype=float)
    cash = float(initial_cash)
    shares: dict[str, float] = {}
    last_price: dict[str, float] = {}
    rows = []
    logs = []
    for i, dt in enumerate(dates):
        raw_today = set()
        row = values[i]
        for j, name in enumerate(names):
            price = row[j]
            if price == price and price > 0:
                last_price[name] = float(price)
                raw_today.add(name)
        equity_pre = cash + sum(shares[n] * last_price[n] for n in list(shares) if n in last_price)
        buy_notional = 0.0
        sell_notional = 0.0
        equity_post = equity_pre
        cash_post = cash
        if i in event_at:
            for event in event_at[i]:
                (
                    cash,
                    shares,
                    buys,
                    sells,
                    fee_rate,
                    tradable,
                    equity_pre,
                    equity_post,
                ) = rebalance(cash, shares, last_price, raw_today, event["names"], fee)
                cash_post = cash
                buy_notional += buys * equity_pre
                sell_notional += sells * equity_pre
                logs.append(
                    {
                        "idx": i,
                        "date": pd.Timestamp(dt),
                        "signal_idx": event.get("signal_idx"),
                        "kind": event.get("kind"),
                        "equity_pre": equity_pre,
                        "equity_post": equity_post,
                        "buys": buys,
                        "sells": sells,
                        "fee_rate": fee_rate,
                        "n_names": len(tradable),
                        "names": tradable,
                        "buy_notional": buys * equity_pre,
                        "sell_notional": sells * equity_pre,
                    }
                )
        else:
            cash_post = cash
        rows.append(
            {
                "nav_pre": equity_pre,
                "nav": equity_post,
                "cash": cash_post,
                "buy_notional": buy_notional,
                "sell_notional": sell_notional,
            }
        )
    frame = pd.DataFrame(rows, index=pd.DatetimeIndex(dates))
    return frame, logs


def _max_drawdown(nav: pd.Series) -> float:
    arr = nav.to_numpy(dtype=float)
    if len(arr) == 0 or not np.isfinite(arr).all():
        finite = arr[np.isfinite(arr)] if len(arr) else arr
        if len(finite) == 0:
            return float("nan")
        arr = finite
    peak = np.maximum.accumulate(arr)
    dd = arr / peak - 1.0
    return float(dd.min())


def _cagr(total_return: float, years: float) -> float:
    if not np.isfinite(total_return) or years <= 0 or total_return <= -1:
        return float("nan")
    return float((1.0 + total_return) ** (1.0 / years) - 1.0)


def _cohort_net(left: dict, right: dict) -> float:
    if left["equity_pre"] <= 0:
        return float("nan")
    if right["kind"] == "liquidate":
        if right["equity_post"] <= 0:
            return float("nan")
        return right["equity_post"] / left["equity_pre"] - 1.0
    if right["equity_pre"] <= 0:
        return float("nan")
    return right["equity_pre"] / left["equity_pre"] - 1.0


def _cohort_rows(logs: list[dict], bench_close: pd.Series, ew_pairs: dict[int, tuple[dict, dict]], dates) -> list[dict]:
    rows = []
    for left, right in zip(logs, logs[1:]):
        if left["kind"] == "liquidate":
            continue
        if left["equity_pre"] <= 0 or left["equity_post"] <= 0 or right["equity_pre"] <= 0:
            continue
        gross = right["equity_pre"] / left["equity_post"] - 1.0
        # Opening turnover fee plus the price path. The closing fee is the next
        # cohort's opening fee, so it is not charged again here. The final
        # liquidation has no following cohort, so that sell fee stays in the
        # last cohort. The product of (1 + net) along a sleeve equals that
        # sleeve's ending wealth divided by its starting cash.
        net = _cohort_net(left, right)
        b0 = float(bench_close.iloc[left["idx"]])
        b1 = float(bench_close.iloc[right["idx"]])
        bench_ret = b1 / b0 - 1.0 if b0 > 0 else float("nan")
        ew = ew_pairs.get(left["idx"])
        if ew is not None:
            ew_net = _cohort_net(ew[0], ew[1])
        else:
            ew_net = float("nan")
        signal_idx = left["signal_idx"]
        rows.append(
            {
                "signal_date": None if signal_idx is None else pd.Timestamp(dates[signal_idx]),
                "entry_date": pd.Timestamp(left["date"]),
                "exit_date": pd.Timestamp(right["date"]),
                "hold_sessions": int(right["idx"] - left["idx"]),
                "n_names": int(left["n_names"]),
                "names": "|".join(left["names"]),
                "gross_return": gross,
                "net_return": net,
                "benchmark_return": bench_ret,
                "excess_net": net - bench_ret if np.isfinite(bench_ret) else float("nan"),
                "beat_benchmark": bool(np.isfinite(bench_ret) and net > bench_ret + 1e-12),
                "ew_net_return": ew_net,
                "excess_vs_ew": net - ew_net if np.isfinite(ew_net) else float("nan"),
                "beat_ew": bool(np.isfinite(ew_net) and net > ew_net + 1e-12),
                "entry_fee_rate": left["fee_rate"],
                "exit_fee_rate": right["fee_rate"],
            }
        )
    return rows


def _window_stats(nav: pd.DataFrame, m: int, e: int, fee: FeeSchedule, initial: float) -> dict:
    sl = nav.iloc[m : e + 1]
    nav_end = float(nav["nav"].iloc[e])
    cumulative = nav_end / initial - 1.0
    invested = []
    one_ways = []
    fee_dollars = 0.0
    for i in range(m, e + 1):
        pre = float(nav["nav_pre"].iloc[i])
        post = float(nav["nav"].iloc[i])
        cash = float(nav["cash"].iloc[i])
        if post > 0:
            invested.append(max(0.0, 1.0 - cash / post))
        buy_n = float(nav["buy_notional"].iloc[i])
        sell_n = float(nav["sell_notional"].iloc[i])
        fee_dollars += buy_n * fee.buy_rate + sell_n * fee.sell_rate
        if pre > 0 and (buy_n + sell_n) > 0:
            one_ways.append(0.5 * (buy_n + sell_n) / pre)
    return {
        "cumulative_net": cumulative,
        "max_drawdown": _max_drawdown(nav["nav"]),
        "avg_invested_fraction": float(np.mean(invested)) if invested else float("nan"),
        "avg_one_way_turnover": float(np.mean(one_ways)) if one_ways else 0.0,
        "sum_one_way_turnover": float(np.sum(one_ways)) if one_ways else 0.0,
        "n_rebalances": len(one_ways),
        "fee_paid_over_start_nav": fee_dollars / initial if initial else float("nan"),
        "path_start_nav": float(nav["nav"].iloc[0]),
        "path_end_nav": nav_end,
        "_slice_rows": len(sl),
    }


def _cohort_stats(rows: list[dict]) -> dict:
    if not rows:
        return {
            "n_cohorts": 0,
            "n_cohorts_invested": 0,
            "mean_n_names": float("nan"),
            "median_n_names": float("nan"),
            "mean_gross_return": float("nan"),
            "mean_net_return": float("nan"),
            "mean_benchmark_return": float("nan"),
            "mean_excess_net": float("nan"),
            "median_excess_net": float("nan"),
            "win_rate_vs_benchmark": float("nan"),
            "mean_excess_vs_ew": float("nan"),
            "win_rate_vs_ew": float("nan"),
        }
    n_names = np.array([r["n_names"] for r in rows], dtype=float)
    gross = np.array([r["gross_return"] for r in rows], dtype=float)
    net = np.array([r["net_return"] for r in rows], dtype=float)
    bench = np.array([r["benchmark_return"] for r in rows], dtype=float)
    excess = net - bench
    ew_excess = np.array([r["excess_vs_ew"] for r in rows], dtype=float)
    return {
        "n_cohorts": len(rows),
        "n_cohorts_invested": int(np.sum(n_names > 0)),
        "mean_n_names": float(np.mean(n_names)),
        "median_n_names": float(np.median(n_names)),
        "mean_gross_return": float(np.nanmean(gross)),
        "mean_net_return": float(np.nanmean(net)),
        "mean_benchmark_return": float(np.nanmean(bench)),
        "mean_excess_net": float(np.nanmean(excess)),
        "median_excess_net": float(np.nanmedian(excess)),
        "win_rate_vs_benchmark": float(np.mean([r["beat_benchmark"] for r in rows])),
        "mean_excess_vs_ew": float(np.nanmean(ew_excess)),
        "win_rate_vs_ew": float(np.mean([r["beat_ew"] for r in rows])),
    }


def benchmark_nav(dates, close: pd.Series, m: int, e: int, fee: FeeSchedule) -> pd.Series:
    """Buy-and-hold ETF from the first strategy entry through the last exit."""
    nav = pd.Series(1.0, index=pd.DatetimeIndex(dates), dtype=float)
    px = close.astype(float)
    p0 = float(px.iloc[m])
    path = px.iloc[m : e + 1] / p0 * (1.0 - fee.buy_rate)
    path = path.copy()
    path.iloc[-1] = float(path.iloc[-1]) * (1.0 - fee.sell_rate)
    nav.iloc[m : e + 1] = path.to_numpy()
    if e + 1 < len(nav):
        nav.iloc[e + 1 :] = float(path.iloc[-1])
    return nav


def _combine(frames: list[pd.DataFrame]) -> pd.DataFrame:
    nav = sum(frame["nav"] for frame in frames)
    nav_pre = sum(frame["nav_pre"] for frame in frames)
    cash = sum(frame["cash"] for frame in frames)
    buy = sum(frame["buy_notional"] for frame in frames)
    sell = sum(frame["sell_notional"] for frame in frames)
    return pd.DataFrame(
        {
            "nav": nav,
            "nav_pre": nav_pre,
            "cash": cash,
            "buy_notional": buy,
            "sell_notional": sell,
        }
    )


def _extreme_moves(close_panel: pd.DataFrame, m: int, e: int) -> list[dict]:
    window = close_panel.iloc[m : e + 1]
    moves = []
    rets = window.pct_change()
    for ticker in rets.columns:
        series = rets[ticker]
        hits = series[series.abs() > 0.5]
        for ts, value in hits.items():
            if np.isfinite(value):
                moves.append({"ticker": ticker, "date": pd.Timestamp(ts), "return": float(value)})
    moves.sort(key=lambda item: abs(item["return"]), reverse=True)
    return moves


def run_market(market: str, years: int, cache_dir: Path) -> dict:
    universe, meta = load_universe(market)
    block = meta["market_block"]
    fee = FEE_SCHEDULES[market]
    end = pd.Timestamp(pd.Timestamp.now(tz="UTC").date()) + pd.Timedelta(days=1)
    start = end - pd.DateOffset(years=years, months=WARMUP_MONTHS)
    bench_ticker = block["benchmark_etf"]
    ref_ticker = block["benchmark_index_reference"]
    symbols = [item.ticker for item in universe]
    download_list = list(dict.fromkeys(symbols + [bench_ticker, ref_ticker]))
    raw_frames, missing = download_closes(download_list, start, end, cache_dir / market)

    benchmark_label = bench_ticker
    benchmark_note = "Tradable ETF, adjusted close, one round-trip fee on the cumulative path."
    if bench_ticker not in raw_frames or len(raw_frames[bench_ticker]) < 300:
        if ref_ticker in raw_frames and len(raw_frames[ref_ticker]) >= 300:
            bench_ticker = ref_ticker
            benchmark_label = ref_ticker
            benchmark_note = (
                f"ETF download failed. Fell back to {ref_ticker}, a price index. "
                "The same fee schedule is still applied once on the cumulative path "
                "as a hypothetical tradable proxy and is labeled as such."
            )
        else:
            raise RuntimeError(f"{market}: benchmark {block['benchmark_etf']} unavailable")

    ind_frames = {}
    too_short = []
    for ticker in symbols:
        frame = raw_frames.get(ticker)
        if frame is None:
            continue
        if len(frame) < MIN_VALID_BARS:
            too_short.append(ticker)
            continue
        try:
            ind_frames[ticker] = attach_indicators(frame)
        except Exception as exc:
            print(f"[WARN] indicators failed {ticker}: {exc}")
            missing.append(ticker)

    bench_clean = clean_ohlcv(raw_frames[bench_ticker])
    master = pd.DatetimeIndex(bench_clean.index).sort_values().unique()
    if len(master) < MIN_VALID_BARS + HOLD_SESSIONS["3M"] + 21:
        raise RuntimeError(f"{market}: benchmark history too short ({len(master)} sessions)")
    if len(ind_frames) < 15:
        raise RuntimeError(
            f"{market}: only {len(ind_frames)} names had enough history "
            f"(missing {len(set(missing))}). Refusing to treat an empty book as a result."
        )

    close_panel = pd.DataFrame({ticker: ind_frames[ticker]["Close"] for ticker in ind_frames})
    close_panel = close_panel.reindex(master)
    bench_close = bench_clean["Close"].reindex(master)
    if bench_close.isna().all():
        raise RuntimeError(f"{market}: benchmark closes did not align")
    # Master calendar is the benchmark's own sessions, so its close should be complete.
    if int(bench_close.notna().sum()) < len(master) - 2:
        bench_close = bench_close.ffill(limit=2)
    ref_close = None
    if ref_ticker in raw_frames and ref_ticker != bench_ticker:
        ref_close = clean_ohlcv(raw_frames[ref_ticker])["Close"].reindex(master)

    window_start = master[-1] - pd.DateOffset(years=years)
    first_entry = int(master.searchsorted(pd.Timestamp(window_start)))
    first_entry = min(max(first_entry, 1), len(master) - 1)
    anchor_seed = max(0, first_entry - 1)
    anchor = anchor_seed - (anchor_seed % 21)

    min_dollar = MIN_DOLLAR_ADV20[market]
    added = {item.ticker: item.date_added for item in universe}
    names = {item.ticker: item.name for item in universe}

    def targets_for(signal_indices: list[int]) -> dict[str, dict[int, list[str]]]:
        grouped = {key: {} for key in ("score_ge_8", "score_ge_5_5", "equal_weight")}
        eligible_counts = []
        for n_sig, signal_idx in enumerate(signal_indices):
            if n_sig % 5 == 0:
                print(f"[SCORE] {market} signal {n_sig + 1}/{len(signal_indices)}", flush=True)
            ts = pd.Timestamp(master[signal_idx])
            scored: dict[str, float | None] = {}
            n_eligible = 0
            for ticker, frame in ind_frames.items():
                if not eligible_at(frame, ts, min_dollar, added.get(ticker)):
                    continue
                n_eligible += 1
                scored[ticker] = score_at(frame, ts)
            eligible_counts.append(n_eligible)
            grouped["score_ge_8"][signal_idx] = select_names(scored, SCORE_STRICT)
            grouped["score_ge_5_5"][signal_idx] = select_names(scored, SCORE_LOOSE)
            grouped["equal_weight"][signal_idx] = select_names(scored, None)
        return grouped, eligible_counts

    horizons = {}
    # Score each distinct signal once across sleeves.
    all_signal_indices = set()
    sleeve_plan = {}
    for horizon, hold in HOLD_SESSIONS.items():
        sleeves = []
        for phase_i in range(N_SLEEVES[horizon]):
            phase = phase_i * HOLD_SESSIONS["1M"]
            sigs = sleeve_signal_indices(len(master), anchor, phase, hold, first_entry)
            sleeves.append(sigs)
            all_signal_indices.update(sigs)
        sleeve_plan[horizon] = sleeves

    print(f"[SCORE] {market}: scoring {len(all_signal_indices)} signal dates x {len(ind_frames)} names")
    grouped_targets, eligible_counts = targets_for(sorted(all_signal_indices))

    moves_holder = {"moves": []}
    for horizon, hold in HOLD_SESSIONS.items():
        groups = {}
        navs = {}
        bounds = None
        ew_pairs_by_sleeve = []
        # Equal-weight first so score groups can compare cohort-by-cohort.
        for group_name in ("equal_weight", "score_ge_8", "score_ge_5_5"):
            sleeve_frames = []
            sleeve_logs = []
            initial_each = 1.0 / N_SLEEVES[horizon]
            for sleeve_i, sigs in enumerate(sleeve_plan[horizon]):
                events = build_events(sigs, grouped_targets[group_name], hold, len(master))
                frame, logs = simulate(master, close_panel, events, fee, initial_each)
                sleeve_frames.append(frame)
                for log in logs:
                    log["sleeve"] = sleeve_i
                sleeve_logs.append(logs)
            combined = _combine(sleeve_frames)
            if group_name == "equal_weight":
                nonempty = [logs for logs in sleeve_logs if logs]
                if not nonempty:
                    raise RuntimeError(f"{market} {horizon}: no rebalance dates in the window")
                for logs in sleeve_logs:
                    pairs = {}
                    for left, right in zip(logs, logs[1:]):
                        pairs[left["idx"]] = (left, right)
                    ew_pairs_by_sleeve.append(pairs)
                first_idx = min(logs[0]["idx"] for logs in nonempty)
                last_idx = max(logs[-1]["idx"] for logs in nonempty)
                bounds = (first_idx, last_idx)
            m, e = bounds
            cohorts = []
            for logs, ew_pairs in zip(sleeve_logs, ew_pairs_by_sleeve):
                for row in _cohort_rows(logs, bench_close, ew_pairs, master):
                    row["sleeve"] = logs[0]["sleeve"] if logs else None
                    cohorts.append(row)
            window = _window_stats(combined, m, e, fee, 1.0)
            years_span = (pd.Timestamp(master[e]) - pd.Timestamp(master[m])).days / 365.25
            bench_path = benchmark_nav(master, bench_close, m, e, fee)
            bench_cum = float(bench_path.iloc[-1] - 1.0)
            ref_gross = None
            if ref_close is not None and np.isfinite(ref_close.iloc[m]) and np.isfinite(ref_close.iloc[e]):
                ref_gross = float(ref_close.iloc[e] / ref_close.iloc[m] - 1.0)
            cohort_part = _cohort_stats(cohorts)
            stats = {
                **cohort_part,
                **{k: v for k, v in window.items() if not k.startswith("_")},
                "cagr_net": _cagr(window["cumulative_net"], years_span),
                "benchmark_cumulative_net": bench_cum,
                "benchmark_cagr_net": _cagr(bench_cum, years_span),
                "benchmark_max_drawdown": _max_drawdown(bench_path),
                "excess_cumulative": window["cumulative_net"] - bench_cum,
                "excess_cagr": _cagr(window["cumulative_net"], years_span) - _cagr(bench_cum, years_span),
                "annualized_one_way_turnover": (
                    window["sum_one_way_turnover"] / years_span if years_span > 0 else float("nan")
                ),
                "start": pd.Timestamp(master[m]),
                "end": pd.Timestamp(master[e]),
                "years": years_span,
                "reference_index_gross": ref_gross,
            }
            # Equal-weight cumulative is filled after all groups exist.
            groups[group_name] = {"stats": stats, "cohorts": cohorts}
            navs[group_name] = combined["nav"]
        ew_cum = groups["equal_weight"]["stats"]["cumulative_net"]
        for group_name, payload in groups.items():
            payload["stats"]["equal_weight_cumulative_net"] = ew_cum
            payload["stats"]["excess_cumulative_vs_ew"] = payload["stats"]["cumulative_net"] - ew_cum
        navs["benchmark_etf"] = benchmark_nav(master, bench_close, bounds[0], bounds[1], fee)
        if not moves_holder["moves"]:
            moves_holder["moves"] = _extreme_moves(close_panel, bounds[0], bounds[1])
        horizons[horizon] = {"groups": groups, "navs": navs, "hold_sessions": hold}

    coverage = {
        "universe_size": len(universe),
        "downloaded": len(ind_frames),
        "missing_or_failed": sorted(set(missing)),
        "too_short": too_short,
        "median_eligible_names": float(np.median(eligible_counts)) if eligible_counts else 0.0,
        "mean_eligible_names": float(np.mean(eligible_counts)) if eligible_counts else 0.0,
        "benchmark": benchmark_label,
        "benchmark_note": benchmark_note,
        "reference_index": ref_ticker if ref_close is not None else None,
        "master_sessions": int(len(master)),
        "master_start": pd.Timestamp(master[0]),
        "master_end": pd.Timestamp(master[-1]),
        "extreme_daily_moves_over_50pct": len(moves_holder["moves"]),
        "extreme_examples": moves_holder["moves"][:8],
        "snapshot_as_of": meta["manifest"].get("as_of"),
        "snapshot_source": block.get("source"),
        "names": names,
    }
    return {
        "market": market,
        "fee": fee,
        "coverage": coverage,
        "horizons": horizons,
    }


def _pct(value) -> str:
    if value is None or not np.isfinite(value):
        return "n/a"
    return f"{value * 100:.2f}%"


def _pct_fee(value) -> str:
    if value is None or not np.isfinite(value):
        return "n/a"
    return f"{value * 100:.4f}%"


def _num(value) -> str:
    if value is None or not np.isfinite(value):
        return "n/a"
    return f"{value:.2f}"


def _beat_phrase(excess) -> str:
    if excess is None or not np.isfinite(excess):
        return "could not be compared"
    if excess > 0:
        return "beat"
    if excess < 0:
        return "trailed"
    return "matched"


def render_summary(results: dict) -> str:
    lines = []
    lines.append("# Close-only 10-point score backtest")
    lines.append("")
    lines.append(
        "This is a short research window, not a final verdict on the live score. "
        "A different sample, a point-in-time membership history, or a wider cost "
        "assumption can change the sign."
    )
    lines.append("")
    lines.append("## Did score ≥ 8 beat the benchmark after fees?")
    lines.append("")
    for market, payload in results["markets"].items():
        if "error" in payload:
            lines.append(f"- **{market}**: not run ({payload['error']}).")
            continue
        for horizon, horizon_payload in payload["horizons"].items():
            stats = horizon_payload["groups"]["score_ge_8"]["stats"]
            loose = horizon_payload["groups"]["score_ge_5_5"]["stats"]
            verb = _beat_phrase(stats["excess_cumulative"])
            caution = ""
            if np.isfinite(stats["mean_n_names"]) and stats["mean_n_names"] < 8:
                caution += (
                    f" The ≥ 8 book averaged only {stats['mean_n_names']:.1f} names, "
                    "so the cumulative figure is a concentrated outcome."
                )
            if np.isfinite(stats["avg_invested_fraction"]) and stats["avg_invested_fraction"] < 0.9:
                why = "cash when nothing qualified"
                if horizon == "3M":
                    why += ", plus the sleeve stagger at the ends of the window"
                caution += (
                    f" Average invested fraction was {_pct(stats['avg_invested_fraction'])} ({why})."
                )
            lines.append(
                f"- **{market} {horizon}**: score ≥ 8 **{verb}** the {payload['coverage']['benchmark']} "
                f"benchmark after the labeled fees. Cumulative net {_pct(stats['cumulative_net'])} "
                f"versus benchmark {_pct(stats['benchmark_cumulative_net'])} "
                f"(excess {_pct(stats['excess_cumulative'])}). "
                f"Win rate of cohorts versus the benchmark price change over the same entry and exit: "
                f"{_pct(stats['win_rate_vs_benchmark'])}. "
                f"Versus the equal-weight universe, cumulative excess was "
                f"{_pct(stats['excess_cumulative_vs_ew'])} and cohort win rate was "
                f"{_pct(stats['win_rate_vs_ew'])}. "
                f"Mean cohort excess versus the benchmark was {_pct(stats['mean_excess_net'])}. "
                f"Score ≥ 5.5 cumulative excess versus the same benchmark was "
                f"{_pct(loose['excess_cumulative'])}.{caution}"
            )
    lines.append("")
    lines.append("## Results")
    lines.append("")
    lines.append(
        "Cumulative figures compound the stitched account from cash, including every "
        "rebalance fee exactly once. The 3-month account is three sleeves started 21 "
        "sessions apart, so it is only partly invested for the first and last 42 sessions; "
        "average invested fraction is in the table. That cash does not remove a completed "
        "cohort from the win rate. Along one sleeve, the product of (1 + cohort net return) "
        "equals the sleeve's ending wealth divided by its starting cash. "
        "Annualized one-way turnover near 1,000% means the selected names are replaced "
        "about once a month; 100% means the book is replaced about once a year."
    )
    lines.append("")
    lines.append(
        "| Market | Horizon | Group | Window | Cohorts (invested) | Avg names | Cum net | Benchmark cum net | Excess cum | "
        "Mean cohort excess | Win rate | Max DD | Ann. one-way turnover | Avg invested | Fee / start NAV |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for market, payload in results["markets"].items():
        if "error" in payload:
            continue
        bench = payload["coverage"]["benchmark"]
        for horizon, horizon_payload in payload["horizons"].items():
            for group_name, label in (
                ("score_ge_8", "score ≥ 8"),
                ("score_ge_5_5", "score ≥ 5.5"),
                ("equal_weight", "equal-weight universe"),
            ):
                stats = horizon_payload["groups"][group_name]["stats"]
                window = f"{pd.Timestamp(stats['start']).date()} → {pd.Timestamp(stats['end']).date()}"
                lines.append(
                    "| {market} | {horizon} | {label} | {window} | {n} ({inv}) | {names} | {cum} | {bcum} | {ex} | {mex} | {win} | {dd} | {turn} | {invfrac} | {fee} |".format(
                        market=market,
                        horizon=horizon,
                        label=label,
                        window=window,
                        n=stats["n_cohorts"],
                        inv=stats["n_cohorts_invested"],
                        names=_num(stats["mean_n_names"]),
                        cum=_pct(stats["cumulative_net"]),
                        bcum=_pct(stats["benchmark_cumulative_net"]),
                        ex=_pct(stats["excess_cumulative"]),
                        mex=_pct(stats["mean_excess_net"]),
                        win=_pct(stats["win_rate_vs_benchmark"]),
                        dd=_pct(stats["max_drawdown"]),
                        turn=_pct(stats["annualized_one_way_turnover"]),
                        invfrac=_pct(stats["avg_invested_fraction"]),
                        fee=_pct(stats["fee_paid_over_start_nav"]),
                    )
                )
            lines.append(
                f"| {market} | {horizon} | benchmark {bench} |  |  |  | "
                f"{_pct(horizon_payload['groups']['score_ge_8']['stats']['benchmark_cumulative_net'])} |  |  |  |  | "
                f"{_pct(horizon_payload['groups']['score_ge_8']['stats']['benchmark_max_drawdown'])} |  | 100% | one round trip |"
            )
    lines.append("")
    lines.append("### Equal-weight universe (same dates, same fee model)")
    lines.append("")
    lines.append("| Market | Horizon | Group | Cum excess vs equal-weight | Cohort win rate vs equal-weight |")
    lines.append("| --- | --- | --- | --- | --- |")
    for market, payload in results["markets"].items():
        if "error" in payload:
            continue
        for horizon, horizon_payload in payload["horizons"].items():
            for group_name, label in (("score_ge_8", "score ≥ 8"), ("score_ge_5_5", "score ≥ 5.5")):
                stats = horizon_payload["groups"][group_name]["stats"]
                lines.append(
                    f"| {market} | {horizon} | {label} | {_pct(stats['excess_cumulative_vs_ew'])} | {_pct(stats['win_rate_vs_ew'])} |"
                )
    lines.append("")
    lines.append("## Definitions")
    lines.append("")
    lines.append(
        "- **Score.** Daily BOLL → MACD → KDJ → RSI 10-point snapshot from `analyzer.py` "
        f"(BOLL {BOLL_PERIOD}/{BOLL_STD}, MACD {MACD_FAST}/{MACD_SLOW}/{MACD_SIGNAL}, "
        f"KDJ {KDJ_N}/{KDJ_M1}/{KDJ_M2}, RSI {','.join(str(p) for p in RSI_PERIODS)}). "
        "Point caps are BOLL 2, MACD 3, KDJ 3, RSI 2. The weekly scorer is a different "
        "point scale and is not in this test. Thresholds are ≥ 8 and ≥ 5.5, matching the live page. "
        "≥ 5.5 includes names that also score ≥ 8."
    )
    lines.append(
        "- **No look-ahead.** The universe is the frozen snapshot in `backtest/universes/`, "
        "not the live TradingView top-25 screen. US names are ineligible before the Wikipedia "
        "date-added. Liquidity is the trailing 20-session average of close×volume on the signal "
        f"date (floor {int(MIN_DOLLAR_ADV20['US']):,} USD or HKD). A name also needs "
        f"{MIN_VALID_BARS} completed bars so the EMA/KDJ recursion is warm. The live scanner "
        "requires 36 bars inside a 6-month download; 120 is a stricter warmup, not a new formula. "
        "The book is filled at the next session's close. High and low of each completed daily bar "
        "are read because the existing KDJ and RSI-divergence rules use them. No future bar is read."
    )
    lines.append(
        "- **Prices.** Yahoo adjusted daily OHLC (`auto_adjust=True`). Close-to-close total return, "
        "local currency. This is not the raw exchange print after a later split or dividend."
    )
    lines.append(
        "- **Holds.** 21 and 63 benchmark sessions, about one and three months. Non-overlapping "
        "inside each sleeve. Three-month results stagger three sleeves."
    )
    lines.append(
        "- **Benchmark.** US primary is SPY; HK primary is 2800.HK (Tracker Fund). "
        "Cumulative benchmark return is buy-and-hold between the strategy's first entry close "
        "and last exit close, minus one round trip on that schedule. Cohort win rate compares "
        "each strategy hold with the benchmark's **price** change over those same closes "
        "(the ETF is not charged a fresh round trip on every cohort). "
        "`^GSPC` / `^HSI`, when present, are price-index references only."
    )
    lines.append(
        "- **Equal-weight.** Every name that passes the same date's history and liquidity tests, "
        "ignoring the score. Same rebalance dates and the same fee-on-turnover model."
    )
    lines.append(
        "- **Cohort net return.** Price change of that hold, after the fee to enter it. "
        "The fee to leave is the next hold's entry fee, except the last hold, which also "
        "pays the final sale. A cash cohort (nothing qualified) has return 0."
    )
    lines.append(
        "- **Win rate.** Share of cohorts whose net return exceeds the comparison return. "
        "Versus the ETF, the comparison is the ETF price change between the same closes, "
        "not a fresh ETF round trip each month. Versus equal-weight, both sides use this "
        "same net-of-actual-turnover definition. Ties are not wins."
    )
    lines.append(
        "- **Turnover.** On a rebalance, one-way turnover is "
        "`0.5 * (bought weight + sold weight)` measured against portfolio equity that day. "
        "Annualized turnover sums those fractions and divides by the window length in years. "
        "Going from cash to fully invested is 0.5 one-way; replacing the whole book is 1.0."
    )
    lines.append(
        "- **Max drawdown.** Peak-to-trough of the fee-inclusive equity curve, including the "
        "flat cash periods outside the holds (those flats do not deepen the drawdown)."
    )
    lines.append(
        "- **Survivorship.** The frozen snapshot omits companies that left the S&P 500 or "
        "Hang Seng before 2026-12-03. Those names are absent, which biases both the score "
        "groups and the equal-weight universe upward versus a true historical membership "
        "list. SPY and 2800.HK still reflect the historical index, including names that later dropped out."
    )
    lines.append("")
    lines.append("## Fee assumptions")
    lines.append("")
    lines.append("These are conservative public-schedule stand-ins. They are not this user's brokerage costs.")
    lines.append("")
    for market, payload in results["markets"].items():
        if "error" in payload:
            fee = FEE_SCHEDULES[market]
        else:
            fee = payload["fee"]
        lines.append(
            f"- **{market}** buy {_pct_fee(fee.buy_rate)} / sell {_pct_fee(fee.sell_rate)} of traded notional. {fee.notes}"
        )
    lines.append("")
    lines.append("## Coverage")
    lines.append("")
    for market, payload in results["markets"].items():
        if "error" in payload:
            lines.append(f"- **{market}**: {payload['error']}")
            continue
        cov = payload["coverage"]
        lines.append(
            f"- **{market}**: snapshot {cov['snapshot_as_of']} from {cov['snapshot_source']}. "
            f"Universe {cov['universe_size']}, scored with history {cov['downloaded']}, "
            f"missing/failed {len(cov['missing_or_failed'])}, shorter than {MIN_VALID_BARS} bars {len(cov['too_short'])}. "
            f"Median eligible names per signal {cov['median_eligible_names']:.1f}. "
            f"Benchmark {cov['benchmark']}. {cov['benchmark_note']} "
            f"Master calendar {pd.Timestamp(cov['master_start']).date()} → {pd.Timestamp(cov['master_end']).date()} "
            f"({cov['master_sessions']} sessions). "
            f"Daily moves larger than 50% while the window was open: {cov['extreme_daily_moves_over_50pct']}."
        )
        if cov["extreme_examples"]:
            examples = ", ".join(
                f"{item['ticker']} {pd.Timestamp(item['date']).date()} {_pct(item['return'])}"
                for item in cov["extreme_examples"][:5]
            )
            lines.append(f"  Largest absolute daily moves (kept in the test): {examples}.")
        if cov["missing_or_failed"]:
            shown = ", ".join(cov["missing_or_failed"][:20])
            extra = len(cov["missing_or_failed"]) - 20
            suffix = f" (+{extra} more)" if extra > 0 else ""
            lines.append(f"  Missing tickers: {shown}{suffix}.")
    lines.append("")
    lines.append("## What this does not change")
    lines.append("")
    lines.append(
        "The live site, `index.html`, the daily/weekly scanner thresholds, and "
        "`update_radar.yml` are outside this backtest. Nothing here is a trading instruction."
    )
    lines.append("")
    return "\n".join(lines) + "\n"


def _jsonable(value):
    if isinstance(value, FeeSchedule):
        return {
            "market": value.market,
            "buy_rate": value.buy_rate,
            "sell_rate": value.sell_rate,
            "components": value.components,
            "notes": value.notes,
        }
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, (np.floating, float)):
        value = float(value)
        return value if np.isfinite(value) else None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items() if k != "names"}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def write_outputs(results: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = render_summary(results)
    (out_dir / "summary.md").write_text(summary, encoding="utf-8")
    public = {
        "generated_at": results["generated_at"],
        "years_requested": results["years_requested"],
        "indicator_params": results["indicator_params"],
        "markets": {},
    }
    cohort_path = out_dir / "cohorts.csv"
    nav_path = out_dir / "nav.csv"
    cohort_fields = [
        "market",
        "horizon",
        "group",
        "sleeve",
        "signal_date",
        "entry_date",
        "exit_date",
        "hold_sessions",
        "n_names",
        "names",
        "gross_return",
        "net_return",
        "benchmark_return",
        "excess_net",
        "beat_benchmark",
        "ew_net_return",
        "excess_vs_ew",
        "beat_ew",
        "entry_fee_rate",
        "exit_fee_rate",
    ]
    with cohort_path.open("w", encoding="utf-8", newline="") as cohort_file, nav_path.open(
        "w", encoding="utf-8", newline=""
    ) as nav_file:
        cohort_writer = csv.DictWriter(cohort_file, fieldnames=cohort_fields)
        cohort_writer.writeheader()
        nav_writer = csv.DictWriter(nav_file, fieldnames=["date", "market", "horizon", "series", "nav"])
        nav_writer.writeheader()
        for market, payload in results["markets"].items():
            if "error" in payload:
                public["markets"][market] = {"error": payload["error"]}
                continue
            public["markets"][market] = {
                "fee": _jsonable(payload["fee"]),
                "coverage": _jsonable(payload["coverage"]),
                "horizons": {},
            }
            for horizon, horizon_payload in payload["horizons"].items():
                public["markets"][market]["horizons"][horizon] = {}
                for group_name, group_payload in horizon_payload["groups"].items():
                    public["markets"][market]["horizons"][horizon][group_name] = _jsonable(group_payload["stats"])
                    for row in group_payload["cohorts"]:
                        out_row = {"market": market, "horizon": horizon, "group": group_name}
                        for key in cohort_fields:
                            if key in out_row:
                                continue
                            value = row.get(key)
                            if isinstance(value, pd.Timestamp):
                                value = value.strftime("%Y-%m-%d")
                            out_row[key] = value
                        cohort_writer.writerow(out_row)
                for series_name, series in horizon_payload["navs"].items():
                    for ts, value in series.items():
                        nav_writer.writerow(
                            {
                                "date": pd.Timestamp(ts).strftime("%Y-%m-%d"),
                                "market": market,
                                "horizon": horizon,
                                "series": series_name,
                                "nav": f"{float(value):.8f}",
                            }
                        )
    (out_dir / "summary.json").write_text(json.dumps(public, indent=2), encoding="utf-8")
    print(f"[OK] wrote {out_dir / 'summary.md'}")


def self_check() -> None:
    """Network-free checks: live thresholds, causal score, fees, and portfolio math."""
    analyzer_text = (ROOT / "analyzer.py").read_text(encoding="utf-8")
    scanner_text = (ROOT / "daily_scanner.py").read_text(encoding="utf-8")
    if "total_score >= 8.0" not in analyzer_text or "elif total_score >= 5.5" not in analyzer_text:
        raise AssertionError("live 8.0 / 5.5 cutoffs not found in analyzer.py")
    if "MIN_PUBLIC_SCORE = 5.5" not in scanner_text:
        raise AssertionError("MIN_PUBLIC_SCORE drifted from 5.5")
    if SCORE_STRICT != 8.0 or SCORE_LOOSE != 5.5:
        raise AssertionError("backtest thresholds drifted")

    hk = FEE_SCHEDULES["HK"]
    us = FEE_SCHEDULES["US"]
    if abs(hk.buy_rate - 0.002205) > 1e-12 or abs(hk.sell_rate - hk.buy_rate) > 1e-12:
        raise AssertionError(f"unexpected HK fee {hk.buy_rate}")
    if abs(us.buy_rate - 0.0005) > 1e-12 or abs(us.sell_rate - 0.00053) > 1e-12:
        raise AssertionError(f"unexpected US fee {us.buy_rate} {us.sell_rate}")

    rng = np.random.default_rng(0)
    n = 250
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    high = close * (1 + rng.uniform(0, 0.01, n))
    low = close * (1 - rng.uniform(0, 0.01, n))
    opened = close * (1 + rng.normal(0, 0.002, n))
    volume = rng.integers(1_000_000, 2_000_000, n).astype(float)
    idx = pd.bdate_range("2020-01-01", periods=n)
    frame = pd.DataFrame(
        {"Open": opened, "High": high, "Low": low, "Close": close, "Volume": volume},
        index=idx,
    )
    cut = 200
    full = attach_indicators(frame)
    prefix = attach_indicators(frame.iloc[:cut])
    ts = idx[cut - 1]
    for col in ("BOLL_MID", "DIF", "DEA", "K", "D", "RSI1"):
        a = float(full.loc[ts, col])
        b = float(prefix.loc[ts, col])
        if not np.isfinite(a) or abs(a - b) > 1e-8:
            raise AssertionError(f"look-ahead in {col}: full {a} prefix {b}")
    score_full = score_at(full, ts)
    score_prefix = score_at(prefix, ts)
    if score_full is None or score_full != score_prefix:
        raise AssertionError(f"score mismatch {score_full} vs {score_prefix}")
    direct = _score_daily_snapshot(prefix.tail(40), detect_rsi_divergence(prefix.tail(40)))[0]
    if float(direct) != score_full:
        raise AssertionError("wrapper diverged from analyzer._score_daily_snapshot")
    # A future row must not change the score at ts.
    if score_at(full, ts) != score_at(full.iloc[: cut + 30], ts):
        raise AssertionError("later rows changed an earlier score")

    picked = select_names({"AAA": 8.0, "BBB": 7.9, "CCC": 5.5, "DDD": None}, SCORE_STRICT)
    if picked != ["AAA"]:
        raise AssertionError(picked)
    picked_loose = select_names({"AAA": 8.0, "BBB": 7.9, "CCC": 5.5, "DDD": 5.4}, SCORE_LOOSE)
    if picked_loose != ["AAA", "BBB", "CCC"]:
        raise AssertionError(picked_loose)

    events = build_events([10], {10: ["A"]}, 21, 100)
    if [event["idx"] for event in events] != [11, 32]:
        raise AssertionError(f"fill timing drifted: {events}")
    if events[0]["kind"] != "enter" or events[1]["kind"] != "liquidate":
        raise AssertionError("event kinds drifted")

    toy_fee = FeeSchedule("TOY", 0.01, 0.02, {}, "unit test")
    dates = pd.bdate_range("2021-01-01", periods=6)
    # Hold from index 1 to index 4 (3 sessions). A +10%, B flat → equal-weight +5%.
    raw = pd.DataFrame(
        {
            "A": [100.0, 100.0, 110.0, 110.0, 110.0, 110.0],
            "B": [50.0, 50.0, 50.0, 50.0, 50.0, 50.0],
        },
        index=dates,
    )
    toy_events = [
        {"idx": 1, "signal_idx": 0, "names": ["A", "B"], "kind": "enter"},
        {"idx": 4, "signal_idx": None, "names": [], "kind": "liquidate"},
    ]
    nav, logs = simulate(dates, raw, toy_events, toy_fee, 1.0)
    expected = (1 - 0.01) * 1.05 * (1 - 0.02)
    if abs(float(nav["nav"].iloc[-1]) - expected) > 1e-9:
        raise AssertionError(f"nav {float(nav['nav'].iloc[-1])} != {expected}")
    if abs(logs[1]["equity_post"] / logs[0]["equity_pre"] - expected) > 1e-9:
        raise AssertionError("cohort net does not match the round trip")
    gross = logs[1]["equity_pre"] / logs[0]["equity_post"] - 1
    if abs(gross - 0.05) > 1e-9:
        raise AssertionError(f"gross {gross}")
    # No backfill: a name with no print on the entry day is not bought.
    sparse = raw.copy()
    sparse.loc[dates[1], "B"] = np.nan
    _nav2, logs2 = simulate(dates, sparse, toy_events, toy_fee, 1.0)
    if logs2[0]["names"] != ["A"]:
        raise AssertionError(f"bought a name with no close: {logs2[0]['names']}")
    # Cash when nothing qualifies stays at 1.
    cash_events = [
        {"idx": 1, "signal_idx": 0, "names": [], "kind": "enter"},
        {"idx": 4, "signal_idx": None, "names": [], "kind": "liquidate"},
    ]
    nav3, logs3 = simulate(dates, raw, cash_events, toy_fee, 1.0)
    if abs(float(nav3["nav"].iloc[-1]) - 1.0) > 1e-12 or logs3[0]["fee_rate"] != 0:
        raise AssertionError("empty book charged a fee or drifted")
    print("[OK] self-check passed")


def _parse_markets(raw: str) -> list[str]:
    parts = [p.strip().upper() for p in raw.split(",") if p.strip()]
    if not parts or any(p not in {"US", "HK"} for p in parts):
        raise SystemExit("markets must be US, HK, or US,HK")
    # Preserve order, drop duplicates.
    seen = []
    for part in parts:
        if part not in seen:
            seen.append(part)
    return seen


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Close-only backtest of the live daily 10-point score")
    parser.add_argument("--self-check", action="store_true", help="Run network-free checks and exit")
    parser.add_argument("--years", type=int, default=2, help="Completed-hold window length (1-5). Default 2.")
    parser.add_argument("--markets", default="US,HK", help="US, HK, or US,HK")
    parser.add_argument("--out", default=str(ROOT / "backtest" / "results"))
    parser.add_argument("--cache", default=str(ROOT / "backtest" / "data_cache"))
    args = parser.parse_args(argv)
    if args.self_check:
        self_check()
        return 0
    if args.years < 1 or args.years > 5:
        raise SystemExit("years must be an integer from 1 to 5")
    markets = _parse_markets(args.markets)
    cache_dir = Path(args.cache)
    results = {
        "generated_at": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
        "years_requested": args.years,
        "indicator_params": {
            "boll_period": BOLL_PERIOD,
            "boll_std": BOLL_STD,
            "macd": [MACD_FAST, MACD_SLOW, MACD_SIGNAL],
            "kdj": [KDJ_N, KDJ_M1, KDJ_M2],
            "rsi": list(RSI_PERIODS),
            "score_strict": SCORE_STRICT,
            "score_loose": SCORE_LOOSE,
            "min_valid_bars": MIN_VALID_BARS,
            "min_dollar_adv20": MIN_DOLLAR_ADV20,
            "hold_sessions": HOLD_SESSIONS,
        },
        "markets": {},
    }
    for market in markets:
        print(f"[RUN] {market} {args.years}y")
        try:
            results["markets"][market] = run_market(market, args.years, cache_dir)
        except Exception as exc:
            print(f"[ERROR] {market} failed: {exc}")
            results["markets"][market] = {"error": str(exc)}
    write_outputs(results, Path(args.out))
    if all("error" in payload for payload in results["markets"].values()):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
