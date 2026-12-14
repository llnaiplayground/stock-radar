# -*- coding: utf-8 -*-
"""
radar_signals/us_options.py
美股期權唯讀情報與每日快照模組（僅作止賺位置校準與高波幅風險提示，不改動選股排序或一票否決）：
- 只讀取現價 ±20% 範圍內且未平倉合約 (OI) >= 500 之近價期權，過濾遠價 LEAPS／尾部對沖單噪音
- 快照記錄寫入 backtest/results/us_options_snapshots.csv（僅客觀公開市場數據，嚴禁寫入個人資金或持倉）
"""

from __future__ import annotations

import csv
import json
import math
import os
import tempfile
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

import yfinance as yf

HK_TZ = ZoneInfo("Asia/Hong_Kong")
US_TZ = ZoneInfo("America/New_York")

MIN_WALL_OI = 500
NEAR_SPOT_BAND_PCT = 0.20
PREFERRED_DTE_MIN = 5
PREFERRED_DTE_MAX = 35
TARGET_SWING_DTE = 14
FALLBACK_DTE_MIN = 2
CACHE_TTL_SECONDS = 6 * 3600

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_SNAPSHOT_CSV = os.path.join(PROJECT_DIR, "backtest", "results", "us_options_snapshots.csv")

SNAPSHOT_FIELDS = [
    "date_hkt",
    "ticker",
    "spot",
    "expiry",
    "dte",
    "call_wall",
    "call_wall_oi",
    "call_wall_pct",
    "put_wall",
    "put_wall_oi",
    "put_wall_pct",
    "atm_iv_pct",
    "expected_move_1w_pct",
    "near_pc_oi_ratio",
]


def _default_cache_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return os.path.join(base, "stock-radar", "us_options_live_cache.json")


def select_swing_expiry(expirations: list[str], ref_date: date) -> tuple[str | None, int | None]:
    """
    從期權到期日清單中挑選最適合 5–21 日波段參考的到期日：
    1. 優先選落於 [5, 35] DTE 且最接近 14 日者（距離相等時傾向較遠少少、流動性更佳的月/次週結算）
    2. 若無則退而求其次選 DTE >= 2 中最接近者
    """
    if not expirations:
        return None, None

    candidates: list[tuple[str, int]] = []
    for raw_exp in expirations:
        s = str(raw_exp or "").strip()[:10]
        if not s:
            continue
        try:
            exp_dt = date.fromisoformat(s)
        except ValueError:
            continue
        dte = (exp_dt - ref_date).days
        if dte >= FALLBACK_DTE_MIN:
            candidates.append((s, dte))

    if not candidates:
        return None, None

    preferred = [c for c in candidates if PREFERRED_DTE_MIN <= c[1] <= PREFERRED_DTE_MAX]
    if preferred:
        best_exp, best_dte = min(preferred, key=lambda item: (abs(item[1] - TARGET_SWING_DTE), -item[1]))
        return best_exp, best_dte

    best_exp, best_dte = min(candidates, key=lambda item: item[1])
    return best_exp, best_dte


def _safe_float(val, default: float | None = None) -> float | None:
    try:
        v = float(val)
        if math.isfinite(v):
            return v
    except (TypeError, ValueError):
        pass
    return default


def _extract_atm_iv_pct(spot_price: float, df) -> float | None:
    if df is None or getattr(df, "empty", True) or spot_price <= 0:
        return None
    if "strike" not in df.columns or "impliedVolatility" not in df.columns:
        return None

    tmp = df[["strike", "impliedVolatility"]].copy()
    tmp["strike_f"] = tmp["strike"].apply(lambda x: _safe_float(x, None))
    tmp["iv_f"] = tmp["impliedVolatility"].apply(lambda x: _safe_float(x, None))
    tmp = tmp[tmp["strike_f"].notna() & tmp["iv_f"].notna()]
    # 過濾盤後／盤前 Yahoo 假低 IV 壞值 (如 0.00001 或 0.015~0.03) 與極端壞值 (> 500%)
    tmp = tmp[(tmp["iv_f"] >= 0.05) & (tmp["iv_f"] <= 5.0)]
    if tmp.empty:
        return None

    tmp["dist"] = (tmp["strike_f"] - spot_price).abs()
    nearest_row = tmp.sort_values("dist").iloc[0]
    return float(nearest_row["iv_f"]) * 100.0


