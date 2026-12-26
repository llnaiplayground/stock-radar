# -*- coding: utf-8 -*-
"""
backtest/blien_thematic_lockbox_bt.py
純研究零未來函數驗證：針對 @blien_stock 觀察名單中非標普 500 題材股（加 BE/PWR 電力基準），
套用現行 Stock-Radar 美股日線 V2（Stage 2 + RS63>0 + 貼 20MA -1.5%~+5.0% + 2.5×ATR + 1B + 21d），
並經由 backtest/lockbox_guard.py 三段式鎖箱盲測閘門（IS / VAL 6M / LOCKBOX 6M）把關。
零改動任何實盤程式碼與觀察池。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtest.lockbox_guard import (  # noqa: E402
    compute_three_way_splits,
    evaluate_lockbox_gate,
    record_lockbox_peek,
)
from backtest.vix_regime_backtest import _load_tz_normalized_csv  # noqa: E402
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402

CACHE_US_DIR = ROOT / "backtest" / "data_cache" / "US"
RESULTS_DIR = ROOT / "backtest" / "results"
OUT_CSV = RESULTS_DIR / "blien_thematic_lockbox_20261226.csv"

TARGET_TICKERS: list[tuple[str, str]] = [
    ("ATI", "資源材料/航太合金 (非標普)"),
    ("CDNA", "生技分子診斷 (非標普)"),
    ("GH", "生技液體活檢 (非標普)"),
    ("TIGO", "拉美電信 (非標普)"),
    ("FROG", "軟件 DevOps (非標普)"),
    ("RBRK", "資安數據備份 (非標普)"),
    ("LSCC", "FPGA 低功耗晶片 (非標普)"),
    ("RBLX", "遊戲元宇宙 (非標普)"),
    ("HNGE", "數碼醫療健康 (非標普)"),
    ("NTSK", "資安雲端 (非標普)"),
    ("BE", "電力/燃料電池 (已入池對照)"),
    ("PWR", "電力基建 (已入池對照)"),
]


def _normalize_yf_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = [c[0] if isinstance(c, tuple) else c for c in out.columns]
    keep = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in out.columns]
    out = out[keep].dropna(subset=["Open", "High", "Low", "Close"])
    idx = pd.to_datetime(out.index)
    if idx.tz is not None:
        idx = idx.tz_convert(None)
    out.index = idx.normalize()
    out = out[~out.index.duplicated(keep="last")].sort_index()
    for c in keep:
        out[c] = pd.to_numeric(out[c], errors="coerce")
    return out.dropna(subset=["Open", "High", "Low", "Close"])


def _load_ticker_df(tk: str, min_end_dt: pd.Timestamp) -> tuple[pd.DataFrame, str]:
    csv_path = CACHE_US_DIR / f"{tk}.csv"
    if csv_path.exists():
        try:
            df = _load_tz_normalized_csv(csv_path)
            if not df.empty and df.index[-1] >= (min_end_dt - pd.Timedelta(days=10)) and len(df) >= 250:
                return _normalize_yf_df(df), "local_cache"
        except Exception:
            pass

    import yfinance as yf

    dl = yf.download(tk, period="3y", interval="1d", auto_adjust=False, progress=False, threads=False)
    return _normalize_yf_df(dl), "yfinance_3y"


def _compute_atr14_pct_series(df: pd.DataFrame) -> pd.Series:
    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    prev_c = close.shift(1)
    tr = pd.concat([(high - low).abs(), (high - prev_c).abs(), (low - prev_c).abs()], axis=1).max(axis=1)
    atr14 = tr.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean()
    return (atr14 / close.replace(0.0, np.nan)) * 100.0


def simulate_single_ticker_v2(
    tk: str,
    df: pd.DataFrame,
    spy_c: pd.Series,
    spy_red: pd.Series,
    sim_start_dt: pd.Timestamp,
) -> pd.DataFrame:
    """嚴格零未來函數模擬單隻美股 V2（t 收市訊號 -> t+1 開市進場 -> 2.5×ATR + 1B + 21d）。"""
    if len(df) < 220:
        return pd.DataFrame()

    ma20 = df["Close"].rolling(20, min_periods=20).mean()
    atr14_pct = _compute_atr14_pct_series(df)
    fee = 0.0005  # 0.05% per side = 0.10% round-trip

    dates = df.index
    opens = df["Open"].to_numpy(dtype=float)
    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    closes = df["Close"].to_numpy(dtype=float)
    ma20_arr = ma20.to_numpy(dtype=float)
    atr_arr = atr14_pct.to_numpy(dtype=float)

    spy_red_aligned = spy_red.reindex(dates).fillna(False).to_numpy(dtype=bool)
    spy_c_aligned = spy_c.reindex(dates).ffill()

    pos: dict | None = None
    trades: list[dict] = []

    for t in range(200, len(df)):
        dt = dates[t]

        # 1. Manage open position (conservative SL before TP, gap-down aware)
        if pos is not None:
            held_days = t - pos["entry_idx"]
            time_limit = 21 if pos["step_stage"] == 0 else 45
            exit_px = None
            exit_reason = None

            if lows[t] <= pos["stop_px"]:
                exit_px = min(opens[t], pos["stop_px"])
                exit_reason = "SL" if pos["step_stage"] == 0 else f"STEP{pos['step_stage']}_SL"
            elif highs[t] >= pos["tp_px"]:
                exit_px = pos["tp_px"]
                exit_reason = "TP" if pos["step_stage"] == 0 else f"STEP{pos['step_stage']}_TP"
            elif held_days >= time_limit:
                exit_px = closes[t]
                exit_reason = "TIME_21D" if pos["step_stage"] == 0 else "TIME_45D"

            if exit_px is not None:
                net_ret = ((exit_px * (1.0 - fee)) / (pos["entry_px"] * (1.0 + fee))) - 1.0
                trades.append({
                    "ticker": tk,
                    "entry_date": pos["entry_date"],
                    "exit_date": dt.strftime("%Y-%m-%d"),
                    "entry_px": round(pos["entry_px"], 2),
                    "exit_px": round(float(exit_px), 2),
                    "exit_reason": exit_reason,
                    "hold_days": held_days,
                    "net_ret": float(net_ret),
                })
                pos = None
            else:
                # End-of-day 1B StepUp (effective strictly from t+1 onward)
                if np.isfinite(ma20_arr[t]) and closes[t] >= ma20_arr[t]:
                    if pos["step_stage"] < 2 and closes[t] >= pos["entry_px"] * 1.22:
                        pos["stop_px"] = max(pos["stop_px"], pos["entry_px"] * 1.15)
                        pos["tp_px"] = max(pos["tp_px"], pos["entry_px"] * 1.38)
                        pos["step_stage"] = 2
                    elif pos["step_stage"] < 1 and closes[t] >= pos["entry_px"] * 1.10:
                        pos["stop_px"] = max(pos["stop_px"], pos["entry_px"] * 1.05)
                        pos["tp_px"] = max(pos["tp_px"], pos["entry_px"] * 1.24)
                        pos["step_stage"] = 1

        # 2. Signal check at EOD t -> enter at t+1 Open
        if pos is None and t + 1 < len(df) and dates[t + 1] >= sim_start_dt:
            if spy_red_aligned[t]:
                continue
            if not (np.isfinite(ma20_arr[t]) and ma20_arr[t] > 0 and np.isfinite(atr_arr[t]) and atr_arr[t] > 0):
                continue
            dist20 = (closes[t] / ma20_arr[t] - 1.0) * 100.0
            if not (-1.5 <= dist20 <= 5.0):
                continue

            res = evaluate_trend_rs_vcp(df.iloc[: t + 1], spy_c_aligned.iloc[: t + 1], market="US")
            rs_val = res.get("rs_value")
            if res.get("trend_ok") is True and rs_val is not None and float(rs_val) > 0.0:
                entry_px = float(opens[t + 1])
                if not (np.isfinite(entry_px) and entry_px > 0):
                    continue
                stop_pct = min(0.12, max(0.05, 2.5 * float(atr_arr[t]) / 100.0))
                tp_pct = min(0.30, max(0.12, 5.0 * float(atr_arr[t]) / 100.0))
                pos = {
                    "entry_idx": t + 1,
                    "entry_date": dates[t + 1].strftime("%Y-%m-%d"),
                    "entry_px": entry_px,
                    "stop_px": entry_px * (1.0 - stop_pct),
                    "tp_px": entry_px * (1.0 + tp_pct),
                    "step_stage": 0,
                }

    return pd.DataFrame(trades)


def main() -> None:
    try:
        spy_dl, spy_src = _load_ticker_df("SPY", pd.Timestamp.now().normalize())
        if not spy_dl.empty and len(spy_dl) >= 520:
            spy_df = spy_dl
            print(f"[LOCKBOX] SPY loaded from {spy_src} ({spy_df.index[0].date()}..{spy_df.index[-1].date()})")
        else:
            raise ValueError("SPY download incomplete")
    except Exception:
        spy_df = _normalize_yf_df(_load_tz_normalized_csv(CACHE_US_DIR / "SPY.csv"))
        print(f"[LOCKBOX] SPY fallback to local_cache ({spy_df.index[0].date()}..{spy_df.index[-1].date()})")
    master = spy_df.index
    spy_c = spy_df["Close"]
    spy_ma50 = spy_c.rolling(50, min_periods=50).mean()
    spy_chg1d = spy_c.pct_change() * 100.0
    spy_red = (spy_c < spy_ma50) | (spy_chg1d <= -2.0)

    # 2Y window (~504 trading days) split cleanly into IS / VAL(126d) / LOCKBOX(126d)
    start_2y = master[-1] - pd.DateOffset(years=2)
    master_2y = master[master >= start_2y]
    splits = compute_three_way_splits(master_2y, val_days=126, lockbox_days=126)
    print(
        f"[LOCKBOX] Splits | IS: {splits['is_start'].date()}..{splits['is_end'].date()} ({splits['is_days']}d) "
        f"| VAL: {splits['val_start'].date()}..{splits['val_end'].date()} ({splits['val_days']}d) "
        f"| LOCKBOX: {splits['lockbox_start'].date()}..{splits['lockbox_end'].date()} ({splits['lockbox_days']}d)"
    )

    rows: list[dict] = []
    for tk, label in TARGET_TICKERS:
        try:
            df, src = _load_ticker_df(tk, master[-1])
        except Exception as exc:
            rows.append({"ticker": tk, "label": label, "source": "ERROR", "verdict": f"DL_ERR:{exc}"})
            continue

        if df.empty:
            rows.append({"ticker": tk, "label": label, "source": src, "verdict": "EMPTY"})
            continue

        bars = len(df)
        latest_c = float(df["Close"].iloc[-1])
        dv20_m = float((df["Close"] * df["Volume"]).tail(20).mean()) / 1_000_000.0
        atr_ser = _compute_atr14_pct_series(df)
        atr_now = float(atr_ser.iloc[-1]) if np.isfinite(atr_ser.iloc[-1]) else 0.0
        ma20_now = float(df["Close"].rolling(20).mean().iloc[-1]) if bars >= 20 else np.nan
        dist20_now = ((latest_c / ma20_now - 1.0) * 100.0) if (np.isfinite(ma20_now) and ma20_now > 0) else np.nan
        now_sig = evaluate_trend_rs_vcp(df, spy_c, market="US") if bars >= 65 else {"trend_ok": False, "rs_value": None}

        if bars < 300:
            rows.append({
                "ticker": tk,
                "label": label,
                "source": src,
                "bars": bars,
                "close": round(latest_c, 2),
                "dv20_m": round(dv20_m, 1),
                "atr14_pct": round(atr_now, 2),
                "stage2_now": bool(now_sig.get("trend_ok")),
                "rs63_now": now_sig.get("rs_value"),
                "dist20_now_pct": round(float(dist20_now), 1) if np.isfinite(dist20_now) else None,
                "is_n": 0, "is_pf": 0.0, "is_sum_pct": 0.0,
                "val_n": 0, "val_pf": 0.0, "val_sum_pct": 0.0,
                "lb_n": 0, "lb_pf": 0.0, "lb_sum_pct": 0.0, "lb_avg_pct": 0.0,
                "all_n": 0, "all_wr_pct": 0.0, "all_pf": 0.0, "all_sum_pct": 0.0,
                "verdict": "SHORT_HISTORY",
            })
            continue

        trades_df = simulate_single_ticker_v2(tk, df, spy_c, spy_red, splits["is_start"])
        gate = evaluate_lockbox_gate(
            trades_df,
            val_start=splits["val_start"],
            lockbox_start=splits["lockbox_start"],
        )
        rows.append({
            "ticker": tk,
            "label": label,
            "source": src,
            "bars": bars,
            "close": round(latest_c, 2),
            "dv20_m": round(dv20_m, 1),
            "atr14_pct": round(atr_now, 2),
            "stage2_now": bool(now_sig.get("trend_ok")),
            "rs63_now": now_sig.get("rs_value"),
            "dist20_now_pct": round(float(dist20_now), 1) if np.isfinite(dist20_now) else None,
            "is_n": gate["is"]["n"],
            "is_pf": gate["is"]["pf"],
            "is_sum_pct": gate["is"]["sum_ret_pct"],
            "val_n": gate["val"]["n"],
            "val_pf": gate["val"]["pf"],
            "val_sum_pct": gate["val"]["sum_ret_pct"],
            "lb_n": gate["lockbox"]["n"],
            "lb_pf": gate["lockbox"]["pf"],
            "lb_sum_pct": gate["lockbox"]["sum_ret_pct"],
            "lb_avg_pct": gate["lockbox"]["avg_ret_pct"],
            "all_n": gate["all"]["n"],
            "all_wr_pct": gate["all"]["win_rate_pct"],
            "all_pf": gate["all"]["pf"],
            "all_sum_pct": gate["all"]["sum_ret_pct"],
            "verdict": gate["verdict"],
        })

    out_df = pd.DataFrame(rows)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_df.to_csv(OUT_CSV, index=False, encoding="utf-8-sig")

    passed_list = out_df.loc[out_df["verdict"] == "PASS", "ticker"].tolist() if "verdict" in out_df.columns else []
    non_empty_count = int((out_df["verdict"] != "EMPTY").sum()) if "verdict" in out_df.columns else 0
    if non_empty_count >= 10:
        peek = record_lockbox_peek(
            study_family="us_thematic_watchlist",
            description="blien_stock 12-ticker non-S&P thematic V2(2.5xATR+1B+21d) 3-way Lockbox check",
            verdict_summary=f"PASS={passed_list or ['NONE']} ({len(passed_list)}/{len(TARGET_TICKERS)})",
        )
        print(f"[LOCKBOX QUOTA] used={peek['used_this_week']}/{peek['weekly_quota']} (exceeded={peek['quota_exceeded']})")
    else:
        print(f"[LOCKBOX QUOTA] skipped recording because only {non_empty_count}/{len(TARGET_TICKERS)} tickers loaded")

    print(f"\n[SAVED] {OUT_CSV}")
    cols = [
        "ticker", "bars", "close", "dv20_m", "atr14_pct", "stage2_now", "rs63_now", "dist20_now_pct",
        "is_n", "is_pf", "is_sum_pct", "val_n", "val_pf", "val_sum_pct",
        "lb_n", "lb_pf", "lb_sum_pct", "all_n", "all_wr_pct", "all_pf", "all_sum_pct", "verdict",
    ]
    present = [c for c in cols if c in out_df.columns]
    print(out_df[present].to_string(index=False))


if __name__ == "__main__":
    main()
