# -*- coding: utf-8 -*-
"""
backtest/hk_intraday_grid_backtest.py
港股盤中異動參數網格回測腳本（支援方向 C：分級投機倉位配置 ＋ 60日線突破／5日量比對比測試）
紀律：總投機倉上限 10%、跌穿 VWAP 或止蝕位即走、單筆止蝕上限 -8.0%、15:45 HKT 前平倉不過夜。
"""
import argparse
import itertools
import json
import os
import time
from datetime import datetime, time as dt_time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

# ==============================================================================
# 頂層設定常數（ALL_CAPS）
# ==============================================================================
HK_TZ = ZoneInfo("Asia/Hong_Kong")
FORCE_EXIT_TIME = dt_time(15, 45)
DEFAULT_PERIOD = "1y"
MIN_PRICE_HKD = 0.50
MAX_PRICE_HKD = 15.00
MIN_TURNOVER_HKD = 15_000_000.0
SPEC_ALLOC_CAP = 0.10
MAX_STOP_LOSS_PCT = 8.0
DEFAULT_FEE_RATE = 0.0035
RETRY_COUNT = 3
RETRY_DELAY_SECONDS = 2.0
OUTPUT_DIR = os.path.join("backtest", "results")
DEFAULT_SNAPSHOT_CSV = os.path.join("backtest", "results", "hk_intraday_snapshots.csv")

# 方向 C 分級倉位設定（嚴守總上限 10%）
TIER_A_ALLOC = 0.10   # RVOL >= 3.0 且 VWAP 乖離 <= 3.5%
TIER_B_ALLOC = 0.05   # RVOL >= 2.0 且 VWAP 乖離 <= 6.0%
TIER_C_ALLOC = 0.025  # 其餘符合網格基本條件之訊號