def compute_options_intel_from_chain(
    spot_price: float,
    calls_df,
    puts_df,
    expiry_str: str,
    dte_days: int | None = None,
) -> dict:
    """純函數：從單一期權鏈抽出現價 ±20% 內 Call Wall / Put Wall / ATM IV / 1 週預期波幅"""
    spot = _safe_float(spot_price, 0.0) or 0.0
    out: dict = {
        "spot": round(spot, 2) if spot > 0 else None,
        "expiry": expiry_str or "",
        "dte": int(dte_days) if dte_days is not None else None,
        "call_wall": None,
        "call_wall_oi": None,
        "call_wall_pct": None,
        "put_wall": None,
        "put_wall_oi": None,
        "put_wall_pct": None,
        "atm_iv_pct": None,
        "expected_move_1w_pct": None,
        "near_pc_oi_ratio": None,
        "cw_tight_tag": "",
        "iv_risk_tag": "",
    }
    if spot <= 0:
        return out

    upper_cap = spot * (1.0 + NEAR_SPOT_BAND_PCT)
    lower_cap = spot * (1.0 - NEAR_SPOT_BAND_PCT)

    near_call_oi = 0
    if calls_df is not None and not getattr(calls_df, "empty", True):
        c_df = calls_df.copy()
        c_df["strike_f"] = c_df["strike"].apply(lambda x: _safe_float(x, None))
        c_df["oi_f"] = c_df["openInterest"].apply(lambda x: _safe_float(x, 0.0) or 0.0)
        c_near = c_df[c_df["strike_f"].notna() & (c_df["strike_f"] >= spot * 0.995) & (c_df["strike_f"] <= upper_cap)]
        if not c_near.empty:
            near_call_oi = int(c_near["oi_f"].sum())
            best_c = c_near.sort_values(["oi_f", "strike_f"], ascending=[False, True]).iloc[0]
            best_c_oi = int(best_c["oi_f"])
            if best_c_oi >= MIN_WALL_OI:
                cw_strike = float(best_c["strike_f"])
                out["call_wall"] = round(cw_strike, 2)
                out["call_wall_oi"] = best_c_oi
                out["call_wall_pct"] = round((cw_strike - spot) / spot * 100.0, 1)

    near_put_oi = 0
    if puts_df is not None and not getattr(puts_df, "empty", True):
        p_df = puts_df.copy()
        p_df["strike_f"] = p_df["strike"].apply(lambda x: _safe_float(x, None))
        p_df["oi_f"] = p_df["openInterest"].apply(lambda x: _safe_float(x, 0.0) or 0.0)
        p_near = p_df[p_df["strike_f"].notna() & (p_df["strike_f"] >= lower_cap) & (p_df["strike_f"] <= spot * 1.005)]
        if not p_near.empty:
            near_put_oi = int(p_near["oi_f"].sum())
            best_p = p_near.sort_values(["oi_f", "strike_f"], ascending=[False, False]).iloc[0]
            best_p_oi = int(best_p["oi_f"])
            if best_p_oi >= MIN_WALL_OI:
                pw_strike = float(best_p["strike_f"])
                out["put_wall"] = round(pw_strike, 2)
                out["put_wall_oi"] = best_p_oi
                out["put_wall_pct"] = round((pw_strike - spot) / spot * 100.0, 1)

    if near_call_oi >= MIN_WALL_OI and near_put_oi >= 0:
        out["near_pc_oi_ratio"] = round(near_put_oi / near_call_oi, 2)

    c_iv = _extract_atm_iv_pct(spot, calls_df)
    p_iv = _extract_atm_iv_pct(spot, puts_df)
    valid_ivs = [v for v in (c_iv, p_iv) if v is not None]
    if valid_ivs:
        avg_iv = sum(valid_ivs) / len(valid_ivs)
        out["atm_iv_pct"] = round(avg_iv, 1)
        out["expected_move_1w_pct"] = round(avg_iv * math.sqrt(5.0 / 252.0), 1)

    cw_pct = out.get("call_wall_pct")
    if cw_pct is not None and 0.0 <= cw_pct <= 3.0:
        out["cw_tight_tag"] = f"🧱近Call牆({cw_pct:+.1f}%)"

    em_1w = out.get("expected_move_1w_pct")
    if em_1w is not None and em_1w >= 10.0:
        out["iv_risk_tag"] = f"⚠️高波幅(1W±{em_1w:.1f}%)"

    return out


def _fmt_oi_short(oi: int | None) -> str:
    if not oi or oi <= 0:
        return "0"
    if oi >= 1_000_000:
        return f"{oi / 1_000_000.0:.1f}M"
    if oi >= 1_000:
        return f"{oi / 1_000.0:.0f}k"
    return str(oi)


