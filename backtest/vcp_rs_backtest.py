import os
import yfinance as yf
import pandas as pd
import numpy as np
from datetime import datetime

# ================= 1. 測試股票池 =================
US_UNIVERSE = [
    "NVDA", "AVGO", "MSFT", "AAPL", "GOOGL", "META", "AMZN", "TSLA",
    "PANW", "CRWD", "ZS", "FTNT", "NET", "OKTA", "IBM", "PWR", "TMDX"
]
HK_UNIVERSE = [
    "0700.HK", "9988.HK", "3690.HK", "1211.HK", "0992.HK", "0763.HK",
    "6869.HK", "0268.HK", "3888.HK", "0941.HK", "1810.HK", "2382.HK"
]

MARKET_CONFIG = {
    "US": {
        "benchmark": "SPY",
        "min_price": 20.0,
        "min_dollar_vol": 40_000_000,
        "fee_rate": 0.001,
    },
    "HK": {
        "benchmark": "2800.HK",
        "min_price": 5.0,
        "min_dollar_vol": 30_000_000,
        "fee_rate": 0.0035,
    }
}

def calc_indicators(df: pd.DataFrame, bench_close: pd.Series) -> pd.DataFrame:
    df = df.copy()
    # 均線
    df["SMA20"] = df["Close"].rolling(20).mean()
    df["SMA50"] = df["Close"].rolling(50).mean()
    df["SMA200"] = df["Close"].rolling(200).mean()
    df["SMA200_20d_ago"] = df["SMA200"].shift(20)

    # ATR 收縮
    high_low = df["High"] - df["Low"]
    high_close = (df["High"] - df["Close"].shift(1)).abs()
    low_close = (df["Low"] - df["Close"].shift(1)).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    df["ATR10"] = tr.rolling(10).mean()
    df["ATR50"] = tr.rolling(50).mean()
    df["ATR_Ratio"] = df["ATR10"] / df["ATR50"]

    # 近20日波幅
    high_20 = df["High"].rolling(20).max()
    low_20 = df["Low"].rolling(20).min()
    df["Range20d"] = (high_20 - low_20) / low_20

    # 成交量與成交額
    df["DollarVol30"] = (df["Close"] * df["Volume"]).rolling(30).mean()
    df["Vol5"] = df["Volume"].rolling(5).mean()
    df["Vol50"] = df["Volume"].rolling(50).mean()
    df["Vol_Ratio"] = df["Vol5"] / df["Vol50"]

    # 相對強度 (20日與63日)
    bench_aligned = bench_close.reindex(df.index).ffill()
    df["RS_20d"] = df["Close"].pct_change(20) - bench_aligned.pct_change(20)
    df["RS_63d"] = df["Close"].pct_change(63) - bench_aligned.pct_change(63)

    # 樞紐突破點 (前一日的10日高點)
    df["Pivot10"] = df["High"].rolling(10).max().shift(1)

    # 未來報酬與最大回撤
    for horizon in [5, 10, 20]:
        df[f"FwdRet_{horizon}d"] = df["Close"].shift(-horizon) / df["Close"] - 1
        future_low = df["Low"].iloc[::-1].rolling(horizon).min().iloc[::-1].shift(-1)
        df[f"FwdMAE_{horizon}d"] = future_low / df["Close"] - 1

    return df