# 擴充低至中價港股池（涵蓋科技、AI、生物醫藥、消費、新能源、有色及活躍二三線中價股，貼合 $0.50–$15.00 掃描區間）
DEFAULT_HK_UNIVERSE = [
    # 原有基礎清單
    "0020.HK", "9660.HK", "0003.HK", "0008.HK", "0010.HK", "0017.HK",
    "0025.HK", "0135.HK", "0144.HK", "0151.HK", "0175.HK", "0241.HK",
    "0267.HK", "0268.HK", "0285.HK", "0293.HK", "0300.HK", "0316.HK",
    "0336.HK", "0358.HK", "0386.HK", "0576.HK", "0586.HK", "0669.HK",
    "0688.HK", "0763.HK", "0823.HK", "0857.HK", "0883.HK", "0939.HK",
    "0960.HK", "0992.HK", "1030.HK", "1044.HK", "1066.HK", "1093.HK",
    "1109.HK", "1177.HK", "1347.HK", "1378.HK", "1801.HK", "1888.HK",
    "1919.HK", "1928.HK", "1997.HK", "2020.HK", "2202.HK", "2313.HK",
    "2318.HK", "2319.HK", "2331.HK", "2382.HK", "2688.HK", "2899.HK",
    "3328.HK", "3690.HK", "3888.HK", "3968.HK", "6181.HK", "6618.HK",
    "6690.HK", "6869.HK", "9618.HK", "9626.HK", "9633.HK", "9888.HK",
    "9988.HK", "9999.HK", "0700.HK", "1211.HK", "1810.HK",
    # 擴充活躍低至中價港股（提升 $0.50-$15.00 區間有效樣本數）
    "0100.HK", "0189.HK", "0257.HK", "0270.HK", "0288.HK", "0291.HK",
    "0302.HK", "0322.HK", "0347.HK", "0371.HK", "0384.HK", "0412.HK",
    "0425.HK", "0460.HK", "0522.HK", "0552.HK", "0604.HK", "0631.HK",
    "0656.HK", "0696.HK", "0753.HK", "0772.HK", "0780.HK", "0813.HK",
    "0836.HK", "0853.HK", "0868.HK", "0881.HK", "0909.HK", "0916.HK",
    "0921.HK", "0956.HK", "0968.HK", "0981.HK", "1055.HK", "1070.HK",
    "1088.HK", "1113.HK", "1138.HK", "1157.HK", "1193.HK", "1208.HK",
    "1209.HK", "1238.HK", "1288.HK", "1299.HK", "1308.HK", "1316.HK",
    "1336.HK", "1357.HK", "1368.HK", "1385.HK", "1415.HK", "1448.HK",
    "1513.HK", "1530.HK", "1548.HK", "1579.HK", "1610.HK", "1658.HK",
    "1681.HK", "1766.HK", "1772.HK", "1776.HK", "1787.HK", "1797.HK",
    "1816.HK", "1818.HK", "1833.HK", "1876.HK", "1896.HK", "1908.HK",
    "1951.HK", "1958.HK", "1999.HK", "2007.HK", "2013.HK", "2015.HK",
    "2018.HK", "2096.HK", "2128.HK", "2150.HK", "2158.HK", "2162.HK",
    "2186.HK", "2196.HK", "2238.HK", "2252.HK", "2269.HK", "2273.HK",
    "2282.HK", "2333.HK", "2343.HK", "2357.HK", "2359.HK", "2367.HK",
    "2380.HK", "2386.HK", "2400.HK", "2498.HK", "2518.HK", "2600.HK",
    "2601.HK", "2618.HK", "2628.HK", "2727.HK", "2800.HK", "2828.HK",
    "2858.HK", "2877.HK", "2883.HK", "3033.HK", "3311.HK", "3320.HK",
    "3323.HK", "3333.HK", "3347.HK", "3606.HK", "3613.HK", "3668.HK",
    "3738.HK", "3759.HK", "3800.HK", "3808.HK", "3898.HK", "3900.HK",
    "3908.HK", "3933.HK", "3958.HK", "3988.HK", "3993.HK", "3998.HK",
    "6030.HK", "6049.HK", "6060.HK", "6066.HK", "6078.HK", "6098.HK",
    "6110.HK", "6160.HK", "6185.HK", "6608.HK", "6655.HK", "6682.HK",
    "6699.HK", "6808.HK", "6821.HK", "6855.HK", "6862.HK", "6865.HK",
    "6881.HK", "6886.HK", "6969.HK", "9668.HK", "9696.HK", "9698.HK",
    "9863.HK", "9866.HK", "9868.HK", "9878.HK", "9896.HK", "9901.HK",
    "9922.HK", "9923.HK", "9926.HK", "9959.HK", "9961.HK", "9966.HK",
    "9969.HK", "9979.HK", "9985.HK", "9987.HK", "9992.HK", "9995.HK",
]

# 去重並保留順序
DEFAULT_HK_UNIVERSE = list(dict.fromkeys(DEFAULT_HK_UNIVERSE))

DEFAULT_PARAM_GRID = {
    "min_chg_pct": [2.0, 3.0, 5.0],
    "max_chg_pct": [15.0, 20.0],
    "min_rvol": [1.5, 2.0, 2.5, 3.5],
    "rvol_window": [5, 10],                # 對比 5 日均量 vs 10 日均量
    "sma60_filter": ["none", "above", "breakout"],  # none=不限 / above=企穩60日線 / breakout=當日剛突破60日線
    "max_vwap_diff_pct": [3.5, 6.0, 8.0],
    "stop_loss_pct": [3.5, 5.0, 7.0],
    "take_profit_pct": [5.0, 7.5, 10.35],  # 10.35% 毛利約對應扣費後 ~10% 淨利
}


def resolve_position_alloc(rvol: float, vwap_diff_pct: float, tier_mode: str = "tiered") -> tuple[str, float]:
    """
    方向 C 分級投機倉位計算（嚴守 SPEC_ALLOC_CAP = 10% 上限）。
    回傳 (tier_label, allocation_ratio)。
    """
    if tier_mode == "flat_10pct":
        return "FLAT", SPEC_ALLOC_CAP

    if rvol >= 3.0 and 0.0 <= vwap_diff_pct <= 3.5:
        return "A", min(TIER_A_ALLOC, SPEC_ALLOC_CAP)
    if rvol >= 2.0 and 0.0 <= vwap_diff_pct <= 6.0:
        return "B", min(TIER_B_ALLOC, SPEC_ALLOC_CAP)
    return "C", min(TIER_C_ALLOC, SPEC_ALLOC_CAP)