def _fmt_price_short(px: float | None) -> str:
    if px is None:
        return "-"
    return f"{int(px)}" if abs(px - round(px)) < 1e-6 else f"{px:.2f}".rstrip("0").rstrip(".")


def format_options_intel_summary(opt: dict | None) -> str:
    """回傳單行精簡中文期權摘要，無有效數據則回傳空字串"""
    if not isinstance(opt, dict):
        return ""
    parts: list[str] = []
    if opt.get("call_wall") is not None:
        parts.append(
            f"Call牆${_fmt_price_short(opt['call_wall'])}({float(opt['call_wall_pct']):+.1f}%,OI{_fmt_oi_short(opt.get('call_wall_oi'))})"
        )
    if opt.get("put_wall") is not None:
        parts.append(
            f"Put牆${_fmt_price_short(opt['put_wall'])}({float(opt['put_wall_pct']):+.1f}%,OI{_fmt_oi_short(opt.get('put_wall_oi'))})"
        )
    if opt.get("expected_move_1w_pct") is not None and opt.get("atm_iv_pct") is not None:
        parts.append(
            f"1W預期±{float(opt['expected_move_1w_pct']):.1f}%(IV{float(opt['atm_iv_pct']):.0f}%)"
        )
    if not parts:
        return ""

    tags = [t for t in (opt.get("cw_tight_tag"), opt.get("iv_risk_tag")) if t]
    exp_short = str(opt.get("expiry") or "")[5:]
    head = f"期權({exp_short})" if exp_short else "期權"
    tag_s = f" [{'·'.join(tags)}]" if tags else ""
    return f"{head}: {' | '.join(parts)}{tag_s}"


def format_options_brief_tag(opt: dict | None) -> str:
    """壓縮版短標籤（供第 5 區壓縮持倉行附註）"""
    if not isinstance(opt, dict):
        return ""
    bits: list[str] = []
    if opt.get("call_wall") is not None and opt.get("call_wall_pct") is not None:
        bits.append(f"Call牆${_fmt_price_short(opt['call_wall'])}({float(opt['call_wall_pct']):+.1f}%)")
    if opt.get("put_wall") is not None and opt.get("put_wall_pct") is not None:
        bits.append(f"Put牆${_fmt_price_short(opt['put_wall'])}({float(opt['put_wall_pct']):+.1f}%)")
    if opt.get("expected_move_1w_pct") is not None:
        bits.append(f"1W±{float(opt['expected_move_1w_pct']):.1f}%")
    if opt.get("iv_risk_tag"):
        bits.append("⚠️高IV")
    elif opt.get("cw_tight_tag"):
        bits.append("🧱近牆")
    return " · ".join(bits)


def append_options_snapshots(
    records: dict[str, dict],
    csv_path: str = DEFAULT_SNAPSHOT_CSV,
    date_hkt: str | None = None,
) -> int:
    """將當日美股期權情報以 (date_hkt, ticker) 去重寫入 CSV，作為日後真歷史回測素材"""
    if not records or not csv_path:
        return 0
    day_str = date_hkt or datetime.now(HK_TZ).strftime("%Y-%m-%d")

    existing_rows: dict[tuple[str, str], dict] = {}
    if os.path.exists(csv_path):
        try:
            with open(csv_path, "r", encoding="utf-8", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    d_k = str(row.get("date_hkt") or "").strip()
                    t_k = str(row.get("ticker") or "").strip().upper()
                    if d_k and t_k:
                        existing_rows[(d_k, t_k)] = {fld: row.get(fld, "") for fld in SNAPSHOT_FIELDS}
        except Exception:
            pass

    written = 0
    for raw_tk, opt in records.items():
        tk = str(raw_tk or "").strip().upper()
        if not tk or not isinstance(opt, dict):
            continue
        if not opt.get("expiry") and opt.get("atm_iv_pct") is None:
            continue
        row_obj = {
            "date_hkt": day_str,
            "ticker": tk,
            "spot": opt.get("spot") if opt.get("spot") is not None else "",
            "expiry": opt.get("expiry") or "",
            "dte": opt.get("dte") if opt.get("dte") is not None else "",
            "call_wall": opt.get("call_wall") if opt.get("call_wall") is not None else "",
            "call_wall_oi": opt.get("call_wall_oi") if opt.get("call_wall_oi") is not None else "",
            "call_wall_pct": opt.get("call_wall_pct") if opt.get("call_wall_pct") is not None else "",
            "put_wall": opt.get("put_wall") if opt.get("put_wall") is not None else "",
            "put_wall_oi": opt.get("put_wall_oi") if opt.get("put_wall_oi") is not None else "",
            "put_wall_pct": opt.get("put_wall_pct") if opt.get("put_wall_pct") is not None else "",
            "atm_iv_pct": opt.get("atm_iv_pct") if opt.get("atm_iv_pct") is not None else "",
            "expected_move_1w_pct": opt.get("expected_move_1w_pct") if opt.get("expected_move_1w_pct") is not None else "",
            "near_pc_oi_ratio": opt.get("near_pc_oi_ratio") if opt.get("near_pc_oi_ratio") is not None else "",
        }
        existing_rows[(day_str, tk)] = row_obj
        written += 1

    if written == 0:
        return 0

    os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
    ordered = [existing_rows[k] for k in sorted(existing_rows.keys())]
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SNAPSHOT_FIELDS)
        writer.writeheader()
        writer.writerows(ordered)
    return written


