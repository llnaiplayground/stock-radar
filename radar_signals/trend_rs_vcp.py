from __future__ import annotations

from typing import Any, Literal

import numpy as np
import pandas as pd

MarketType = Literal["US", "HK"]


def _compute_atr(df: pd.DataFrame, period: int) -> pd.Series:
    """計算 Wilder ATR（支援 High/Low/Close，若缺 High/Low 則退回 Close 變化）。"""
    close = df["Close"].astype(float)
    if {"High", "Low"}.issubset(df.columns):
        high = df["High"].astype(float)
        low = df["Low"].astype(float)
        prev_close = close.shift(1)
        tr = pd.concat(
            [
                (high - low).abs(),
                (high - prev_close).abs(),
                (low - prev_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
    else:
        tr = close.diff().abs()

    return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def _calc_excess_return(
    stock_close: pd.Series,
    bench_close: pd.Series | None,
    lookback: int,
) -> float | None:
    """計算相對基準指數於 lookback 交易日的超額報酬（小數形式，例如 +0.045 = +4.5%）。"""
    if bench_close is None or bench_close.empty or len(stock_close) <= lookback:
        return None

    s_aligned, b_aligned = stock_close.align(bench_close.astype(float), join="inner")
    s_aligned = s_aligned.dropna()
    b_aligned = b_aligned.reindex(s_aligned.index).ffill().dropna()

    # 若索引無法對齊（例如無 DatetimeIndex），改以尾段長度對齊
    if len(s_aligned) <= lookback or len(b_aligned) <= lookback:
        s_tail = stock_close.dropna().iloc[-(lookback + 1) :]
        b_tail = bench_close.dropna().astype(float).iloc[-(lookback + 1) :]
        if len(s_tail) <= lookback or len(b_tail) <= lookback:
            return None
        s_ret = s_tail.iloc[-1] / s_tail.iloc[0] - 1.0
        b_ret = b_tail.iloc[-1] / b_tail.iloc[0] - 1.0
    else:
        s_ret = s_aligned.iloc[-1] / s_aligned.iloc[-(lookback + 1)] - 1.0
        b_ret = b_aligned.iloc[-1] / b_aligned.iloc[-(lookback + 1)] - 1.0

    if not np.isfinite(s_ret) or not np.isfinite(b_ret):
        return None
    return float(s_ret - b_ret)


def _calc_rs_line_near_high(
    stock_close: pd.Series,
    bench_close: pd.Series | None,
    lookback: int = 63,
    threshold: float = 0.98,
) -> bool:
    """判斷個股相對基準指數強弱線 (Stock / Benchmark) 是否處於近 lookback 日高位 >= threshold。"""
    if bench_close is None or bench_close.empty or len(stock_close) < 20:
        return False

    s_aligned, b_aligned = stock_close.align(bench_close.astype(float), join="inner")
    s_aligned = s_aligned.dropna()
    b_aligned = b_aligned.reindex(s_aligned.index).ffill().dropna()

    if len(s_aligned) < 20 or len(b_aligned) < 20:
        min_len = min(len(stock_close.dropna()), len(bench_close.dropna()))
        if min_len < 20:
            return False
        s_tail = stock_close.dropna().iloc[-min_len:].reset_index(drop=True)
        b_tail = bench_close.dropna().astype(float).iloc[-min_len:].reset_index(drop=True)
        rs_line = (s_tail / b_tail.replace(0.0, np.nan)).dropna().tail(lookback)
    else:
        rs_line = (s_aligned / b_aligned.replace(0.0, np.nan)).dropna().tail(lookback)

    if len(rs_line) < 20:
        return False
    rs_max = float(rs_line.max())
    rs_now = float(rs_line.iloc[-1])
    if not (np.isfinite(rs_max) and rs_max > 0 and np.isfinite(rs_now)):
        return False
    return bool(rs_now >= rs_max * threshold)


def evaluate_trend_rs_vcp(
    df: pd.DataFrame,
    benchmark_close: pd.Series | None = None,
    market: MarketType = "US",
) -> dict[str, Any]:
    """
    評估單一股票日線 DataFrame 的趨勢（Trend）、相對強度（RS）與波幅收縮（VCP / 低波收縮）。

    參數:
        df: 需包含 'Close' 與 'Volume'（可選 'High', 'Low', 'Turnover'）的日線 DataFrame。
        benchmark_close: 基準指數收市價序列（美股建議傳入 SPY，港股建議傳入 2800.HK）。
        market: 'US' 或 'HK'。

    回傳精簡 dict:
        {
            "market": "US" | "HK",
            "rule_code": str,
            "trend_ok": bool,
            "rs_value": float | None,      # 超額報酬（例如 0.082 代表相對基準高 8.2%）
            "vcp_tight": bool,
            "near_sma20": bool,
            "tags": list[str],
            "badge_text": str,
        }
    """
    mkt = market.upper()
    if mkt not in ("US", "HK"):
        raise ValueError(f"Unsupported market: {market}. Expected 'US' or 'HK'.")

    rule_code = "US_Trend_RS_VCP" if mkt == "US" else "HK_MidTrend_RS20"
    empty_result: dict[str, Any] = {
        "market": mkt,
        "rule_code": rule_code,
        "trend_ok": False,
        "rs_value": None,
        "rs_line_near_high": False,
        "vcp_tight": False,
        "near_sma20": False,
        "tags": [],
        "badge_text": "",
    }

    if df is None or df.empty or "Close" not in df.columns:
        return empty_result

    work = df.copy()
    if isinstance(work.index, pd.DatetimeIndex):
        work = work.sort_index()
        if work.index.tz is not None:
            work.index = work.index.tz_localize(None)

    close = work["Close"].astype(float)
    volume = work["Volume"].astype(float) if "Volume" in work.columns else pd.Series(0.0, index=work.index)

    min_bars = 225 if mkt == "US" else 65
    if len(close.dropna()) < min_bars:
        return empty_result

    last_close = float(close.iloc[-1])
    if not np.isfinite(last_close) or last_close <= 0:
        return empty_result

    # 30 日均成交額（優先使用 Turnover，否則以 Close * Volume 估算）
    if "Turnover" in work.columns:
        turnover_series = work["Turnover"].astype(float)
    else:
        turnover_series = close * volume
    avg_turnover_30d = float(turnover_series.tail(30).mean())

    sma20 = close.rolling(20, min_periods=20).mean()
    sma50 = close.rolling(50, min_periods=50).mean()
    atr10 = _compute_atr(work, 10)
    atr50 = _compute_atr(work, 50)

    last_sma20 = float(sma20.iloc[-1]) if np.isfinite(sma20.iloc[-1]) else np.nan
    last_sma50 = float(sma50.iloc[-1]) if np.isfinite(sma50.iloc[-1]) else np.nan
    last_atr10 = float(atr10.iloc[-1]) if np.isfinite(atr10.iloc[-1]) else np.nan
    last_atr50 = float(atr50.iloc[-1]) if np.isfinite(atr50.iloc[-1]) else np.nan

    atr_ratio = (
        (last_atr10 / last_atr50)
        if (np.isfinite(last_atr10) and np.isfinite(last_atr50) and last_atr50 > 0)
        else np.nan
    )

    near_sma20 = bool(
        np.isfinite(last_sma20)
        and last_sma20 > 0
        and abs(last_close - last_sma20) / last_sma20 <= 0.02
    )

    tags: list[str] = []
    rs_line_near_high = False

    if mkt == "US":
        sma200 = close.rolling(200, min_periods=200).mean()
        last_sma200 = float(sma200.iloc[-1]) if np.isfinite(sma200.iloc[-1]) else np.nan
        sma200_20d_ago = (
            float(sma200.iloc[-21])
            if (len(sma200) >= 21 and np.isfinite(sma200.iloc[-21]))
            else np.nan
        )
        sma200_slope_20d = (
            (last_sma200 - sma200_20d_ago)
            if (np.isfinite(last_sma200) and np.isfinite(sma200_20d_ago))
            else np.nan
        )

        rs_val = _calc_excess_return(close, benchmark_close, lookback=63)
        price_ok = last_close >= 20.0
        liq_ok = np.isfinite(avg_turnover_30d) and avg_turnover_30d >= 40_000_000.0
        ma_stack_ok = (
            np.isfinite(last_sma50)
            and np.isfinite(last_sma200)
            and np.isfinite(sma200_slope_20d)
            and (last_close > last_sma50 > last_sma200)
            and (sma200_slope_20d > 0.0)
        )
        rs_ok = rs_val is not None and rs_val > 0.0
        trend_ok = bool(price_ok and liq_ok and ma_stack_ok and rs_ok)

        # VCP 波動收縮：ATR10/ATR50 <= 0.85 或 20日高低波幅 <= 22%
        high_20 = work["High"].astype(float).tail(20).max() if "High" in work.columns else close.tail(20).max()
        low_20 = work["Low"].astype(float).tail(20).min() if "Low" in work.columns else close.tail(20).min()
        range_20d_pct = (
            float((high_20 - low_20) / low_20)
            if (np.isfinite(high_20) and np.isfinite(low_20) and low_20 > 0)
            else np.nan
        )
        vcp_tight = bool(
            (np.isfinite(atr_ratio) and atr_ratio <= 0.85)
            or (np.isfinite(range_20d_pct) and range_20d_pct <= 0.22)
        )

        rs_line_near_high = _calc_rs_line_near_high(close, benchmark_close, lookback=63, threshold=0.98)

        if trend_ok:
            tags.append("US趨勢+RS63")
            if rs_line_near_high:
                tags.append("RS線近頂")
            if vcp_tight:
                tags.append("VCP波動收縮")

    else:  # HK
        rs_val = _calc_excess_return(close, benchmark_close, lookback=20)
        price_ok = last_close >= 5.0
        liq_ok = np.isfinite(avg_turnover_30d) and avg_turnover_30d >= 30_000_000.0
        ma_ok = np.isfinite(last_sma50) and (last_close > last_sma50)
        rs_ok = rs_val is not None and rs_val > 0.0
        trend_ok = bool(price_ok and liq_ok and ma_ok and rs_ok)

        vol5 = float(volume.tail(5).mean()) if len(volume) >= 5 else np.nan
        vol50 = float(volume.tail(50).mean()) if len(volume) >= 50 else np.nan
        vol_ratio = (vol5 / vol50) if (np.isfinite(vol5) and np.isfinite(vol50) and vol50 > 0) else np.nan

        vcp_tight = bool(
            np.isfinite(atr_ratio)
            and np.isfinite(vol_ratio)
            and (atr_ratio <= 0.85)
            and (vol_ratio <= 0.95)
        )

        if trend_ok:
            tags.append("HK中趨勢+RS20")
            if vcp_tight:
                tags.append("低波收縮")
            if near_sma20:
                tags.append("均線回調觀察")

    rs_rounded = round(rs_val * 100.0, 2) if rs_val is not None else None  # 轉為百分比數值，例如 +6.45 表示 +6.45%
    badge_parts: list[str] = []
    if tags:
        rs_str = f"RS {rs_rounded:+.2f}%" if rs_rounded is not None else "RS N/A"
        badge_parts.append(" | ".join(tags))
        badge_parts.append(rs_str)

    return {
        "market": mkt,
        "rule_code": rule_code,
        "trend_ok": trend_ok,
        "rs_value": rs_rounded,
        "rs_line_near_high": rs_line_near_high,
        "vcp_tight": vcp_tight,
        "near_sma20": near_sma20,
        "tags": tags,
        "badge_text": " · ".join(badge_parts),
    }
