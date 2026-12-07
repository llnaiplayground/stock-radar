# -*- coding: utf-8 -*-
"""
backtest/hk_intraday_grid_backtest.py
港股盤中異動參數網格回測腳本（對齊 hk_intraday_radar.py 與 vcp_rs_backtest.py 風格）
紀律：最多 10% 投機倉、跌穿 VWAP 或止蝕位即走、15:45 HKT 前平倉不過夜。
"""
import argparse
import itertools
import os
from datetime import datetime, time as dt_time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

HK_TZ = ZoneInfo("Asia/Hong_Kong")
FORCE_EXIT_TIME = dt_time(15, 45)

DEFAULT_HK_UNIVERSE = [
    "0700.HK", "9988.HK", "3690.HK", "1211.HK", "0992.HK", "0763.HK",
    "6869.HK", "0268.HK", "3888.HK", "0941.HK", "1810.HK", "2382.HK",
    "0300.HK", "0293.HK", "6181.HK", "01888.HK",
]

DEFAULT_PARAM_GRID = {
    "min_chg_pct": [3.0, 5.0],
    "max_chg_pct": [15.0, 18.0],
    "min_rvol": [2.5, 3.5],
    "max_vwap_diff_pct": [3.5, 6.0],
    "stop_loss_pct": [3.5, 5.0],  # 嚴格受制於港股單筆止蝕上限 -8.0%
    "take_profit_pct": [5.0, 7.5],
}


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


def prepare_daily_proxy_data(tickers: list[str], period: str = "1y", min_turnover_hkd: float = 15_000_000.0) -> dict[str, pd.DataFrame]:
    """用日線建立盤中代理特徵（僅作初步參數網格探索，非精準分鐘回測）"""
    data_map: dict[str, pd.DataFrame] = {}
    for ticker in tickers:
        raw = yf.download(ticker, period=period, progress=False, auto_adjust=True)
        df = normalize_ohlcv(raw)
        if len(df) < 35:
            continue

        df["Prev_Close"] = df["Close"].shift(1)
        df["Prev_High"] = df["High"].shift(1)
        df["Turnover_HKD"] = df["Close"] * df["Volume"]
        df["Prev_Turnover_HKD"] = df["Turnover_HKD"].shift(1)

        # 用前 10 日均量作為 RVOL 代理（避免未來函數）
        vol_10d_prev = df["Volume"].shift(1).rolling(10).mean()
        df["RVOL_Proxy"] = df["Volume"] / vol_10d_prev.replace(0, np.nan)

        # 盤中開盤相對昨日收市升幅與 VWAP 代理（典型價 Typical Price）
        df["Open_Chg_Pct"] = (df["Open"] - df["Prev_Close"]) / df["Prev_Close"].replace(0, np.nan) * 100.0
        df["Day_Chg_Pct"] = (df["Close"] - df["Prev_Close"]) / df["Prev_Close"].replace(0, np.nan) * 100.0
        df["Typical_Price"] = (df["High"] + df["Low"] + df["Close"]) / 3.0
        df["VWAP_Diff_Pct"] = (df["Open"] - df["Typical_Price"]) / df["Typical_Price"].replace(0, np.nan) * 100.0

        # 下一日表現作簡化平倉代理（實盤需以 15:45 HKT 前分鐘 bar 準確計算）
        df["Next_Open"] = df["Open"].shift(-1)
        df["Next_High"] = df["High"].shift(-1)
        df["Next_Low"] = df["Low"].shift(-1)
        df["Next_Close"] = df["Close"].shift(-1)

        valid = df.dropna(
            subset=["Prev_Close", "Prev_Turnover_HKD", "RVOL_Proxy", "Open_Chg_Pct", "VWAP_Diff_Pct", "Next_Open", "Next_Low", "Next_High", "Next_Close"]
        ).copy()
        valid = valid[valid["Prev_Turnover_HKD"] >= min_turnover_hkd * 0.5]
        if not valid.empty:
            data_map[ticker] = valid
    return data_map