def download_ticker_history(ticker: str, period: str) -> pd.DataFrame:
    last_err = None
    for attempt in range(1, RETRY_COUNT + 1):
        try:
            raw = yf.download(ticker, period=period, progress=False, auto_adjust=True)
            if raw is not None and not raw.empty:
                return raw
        except Exception as exc:
            last_err = exc
        if attempt < RETRY_COUNT:
            time.sleep(RETRY_DELAY_SECONDS * attempt)
    if last_err is not None:
        print(f"[WARN] 下載 {ticker} 失敗（已重試 {RETRY_COUNT} 次）：{last_err}")
    return pd.DataFrame()


def normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = out.columns.get_level_values(0)
    out = out.rename(columns={c: str(c).title() for c in out.columns})
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["Open", "High", "Low", "Close", "Volume"])
    return out


def prepare_daily_proxy_data(
    tickers: list[str],
    period: str = DEFAULT_PERIOD,
    min_turnover_hkd: float = MIN_TURNOVER_HKD,
) -> dict[str, pd.DataFrame]:
    data_map: dict[str, pd.DataFrame] = {}
    total = len(tickers)
    loaded = 0
    skipped = 0
    failed = 0

    for idx, ticker in enumerate(tickers, start=1):
        print(f"[{idx}/{total}] 處理日線代理資料：{ticker}...")
        try:
            raw = download_ticker_history(ticker, period=period)
            df = normalize_ohlcv(raw)
            # 需至少 65 根日線以計算前一日 SMA60（avoid lookahead）
            if len(df) < 65:
                skipped += 1
                continue

            df["Prev_Close"] = df["Close"].shift(1)
            df["Prev_High"] = df["High"].shift(1)
            df["Turnover_HKD"] = df["Close"] * df["Volume"]
            df["Prev_Turnover_HKD"] = df["Turnover_HKD"].shift(1)

            # 5 日與 10 日前均量（嚴格使用 shift(1) 避免未來函數）
            vol_5d_prev = df["Volume"].shift(1).rolling(5).mean()
            vol_10d_prev = df["Volume"].shift(1).rolling(10).mean()
            df["RVOL_5d_Proxy"] = df["Volume"] / vol_5d_prev.replace(0, np.nan)
            df["RVOL_10d_Proxy"] = df["Volume"] / vol_10d_prev.replace(0, np.nan)
            df["RVOL_Proxy"] = df["RVOL_10d_Proxy"]

            # 60 日均線狀態（以昨日收盤計算之 SMA60 作為當日開盤/盤中參考基準）
            df["Prev_SMA60"] = df["Close"].shift(1).rolling(60).mean()
            df["Above_SMA60"] = (df["Open"] > df["Prev_SMA60"]) | (df["Close"] > df["Prev_SMA60"])
            df["Breakout_SMA60"] = (df["Prev_Close"] <= df["Prev_SMA60"]) & (
                (df["Open"] > df["Prev_SMA60"]) | (df["Close"] > df["Prev_SMA60"])
            )

            df["Open_Chg_Pct"] = (df["Open"] - df["Prev_Close"]) / df["Prev_Close"].replace(0, np.nan) * 100.0
            df["Day_Chg_Pct"] = (df["Close"] - df["Prev_Close"]) / df["Prev_Close"].replace(0, np.nan) * 100.0
            df["Typical_Price"] = (df["High"] + df["Low"] + df["Close"]) / 3.0
            df["VWAP_Diff_Pct"] = (df["Open"] - df["Typical_Price"]) / df["Typical_Price"].replace(0, np.nan) * 100.0

            df["Next_Open"] = df["Open"].shift(-1)
            df["Next_High"] = df["High"].shift(-1)
            df["Next_Low"] = df["Low"].shift(-1)
            df["Next_Close"] = df["Close"].shift(-1)

            valid = df.dropna(
                subset=[
                    "Prev_Close", "Prev_Turnover_HKD", "RVOL_5d_Proxy", "RVOL_10d_Proxy",
                    "Prev_SMA60", "Open_Chg_Pct", "VWAP_Diff_Pct",
                    "Next_Open", "Next_Low", "Next_High", "Next_Close",
                ]
            ).copy()
            valid = valid[valid["Prev_Turnover_HKD"] >= min_turnover_hkd * 0.5]
            if not valid.empty:
                data_map[ticker] = valid
                loaded += 1
            else:
                skipped += 1
        except Exception as exc:
            failed += 1
            print(f"[ERROR] 處理 {ticker} 時發生例外：{exc}")

    print(
        "\n================ DATA PREP JOB SUMMARY ================"
        f"\ntotal: {total} | success: {loaded} | skipped: {skipped} | failed: {failed}"
        "\n======================================================\n"
    )
    return data_map


