# -*- coding: utf-8 -*-
"""
backtest/dynamic_tp_backtest.py
零未來函數回測：對比富途 OCO 實戰下 4 套「固定止賺 vs 動態上調／下調止賺」出場機制（近 2 年，最多持有 45 個交易日）：
入場基準：
  - 美股 (US)：S2 開關允許區（SPY >= 50MA 且無單日 >=2% 急瀉）內，貼近 20 日線 (-1.5% ~ +5%) 之 Stage 2 + RS63 + VCP Top 3 領頭羊（T+1 開市買入，雙邊費率 0.05%）
  - 港股 (HK)：港股日線四關 >= 8.0 或 🔥放量起爆初段 (0%~+12% 距 20MA) Top 3 強勢股（T+1 開市買入，雙邊印花稅及費率 0.35%）

對比 4 套富途 OCO 相容出場機制（全程僅用當日收市已知指標調整「次日 T+1 生效」的 OCO 止賺/止損價，0 未來函數）：
  1. E1_Fixed_OCO_12       : 傳統固定 OCO（SL -7% [港-8%] / TP +12%，觸價即走，不改單）
  2. E2_Fixed_OCO_20       : 單純拉闊固定 OCO（SL -7% [港-8%] / TP +20%，不改單）
  3. E3_StepUp_OCO         : 單向上調階梯 OCO（防賣飛大牛股）：
       - 初始 SL -7% (港-8%) / TP +12%
       - 當收市浮盈 >= +8% 且趨勢健康（收市 > SMA10 且 > BOLL_MID）：次日起 OCO 止賺上調至 +24%，止損上移至成本 +1.0%（保本鎖勝）
       - 當收市浮盈 >= +18% 且仍企穩 SMA10：次日起 OCO 止賺再上調至 +38%，止損跟隨 max(成本+8%, SMA10 * 0.985)
  4. E4_TwoWay_Dynamic_OCO : 雙向動態 OCO（強勢上調捉長牛 ＋ 轉弱/假突破下調止賺快閃鎖利）：
       - 包含 E3 全部強勢上調規則；
       - 另加「轉弱下調止賺」：持倉滿 3 日後，若曾有浮盈但尚未達 +8%，一旦出現「跌穿 BOLL_MID (20MA)」或「衝高縮量轉弱 (Close < Open 且 RVOL < 0.75 且 RSI6 < 50)」，
         次日起將原定 +12% 遠止賺下調至 max(成本 +1.5%, 當日收市 +2.5%) 趁反彈優先脫身，並將止損收緊至 -4.5% 減少深套。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtest import score_backtest as sb  # noqa: E402
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402

OUT_CSV = ROOT / "backtest" / "results" / "dynamic_tp_oco_20261211.csv"


def simulate_exit_mode(
    df_future: pd.DataFrame,
    entry_px: float,
    init_sl_pct: float,
    mode: str,
    fee: float,
) -> tuple[float, int, str]:
    """
    以日 K 模擬富途 OCO 訂單逐日執行（嚴格遵守：T 日收市後檢視指標決定是否改單，新 OCO 價於 T+1 日盤中生效；同日若高低同時觸及 SL 與 TP，保守按 SL 計）。
    回傳：(扣費後淨回報小數, 持有天數, 出場原因)
    """
    sl_px = entry_px * (1.0 - init_sl_pct)
    if mode == "E2_Fixed_OCO_20":
        tp_px = entry_px * 1.20
    else:
        tp_px = entry_px * 1.12

    step_level = 0
    n_bars = len(df_future)
    for d_idx in range(n_bars):
        row = df_future.iloc[d_idx]
        o_px = float(row["Open"])
        h_px = float(row["High"])
        l_px = float(row["Low"])
        c_px = float(row["Close"])

        # 1) 開市跳空先判
        if o_px <= sl_px:
            return (o_px / entry_px - 1.0) - fee, d_idx + 1, "SL"
        if o_px >= tp_px:
            return (o_px / entry_px - 1.0) - fee, d_idx + 1, "TP"

        # 2) 盤中觸價（保守原則：同日雙觸先計 SL）
        hit_sl = l_px <= sl_px
        hit_tp = h_px >= tp_px
        if hit_sl:
            return (sl_px / entry_px - 1.0) - fee, d_idx + 1, "SL"
        if hit_tp:
            return (tp_px / entry_px - 1.0) - fee, d_idx + 1, "TP"

        # 3) 收市後按當日已知指標決定是否修改「下一交易日」生效之 OCO 止賺／止損
        if mode in ("E3_StepUp_OCO", "E4_TwoWay_Dynamic_OCO"):
            gain_pct = (c_px / entry_px - 1.0) * 100.0
            sma10 = float(row.get("SMA10", np.nan))
            b_mid = float(row.get("BOLL_MID", np.nan))
            rvol = float(row.get("RVOL", 1.0)) if np.isfinite(row.get("RVOL", np.nan)) else 1.0
            rsi6 = float(row.get("RSI6", 55.0)) if np.isfinite(row.get("RSI6", np.nan)) else 55.0

            above_10 = np.isfinite(sma10) and c_px >= sma10
            above_20 = np.isfinite(b_mid) and c_px >= b_mid

            # 強勢二階上調 (+18% -> TP +38%)
            if gain_pct >= 18.0 and above_10:
                step_level = max(step_level, 2)
                tp_px = max(tp_px, entry_px * 1.38)
                trail_10 = sma10 * 0.985 if np.isfinite(sma10) else entry_px * 1.08
                sl_px = max(sl_px, entry_px * 1.08, min(c_px * 0.96, trail_10))
            # 強勢一階上調 (+8% -> TP +24% + 保本+1%)
            elif gain_pct >= 8.0 and above_10 and above_20 and step_level < 1:
                step_level = 1
                tp_px = max(tp_px, entry_px * 1.24)
                sl_px = max(sl_px, entry_px * 1.01)
            # 若已上調過一階，一旦收市跌穿 10MA 則收緊止賺與止損鎖利
            elif step_level >= 1 and not above_10:
                if mode == "E4_TwoWay_Dynamic_OCO":
                    tp_px = min(tp_px, max(c_px * 1.02, entry_px * 1.04))
                    sl_px = max(sl_px, min(c_px * 0.975, entry_px * 1.02))

            # 雙向模式專屬：未起飛而技術轉弱 / 縮量陰線破位 -> 下調止賺趁反彈閃人 + 收緊止損
            if mode == "E4_TwoWay_Dynamic_OCO" and step_level == 0 and d_idx >= 2:
                weak_break = (np.isfinite(b_mid) and c_px < b_mid * 0.992)
                stalled_fade = (c_px < o_px and rvol < 0.75 and rsi6 < 48.0)
                if weak_break or stalled_fade:
                    new_low_tp = max(entry_px * 1.015, c_px * 1.025)
                    if new_low_tp < tp_px and new_low_tp > c_px * 1.003:
                        tp_px = new_low_tp
                    tight_sl = entry_px * (1.0 - min(init_sl_pct, 0.048))
                    if tight_sl < c_px * 0.99:
                        sl_px = max(sl_px, tight_sl)

    final_c = float(df_future.iloc[-1]["Close"])
    return (final_c / entry_px - 1.0) - fee, n_bars, "TIME"


def _collect_market_entries(market: str, years: int = 2, step_days: int = 10, max_hold: int = 45) -> list[tuple[str, str, float, pd.DataFrame]]:
    cache_dir = ROOT / "backtest" / "data_cache" / market
    universe, _ = sb.load_universe(market)
    bench_tk = "SPY" if market == "US" else "2800.HK"
    ind_frames: dict[str, pd.DataFrame] = {}
    for it in universe:
        p = cache_dir / f"{it.ticker}.csv"
        if not p.exists():
            continue
        raw = pd.read_csv(p, index_col=0, parse_dates=True)
        if len(raw) < sb.MIN_VALID_BARS:
            continue
        try:
            df = sb.attach_indicators(raw)
            df["SMA10"] = df["Close"].rolling(10, min_periods=10).mean()
            df["RVOL"] = df["Volume"] / df["Volume"].rolling(20, min_periods=10).mean().replace(0, np.nan)
            delta = df["Close"].diff()
            up = delta.clip(lower=0.0).ewm(alpha=1 / 6, adjust=False).mean()
            dn = (-delta.clip(upper=0.0)).ewm(alpha=1 / 6, adjust=False).mean().replace(0, np.nan)
            df["RSI6"] = 100.0 - (100.0 / (1.0 + up / dn))
            ind_frames[it.ticker] = df
        except Exception:
            continue

    b_path = cache_dir / f"{bench_tk}.csv"
    bench = sb.clean_ohlcv(pd.read_csv(b_path, index_col=0, parse_dates=True))
    master = pd.DatetimeIndex(bench.index).sort_values().unique()
    b_close = bench["Close"].reindex(master).ffill(limit=2)
    b_sma50 = b_close.rolling(50, min_periods=50).mean()
    b_chg1d = b_close.pct_change() * 100.0

    window_start = master[-1] - pd.DateOffset(years=years)
    first_idx = min(max(int(master.searchsorted(pd.Timestamp(window_start))), 65), len(master) - max_hold - 2)
    added = {it.ticker: it.date_added for it in universe}
    entries: list[tuple[str, str, float, pd.DataFrame]] = []

    for idx in range(first_idx, len(master) - max_hold - 1, step_days):
        ts = pd.Timestamp(master[idx])
        if market == "US":
            if float(b_close.iloc[idx]) < float(b_sma50.iloc[idx]) or float(b_chg1d.iloc[idx]) <= -2.0:
                continue
        bt = b_close.iloc[: idx + 1].dropna().tail(260)
        cands: list[tuple[float, str, float, pd.DataFrame]] = []

        for tk, f in ind_frames.items():
            if not sb.eligible_at(f, ts, sb.MIN_DOLLAR_ADV20[market], added.get(tk)):
                continue
            hist = f.loc[:ts].tail(260)
            if len(hist) < 65:
                continue
            last_row = hist.iloc[-1]
            c_val = float(last_row["Close"])
            b_mid = float(last_row.get("BOLL_MID", np.nan))
            if not (np.isfinite(b_mid) and b_mid > 0):
                continue
            dist20 = (c_val - b_mid) / b_mid * 100.0

            fut = f.loc[master[idx + 1] : master[idx + max_hold]]
            if len(fut) < 10:
                continue
            entry_px = float(fut.iloc[0]["Open"])
            if not (np.isfinite(entry_px) and entry_px > 0):
                continue

            if market == "US":
                if not (-1.5 <= dist20 <= 5.0):
                    continue
                sig = evaluate_trend_rs_vcp(hist, bt, market="US")
                if not (sig.get("trend_ok") and (sig.get("rs_value") or 0.0) > 0):
                    continue
                rank_val = float(sig.get("rs_value") or 0.0) + (5.0 if sig.get("vcp_tight") else 0.0)
                cands.append((rank_val, tk, entry_px, fut))
            else:
                sig = evaluate_trend_rs_vcp(hist, bt, market="HK")
                sc_val = float(last_row.get("SCORE", 0.0)) + (0.5 if (sig.get("trend_ok") and (sig.get("rs_value") or 0.0) > 0) else 0.0)
                dif_v = float(last_row.get("DIF", 0.0))
                dea_v = float(last_row.get("DEA", 0.0))
                hist_v = float(last_row.get("MACD_HIST", 0.0))
                prev_hist_v = float(hist.iloc[-2].get("MACD_HIST", hist_v))
                rvol_v = float(last_row.get("RVOL", 1.0)) if np.isfinite(last_row.get("RVOL", np.nan)) else 1.0
                rsi6_v = float(last_row.get("RSI6", 55.0)) if np.isfinite(last_row.get("RSI6", np.nan)) else 55.0
                rs20_v = float(sig["rs_value"]) if sig.get("rs_value") is not None else -999.0
                eb = (
                    (0.0 <= dist20 <= 12.0)
                    and (dif_v > dea_v)
                    and (hist_v >= prev_hist_v)
                    and (rvol_v >= 1.3)
                    and (rs20_v >= 5.0)
                    and (55.0 <= rsi6_v <= 78.0)
                )
                if sc_val >= 8.0 or eb:
                    rank_val = (100.0 if eb else 0.0) + sc_val * 5.0 + float(sig.get("rs_value") or 0.0)
                    cands.append((rank_val, tk, entry_px, fut))

        cands.sort(key=lambda x: -x[0])
        for _, tk, e_px, fut in cands[:3]:
            entries.append((str(ts.date()), tk, e_px, fut))
    return entries


def main() -> int:
    modes = ("E1_Fixed_OCO_12", "E2_Fixed_OCO_20", "E3_StepUp_OCO", "E4_TwoWay_Dynamic_OCO")
    rows: list[dict] = []

    for mkt, sl_init, fee in (("US", 0.07, 0.0005), ("HK", 0.08, 0.0035)):
        entries = _collect_market_entries(mkt, years=2, step_days=10, max_hold=45)
        print(f"[DYNAMIC-TP] Market={mkt} | Collected {len(entries)} zero-lookahead entries", flush=True)
        for mode in modes:
            rets: list[float] = []
            days_held: list[int] = []
            big_wins_20 = 0
            for _, _, e_px, fut in entries:
                r, d_cnt, _ = simulate_exit_mode(fut, e_px, sl_init, mode, fee)
                rets.append(r)
                days_held.append(d_cnt)
                if r >= 0.18:
                    big_wins_20 += 1

            arr = np.array(rets, dtype=float)
            wins = arr[arr > 0]
            losses = arr[arr < 0]
            gw = float(wins.sum()) if len(wins) else 0.0
            gl = abs(float(losses.sum())) if len(losses) else 0.0
            pf = gw / gl if gl > 1e-9 else 0.0
            # 等權每筆 10% 倉位計算累積淨值曲線與最大回撤
            eq = 1.0
            peak = 1.0
            mdd = 0.0
            for r in arr:
                eq *= (1.0 + 0.10 * float(r))
                peak = max(peak, eq)
                mdd = min(mdd, (eq / peak - 1.0) * 100.0)

            rows.append({
                "market": mkt,
                "mode": mode,
                "trades": len(rets),
                "win_rate_pct": round(float((arr > 0).mean() * 100.0), 2) if len(arr) else 0.0,
                "avg_ret_pct": round(float(arr.mean() * 100.0), 2) if len(arr) else 0.0,
                "avg_win_pct": round(float(wins.mean() * 100.0), 2) if len(wins) else 0.0,
                "avg_loss_pct": round(float(losses.mean() * 100.0), 2) if len(losses) else 0.0,
                "max_win_pct": round(float(arr.max() * 100.0), 2) if len(arr) else 0.0,
                "big_winners_18pct_cnt": big_wins_20,
                "profit_factor": round(pf, 2),
                "cum_port_ret_pct": round((eq - 1.0) * 100.0, 2),
                "max_dd_pct": round(mdd, 2),
                "avg_hold_days": round(float(np.mean(days_held)), 1) if days_held else 0.0,
            })

    out_df = pd.DataFrame(rows)
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    out_df.to_csv(OUT_CSV, index=False, encoding="utf-8-sig")
    print(out_df.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