def simulate_daily_proxy_grid(
    data_map: dict[str, pd.DataFrame],
    param_grid: dict[str, list],
    min_price: float = 0.50,
    max_price: float = 15.00,
    min_turnover_hkd: float = 15_000_000.0,
    spec_alloc_cap: float = 0.10,
    fee_rate: float = 0.0035,
) -> pd.DataFrame:
    keys = list(param_grid.keys())
    combos = list(itertools.product(*(param_grid[k] for k in keys)))
    summary_rows = []

    for idx, values in enumerate(combos, start=1):
        params = dict(zip(keys, values))
        stop_pct = min(float(params["stop_loss_pct"]), 8.0)  # 港股單筆止蝕上限 -8%
        tp_pct = float(params["take_profit_pct"])

        trade_rets = []
        for ticker, df in data_map.items():
            cond = (
                (df["Open"] >= min_price)
                & (df["Open"] <= max_price)
                & (df["Turnover_HKD"] >= min_turnover_hkd)
                & (df["Open_Chg_Pct"] >= params["min_chg_pct"])
                & (df["Open_Chg_Pct"] <= params["max_chg_pct"])
                & (df["RVOL_Proxy"] >= params["min_rvol"])
                & (df["Open"] >= df["Typical_Price"])
                & (df["VWAP_Diff_Pct"] <= params["max_vwap_diff_pct"])
            )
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

                # 保守假設：同一日同時觸及止蝕與止賺時先計止蝕
                if low_px <= stop_px:
                    exit_px = stop_px
                elif high_px >= tp_px:
                    exit_px = tp_px
                else:
                    exit_px = close_px

                gross_ret = (exit_px - entry_px) / entry_px
                net_ret = gross_ret - fee_rate
                trade_rets.append(net_ret * spec_alloc_cap)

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
            **params,
            "Effective_Stop_Pct": stop_pct,
            "Trades": len(arr),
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


