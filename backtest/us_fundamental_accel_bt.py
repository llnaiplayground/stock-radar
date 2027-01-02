# -*- coding: utf-8 -*-
"""
backtest/us_fundamental_accel_bt.py
純研究・100% Point-in-Time 零未來函數 ＋ 三段式鎖箱盲測（IS / VAL / LOCKBOX）：
對標 Danelfin / O'Neil CANSLIM，採用官方免費免 Key 之 SEC EDGAR XBRL companyfacts API，
嚴格按每份 10-Q / 10-K 之真實申報日期（filed <= signal_date）還原「當日已知」之季度營收／EPS 年增率及加速度，
驗證疊加於現行 v3.15 美股基線（S2+VIX22 + 2.5×ATR + 1B + E2 + 21d）之上是否真正提升勝率、PF 與盲測回報。

使用方式：
  1. 僅下載／更新本機 SEC XBRL 精簡快取（需聯網）：
     python backtest/us_fundamental_accel_bt.py --fetch-only
  2. 純離線執行零未來函數＋鎖箱盲測：
     python backtest/us_fundamental_accel_bt.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtest import score_backtest as sb  # noqa: E402
from backtest.lockbox_guard import (  # noqa: E402
    compute_three_way_splits,
    evaluate_lockbox_gate,
    record_lockbox_peek,
)
from backtest.vix_regime_backtest import _load_tz_normalized_csv  # noqa: E402
from radar_signals.sec_form4 import _sec_headers  # noqa: E402
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402

CACHE_US_DIR = ROOT / "backtest" / "data_cache" / "US"
XBRL_CACHE_PATH = ROOT / "backtest" / "data_cache" / "sec_xbrl_fundamentals_v1.json"
OUT_BUCKETS_CSV = ROOT / "backtest" / "results" / "us_fundamental_accel_buckets.csv"
OUT_PORTS_CSV = ROOT / "backtest" / "results" / "us_fundamental_accel_portfolios.csv"

SEC_HEADERS = _sec_headers()
REVENUE_TAGS = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "SalesRevenueNet",
    "SalesRevenueGoodsNet",
    "TotalRevenuesAndOtherIncome",
)
EPS_TAGS = (
    "EarningsPerShareDiluted",
    "EarningsPerShareBasicAndDiluted",
    "EarningsPerShareBasic",
)
VALID_FORMS = frozenset({"10-Q", "10-K", "10-Q/A", "10-K/A"})


def _parse_iso(d_str: str | None) -> date | None:
    if not d_str:
        return None
    try:
        return date.fromisoformat(str(d_str)[:10])
    except ValueError:
        return None


def _extract_quarterly_series(us_gaap: dict, tag_candidates: tuple[str, ...], unit_key: str, min_end: str = "2022-06-01") -> list[dict]:
    """
    從 SEC XBRL us-gaap 抽取單季 duration 數據（80–105 日），並由 FY 10-K 減去 9M YTD 推算缺失之 Q4 單季；
    嚴格保留每筆原始 filed 日期（不覆蓋歷史版本），供回測端按 filed <= signal_date 做 Point-in-Time 查詢。
    """
    q_items: list[dict] = []
    fy_items: list[dict] = []
    m9_items: list[dict] = []

    for tag in tag_candidates:
        node = us_gaap.get(tag)
        if not isinstance(node, dict):
            continue
        entries = (node.get("units") or {}).get(unit_key) or []
        if not entries:
            continue
        tag_q: list[dict] = []
        tag_fy: list[dict] = []
        tag_m9: list[dict] = []
        for e in entries:
            form = str(e.get("form") or "").upper()
            if form not in VALID_FORMS:
                continue
            s_d = _parse_iso(e.get("start"))
            e_d = _parse_iso(e.get("end"))
            f_d = _parse_iso(e.get("filed"))
            val = e.get("val")
            if s_d is None or e_d is None or f_d is None or val is None:
                continue
            if str(e_d) < min_end:
                continue
            try:
                val_f = float(val)
            except (TypeError, ValueError):
                continue
            days = (e_d - s_d).days
            rec = {"s": s_d.isoformat(), "e": e_d.isoformat(), "f": f_d.isoformat(), "v": val_f, "tag": tag}
            if 80 <= days <= 105:
                tag_q.append(rec)
            elif 350 <= days <= 385 and form in ("10-K", "10-K/A"):
                tag_fy.append(rec)
            elif 260 <= days <= 290:
                tag_m9.append(rec)
        # 合併各 tag（較高優先 tag 放前面）
        q_items.extend(tag_q)
        fy_items.extend(tag_fy)
        m9_items.extend(tag_m9)

    # 推算缺失的 Q4 單季：相同 tag 且相同財年起點 start 之 FY 10-K 減去 9M YTD（filed 嚴格取 FY 10-K 的 filed）
    m9_by_tag_start: dict[tuple[str, str], list[dict]] = {}
    for m in m9_items:
        m9_by_tag_start.setdefault((m["tag"], m["s"]), []).append(m)

    derived_q4: list[dict] = []
    for fy in fy_items:
        cands = [m for m in m9_by_tag_start.get((fy["tag"], fy["s"]), []) if m["f"] <= fy["f"] and m["e"] < fy["e"]]
        if not cands:
            continue
        # 取 end 最接近 FY 期末且 filed <= fy.f 之最新 9M
        cands.sort(key=lambda x: (x["e"], x["f"]))
        best_m9 = cands[-1]
        m9_e = _parse_iso(best_m9["e"])
        fy_e = _parse_iso(fy["e"])
        if m9_e is None or fy_e is None:
            continue
        q4_days = (fy_e - m9_e).days
        if not (80 <= q4_days <= 105):
            continue
        derived_q4.append({
            "s": best_m9["e"],
            "e": fy["e"],
            "f": fy["f"],
            "v": round(fy["v"] - best_m9["v"], 4),
            "tag": fy["tag"],
        })

    all_recs = q_items + derived_q4
    # 按 tag 優先序去重（同 end + 同 filed 保留最高優先 tag）
    tag_rank = {t: i for i, t in enumerate(tag_candidates)}
    by_ef: dict[tuple[str, str], dict] = {}
    for r in all_recs:
        k = (r["e"], r["f"])
        prev = by_ef.get(k)
        if prev is None or tag_rank.get(r["tag"], 99) < tag_rank.get(prev["tag"], 99):
            by_ef[k] = r
    out = sorted(by_ef.values(), key=lambda x: (x["e"], x["f"]))
    # 移除 tag 欄位縮細快取體積
    return [{"e": x["e"], "f": x["f"], "v": x["v"]} for x in out]


def _compute_pit_fundamentals(records_bundle: dict | None, as_of_date: str) -> dict:
    """
    嚴格 Point-in-Time 計算：只使用 filed <= as_of_date 之紀錄！
    回傳 rev_yoy_pct / rev_accel / eps_yoy_pct / eps_accel / eps_turnaround / has_data。
    """
    empty = {
        "has_rev": False,
        "has_eps": False,
        "rev_yoy": None,
        "rev_accel": None,
        "eps_yoy": None,
        "eps_accel": None,
        "eps_pos": None,
        "eps_turnaround": False,
    }
    if not isinstance(records_bundle, dict):
        return empty
    ref_d = _parse_iso(as_of_date)
    if ref_d is None:
        return empty

    def _as_of_quarters(items: list[dict]) -> list[tuple[date, float]]:
        latest_by_end: dict[str, dict] = {}
        for r in items or []:
            if r["f"] <= as_of_date:
                prev = latest_by_end.get(r["e"])
                if prev is None or r["f"] >= prev["f"]:
                    latest_by_end[r["e"]] = r
        parsed: list[tuple[date, float]] = []
        for e_s, r in latest_by_end.items():
            e_d = _parse_iso(e_s)
            if e_d is not None:
                parsed.append((e_d, float(r["v"])))
        parsed.sort(key=lambda x: x[0])
        return parsed

    def _yoy_for_idx(qs: list[tuple[date, float]], idx: int, is_eps: bool) -> tuple[float | None, bool]:
        if idx < 0 or idx >= len(qs):
            return None, False
        cur_d, cur_v = qs[idx]
        # 找前一年同季（340–390 日前）
        prev_match = None
        for j in range(idx - 1, -1, -1):
            gap = (cur_d - qs[j][0]).days
            if 340 <= gap <= 390:
                prev_match = qs[j][1]
                break
            if gap > 420:
                break
        if prev_match is None:
            return None, False
        if is_eps:
            if prev_match <= 0 and cur_v > 0:
                return 100.0, True  # 轉虧為盈（記為 +100% cap + turnaround=True）
            if abs(prev_match) < 0.05:
                return None, False
            yoy = (cur_v - prev_match) / abs(prev_match) * 100.0
            return float(np.clip(yoy, -200.0, 200.0)), False
        if prev_match <= 0:
            return None, False
        yoy = (cur_v - prev_match) / prev_match * 100.0
        return float(np.clip(yoy, -100.0, 300.0)), False

    rev_qs = _as_of_quarters(records_bundle.get("rev") or [])
    if rev_qs and (ref_d - rev_qs[-1][0]).days <= 200:
        r_cur, _ = _yoy_for_idx(rev_qs, len(rev_qs) - 1, is_eps=False)
        r_prv, _ = _yoy_for_idx(rev_qs, len(rev_qs) - 2, is_eps=False)
        empty["has_rev"] = r_cur is not None
        empty["rev_yoy"] = round(r_cur, 2) if r_cur is not None else None
        empty["rev_accel"] = round(r_cur - r_prv, 2) if (r_cur is not None and r_prv is not None) else None

    eps_qs = _as_of_quarters(records_bundle.get("eps") or [])
    if eps_qs and (ref_d - eps_qs[-1][0]).days <= 200:
        e_cur, turned = _yoy_for_idx(eps_qs, len(eps_qs) - 1, is_eps=True)
        e_prv, _ = _yoy_for_idx(eps_qs, len(eps_qs) - 2, is_eps=True)
        empty["eps_pos"] = bool(eps_qs[-1][1] > 0)
        empty["eps_turnaround"] = turned
        empty["has_eps"] = e_cur is not None
        empty["eps_yoy"] = round(e_cur, 2) if e_cur is not None else None
        empty["eps_accel"] = round(e_cur - e_prv, 2) if (e_cur is not None and e_prv is not None) else None

    return empty


def scan_candidate_dataset(years: int = 2) -> dict:
    universe, _ = sb.load_universe("US")
    frames: dict[str, pd.DataFrame] = {}
    for it in universe:
        p = CACHE_US_DIR / f"{it.ticker}.csv"
        if not p.exists():
            continue
        raw = pd.read_csv(p, index_col=0, parse_dates=True)
        if len(raw) < sb.MIN_VALID_BARS:
            continue
        try:
            frames[it.ticker] = sb.clean_ohlcv(raw)
        except Exception:
            continue

    spy = sb.clean_ohlcv(pd.read_csv(CACHE_US_DIR / "SPY.csv", index_col=0, parse_dates=True))
    vix = _load_tz_normalized_csv(CACHE_US_DIR / "VIX.csv")
    master = pd.DatetimeIndex(spy.index).sort_values().unique()
    spy_c = spy["Close"].reindex(master).ffill(limit=2)
    spy_ma20 = spy_c.rolling(20, min_periods=20).mean()
    spy_ma50 = spy_c.rolling(50, min_periods=50).mean()
    spy_chg = spy_c.pct_change() * 100.0
    vix_c = vix["Close"].reindex(master).ffill(limit=3)

    window_start = master[-1] - pd.DateOffset(years=years)
    first_idx = max(int(master.searchsorted(pd.Timestamp(window_start))), 210)
    splits = compute_three_way_splits(master[first_idx:], val_days=126, lockbox_days=126)

    us_red = np.zeros(len(master), dtype=bool)
    for i in range(len(master)):
        sc, s20, s50, chg = spy_c.iloc[i], spy_ma20.iloc[i], spy_ma50.iloc[i], spy_chg.iloc[i]
        if pd.notna(s20) and pd.notna(s50):
            us_red[i] = bool((sc < s20 and sc < s50) or (pd.notna(chg) and chg <= -2.0))

    close_p = pd.DataFrame({t: f["Close"] for t, f in frames.items()}).reindex(master)
    high_p = pd.DataFrame({t: f["High"] for t, f in frames.items()}).reindex(master)
    low_p = pd.DataFrame({t: f["Low"] for t, f in frames.items()}).reindex(master)
    ma20_p = pd.DataFrame({t: f["Close"].rolling(20, min_periods=20).mean() for t, f in frames.items()}).reindex(master)

    ind_map: dict[str, pd.DataFrame] = {}
    for tk, f in frames.items():
        c, h, lo = f["Close"], f["High"], f["Low"]
        prev_c = c.shift(1)
        tr = pd.concat([(h - lo), (h - prev_c).abs(), (lo - prev_c).abs()], axis=1).max(axis=1)
        atr14_pct = (tr.rolling(14, min_periods=14).mean() / c.replace(0.0, np.nan)) * 100.0
        ma10 = c.rolling(10, min_periods=10).mean()
        ma20 = c.rolling(20, min_periods=20).mean()
        std20 = c.rolling(20, min_periods=20).std()
        bw = (4.0 * std20 / ma20.replace(0.0, np.nan)) * 100.0
        ma50 = c.rolling(50, min_periods=50).mean()
        ma150 = c.rolling(150, min_periods=150).mean()
        ma200 = c.rolling(200, min_periods=200).mean()
        ind_map[tk] = pd.DataFrame({
            "c": c,
            "ma10": ma10,
            "ma20": ma20,
            "ma50": ma50,
            "ma150": ma150,
            "ma200": ma200,
            "bw": bw,
            "atr_pct": atr14_pct,
            "dist10": (c - ma10) / ma10.replace(0.0, np.nan) * 100.0,
            "dist20": (c - ma20) / ma20.replace(0.0, np.nan) * 100.0,
        }).reindex(master)

    sig_indices = list(range(first_idx, len(master) - 2, 5))
    signals_by_idx: dict[int, dict] = {}
    unique_cands: set[str] = set()

    for idx in sig_indices:
        ts = master[idx]
        sc, m20, m50 = float(spy_c.iloc[idx]), float(spy_ma20.iloc[idx]), float(spy_ma50.iloc[idx])
        chg = float(spy_chg.iloc[idx]) if pd.notna(spy_chg.iloc[idx]) else 0.0
        vx = float(vix_c.iloc[idx]) if pd.notna(vix_c.iloc[idx]) else 18.0
        if (sc < m20 and sc < m50) or chg <= -2.0:
            s2_mult, s2_reg = 0.0, "RED"
        elif sc < m20 or sc < m50 or vx >= 22.0:
            s2_mult, s2_reg = 0.5, "YELLOW"
        else:
            s2_mult, s2_reg = 1.0, "GREEN"

        bt = spy_c.iloc[: idx + 1]
        pool_20: list[dict] = []
        pool_10_toprs: list[dict] = []
        for tk, idf in ind_map.items():
            row = idf.iloc[idx]
            c_v, d10, d20 = row["c"], row["dist10"], row["dist20"]
            m10_v, m20_v, m50_v, m150_v, m200_v = row["ma10"], row["ma20"], row["ma50"], row["ma150"], row["ma200"]
            bw_v, atr_v = row["bw"], row["atr_pct"]
            if any(pd.isna(x) for x in (c_v, d10, d20, m10_v, m20_v, m50_v, m150_v, m200_v, bw_v, atr_v)):
                continue
            if bw_v < 3.0 or atr_v < 0.8 or not (c_v > m50_v > m150_v and c_v > m200_v):
                continue
            in_20 = -1.5 <= d20 <= 5.0
            in_10 = (5.0 < d20 <= 15.0) and (m10_v > m20_v) and (-1.0 <= d10 <= 3.0)
            if not (in_20 or in_10):
                continue
            hist = frames[tk].loc[:ts]
            if len(hist) < 200:
                continue
            sig = evaluate_trend_rs_vcp(hist, bt, "US")
            if not (sig.get("trend_ok") and sig.get("rs_value") is not None and float(sig["rs_value"]) > 0):
                continue
            rs_v = float(sig["rs_value"])
            vcp_ok = bool(sig.get("vcp_tight"))
            spy_al = bt.reindex(hist.index).ffill()
            rsl = (hist["Close"] / spy_al.replace(0.0, np.nan)).tail(63)
            rs_max = float(rsl.max()) if not rsl.empty else 0.0
            rs_last = float(rsl.iloc[-1]) if not rsl.empty else 0.0
            rs98 = bool(rs_max > 0 and rs_last >= rs_max * 0.98)
            rs95 = bool(rs_max > 0 and rs_last >= rs_max * 0.95)
            rec = {
                "ticker": tk,
                "rs_value": rs_v,
                "vcp_tight": vcp_ok,
                "rs98": rs98,
                "atr14_pct": float(atr_v),
                "base_rank": rs_v + (5.0 if vcp_ok else 0.0) + (15.0 if rs98 else 0.0),
            }
            if in_20:
                pool_20.append(rec)
                unique_cands.add(tk)
            if in_10 and rs_v >= 25.0 and rs95:
                pool_10_toprs.append(rec)
                unique_cands.add(tk)

        pool_20.sort(key=lambda x: x["base_rank"], reverse=True)
        pool_10_toprs.sort(key=lambda x: x["base_rank"], reverse=True)
        signals_by_idx[idx] = {
            "sig_date": ts.strftime("%Y-%m-%d"),
            "s2_regime": s2_reg,
            "s2_vix22_mult": s2_mult,
            "pool_20": pool_20[:25],
            "pool_10_toprs": pool_10_toprs[:25],
        }

    print(f"[DATA] {len(frames)} US stocks | {master[first_idx].date()}..{master[-1].date()} | unique pool tickers: {len(unique_cands)}", flush=True)
    return {
        "master": master,
        "first_idx": first_idx,
        "splits": splits,
        "us_red": us_red,
        "spy_c": spy_c,
        "close_p": close_p,
        "high_p": high_p,
        "low_p": low_p,
        "ma20_p": ma20_p,
        "signals_by_idx": signals_by_idx,
        "unique_cands": sorted(unique_cands),
    }


def fetch_sec_xbrl_cache(tickers: list[str], cache_path: Path = XBRL_CACHE_PATH) -> dict:
    cache: dict = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    session = requests.Session()
    session.headers.update(SEC_HEADERS)

    # Fetch ticker -> CIK map
    r_map = session.get("https://www.sec.gov/files/company_tickers.json", timeout=15)
    r_map.raise_for_status()
    cik_map: dict[str, int] = {}
    for entry in r_map.json().values():
        tk_s = str(entry.get("ticker") or "").strip().upper()
        if tk_s and entry.get("cik_str") is not None:
            cik_map[tk_s] = int(entry["cik_str"])
            cik_map[tk_s.replace("-", ".")] = int(entry["cik_str"])

    todo = [t for t in tickers if t not in cache]
    print(f"[SEC] Total tickers: {len(tickers)} | Cached: {len(tickers) - len(todo)} | To fetch: {len(todo)}", flush=True)
    ok_n, miss_n, err_n = 0, 0, 0
    for i, tk in enumerate(todo, start=1):
        cik = cik_map.get(tk.upper()) or cik_map.get(tk.upper().replace("-", "."))
        if not cik:
            cache[tk] = {"rev": [], "eps": [], "missing": "no_cik"}
            miss_n += 1
            continue
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
        try:
            resp = session.get(url, timeout=18)
            if resp.status_code == 200:
                gaap = resp.json().get("facts", {}).get("us-gaap", {})
                rev_s = _extract_quarterly_series(gaap, REVENUE_TAGS, "USD")
                eps_s = _extract_quarterly_series(gaap, EPS_TAGS, "USD/shares")
                cache[tk] = {"cik": cik, "rev": rev_s, "eps": eps_s}
                ok_n += 1
            elif resp.status_code == 404:
                cache[tk] = {"cik": cik, "rev": [], "eps": [], "missing": "404"}
                miss_n += 1
            else:
                err_n += 1
        except Exception:
            err_n += 1
        time.sleep(0.14)  # polite ~7 req/s (SEC cap 10 req/s)
        if i % 40 == 0 or i == len(todo):
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            print(f"  [SEC] {i}/{len(todo)} (ok={ok_n}, miss={miss_n}, err={err_n})", flush=True)
    print(f"[SEC DONE] Cache saved to {cache_path} | total={len(cache)}", flush=True)
    return cache


@dataclass
class OpenPos:
    ticker: str
    entry_idx: int
    entry_date: str
    entry_px: float
    shares: float
    cost_basis: float
    stop_px: float
    tp_px: float
    step_stage: int = 0
    trimmed: bool = False
    pending_exit: str | None = None


def _calc_pf(vals: list[float]) -> float:
    wins = sum(v for v in vals if v > 0)
    losses = abs(sum(v for v in vals if v < 0))
    return (wins / losses) if losses > 1e-12 else (99.0 if wins > 0 else 0.0)


def _sim_single_21d(master, close_p, high_p, low_p, idx: int, tk: str, stop_pct: float, fee: float = 0.0005) -> float | None:
    en_i = idx + 1
    end_i = min(en_i + 21, len(master) - 1)
    if en_i >= len(master):
        return None
    p_en = close_p.at[master[en_i], tk]
    if pd.isna(p_en) or float(p_en) <= 0:
        return None
    p_en = float(p_en)
    sl_px = p_en * (1.0 - stop_pct)
    tp_px = p_en * (1.0 + stop_pct * (15.0 / 7.0))
    for d in range(en_i + 1, end_i + 1):
        lo = low_p.at[master[d], tk]
        hi = high_p.at[master[d], tk]
        if pd.notna(lo) and float(lo) <= sl_px:
            return -stop_pct - fee * 2.0
        if pd.notna(hi) and float(hi) >= tp_px:
            return stop_pct * (15.0 / 7.0) - fee * 2.0
    p_ex = close_p.at[master[end_i], tk]
    if pd.isna(p_ex) or float(p_ex) <= 0:
        return None
    return (float(p_ex) / p_en - 1.0) - fee * 2.0


def run_bucket_diagnostics(data: dict, xbrl_cache: dict) -> pd.DataFrame:
    master, close_p, high_p, low_p = data["master"], data["close_p"], data["high_p"], data["low_p"]
    rows_ev: list[dict] = []
    for idx, sig in data["signals_by_idx"].items():
        if sig["s2_vix22_mult"] <= 0:
            continue
        dt_s = sig["sig_date"]
        for cand in sig["pool_20"][:15]:
            tk = cand["ticker"]
            stop_pct = float(np.clip((2.5 * cand["atr14_pct"]) / 100.0, 0.05, 0.12))
            ret = _sim_single_21d(master, close_p, high_p, low_p, idx, tk, stop_pct)
            if ret is None:
                continue
            fun = _compute_pit_fundamentals(xbrl_cache.get(tk), dt_s)
            rows_ev.append({"ret": ret, **fun})

    edf = pd.DataFrame(rows_ev)

    def _row(name: str, sub: pd.DataFrame) -> dict:
        arr = sub["ret"].tolist() if not sub.empty else []
        wr = float(np.mean([x > 0 for x in arr]) * 100.0) if arr else 0.0
        avg = float(np.mean(arr) * 100.0) if arr else 0.0
        pf = _calc_pf(arr)
        return {"Bucket": name, "N": len(arr), "WinRate_Pct": round(wr, 1), "PF": round(pf, 2), "AvgRet_Pct": round(avg, 2)}

    out = [
        _row("ALL_20MA_Pool_Top15", edf),
        _row("Rev_YoY >= +15%", edf[edf["rev_yoy"].fillna(-999) >= 15.0]),
        _row("Rev_YoY 0%..+15%", edf[(edf["rev_yoy"].fillna(-999) >= 0.0) & (edf["rev_yoy"].fillna(-999) < 15.0)]),
        _row("Rev_YoY < 0% (shrinking)", edf[(edf["has_rev"] == True) & (edf["rev_yoy"].fillna(999) < 0.0)]),
        _row("Rev_Accel > 0 (加速)", edf[edf["rev_accel"].fillna(-999) > 0.0]),
        _row("Rev_Accel < 0 (減速)", edf[edf["rev_accel"].fillna(999) < 0.0]),
        _row("EPS_YoY >= +20% or Turnaround", edf[(edf["eps_yoy"].fillna(-999) >= 20.0) | (edf["eps_turnaround"] == True)]),
        _row("EPS_YoY < 0% (shrinking)", edf[(edf["has_eps"] == True) & (edf["eps_yoy"].fillna(999) < 0.0)]),
        _row("EPS_Accel > 0 (加速)", edf[edf["eps_accel"].fillna(-999) > 0.0]),
        _row("EPS_Accel < 0 (減速)", edf[edf["eps_accel"].fillna(999) < 0.0]),
        _row("CANSLIM_Core (Rev>=15% & EPS>=20%/turn)", edf[(edf["rev_yoy"].fillna(-999) >= 15.0) & ((edf["eps_yoy"].fillna(-999) >= 20.0) | (edf["eps_turnaround"] == True))]),
        _row("Double_Weak (Rev<-5% & EPS<-10%)", edf[(edf["has_rev"] == True) & (edf["has_eps"] == True) & (edf["rev_yoy"].fillna(999) < -5.0) & (edf["eps_yoy"].fillna(999) < -10.0)]),
        _row("Unknown/No XBRL Data", edf[(edf["has_rev"] == False) & (edf["has_eps"] == False)]),
    ]
    df = pd.DataFrame(out)
    OUT_BUCKETS_CSV.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT_BUCKETS_CSV, index=False, encoding="utf-8-sig")
    return df


def simulate_portfolio(data: dict, xbrl_cache: dict, variant: str, desc: str) -> dict:
    master = data["master"]
    first_idx = data["first_idx"]
    splits = data["splits"]
    us_red = data["us_red"]
    close_p, high_p, low_p, ma20_p = data["close_p"], data["high_p"], data["low_p"], data["ma20_p"]
    signals = data["signals_by_idx"]

    val_start, lb_start = splits["val_start"], splits["lockbox_start"]
    lb_off = max(0, int(master.searchsorted(lb_start)) - first_idx)

    fee = 0.0005
    max_slots, max_new_wk, max_hold = 6, 2, 21
    cash = 1.0
    last_px: dict[str, float] = {}
    open_pos: list[OpenPos] = []
    pending_orders: list[dict] = []
    closed_rows: list[dict] = []
    eq_curve: list[float] = []

    def _equity(dt: pd.Timestamp) -> float:
        mtm = 0.0
        for p in open_pos:
            px = close_p.at[dt, p.ticker]
            if pd.notna(px) and float(px) > 0:
                last_px[p.ticker] = float(px)
            mtm += p.shares * last_px.get(p.ticker, p.entry_px)
        return cash + mtm

    for d in range(first_idx, len(master)):
        dt = master[d]
        is_red = bool(us_red[d])
        still: list[OpenPos] = []
        for p in open_pos:
            if d <= p.entry_idx:
                still.append(p)
                continue
            lo, hi, cl = low_p.at[dt, p.ticker], high_p.at[dt, p.ticker], close_p.at[dt, p.ticker]
            if pd.notna(cl) and float(cl) > 0:
                last_px[p.ticker] = float(cl)
            cl_f = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_px.get(p.ticker, p.entry_px)
            exit_px, exit_reason = None, None
            if pd.notna(lo) and float(lo) <= p.stop_px:
                exit_px, exit_reason = p.stop_px, "SL"
            elif pd.notna(hi) and float(hi) >= p.tp_px:
                exit_px, exit_reason = p.tp_px, "TP"
            elif p.pending_exit == "HALF" and not p.trimmed:
                p.pending_exit = None
                s_sh, s_cb = p.shares * 0.5, p.cost_basis * 0.5
                proc = s_sh * cl_f * (1.0 - fee)
                cash += proc
                p.shares -= s_sh
                p.cost_basis -= s_cb
                p.trimmed = True
                closed_rows.append({"ticker": p.ticker, "entry_date": p.entry_date, "exit_date": dt.strftime("%Y-%m-%d"), "net_ret": (proc / s_cb) - 1.0, "pnl": proc - s_cb})
            if exit_px is None and (d - p.entry_idx) >= max_hold:
                exit_px, exit_reason = cl_f, "TIME"
            if exit_px is not None:
                proc = p.shares * exit_px * (1.0 - fee)
                cash += proc
                closed_rows.append({"ticker": p.ticker, "entry_date": p.entry_date, "exit_date": dt.strftime("%Y-%m-%d"), "net_ret": (proc / p.cost_basis) - 1.0, "pnl": proc - p.cost_basis})
                continue
            m20_v = ma20_p.at[dt, p.ticker]
            if pd.notna(m20_v) and cl_f >= float(m20_v):
                if p.step_stage < 2 and cl_f >= p.entry_px * 1.22:
                    p.stop_px, p.tp_px, p.step_stage = max(p.stop_px, p.entry_px * 1.15), max(p.tp_px, p.entry_px * 1.38), 2
                elif p.step_stage < 1 and cl_f >= p.entry_px * 1.10:
                    p.stop_px, p.tp_px, p.step_stage = max(p.stop_px, p.entry_px * 1.05), max(p.tp_px, p.entry_px * 1.24), 1
            if is_red and (not p.trimmed) and (cl_f / p.entry_px - 1.0) >= 0.05:
                p.stop_px, p.pending_exit = max(p.stop_px, p.entry_px * 1.01), "HALF"
            still.append(p)
        open_pos = still

        if pending_orders:
            for od in pending_orders:
                if len(open_pos) >= max_slots:
                    break
                tk = od["ticker"]
                if any(p.ticker == tk for p in open_pos):
                    continue
                p_en = close_p.at[dt, tk]
                if pd.isna(p_en) or float(p_en) <= 0:
                    continue
                p_en = float(p_en)
                last_px[tk] = p_en
                tot_eq = _equity(dt)
                alloc = min((tot_eq / float(max_slots)) * od["mult"], tot_eq * 0.20, cash / (1.0 + fee))
                if alloc <= 1e-6:
                    continue
                cash -= alloc * (1.0 + fee)
                open_pos.append(OpenPos(tk, d, dt.strftime("%Y-%m-%d"), p_en, alloc / p_en, alloc * (1.0 + fee), p_en * (1.0 - od["stop_pct"]), p_en * (1.0 + od["tp_pct"])))
            pending_orders = []

        if d in signals and (d + 1) < len(master):
            sig = signals[d]
            base_m = float(sig["s2_vix22_mult"])
            avail = min(max_new_wk, max_slots - len(open_pos))
            if base_m > 0.0 and avail > 0:
                held = {p.ticker for p in open_pos}
                dt_s = sig["sig_date"]
                src_pool = sig["pool_10_toprs"] if variant.startswith("F6_10MA_") else sig["pool_20"]
                scored: list[tuple[float, dict]] = []
                for cand in src_pool:
                    tk = cand["ticker"]
                    if tk in held:
                        continue
                    fun = _compute_pit_fundamentals(xbrl_cache.get(tk), dt_s)
                    r_y, e_y = fun["rev_yoy"], fun["eps_yoy"]
                    r_a, e_a = fun["rev_accel"], fun["eps_accel"]
                    turn = bool(fun["eps_turnaround"])
                    rank_s = float(cand["base_rank"])

                    if variant == "F1_Filter_ExcludeWeak":
                        if fun["has_rev"] and fun["has_eps"] and r_y < -5.0 and e_y < -10.0:
                            continue
                    elif variant == "F2_Filter_CANSLIM_Hard":
                        if not (r_y is not None and r_y >= 15.0 and ((e_y is not None and e_y >= 20.0) or turn)):
                            continue
                    elif variant == "F3_Filter_RevGrowth10":
                        if not (r_y is not None and r_y >= 10.0):
                            continue
                    elif variant == "F4_RankBonus_FundScore":
                        if r_y is not None and r_y >= 15.0:
                            rank_s += 15.0
                        if (e_y is not None and e_y >= 20.0) or turn:
                            rank_s += 15.0
                        if r_a is not None and r_a > 0:
                            rank_s += 10.0
                        if e_a is not None and e_a > 0:
                            rank_s += 10.0
                        if fun["has_rev"] and fun["has_eps"] and r_y < 0 and e_y < 0:
                            rank_s -= 15.0
                    elif variant == "F5_Accel_Only_Bonus":
                        if r_a is not None and r_a > 0:
                            rank_s += 15.0
                        if e_a is not None and e_a > 0:
                            rank_s += 15.0
                    elif variant == "F5a_RevAccel_Only_15":
                        if r_a is not None and r_a > 0:
                            rank_s += 15.0
                    elif variant == "F5b_EPSAccel_Only_15":
                        if e_a is not None and e_a > 0:
                            rank_s += 15.0
                    elif variant in ("F7_F1_Plus_RevAccel_10", "F8_F1_Plus_RevAccel_15", "F9_F1_Plus_RevAccel_20"):
                        if fun["has_rev"] and fun["has_eps"] and r_y < -5.0 and e_y < -10.0:
                            continue
                        bonus = 10.0 if variant.endswith("_10") else (15.0 if variant.endswith("_15") else 20.0)
                        if r_a is not None and r_a > 0:
                            rank_s += bonus
                    elif variant == "F6_10MA_TopRS_Plus_CANSLIM":
                        if not (r_y is not None and r_y >= 15.0 and ((e_y is not None and e_y >= 20.0) or turn)):
                            continue
                    scored.append((rank_s, cand))

                scored.sort(key=lambda x: x[0], reverse=True)
                chosen: list[dict] = []
                for _, cand in scored[:avail]:
                    stop_pct = float(np.clip((2.5 * cand["atr14_pct"]) / 100.0, 0.05, 0.12))
                    vol_mult = float(np.clip(0.07 / stop_pct, 0.45, 1.25))
                    chosen.append({"ticker": cand["ticker"], "mult": base_m * vol_mult, "stop_pct": stop_pct, "tp_pct": stop_pct * (15.0 / 7.0)})
                pending_orders = chosen

        eq_curve.append(_equity(dt))

    final_dt = master[-1]
    for p in open_pos:
        cl = close_p.at[final_dt, p.ticker]
        ex = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_px.get(p.ticker, p.entry_px)
        proc = p.shares * ex * (1.0 - fee)
        closed_rows.append({"ticker": p.ticker, "entry_date": p.entry_date, "exit_date": final_dt.strftime("%Y-%m-%d"), "net_ret": (proc / p.cost_basis) - 1.0, "pnl": proc - p.cost_basis})

    eq = np.array(eq_curve, dtype=float)
    peak = np.maximum.accumulate(eq)
    tot_ret = float((eq[-1] / eq[0] - 1.0) * 100.0)
    max_dd = float(((eq / peak - 1.0) * 100.0).min())
    r_dd = tot_ret / abs(max_dd) if max_dd < -1e-6 else 0.0

    lb_eq = eq[lb_off:] if lb_off < len(eq) else eq
    lb_peak = np.maximum.accumulate(lb_eq)
    lb_ret = float((lb_eq[-1] / lb_eq[0] - 1.0) * 100.0) if len(lb_eq) >= 2 else 0.0
    lb_dd = float(((lb_eq / lb_peak - 1.0) * 100.0).min()) if len(lb_eq) else 0.0

    tdf = pd.DataFrame(closed_rows)
    gate = evaluate_lockbox_gate(tdf, val_start=val_start, lockbox_start=lb_start)
    wr = float((tdf["net_ret"] > 0).mean() * 100.0) if not tdf.empty else 0.0
    d_pf = _calc_pf(tdf["pnl"].tolist()) if not tdf.empty else 0.0
    return {
        "Variant": variant,
        "Desc": desc,
        "Trades": len(tdf),
        "WinRate_Pct": round(wr, 1),
        "Dollar_PF": round(d_pf, 2),
        "TotRet_2Y_Pct": round(tot_ret, 2),
        "MaxDD_2Y_Pct": round(max_dd, 2),
        "Ret_to_DD": round(r_dd, 2),
        "IS_PF": gate["is"]["pf"],
        "VAL_PF": gate["val"]["pf"],
        "LOCKBOX_N": gate["lockbox"]["n"],
        "LOCKBOX_Ret_Pct": round(lb_ret, 2),
        "LOCKBOX_PF": gate["lockbox"]["pf"],
        "LOCKBOX_DD_Pct": round(lb_dd, 2),
        "Lockbox_Verdict": gate["verdict"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SEC EDGAR XBRL Point-in-Time 基本面 EPS/營收加速 2Y Lockbox 回測")
    parser.add_argument("--fetch-only", action="store_true", help="僅下載／補齊本機 SEC XBRL 精簡快取")
    parser.add_argument("--ablation", action="store_true", help="僅執行乾淨拆驗：F1 vs Rev_Accel vs EPS_Accel vs F1+Rev_Accel")
    args = parser.parse_args(argv)

    data = scan_candidate_dataset(years=2)
    if args.fetch_only:
        fetch_sec_xbrl_cache(data["unique_cands"])
        return 0

    if not XBRL_CACHE_PATH.exists():
        raise RuntimeError(f"找不到本機 SEC XBRL 快取：{XBRL_CACHE_PATH}，請先執行 --fetch-only")
    xbrl_cache = json.loads(XBRL_CACHE_PATH.read_text(encoding="utf-8"))
    with_data = sum(1 for tk in data["unique_cands"] if (xbrl_cache.get(tk) or {}).get("rev") or (xbrl_cache.get(tk) or {}).get("eps"))
    print(f"[CACHE] XBRL coverage: {with_data}/{len(data['unique_cands'])} pool tickers have quarterly SEC data", flush=True)

    if args.ablation:
        ab_variants = [
            ("F0_Baseline_PureTech", "現行v3.15純技術基線"),
            ("F1_Filter_ExcludeWeak", "僅剔除雙弱(Rev<-5%且EPS<-10%)"),
            ("F5a_RevAccel_Only_15", "僅營收加速 Rev_Accel>0 (+15)"),
            ("F5b_EPSAccel_Only_15", "僅EPS加速 EPS_Accel>0 (+15)對照"),
            ("F7_F1_Plus_RevAccel_10", "剔雙弱 + 營收加速(+10)"),
            ("F8_F1_Plus_RevAccel_15", "剔雙弱 + 營收加速(+15)"),
            ("F9_F1_Plus_RevAccel_20", "剔雙弱 + 營收加速(+20)"),
        ]
        ab_rows = [simulate_portfolio(data, xbrl_cache, v, d) for v, d in ab_variants]
        ab_df = pd.DataFrame(ab_rows)
        ab_out = ROOT / "backtest" / "results" / "us_fundamental_ablation_clean.csv"
        ab_out.parent.mkdir(parents=True, exist_ok=True)
        ab_df.to_csv(ab_out, index=False, encoding="utf-8-sig")
        verdicts = ", ".join(f"{r['Variant']}={r['Lockbox_Verdict']}" for r in ab_rows)
        peek = record_lockbox_peek(
            "us_sec_xbrl_fundamentals",
            "Clean ablation: F1 vs Rev_Accel vs EPS_Accel vs F1+Rev_Accel (+10/+15/+20)",
            verdicts,
        )
        print(f"\n[LOCKBOX] Audit peek recorded: {peek}", flush=True)
        print("\n=== CLEAN ABLATION: F1 + REV_ACCEL (NO EPS_ACCEL NOISE) ===")
        print(ab_df.to_string(index=False))
        return 0

    b_df = run_bucket_diagnostics(data, xbrl_cache)
    print("\n=== [1] POINT-IN-TIME SEC XBRL FUNDAMENTAL BUCKETS (20MA POOL, 21d ATR-OCO) ===")
    print(b_df.to_string(index=False))

    variants = [
        ("F0_Baseline_PureTech", "現行v3.15純技術基線(無基本面)"),
        ("F1_Filter_ExcludeWeak", "剔除雙弱(Rev<-5%且EPS<-10%)"),
        ("F2_Filter_CANSLIM_Hard", "嚴格CANSLIM(Rev>=15%且EPS>=20%/轉盈)"),
        ("F3_Filter_RevGrowth10", "硬要求營收YoY>=+10%"),
        ("F4_RankBonus_FundScore", "軟加權(成長+加速加分,雙弱扣分)"),
        ("F5_Accel_Only_Bonus", "純加速度軟加權(Rev/EPS加速各+15)"),
        ("F6_10MA_TopRS_Plus_CANSLIM", "10MA強龍頭+嚴格CANSLIM"),
    ]
    rows = [simulate_portfolio(data, xbrl_cache, v, d) for v, d in variants]
    p_df = pd.DataFrame(rows)
    OUT_PORTS_CSV.parent.mkdir(parents=True, exist_ok=True)
    p_df.to_csv(OUT_PORTS_CSV, index=False, encoding="utf-8-sig")

    verdicts = ", ".join(f"{r['Variant']}={r['Lockbox_Verdict']}" for r in rows)
    peek = record_lockbox_peek(
        "us_sec_xbrl_fundamentals",
        "2Y Point-in-Time SEC EDGAR XBRL Rev/EPS growth & acceleration Lockbox test",
        verdicts,
    )
    print(f"\n[LOCKBOX] Audit peek recorded: {peek}", flush=True)
    print("\n=== [2] 6-SLOT PORTFOLIO — v3.15 + POINT-IN-TIME FUNDAMENTALS (2Y + LOCKBOX) ===")
    print(p_df.to_string(index=False))

    spy_win = data["spy_c"].iloc[data["first_idx"]:].dropna().to_numpy(dtype=float)
    spy_ret = float((spy_win[-1] / spy_win[0] - 1.0) * 100.0)
    spy_dd = float(((spy_win / np.maximum.accumulate(spy_win) - 1.0) * 100.0).min())
    spy_lb = data["spy_c"].loc[data["splits"]["lockbox_start"]:].dropna().to_numpy(dtype=float)
    spy_lb_ret = float((spy_lb[-1] / spy_lb[0] - 1.0) * 100.0)
    spy_lb_dd = float(((spy_lb / np.maximum.accumulate(spy_lb) - 1.0) * 100.0).min())
    print(f"\n[BENCHMARK] SPY Buy & Hold: 2Y={spy_ret:+.2f}% (DD={spy_dd:.2f}%) | LOCKBOX={spy_lb_ret:+.2f}% (DD={spy_lb_dd:.2f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
