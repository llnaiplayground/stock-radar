import os
import yfinance as yf
import pandas as pd
import numpy as np
from datetime import datetime

# ================= 1. 測試股票池（可按你現有觀察名單替換） =================
US_UNIVERSE = [
    "NVDA", "AVGO", "MSFT", "AAPL", "GOOGL", "META", "AMZN", "TSLA",
    "PANW", "CRWD", "ZS", "FTNT", "NET", "OKTA", "IBM", "PWR", "TMDX"
]
HK_UNIVERSE = [
    "0700.HK", "9988.HK", "3690.HK", "1211.HK", "0992.HK", "0763.HK",
    "6869.HK", "0268.HK", "3888.HK", "0941.HK", "1810.HK", "2382.HK"
]

# 市場參數設定
MARKET_CONFIG = {
    "US": {
        "benchmark": "SPY",
        "min_price": 20.0,
        "min_dollar_vol": 40_000_000,   # 約等於 $20 x 2M 股
        "atr_ratio_max": 0.65,
        "range_20d_max": 0.15,
        "vol_dryup_max": 0.75,
        "fee_rate": 0.001,              # 雙邊估算手續費與滑點 0.1%
    },
    "HK": {
        "benchmark": "2800.HK",
        "min_price": 5.0,
        "min_dollar_vol": 30_000_000,   # 日均成交額 3,000 萬港元
        "atr_ratio_max": 0.70,
        "range_20d_max": 0.18,
        "vol_dryup_max": 0.80,
        "fee_rate": 0.0035,             # 港股印花稅 + 佣金雙邊約 0.35%
    }
}

def calc_indicators(df: pd.DataFrame, bench_close: pd.Series) -> pd.DataFrame:
    df = df.copy()
    # 均線
    df["SMA50"] = df["Close"].rolling(50).mean()
    df["SMA200"] = df["Close"].rolling(200).mean()
    df["SMA200_20d_ago"] = df["SMA200"].shift(20)

    # ATR (14日均值基準，比較近10日 vs 近50日波幅收縮)
    high_low = df["High"] - df["Low"]
    high_close = (df["High"] - df["Close"].shift(1)).abs()
    low_close = (df["Low"] - df["Close"].shift(1)).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    df["ATR10"] = tr.rolling(10).mean()
    df["ATR50"] = tr.rolling(50).mean()

    # 近20日價格區間波幅 (Tightness)
    high_20 = df["High"].rolling(20).max()
    low_20 = df["Low"].rolling(20).min()
    df["Range20d"] = (high_20 - low_20) / low_20

    # 成交量與成交額
    df["DollarVol30"] = (df["Close"] * df["Volume"]).rolling(30).mean()
    df["Vol5"] = df["Volume"].rolling(5).mean()
    df["Vol50"] = df["Volume"].rolling(50).mean()

    # 63日相對強度 (個股報酬 - 大盤報酬)
    stock_ret_63 = df["Close"].pct_change(63)
    bench_aligned = bench_close.reindex(df.index).ffill()
    bench_ret_63 = bench_aligned.pct_change(63)
    df["RS_63d"] = stock_ret_63 - bench_ret_63

    # 前一日的10日最高價（作為次日樞紐突破點 Pivot）
    df["Pivot10"] = df["High"].rolling(10).max().shift(1)

    # 計算未來 5, 10, 20 個交易日報酬與期間最大回撤
    for horizon in [5, 10, 20]:
        df[f"FwdRet_{horizon}d"] = df["Close"].shift(-horizon) / df["Close"] - 1
        future_low = df["Low"].iloc[::-1].rolling(horizon).min().iloc[::-1].shift(-1)
        df[f"FwdMAE_{horizon}d"] = future_low / df["Close"] - 1

    return df