def run_intraday_csv_backtest(csv_path: str, param_grid: dict[str, list], spec_alloc_cap: float = 0.10, fee_rate: float = 0.0035) -> pd.DataFrame:
    """
    若提供港股分鐘級 CSV（需含 Ticker, Datetime, Open, High, Low, Close, Volume, Prev_Close, RVOL, VWAP），
    嚴格執行跌穿 VWAP 或止蝕位即走，並於 15:45 HKT 前最後一根 bar 平倉不過夜。
    """
    df = pd.read_csv(csv_path)
    required = {"Ticker", "Datetime", "Open", "High", "Low", "Close", "Volume", "Prev_Close", "RVOL", "VWAP"}
    if not required.issubset(set(df.columns)):
        raise ValueError(f"CSV 缺少必要欄位：{sorted(required - set(df.columns))}")

    df["dt_hk"] = pd.to_datetime(df["Datetime"]).dt.tz_localize(HK_TZ, ambiguous="NaT", nonexistent="shift_forward") if pd.to_datetime(df["Datetime"]).dt.tz is None else pd.to_datetime(df["Datetime"]).dt.tz_convert(HK_TZ)
    df = df.dropna(subset=["dt_hk"]).sort_values(["Ticker", "dt_hk"])
    df["trade_date"] = df["dt_hk"].dt.date
    df["bar_time"] = df["dt_hk"].dt.time
    df = df[df["bar_time"] <= FORCE_EXIT_TIME].copy()

    keys = list(param_grid.keys())
    combos = list(itertools.product(*(param_grid[k] for k in keys)))
    rows = []

    for idx, values in enumerate(combos, start=1):
        params = dict(zip(keys, values))
        stop_pct = min(float(params["stop_loss_pct"]), 8.0)
        tp_pct = float(params["take_profit_pct"])
        pnls = []

        for (_, _), g in df.groupby(["Ticker", "trade_date"], sort=False):
            g = g.reset_index(drop=True)
            in_pos = False
            entry_px = 0.0
            stop_px = 0.0
            tp_px = 0.0

            for i, bar in g.iterrows():
                px = float(bar["Close"])
                low_px = float(bar["Low"])
                high_px = float(bar["High"])
                vwap = float(bar["VWAP"])
                prev_close = float(bar["Prev_Close"])
                rvol = float(bar["RVOL"])
                turnover = px * float(bar["Volume"])
                chg_pct = ((px - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
                vwap_diff = ((px - vwap) / vwap * 100.0) if vwap > 0 else 999.0

                if not in_pos:
                    if bar["bar_time"] >= FORCE_EXIT_TIME:
                        continue
                    if (
                        0.50 <= px <= 15.00
                        and turnover >= 15_000_000
                        and params["min_chg_pct"] <= chg_pct <= params["max_chg_pct"]
                        and rvol >= params["min_rvol"]
                        and vwap > 0
                        and px >= vwap
                        and vwap_diff <= params["max_vwap_diff_pct"]
                    ):
                        in_pos = True
                        entry_px = px
                        stop_px = entry_px * (1.0 - stop_pct / 100.0)
                        tp_px = entry_px * (1.0 + tp_pct / 100.0)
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
                        pnls.append(net_ret * spec_alloc_cap)
                        break  # 每日同一標的最多做一輪，避免過度交易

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
            **params,
            "Effective_Stop_Pct": stop_pct,
            "Trades": len(arr),
            "Win_Rate_Pct": round(float((arr > 0).mean() * 100.0), 1),
            "Profit_Factor": round(pf, 2),
            "Avg_Portfolio_Ret_Pct": round(float(arr.mean() * 100.0), 4),
            "Cum_Portfolio_Ret_Pct": round(float(arr.sum() * 100.0), 2),
            "Max_Portfolio_DD_Pct": round(dd, 2),
        })

    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).sort_values(by=["Profit_Factor", "Win_Rate_Pct", "Cum_Portfolio_Ret_Pct"], ascending=False).reset_index(drop=True)


def main():
    parser = argparse.ArgumentParser(description="HK Intraday Radar Parameter Grid Backtest")
    parser.add_argument("--mode", choices=["daily_proxy", "intraday_csv"], default="daily_proxy")
    parser.add_argument("--csv", default="", help="分鐘級回測 CSV 路徑（mode=intraday_csv 時使用）")
    parser.add_argument("--period", default="1y", help="日線代理回測期間，例如 6mo, 1y, 2y")
    parser.add_argument("--tickers", nargs="*", default=DEFAULT_HK_UNIVERSE)
    args = parser.parse_args()

    os.makedirs("backtest/results", exist_ok=True)
    stamp = datetime.now(HK_TZ).strftime("%Y%m%d_%H%M")

    if args.mode == "intraday_csv":
        if not args.csv:
            raise ValueError("使用 --mode intraday_csv 時必須提供 --csv 路徑。")
        res_df = run_intraday_csv_backtest(args.csv, DEFAULT_PARAM_GRID)
        out_path = f"backtest/results/hk_intraday_grid_csv_{stamp}.csv"
    else:
        print(f"[INFO] 啟動港股盤中參數網格回測（日線代理模式，period={args.period}，標的數={len(args.tickers)}）...")
        data_map = prepare_daily_proxy_data(args.tickers, period=args.period)
        res_df = simulate_daily_proxy_grid(data_map, DEFAULT_PARAM_GRID)
        out_path = f"backtest/results/hk_intraday_grid_proxy_{stamp}.csv"

    if res_df.empty:
        print("[WARN] 目前參數組合下未產生任何交易訊號。")
        return

    print("\n================ 港股盤中參數網格回測 Top 10 ================")
    print(res_df.head(10).to_string(index=False))
    res_df.to_csv(out_path, index=False, encoding="utf-8-sig")
    print(f"\n[OK] 網格結果已儲存至：{out_path}")


if __name__ == "__main__":
    main()