def simulate_daily_proxy_grid(
    data_map: dict[str, pd.DataFrame],
    param_grid: dict[str, list],
    tier_mode: str = "tiered",
    min_price: float = MIN_PRICE_HKD,
    max_price: float = MAX_PRICE_HKD,
    min_turnover_hkd: float = MIN_TURNOVER_HKD,
    fee_rate: float = DEFAULT_FEE_RATE,
) -> pd.DataFrame:
    keys = list(param_grid.keys())
    combos = list(itertools.product(*(param_grid[k] for k in keys)))
    summary_rows = []

    for idx, values in enumerate(combos, start=1):
        params = dict(zip(keys, values))
        stop_pct = min(float(params["stop_loss_pct"]), MAX_STOP_LOSS_PCT)
        tp_pct = float(params["take_profit_pct"])
        rvol_win = int(params.get("rvol_window", 10))
        rvol_col = "RVOL_5d_Proxy" if rvol_win == 5 else "RVOL_10d_Proxy"
        sma60_mode = str(params.get("sma60_filter", "none"))

        trade_rets = []
        tier_counts = {"A": 0, "B": 0, "C": 0, "FLAT": 0}

        for _, df in data_map.items():
            cond = (
                (df["Open"] >= min_price)
                & (df["Open"] <= max_price)
                & (df["Turnover_HKD"] >= min_turnover_hkd)
                & (df["Open_Chg_Pct"] >= params["min_chg_pct"])
                & (df["Open_Chg_Pct"] <= params["max_chg_pct"])
                & (df[rvol_col] >= params["min_rvol"])
                & (df["Open"] >= df["Typical_Price"])
                & (df["VWAP_Diff_Pct"] <= params["max_vwap_diff_pct"])
            )
            if sma60_mode == "above":
                cond = cond & df["Above_SMA60"]
            elif sma60_mode == "breakout":
                cond = cond & df["Breakout_SMA60"]

            signals = df[cond]
            for _, row in signals.iterrows():
                entry_px = float(row["Open"])
                if entry_px <= 0:
                    continue
                stop_px = entry_px * (1.0 - stop_pct / 100.0)
                tp_px = entry_px * (1.0 + tp_pct / 100.0)

                low_px = float(row["Next_Low"])
                high_px = float(row["Next_High"])
                close_px = float(row["Next_Close"])

                if low_px <= stop_px:
                    exit_px = stop_px
                elif high_px >= tp_px:
                    exit_px = tp_px
                else:
                    exit_px = close_px

                rvol_val = float(row[rvol_col])
                tier_label, alloc = resolve_position_alloc(
                    rvol_val,
                    float(row["VWAP_Diff_Pct"]),
                    tier_mode=tier_mode,
                )
                tier_counts[tier_label] = tier_counts.get(tier_label, 0) + 1

                gross_ret = (exit_px - entry_px) / entry_px
                net_ret = gross_ret - fee_rate
                trade_rets.append(net_ret * alloc)

        if not trade_rets:
            continue

        arr = np.array(trade_rets, dtype=float)
        wins = arr[arr > 0]
        losses = np.abs(arr[arr < 0])
        win_rate = float((arr > 0).mean() * 100.0)
        avg_ret_pct = float(arr.mean() * 100.0)
        cum_ret_pct = float(arr.sum() * 100.0)
        pf = float(wins.sum() / losses.sum()) if losses.sum() > 0 else (round(float(wins.sum()), 2) if wins.sum() > 0 else 0.0)

        equity_curve = np.cumsum(arr)
        running_peak = np.maximum.accumulate(equity_curve)
        max_dd_pct = float((equity_curve - running_peak).min() * 100.0)

        summary_rows.append({
            "Grid_ID": idx,
            "Tier_Mode": tier_mode,
            **params,
            "Effective_Stop_Pct": stop_pct,
            "Trades": len(arr),
            "TierA_Trades": tier_counts["A"],
            "TierB_Trades": tier_counts["B"],
            "TierC_Trades": tier_counts["C"],
            "Win_Rate_Pct": round(win_rate, 1),
            "Profit_Factor": round(pf, 2),
            "Avg_Portfolio_Ret_Pct": round(avg_ret_pct, 4),
            "Cum_Portfolio_Ret_Pct": round(cum_ret_pct, 2),
            "Max_Portfolio_DD_Pct": round(max_dd_pct, 2),
        })

    if not summary_rows:
        return pd.DataFrame()
    res_df = pd.DataFrame(summary_rows)
    return res_df.sort_values(by=["Profit_Factor", "Win_Rate_Pct", "Cum_Portfolio_Ret_Pct"], ascending=False).reset_index(drop=True)