def run_market_backtest(market: str, tickers: list, period: str = "2y") -> pd.DataFrame:
    cfg = MARKET_CONFIG[market]
    print(f"\n[{market}] 正在下載基準指數 {cfg['benchmark']} 與 {len(tickers)} 檔標的 ({period})...")
    bench_df = yf.download(cfg["benchmark"], period=period, progress=False, auto_adjust=True)
    if isinstance(bench_df.columns, pd.MultiIndex):
        bench_df.columns = bench_df.columns.get_level_values(0)
    bench_close = bench_df["Close"]

    records = []
    for ticker in tickers:
        df = yf.download(ticker, period=period, progress=False, auto_adjust=True)
        if df.empty or len(df) < 230:
            continue
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        df = calc_indicators(df, bench_close)

        # 前一日必須已經符合 Stage 2 + 流動性 + VCP 收縮 + RS > 0
        cond_stage2 = (
            (df["Close"].shift(1) > df["SMA50"].shift(1)) &
            (df["SMA50"].shift(1) > df["SMA200"].shift(1)) &
            (df["SMA200"].shift(1) > df["SMA200_20d_ago"].shift(1))
        )
        cond_liq = (
            (df["Close"].shift(1) >= cfg["min_price"]) &
            (df["DollarVol30"].shift(1) >= cfg["min_dollar_vol"])
        )
        cond_vcp = (
            (df["ATR10"].shift(1) / df["ATR50"].shift(1) <= cfg["atr_ratio_max"]) &
            (df["Range20d"].shift(1) <= cfg["range_20d_max"]) &
            (df["Vol5"].shift(1) / df["Vol50"].shift(1) <= cfg["vol_dryup_max"])
        )
        cond_rs = df["RS_63d"].shift(1) > 0

        # 當日放量突破前一日 10 日高點
        cond_breakout = (df["Close"] > df["Pivot10"]) & (df["Volume"] > df["Vol50"])

        # 對照組：單純放量突破 10 日高點（無 Stage 2 / VCP / RS 過濾）
        base_signals = df[cond_breakout & cond_liq].copy()
        base_signals["Strategy"] = "Baseline_Breakout"

        # 實驗組：完整 Minervini 過濾後突破
        vcp_signals = df[cond_breakout & cond_liq & cond_stage2 & cond_vcp & cond_rs].copy()
        vcp_signals["Strategy"] = "Minervini_Stage2_VCP_RS"

        for sub in [base_signals, vcp_signals]:
            if sub.empty:
                continue
            sub = sub.dropna(subset=["FwdRet_20d"])
            # 去除連續 5 日內的重複訊號，避免同一波段重複計算
            sub = sub[sub.index.to_series().diff().dt.days.fillna(99) > 5]
            for dt, row in sub.iterrows():
                records.append({
                    "Market": market,
                    "Ticker": ticker,
                    "Date": dt.strftime("%Y-%m-%d"),
                    "Strategy": row["Strategy"],
                    "Close": round(row["Close"], 2),
                    "RS_63d": round(row["RS_63d"] * 100, 1),
                    "NetRet_5d": round((row["FwdRet_5d"] - cfg["fee_rate"]) * 100, 2),
                    "NetRet_10d": round((row["FwdRet_10d"] - cfg["fee_rate"]) * 100, 2),
                    "NetRet_20d": round((row["FwdRet_20d"] - cfg["fee_rate"]) * 100, 2),
                    "MaxDD_20d": round(row["FwdMAE_20d"] * 100, 2),
                })

    return pd.DataFrame(records)

def summarize(df: pd.DataFrame):
    if df.empty:
        print("沒有產生任何訊號，請檢查數據或放寬 VCP 參數。")
        return
    print("\n================ 回測結果對比摘要（已扣除估算手續費） ================")
    grouped = df.groupby(["Market", "Strategy"]).agg(
        訊號次數=("Ticker", "count"),
        日均10日勝率=("NetRet_10d", lambda x: f"{(x > 0).mean()*100:.1f}%"),
        平均10日淨報酬=("NetRet_10d", lambda x: f"{x.mean():.2f}%"),
        日均20日勝率=("NetRet_20d", lambda x: f"{(x > 0).mean()*100:.1f}%"),
        平均20日淨報酬=("NetRet_20d", lambda x: f"{x.mean():.2f}%"),
        平均20日最大回撤=("MaxDD_20d", lambda x: f"{x.mean():.2f}%"),
    )
    print(grouped.to_string())

if __name__ == "__main__":
    os.makedirs("backtest/results", exist_ok=True)
    us_res = run_market_backtest("US", US_UNIVERSE, period="2y")
    hk_res = run_market_backtest("HK", HK_UNIVERSE, period="2y")
    all_res = pd.concat([us_res, hk_res], ignore_index=True)

    summarize(all_res)
    out_path = f"backtest/results/vcp_rs_backtest_{datetime.now().strftime('%Y%m%d')}.csv"
    all_res.to_csv(out_path, index=False, encoding="utf-8-sig")
    print(f"\n明細已儲存至: {out_path}")