def evaluate_market(market: str, tickers: list, period: str = "2y"):
    cfg = MARKET_CONFIG[market]
    print(f"\n[{market}] 下載基準 {cfg['benchmark']} 與 {len(tickers)} 檔標的...")
    bench_df = yf.download(cfg["benchmark"], period=period, progress=False, auto_adjust=True)
    if isinstance(bench_df.columns, pd.MultiIndex):
        bench_df.columns = bench_df.columns.get_level_values(0)
    bench_close = bench_df["Close"]

    records = []
    funnel_stats = []

    for ticker in tickers:
        df = yf.download(ticker, period=period, progress=False, auto_adjust=True)
        if df.empty or len(df) < 230:
            continue
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        df = calc_indicators(df, bench_close)
        valid = df.iloc[220:].copy()

        # 基礎條件 (用前一日狀態判斷，避免未來函數)
        liq = (df["Close"].shift(1) >= cfg["min_price"]) & (df["DollarVol30"].shift(1) >= cfg["min_dollar_vol"])
        stage2_full = (
            (df["Close"].shift(1) > df["SMA50"].shift(1)) &
            (df["SMA50"].shift(1) > df["SMA200"].shift(1)) &
            (df["SMA200"].shift(1) > df["SMA200_20d_ago"].shift(1))
        )
        stage2_mid = df["Close"].shift(1) > df["SMA50"].shift(1)
        rs63_pos = df["RS_63d"].shift(1) > 0
        rs20_pos = df["RS_20d"].shift(1) > 0

        breakout_10d = (df["Close"] > df["Pivot10"]) & (df["Volume"] > df["Vol50"])
        pullback_sma20 = (
            (df["Close"] >= df["SMA20"] * 0.98) &
            (df["Close"] <= df["SMA20"] * 1.02) &
            (df["Close"] > df["Open"])  # 當日收陽線確認支撐
        )

        # 記錄條件通過天數（漏斗診斷）
        funnel_stats.append({
            "Market": market,
            "Total_Days": len(valid),
            "Liq_Pass": int(liq.loc[valid.index].sum()),
            "Stage2_Full": int((liq & stage2_full).loc[valid.index].sum()),
            "RS63_Pass": int((liq & rs63_pos).loc[valid.index].sum()),
            "ATR_Tight_0.80": int((liq & (df["ATR_Ratio"].shift(1) <= 0.80)).loc[valid.index].sum()),
            "Vol_Dry_0.90": int((liq & (df["Vol_Ratio"].shift(1) <= 0.90)).loc[valid.index].sum()),
        })

        if market == "US":
            vcp_relaxed = (
                (df["ATR_Ratio"].shift(1) <= 0.80) &
                (df["Range20d"].shift(1) <= 0.22) &
                (df["Vol_Ratio"].shift(1) <= 0.90)
            )
            strategies = {
                "A_Baseline_Breakout": liq & breakout_10d,
                "B_Stage2_RS63_Breakout": liq & stage2_full & rs63_pos & breakout_10d,
                "C_Stage2_RS63_VCP_Breakout": liq & stage2_full & rs63_pos & vcp_relaxed & breakout_10d,
                "D_Stage2_RS63_SMA20_Pullback": liq & stage2_full & rs63_pos & pullback_sma20,
            }
        else:
            vcp_hk = (
                (df["ATR_Ratio"].shift(1) <= 0.85) &
                (df["Range20d"].shift(1) <= 0.25) &
                (df["Vol_Ratio"].shift(1) <= 0.95)
            )
            strategies = {
                "A_Baseline_Breakout": liq & breakout_10d,
                "B_MidTrend_RS20_Breakout": liq & stage2_mid & rs20_pos & breakout_10d,
                "C_MidTrend_RS20_VCP_Breakout": liq & stage2_mid & rs20_pos & vcp_hk & breakout_10d,
                "D_Stage2_RS63_SMA20_Pullback": liq & stage2_full & rs63_pos & pullback_sma20,
            }

        for strat_name, cond in strategies.items():
            sub = df[cond].dropna(subset=["FwdRet_20d"]).copy()
            if sub.empty:
                continue
            # 過濾連續 5 日重複訊號
            sub = sub[sub.index.to_series().diff().dt.days.fillna(99) > 5]
            for dt, row in sub.iterrows():
                records.append({
                    "Market": market,
                    "Ticker": ticker,
                    "Date": dt.strftime("%Y-%m-%d"),
                    "Strategy": strat_name,
                    "Close": round(row["Close"], 2),
                    "RS_63d": round(row["RS_63d"] * 100, 1) if pd.notna(row["RS_63d"]) else np.nan,
                    "NetRet_5d": round((row["FwdRet_5d"] - cfg["fee_rate"]) * 100, 2),
                    "NetRet_10d": round((row["FwdRet_10d"] - cfg["fee_rate"]) * 100, 2),
                    "NetRet_20d": round((row["FwdRet_20d"] - cfg["fee_rate"]) * 100, 2),
                    "MaxDD_20d": round(row["FwdMAE_20d"] * 100, 2),
                })

    return pd.DataFrame(records), pd.DataFrame(funnel_stats)

def profit_factor(series: pd.Series) -> float:
    gains = series[series > 0].sum()
    losses = abs(series[series < 0].sum())
    if losses == 0:
        return round(gains, 2) if gains > 0 else 0.0
    return round(gains / losses, 2)

def summarize(df: pd.DataFrame, funnel_df: pd.DataFrame):
    print("\n================ 1. 條件漏斗通過率（診斷邊一關最嚴） ================")
    f_sum = funnel_df.groupby("Market").sum()
    for col in ["Liq_Pass", "Stage2_Full", "RS63_Pass", "ATR_Tight_0.80", "Vol_Dry_0.90"]:
        f_sum[col] = (f_sum[col] / f_sum["Total_Days"] * 100).round(1).astype(str) + "%"
    print(f_sum[["Total_Days", "Liq_Pass", "Stage2_Full", "RS63_Pass", "ATR_Tight_0.80", "Vol_Dry_0.90"]].to_string())

    if df.empty:
        print("\n沒有產生任何策略訊號。")
        return

    print("\n================ 2. 港美股候選 Formula 回測表現對比 ================")
    grouped = df.groupby(["Market", "Strategy"]).agg(
        訊號次數=("Ticker", "count"),
        涵蓋股數=("Ticker", "nunique"),
        _10日勝率=("NetRet_10d", lambda x: f"{(x > 0).mean()*100:.1f}%"),
        _10日均報酬=("NetRet_10d", lambda x: f"{x.mean():.2f}%"),
        _20日勝率=("NetRet_20d", lambda x: f"{(x > 0).mean()*100:.1f}%"),
        _20日均報酬=("NetRet_20d", lambda x: f"{x.mean():.2f}%"),
        _20日中位數=("NetRet_20d", lambda x: f"{x.median():.2f}%"),
        _20日賺蝕比=("NetRet_20d", profit_factor),
        平均20日最大回撤=("MaxDD_20d", lambda x: f"{x.mean():.2f}%"),
    )
    print(grouped.to_string())

if __name__ == "__main__":
    os.makedirs("backtest/results", exist_ok=True)
    us_res, us_fun = evaluate_market("US", US_UNIVERSE, period="2y")
    hk_res, hk_fun = evaluate_market("HK", HK_UNIVERSE, period="2y")

    all_res = pd.concat([us_res, hk_res], ignore_index=True)
    all_fun = pd.concat([us_fun, hk_fun], ignore_index=True)

    summarize(all_res, all_fun)
    out_path = f"backtest/results/vcp_rs_grid_{datetime.now().strftime('%Y%m%d')}.csv"
    all_res.to_csv(out_path, index=False, encoding="utf-8-sig")
    print(f"\n完整明細已儲存至: {out_path}")