def _normalize_snapshot_dataframe(raw_df: pd.DataFrame) -> pd.DataFrame:
    """標準化 hk_intraday_snapshots.csv 欄位，兼容最新快照與舊版欄位"""
    df = raw_df.copy()
    rename_map = {}
    for col in df.columns:
        low = str(col).strip().lower()
        if low == "ticker":
            rename_map[col] = "Ticker"
        elif low in ("datetime", "logged_at_hk"):
            rename_map[col] = "Datetime"
        elif low == "open":
            rename_map[col] = "Open"
        elif low == "high":
            rename_map[col] = "High"
        elif low == "low":
            rename_map[col] = "Low"
        elif low == "close":
            rename_map[col] = "Close"
        elif low == "volume":
            rename_map[col] = "Volume"
        elif low == "prev_close":
            rename_map[col] = "Prev_Close"
        elif low == "rvol":
            rename_map[col] = "RVOL"
        elif low == "vwap":
            rename_map[col] = "VWAP"
        elif low == "vwap_diff_pct":
            rename_map[col] = "VWAP_Diff_Pct"
        elif low == "chg_pct":
            rename_map[col] = "Chg_Pct"
        elif low == "turnover_hkd":
            rename_map[col] = "Turnover_HKD"
        elif low == "sma60":
            rename_map[col] = "SMA60"
        elif low == "rvol_5d":
            rename_map[col] = "RVOL_5d"

    df = df.rename(columns=rename_map)
    required = {"Ticker", "Datetime", "Close", "RVOL", "VWAP"}
    if not required.issubset(set(df.columns)):
        raise ValueError(f"快照 CSV 缺少必要欄位：{sorted(required - set(df.columns))}")

    for num_col in ["Open", "High", "Low", "Close", "Volume", "Prev_Close", "RVOL", "VWAP", "Chg_Pct", "Turnover_HKD", "SMA60", "RVOL_5d"]:
        if num_col in df.columns:
            df[num_col] = pd.to_numeric(df[num_col], errors="coerce")

    df = df.dropna(subset=["Ticker", "Datetime", "Close", "RVOL", "VWAP"]).copy()
    df["Ticker"] = df["Ticker"].astype(str).str.strip()

    if "Open" not in df.columns or df["Open"].isna().all():
        df["Open"] = df["Close"]
    else:
        df["Open"] = df["Open"].fillna(df["Close"])

    if "High" not in df.columns or df["High"].isna().all():
        df["High"] = np.maximum(df["Open"], df["Close"])
    else:
        df["High"] = df["High"].fillna(np.maximum(df["Open"], df["Close"]))

    if "Low" not in df.columns or df["Low"].isna().all():
        df["Low"] = np.minimum(df["Open"], df["Close"])
    else:
        df["Low"] = df["Low"].fillna(np.minimum(df["Open"], df["Close"]))

    if "Turnover_HKD" not in df.columns:
        df["Turnover_HKD"] = np.nan

    if "Volume" not in df.columns or df["Volume"].isna().all():
        df["Volume"] = np.where(df["Close"] > 0, df["Turnover_HKD"].fillna(0.0) / df["Close"].replace(0, np.nan), 0.0)
    else:
        df["Volume"] = df["Volume"].fillna(0.0)

    if "Turnover_HKD" in df.columns:
        df["Turnover_HKD"] = df["Turnover_HKD"].fillna(df["Close"] * df["Volume"])
    else:
        df["Turnover_HKD"] = df["Close"] * df["Volume"]

    if "Prev_Close" not in df.columns or df["Prev_Close"].isna().all():
        if "Chg_Pct" in df.columns:
            denom = 1.0 + (df["Chg_Pct"].fillna(0.0) / 100.0)
            est_prev = np.where(np.abs(denom) > 1e-6, df["Close"] / denom, df["Close"])
            df["Prev_Close"] = pd.Series(est_prev, index=df.index).fillna(df["Close"])
        else:
            df["Prev_Close"] = df["Close"]
    else:
        df["Prev_Close"] = df["Prev_Close"].fillna(df["Close"])

    return df