def _fetch_single_ticker_options(sym: str, spot_hint: float | None, ref_date: date) -> dict | None:
    tkr = yf.Ticker(sym)
    exps = list(getattr(tkr, "options", None) or [])
    exp_str, dte = select_swing_expiry(exps, ref_date)
    if not exp_str:
        return None

    spot = _safe_float(spot_hint, 0.0) or 0.0
    if spot <= 0:
        hist = tkr.history(period="5d")
        if hist is not None and not hist.empty:
            spot = float(hist["Close"].iloc[-1])
    if spot <= 0:
        return None

    chain = tkr.option_chain(exp_str)
    if chain is None:
        return None
    return compute_options_intel_from_chain(
        spot_price=spot,
        calls_df=getattr(chain, "calls", None),
        puts_df=getattr(chain, "puts", None),
        expiry_str=exp_str,
        dte_days=dte,
    )


def fetch_us_options_intel(
    tickers: list[str],
    spot_map: dict[str, float] | None = None,
    cache_path: str | None = None,
    snapshot_csv_path: str | None = DEFAULT_SNAPSHOT_CSV,
    now_dt: datetime | None = None,
    record_snapshot: bool = True,
) -> dict[str, dict]:
    """
    批次查詢美股近期（5–35 DTE）±20% 期權情報（含 6h 本機快取與每日 CSV 快照）。
    自動略過 .HK 標的；單股失敗靜默略過，絕不影響主掃描。
    """
    clean_tks: list[str] = []
    for raw_t in tickers:
        s = str(raw_t or "").strip().upper()
        if s and not s.endswith(".HK") and s not in clean_tks:
            clean_tks.append(s)
    if not clean_tks:
        return {}

    c_path = cache_path if cache_path is not None else _default_cache_path()
    cache: dict = {"items": {}}
    if c_path and os.path.exists(c_path):
        try:
            with open(c_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict) and isinstance(loaded.get("items"), dict):
                cache = loaded
        except Exception:
            pass

    now_ts = time.time()
    ref_hk = now_dt or datetime.now(HK_TZ)
    ref_us_date = ref_hk.astimezone(US_TZ).date()
    today_hk = ref_hk.strftime("%Y-%m-%d")

    items_cache = cache.setdefault("items", {})
    results: dict[str, dict] = {}
    cache_dirty = False
    spots = spot_map or {}

    for sym in clean_tks:
        cached_entry = items_cache.get(sym)
        if (
            isinstance(cached_entry, dict)
            and cached_entry.get("date_hkt") == today_hk
            and (now_ts - float(cached_entry.get("ts") or 0)) < CACHE_TTL_SECONDS
            and isinstance(cached_entry.get("data"), dict)
        ):
            results[sym] = cached_entry["data"]
            continue

        try:
            opt = _fetch_single_ticker_options(sym, spots.get(sym), ref_us_date)
        except Exception:
            opt = None

        if opt is not None:
            results[sym] = opt
            items_cache[sym] = {"date_hkt": today_hk, "ts": now_ts, "data": opt}
            cache_dirty = True

    if cache_dirty and c_path:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(c_path)), exist_ok=True)
            with open(c_path, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
        except Exception:
            pass

    if record_snapshot and snapshot_csv_path and results:
        try:
            append_options_snapshots(results, csv_path=snapshot_csv_path, date_hkt=today_hk)
        except Exception:
            pass

    return results
