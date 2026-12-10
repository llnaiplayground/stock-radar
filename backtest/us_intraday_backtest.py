# -*- coding: utf-8 -*-
"""
backtest/us_intraday_backtest.py
美股近 60 日真實 15 分鐘盤中 K 線回測腳本（零未來函數）：
對比：
1. 入場窗口：香港睡前首兩小時 (09:30-11:30 ET / 冬令 22:30-00:30 HKT) vs 全日 (09:30-15:30 ET)
2. 趨勢濾網：純盤中突破 (All US) vs 疊加前一日 Stage 2 + RS63 > 0 (US Trend+RS63)
3. 出場方式：當日收市平倉 (Daytrade) vs 強勢企穩 VWAP / 波段續抱 1-5 日 (Swing)
4. 交易成本：美股無印花稅，預設雙邊費率 0.05% (0.0005)
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtest.hk_intraday_grid_backtest import normalize_ohlcv, write_csv_with_retry  # noqa: E402

US_TZ = ZoneInfo("America/New_York")
HK_TZ = ZoneInfo("Asia/Hong_Kong")
US_CACHE_DIR = os.path.join("backtest", "data_cache", "US")
US_15M_CACHE = os.path.join("backtest", "data_cache", "us_yf_15m_60d.csv.gz")
OUTPUT_DIR = os.path.join("backtest", "results")

US_FORCE_CLOSE_TIME = dt_time(15, 45)
US_FEE_RATE = 0.0005  # 美股無印花稅，雙邊佣金/平台/監管費約 0.05%
MIN_US_PRICE = 10.0
MIN_US_INTRADAY_TURNOVER = 10_000_000.0


def load_cached_us_tickers(us_dir: str = US_CACHE_DIR) -> list[str]:
    """讀取本地快取的美股清單（排除 SPY 基準）"""
    if not os.path.isdir(us_dir):
        return []
    tickers = []
    for fn in sorted(os.listdir(us_dir)):
        if fn.endswith(".csv"):
            tk = fn[:-4].upper()
            if tk != "SPY":
                tickers.append(tk)
    return tickers


def build_us_daily_trend_map(us_dir: str = US_CACHE_DIR) -> dict[tuple[str, object], bool]:
    """
    從本地日線快取計算每隻美股每個交易日「開市前已知」的 Stage 2 + RS63 > 0 狀態（嚴格 shift(1) 零未來函數）。
    """
    spy_path = os.path.join(us_dir, "SPY.csv")
    if not os.path.exists(spy_path):
        return {}

    spy_df = pd.read_csv(spy_path)
    spy_df["Date"] = pd.to_datetime(spy_df["Date"])
    spy_df = spy_df.sort_values("Date").set_index("Date")
    spy_close = spy_df["Close"].astype(float)
    spy_ret63 = spy_close / spy_close.shift(63) - 1.0

    trend_map: dict[tuple[str, object], bool] = {}
    for tk in load_cached_us_tickers(us_dir):
        fpath = os.path.join(us_dir, f"{tk}.csv")
        try:
            df = pd.read_csv(fpath)
            if df.empty or len(df) < 225:
                continue
            df["Date"] = pd.to_datetime(df["Date"])
            df = df.sort_values("Date").set_index("Date")
            close = df["Close"].astype(float)
            vol = df["Volume"].astype(float) if "Volume" in df.columns else pd.Series(0.0, index=df.index)
            turnover30 = (close * vol).rolling(30, min_periods=20).mean()
            sma50 = close.rolling(50, min_periods=50).mean()
            sma200 = close.rolling(200, min_periods=200).mean()
            sma200_slope = sma200 - sma200.shift(20)
            stock_ret63 = close / close.shift(63) - 1.0
            aligned_spy = spy_ret63.reindex(close.index).ffill()
            rs63 = stock_ret63 - aligned_spy

            raw_ok = (
                (close >= 20.0)
                & (turnover30 >= 40_000_000.0)
                & (close > sma50)
                & (sma50 > sma200)
                & (sma200_slope > 0.0)
                & (rs63 > 0.0)
            )
            # 嚴格使用前一日收盤狀態供今日盤中使用
            prior_ok = raw_ok.shift(1, fill_value=False)
            for dt_idx, flag in prior_ok.items():
                trend_map[(tk, pd.Timestamp(dt_idx).date())] = bool(flag)
        except Exception:
            continue
    return trend_map


def prepare_us_intraday_features(raw_df: pd.DataFrame) -> pd.DataFrame:
    """將美股 15m K 線轉為美東時間零未來函數特徵（累積 VWAP ＋ 同鐘點 10 日 RVOL）"""
    df = normalize_ohlcv(raw_df)
    if df.empty or not isinstance(df.index, pd.DatetimeIndex):
        return pd.DataFrame()

    idx = df.index
    if idx.tz is None:
        df["dt_et"] = idx.tz_localize(US_TZ, ambiguous="NaT", nonexistent="shift_forward")
    else:
        df["dt_et"] = idx.tz_convert(US_TZ)

    df = df.dropna(subset=["dt_et"]).sort_values("dt_et").copy()
    df["bar_time"] = df["dt_et"].dt.time
    df["trade_date"] = df["dt_et"].dt.date

    # 僅保留美股正規交易時段（09:30-16:00 ET，自動適應冬夏令）
    df = df[(df["bar_time"] >= dt_time(9, 30)) & (df["bar_time"] <= dt_time(16, 0))].copy()
    if df.empty:
        return df

    df["Typical_Price"] = (df["High"] + df["Low"] + df["Close"]) / 3.0
    df["Bar_Turnover"] = df["Typical_Price"] * df["Volume"]
    df["Cum_Vol"] = df.groupby("trade_date")["Volume"].cumsum()
    df["Cum_PV"] = df.groupby("trade_date")["Bar_Turnover"].cumsum()
    df["VWAP"] = df["Cum_PV"] / df["Cum_Vol"].replace(0, np.nan)

    daily_close = df.groupby("trade_date")["Close"].last()
    prev_close_map = daily_close.shift(1).to_dict()
    df["Prev_Close"] = df["trade_date"].map(prev_close_map)

    df["Avg_Cum_Vol_10d"] = df.groupby("bar_time")["Cum_Vol"].transform(
        lambda s: s.shift(1).rolling(10, min_periods=5).mean()
    )
    df["RVOL"] = df["Cum_Vol"] / df["Avg_Cum_Vol_10d"].replace(0, np.nan)
    df["Chg_Pct"] = (df["Close"] - df["Prev_Close"]) / df["Prev_Close"].replace(0, np.nan) * 100.0
    df["VWAP_Diff_Pct"] = (df["Close"] - df["VWAP"]) / df["VWAP"].replace(0, np.nan) * 100.0
    return df.dropna(subset=["Prev_Close", "VWAP", "RVOL", "Chg_Pct", "VWAP_Diff_Pct"]).reset_index(drop=True)


def download_us_intraday_map(
    tickers: list[str],
    period: str = "60d",
    interval: str = "15m",
    cache_path: str = US_15M_CACHE,
    refresh_cache: bool = False,
) -> dict[str, pd.DataFrame]:
    """批量下載美股 15m 盤中 K 線並快取為 gzip CSV"""
    if cache_path and (not refresh_cache) and os.path.exists(cache_path):
        try:
            cached = pd.read_csv(cache_path, compression="gzip")
            if not cached.empty and "Ticker" in cached.columns:
                cached["dt_et"] = pd.to_datetime(cached["dt_et"])
                cached["trade_date"] = pd.to_datetime(cached["trade_date"]).dt.date
                cached["bar_time"] = pd.to_datetime(cached["bar_time"], format="%H:%M:%S").dt.time
                data_map = {tk: grp.drop(columns=["Ticker"]).reset_index(drop=True) for tk, grp in cached.groupby("Ticker", sort=False)}
                print(f"[CACHE] 已從 {cache_path} 載入 {len(data_map)} 隻美股 {interval} 盤中快取")
                return data_map
        except Exception as exc:
            print(f"[WARN] 讀取美股盤中快取失敗，重新下載：{exc}")

    data_map: dict[str, pd.DataFrame] = {}
    batch_size = 80
    for start in range(0, len(tickers), batch_size):
        chunk = tickers[start:start + batch_size]
        print(f"[INFO] 批量下載美股 {interval} 盤中數據 ({start + 1}-{start + len(chunk)} / {len(tickers)})...")
        try:
            raw = yf.download(
                chunk,
                period=period,
                interval=interval,
                group_by="ticker",
                threads=True,
                progress=False,
                auto_adjust=True,
            )
        except Exception as exc:
            print(f"[WARN] 批量下載美股數據失敗：{exc}")
            continue
        if raw is None or raw.empty:
            continue

        if not isinstance(raw.columns, pd.MultiIndex):
            if len(chunk) == 1:
                feat = prepare_us_intraday_features(raw)
                if not feat.empty:
                    data_map[chunk[0]] = feat
            continue

        lvl0 = set(raw.columns.get_level_values(0))
        for tk in chunk:
            if tk not in lvl0:
                continue
            sub = raw[tk].dropna(how="all")
            if sub.empty:
                continue
            feat = prepare_us_intraday_features(sub)
            if not feat.empty:
                data_map[tk] = feat

    print(f"[INFO] 美股 {interval} 數據載入完成：{len(data_map)} / {len(tickers)} 隻有效")
    if cache_path and data_map:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            combined = pd.concat([df.assign(Ticker=tk) for tk, df in data_map.items()], ignore_index=True)
            combined.to_csv(cache_path, index=False, compression="gzip")
            print(f"[CACHE] 已快取美股盤中數據至 {cache_path}")
        except Exception as exc:
            print(f"[WARN] 寫入美股快取失敗：{exc}")
    return data_map


def _match_us_window(bt: dt_time, win_mode: str) -> bool:
    if win_mode == "First2H":
        return dt_time(9, 30) <= bt <= dt_time(11, 30)
    return dt_time(9, 30) <= bt <= dt_time(15, 30)


def _simulate_us_config(
    prepared_days: dict[str, list[tuple[object, list[tuple]]]],
    trend_map: dict[tuple[str, object], bool],
    win_mode: str,
    trend_only: bool,
    min_rvol: float,
    min_chg: float,
    max_vwap_diff: float,
    exit_rule: str,
    max_hold_days: int,
    stop_pct: float,
    tp_pct: float,
    fee_rate: float = US_FEE_RATE,
) -> dict:
    raw_rets = []
    port_rets = []
    reason_counts = {"TP": 0, "SL": 0, "DAY_EXIT": 0, "SWING_EXIT": 0, "GAP_TP": 0, "GAP_SL": 0}
    overnight_count = 0

    for tk, day_list in prepared_days.items():
        num_days = len(day_list)
        d_idx = 0
        while d_idx < num_days:
            trade_date, bars = day_list[d_idx]
            if trend_only and not trend_map.get((tk, trade_date), False):
                d_idx += 1
                continue

            entry_idx = None
            entry_px = 0.0
            alloc = 0.10
            n_bars = len(bars)

            for idx in range(n_bars - 1):
                bt, _, _, _, px, _, cum_pv, chg_pct, rvol, vwap_diff = bars[idx]
                if bt >= US_FORCE_CLOSE_TIME:
                    break
                if not _match_us_window(bt, win_mode):
                    continue
                if px < MIN_US_PRICE or cum_pv < MIN_US_INTRADAY_TURNOVER:
                    continue
                if not (min_chg <= chg_pct <= 18.0):
                    continue
                if rvol < min_rvol or not (0.0 <= vwap_diff <= max_vwap_diff):
                    continue
                entry_idx = idx
                entry_px = px
                alloc = 0.10 if rvol >= 3.0 else 0.05
                break

            if entry_idx is None:
                d_idx += 1
                continue

            stop_px = entry_px * (1.0 - stop_pct / 100.0)
            tp_px = entry_px * (1.0 + tp_pct / 100.0)
            exit_px = None
            exit_reason = None
            exit_day_idx = d_idx

            for idx in range(entry_idx + 1, n_bars):
                bt, _, high_px, low_px, close_px, vwap_px, _, _, _, _ = bars[idx]
                if low_px <= stop_px:
                    exit_px = stop_px
                    exit_reason = "SL"
                    break
                if high_px >= tp_px:
                    exit_px = tp_px
                    exit_reason = "TP"
                    break
                if bt >= US_FORCE_CLOSE_TIME or idx == n_bars - 1:
                    go_overnight = False
                    if max_hold_days > 0 and (d_idx + 1 < num_days):
                        if exit_rule == "always_swing":
                            go_overnight = True
                        elif exit_rule == "vwap_overnight":
                            go_overnight = close_px >= vwap_px
                        elif exit_rule == "green_vwap_overnight":
                            go_overnight = (close_px >= vwap_px) and (close_px > entry_px)
                    if not go_overnight:
                        exit_px = close_px
                        exit_reason = "DAY_EXIT"
                    else:
                        overnight_count += 1
                    break

            if exit_px is None:
                last_hold_idx = min(num_days - 1, d_idx + max_hold_days)
                for hold_idx in range(d_idx + 1, last_hold_idx + 1):
                    _, hbars = day_list[hold_idx]
                    n_h = len(hbars)
                    for j in range(n_h):
                        bt, open_px, high_px, low_px, close_px, _, _, _, _, _ = hbars[j]
                        if j == 0:
                            if open_px <= stop_px:
                                exit_px = open_px
                                exit_reason = "GAP_SL"
                                exit_day_idx = hold_idx
                                break
                            if open_px >= tp_px:
                                exit_px = open_px
                                exit_reason = "GAP_TP"
                                exit_day_idx = hold_idx
                                break
                        if low_px <= stop_px:
                            exit_px = stop_px
                            exit_reason = "SL"
                            exit_day_idx = hold_idx
                            break
                        if high_px >= tp_px:
                            exit_px = tp_px
                            exit_reason = "TP"
                            exit_day_idx = hold_idx
                            break
                        if hold_idx == last_hold_idx and (bt >= US_FORCE_CLOSE_TIME or j == n_h - 1):
                            exit_px = close_px
                            exit_reason = "SWING_EXIT"
                            exit_day_idx = hold_idx
                            break
                    if exit_px is not None:
                        break

                if exit_px is None:
                    _, lg_bars = day_list[last_hold_idx]
                    exit_px = lg_bars[-1][4]
                    exit_reason = "SWING_EXIT"
                    exit_day_idx = last_hold_idx

            net_ret = (exit_px - entry_px) / entry_px - fee_rate
            raw_rets.append(net_ret)
            port_rets.append(net_ret * alloc)
            reason_counts[exit_reason] = reason_counts.get(exit_reason, 0) + 1
            d_idx = exit_day_idx + 1

    if not raw_rets:
        return {
            "Window": win_mode,
            "Trend_RS63": trend_only,
            "Min_RVOL": min_rvol,
            "Min_Chg": min_chg,
            "Rule": exit_rule,
            "Max_Days": max_hold_days,
            "SL_Pct": stop_pct,
            "TP_Pct": tp_pct,
            "Trades": 0,
            "Overnight": 0,
            "Win_Rate_Pct": 0.0,
            "Profit_Factor": 0.0,
            "Avg_Raw_Trade_Pct": 0.0,
            "Cum_Portfolio_Ret_Pct": 0.0,
            "Max_Portfolio_DD_Pct": 0.0,
            "TP_All": 0,
            "SL_All": 0,
        }

    raw_arr = np.array(raw_rets, dtype=float)
    port_arr = np.array(port_rets, dtype=float)
    wins = port_arr[port_arr > 0]
    losses = np.abs(port_arr[port_arr < 0])
    pf = float(wins.sum() / losses.sum()) if losses.sum() > 0 else (round(float(wins.sum()), 2) if wins.sum() > 0 else 0.0)
    eq = np.cumsum(port_arr)
    dd = float((eq - np.maximum.accumulate(eq)).min() * 100.0)
    return {
        "Window": win_mode,
        "Trend_RS63": trend_only,
        "Min_RVOL": min_rvol,
        "Min_Chg": min_chg,
        "Rule": exit_rule,
        "Max_Days": max_hold_days,
        "SL_Pct": stop_pct,
        "TP_Pct": tp_pct,
        "Trades": len(raw_arr),
        "Overnight": overnight_count,
        "Win_Rate_Pct": round(float((raw_arr > 0).mean() * 100.0), 1),
        "Profit_Factor": round(pf, 2),
        "Avg_Raw_Trade_Pct": round(float(raw_arr.mean() * 100.0), 2),
        "Cum_Portfolio_Ret_Pct": round(float(port_arr.sum() * 100.0), 2),
        "Max_Portfolio_DD_Pct": round(dd, 2),
        "TP_All": reason_counts["TP"] + reason_counts["GAP_TP"],
        "SL_All": reason_counts["SL"] + reason_counts["GAP_SL"],
    }


def simulate_us_intraday_suite(
    intraday_map: dict[str, pd.DataFrame],
    trend_map: dict[tuple[str, object], bool] | None = None,
    fee_rate: float = US_FEE_RATE,
) -> pd.DataFrame:
    """跑完美國近 60 日盤中測試矩陣：First2H vs Full × Trend_RS63 × Daytrade vs Overnight Swing"""
    t_map = trend_map or {}
    prepared_days: dict[str, list[tuple[object, list[tuple]]]] = {}
    for tk, df in intraday_map.items():
        if df.empty:
            continue
        day_entries = []
        for d, g in df.groupby("trade_date", sort=True):
            bars = list(zip(
                g["bar_time"].tolist(),
                g["Open"].astype(float).tolist(),
                g["High"].astype(float).tolist(),
                g["Low"].astype(float).tolist(),
                g["Close"].astype(float).tolist(),
                g["VWAP"].astype(float).tolist(),
                g["Cum_PV"].astype(float).tolist(),
                g["Chg_Pct"].astype(float).tolist(),
                g["RVOL"].astype(float).tolist(),
                g["VWAP_Diff_Pct"].astype(float).tolist(),
            ))
            day_entries.append((d, bars))
        prepared_days[tk] = day_entries

    configs = []
    # 1. 純即日（First2H vs Full，對比 All US vs Trend_RS63）
    for win_mode in ("First2H", "Full"):
        for trend_only in (False, True):
            for min_rvol in (2.0, 2.5, 3.0):
                for min_chg in (2.0, 3.0):
                    for tp_pct in (3.0, 5.0, 8.0):
                        configs.append((win_mode, trend_only, min_rvol, min_chg, "daytrade_close", 0, 5.0, tp_pct))

    # 2. 盤中開市首兩小時切入 -> 強勢留過夜 / 波段持有 1~5 日（重點測試 Trend_RS63 加成效果）
    for trend_only in (False, True):
        for min_rvol in (2.0, 2.5, 3.0):
            for rule, days in (
                ("vwap_overnight", 1),
                ("vwap_overnight", 3),
                ("vwap_overnight", 5),
                ("green_vwap_overnight", 3),
                ("always_swing", 3),
                ("always_swing", 5),
            ):
                for sl_pct, tp_pct in ((5.0, 6.0), (5.0, 10.0), (7.0, 10.0), (7.0, 15.0)):
                    configs.append(("First2H", trend_only, min_rvol, 2.0, rule, days, sl_pct, tp_pct))

    rows = [
        _simulate_us_config(
            prepared_days,
            t_map,
            win_m,
            t_only,
            m_rv,
            m_chg,
            3.5,
            e_rule,
            h_days,
            sl_p,
            tp_p,
            fee_rate=fee_rate,
        )
        for (win_m, t_only, m_rv, m_chg, e_rule, h_days, sl_p, tp_p) in configs
    ]
    res = pd.DataFrame(rows)
    return res.sort_values(
        by=["Profit_Factor", "Cum_Portfolio_Ret_Pct", "Avg_Raw_Trade_Pct"],
        ascending=False,
    ).reset_index(drop=True)


def main():
    parser = argparse.ArgumentParser(description="US 15m Intraday vs Overnight Swing Backtest")
    parser.add_argument("--interval", default="15m")
    parser.add_argument("--period", default="60d")
    parser.add_argument("--refresh-cache", action="store_true")
    args = parser.parse_args()

    tickers = load_cached_us_tickers()
    if not tickers:
        print("[ERROR] 找不到 backtest/data_cache/US/*.csv 美股清單。")
        return

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    stamp = datetime.now(HK_TZ).strftime("%Y%m%d_%H%M")
    trend_map = build_us_daily_trend_map()
    intraday_map = download_us_intraday_map(
        tickers,
        period=args.period,
        interval=args.interval,
        refresh_cache=args.refresh_cache,
    )
    res_df = simulate_us_intraday_suite(intraday_map, trend_map=trend_map)
    if res_df.empty:
        print("[WARN] 美股盤中回測未產生有效數據。")
        return

    out_path = os.path.join(OUTPUT_DIR, f"us_intraday_yf_{args.interval}_{stamp}.csv")
    print("\n================ 美股近 60 日 15m 盤中 vs 轉波段 Top 25 ================")
    print(res_df.head(25).to_string(index=False))
    write_csv_with_retry(res_df, out_path)
    print(f"\n[OK] 結果已儲存至：{out_path}")


if __name__ == "__main__":
    main()