def run_intraday_csv_backtest(
    csv_path: str,
    param_grid: dict[str, list],
    tier_mode: str = "tiered",
    fee_rate: float = DEFAULT_FEE_RATE,
) -> pd.DataFrame:
    raw_df = pd.read_csv(csv_path)
    df = _normalize_snapshot_dataframe(raw_df)
    if df.empty:
        return pd.DataFrame()

    has_sma60 = "SMA60" in df.columns
    has_rvol5 = "RVOL_5d" in df.columns

    clean_dt_str = df["Datetime"].astype(str).str.replace("HKT", "", regex=False).str.strip()
    parsed_dt = pd.to_datetime(clean_dt_str, errors="coerce")
    df["dt_check"] = parsed_dt
    df = df.dropna(subset=["dt_check"]).copy()

    if df["dt_check"].dt.tz is None:
        df["dt_hk"] = df["dt_check"].dt.tz_localize(HK_TZ, ambiguous="NaT", nonexistent="shift_forward")
    else:
        df["dt_hk"] = df["dt_check"].dt.tz_convert(HK_TZ)

    df = df.dropna(subset=["dt_hk"]).sort_values(["Ticker", "dt_hk"])
    df["trade_date"] = df["dt_hk"].dt.date
    df["bar_time"] = df["dt_hk"].dt.time
    df = df[df["bar_time"] <= FORCE_EXIT_TIME].copy()

    keys = list(param_grid.keys())
    combos = list(itertools.product(*(param_grid[k] for k in keys)))
    rows = []

    for idx, values in enumerate(combos, start=1):
        params = dict(zip(keys, values))
        stop_pct = min(float(params["stop_loss_pct"]), MAX_STOP_LOSS_PCT)
        tp_pct = float(params["take_profit_pct"])
        rvol_win = int(params.get("rvol_window", 10))
        sma60_mode = str(params.get("sma60_filter", "none"))
        pnls = []
        tier_counts = {"A": 0, "B": 0, "C": 0, "FLAT": 0}

        for (_, _), g in df.groupby(["Ticker", "trade_date"], sort=False):
            g = g.reset_index(drop=True)
            in_pos = False
            entry_px = 0.0
            stop_px = 0.0
            tp_px = 0.0
            entry_alloc = SPEC_ALLOC_CAP

            for i, bar in g.iterrows():
                px = float(bar["Close"])
                low_px = float(bar["Low"])
                high_px = float(bar["High"])
                vwap = float(bar["VWAP"])
                prev_close = float(bar["Prev_Close"])
                rvol = float(bar["RVOL_5d"]) if (rvol_win == 5 and has_rvol5 and pd.notna(bar["RVOL_5d"])) else float(bar["RVOL"])
                turnover = float(bar["Turnover_HKD"]) if pd.notna(bar["Turnover_HKD"]) else (px * float(bar["Volume"]))
                chg_pct = ((px - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
                vwap_diff = ((px - vwap) / vwap * 100.0) if vwap > 0 else 999.0

                sma60_ok = True
                if has_sma60 and sma60_mode != "none" and pd.notna(bar["SMA60"]):
                    sma60_val = float(bar["SMA60"])
                    if sma60_val > 0:
                        if sma60_mode == "above":
                            sma60_ok = px > sma60_val
                        elif sma60_mode == "breakout":
                            sma60_ok = (prev_close <= sma60_val) and (px > sma60_val)

                if not in_pos:
                    if bar["bar_time"] >= FORCE_EXIT_TIME:
                        continue
                    if (
                        MIN_PRICE_HKD <= px <= MAX_PRICE_HKD
                        and turnover >= MIN_TURNOVER_HKD
                        and params["min_chg_pct"] <= chg_pct <= params["max_chg_pct"]
                        and rvol >= params["min_rvol"]
                        and vwap > 0
                        and px >= vwap
                        and vwap_diff <= params["max_vwap_diff_pct"]
                        and sma60_ok
                    ):
                        in_pos = True
                        entry_px = px
                        stop_px = entry_px * (1.0 - stop_pct / 100.0)
                        tp_px = entry_px * (1.0 + tp_pct / 100.0)
                        tier_label, entry_alloc = resolve_position_alloc(rvol, vwap_diff, tier_mode=tier_mode)
                        tier_counts[tier_label] = tier_counts.get(tier_label, 0) + 1

                        # 若當日僅有一筆快照樣本，直接於該快照收盤／15:45 結算，避免單點快照無法平倉
                        if len(g) == 1 or bar["bar_time"] >= FORCE_EXIT_TIME:
                            net_ret = (px - entry_px) / entry_px - fee_rate
                            pnls.append(net_ret * entry_alloc)
                            break
                else:
                    exit_px = None
                    if bar["bar_time"] >= FORCE_EXIT_TIME or i == len(g) - 1:
                        exit_px = px
                    elif low_px <= stop_px or (vwap > 0 and px < vwap):
                        exit_px = min(px, vwap) if (vwap > 0 and low_px <= stop_px) else (stop_px if low_px <= stop_px else px)
                    elif high_px >= tp_px:
                        exit_px = tp_px

                    if exit_px is not None:
                        net_ret = (exit_px - entry_px) / entry_px - fee_rate
                        pnls.append(net_ret * entry_alloc)
                        break

        if not pnls:
            continue
        arr = np.array(pnls, dtype=float)
        wins = arr[arr > 0]
        losses = np.abs(arr[arr < 0])
        pf = float(wins.sum() / losses.sum()) if losses.sum() > 0 else (round(float(wins.sum()), 2) if wins.sum() > 0 else 0.0)
        eq = np.cumsum(arr)
        dd = float((eq - np.maximum.accumulate(eq)).min() * 100.0)
        rows.append({
            "Grid_ID": idx,
            "Tier_Mode": tier_mode,
            **params,
            "Effective_Stop_Pct": stop_pct,
            "Trades": len(arr),
            "TierA_Trades": tier_counts["A"],
            "TierB_Trades": tier_counts["B"],
            "TierC_Trades": tier_counts["C"],
            "Win_Rate_Pct": round(float((arr > 0).mean() * 100.0), 1),
            "Profit_Factor": round(pf, 2),
            "Avg_Portfolio_Ret_Pct": round(float(arr.mean() * 100.0), 4),
            "Cum_Portfolio_Ret_Pct": round(float(arr.sum() * 100.0), 2),
            "Max_Portfolio_DD_Pct": round(dd, 2),
        })

    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).sort_values(by=["Profit_Factor", "Win_Rate_Pct", "Cum_Portfolio_Ret_Pct"], ascending=False).reset_index(drop=True)


def parse_param_grid(grid_json: str) -> dict[str, list]:
    if not grid_json.strip():
        return DEFAULT_PARAM_GRID
    parsed = json.loads(grid_json)
    if not isinstance(parsed, dict) or not parsed:
        raise ValueError("--param-grid 必須是非空的 JSON 物件。")
    merged = dict(DEFAULT_PARAM_GRID)
    for k, v in parsed.items():
        if not isinstance(v, list) or not v:
            raise ValueError(f"參數 {k} 必須是非空清單。")
        merged[k] = v
    return merged


def write_csv_with_retry(df: pd.DataFrame, out_path: str) -> None:
    last_err = None
    for attempt in range(1, RETRY_COUNT + 1):
        try:
            df.to_csv(out_path, index=False, encoding="utf-8-sig")
            return
        except Exception as exc:
            last_err = exc
            if attempt < RETRY_COUNT:
                time.sleep(RETRY_DELAY_SECONDS)
    raise RuntimeError(f"寫入 CSV 失敗（{out_path}）：{last_err}")


def main():
    parser = argparse.ArgumentParser(description="HK Intraday Radar Parameter Grid Backtest (Tiered Allocation + SMA60)")
    parser.add_argument("--mode", choices=["daily_proxy", "intraday_csv"], default="daily_proxy")
    parser.add_argument("--tier-mode", choices=["tiered", "flat_10pct", "both"], default="both")
    parser.add_argument("--csv", default=DEFAULT_SNAPSHOT_CSV, help="盤中快照或分鐘級回測 CSV 路徑（mode=intraday_csv 時使用）")
    parser.add_argument("--period", default=DEFAULT_PERIOD, help="日線代理回測期間，例如 6mo, 1y, 2y")
    parser.add_argument("--tickers", nargs="*", default=DEFAULT_HK_UNIVERSE)
    parser.add_argument("--min-price", type=float, default=MIN_PRICE_HKD)
    parser.add_argument("--max-price", type=float, default=MAX_PRICE_HKD)
    parser.add_argument("--min-turnover", type=float, default=MIN_TURNOVER_HKD)
    parser.add_argument("--param-grid", default="", help="可選 JSON 字串，用以覆寫預設參數網格")
    args = parser.parse_args()

    param_grid = parse_param_grid(args.param_grid)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    stamp = datetime.now(HK_TZ).strftime("%Y%m%d_%H%M")
    modes_to_run = ["tiered", "flat_10pct"] if args.tier_mode == "both" else [args.tier_mode]

    frames = []
    if args.mode == "intraday_csv":
        if not args.csv:
            raise ValueError("使用 --mode intraday_csv 時必須提供 --csv 路徑。")
        if not os.path.exists(args.csv):
            print(f"[WARN] 找不到快照檔案 {args.csv}，尚未累積盤中快照，略過本次 intraday_csv 回測。")
            return
        for tm in modes_to_run:
            frames.append(run_intraday_csv_backtest(args.csv, param_grid, tier_mode=tm))
        out_path = os.path.join(OUTPUT_DIR, f"hk_intraday_grid_csv_{stamp}.csv")
    else:
        print(
            f"[INFO] 啟動港股盤中參數網格回測（日線代理模式，period={args.period}，tier_mode={args.tier_mode}，"
            f"標的數={len(args.tickers)}，價位={args.min_price:.2f}-{args.max_price:.2f} HKD）..."
        )
        data_map = prepare_daily_proxy_data(args.tickers, period=args.period, min_turnover_hkd=args.min_turnover)
        for tm in modes_to_run:
            frames.append(
                simulate_daily_proxy_grid(
                    data_map,
                    param_grid,
                    tier_mode=tm,
                    min_price=args.min_price,
                    max_price=args.max_price,
                    min_turnover_hkd=args.min_turnover,
                )
            )
        out_path = os.path.join(OUTPUT_DIR, f"hk_intraday_grid_proxy_{stamp}.csv")

    non_empty = [f for f in frames if not f.empty]
    if not non_empty:
        print("[WARN] 目前參數組合下未產生任何交易訊號。")
        return

    res_df = pd.concat(non_empty, ignore_index=True).sort_values(
        by=["Profit_Factor", "Win_Rate_Pct", "Cum_Portfolio_Ret_Pct"], ascending=False
    ).reset_index(drop=True)

    print("\n================ 港股盤中分級倉位＋60日線網格回測 Top 10 ================")
    print(res_df.head(10).to_string(index=False))
    write_csv_with_retry(res_df, out_path)
    print(f"\n[OK] 網格結果已儲存至：{out_path}")


if __name__ == "__main__":
    main()
